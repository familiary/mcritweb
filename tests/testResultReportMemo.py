#!/usr/bin/python
"""The parsed matching report is memoized per job and cached file (issue #441).

`data.result` used to `json.load` the cached report and run `MatchingResult.fromDict`
on every view: every page of a table, every filter, every drill-down. At 95,650
matches that was most of a ~900 ms view. The parse is now kept, keyed on the job and
on the identity of the cached file it came from, and each request filters its own
shallow copy of it.
"""

import json
import os
import re

import pytest
from fixtureData import job_id_of
from mcrit.storage.MatchingResult import MatchingResult

from mcritweb.views import data
from mcritweb.views.memo import app_memo


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


JOB_ID = job_id_of("matches_for_sample")


@pytest.fixture
def parses(monkeypatch):
    """Every report MatchingResult.fromDict parses, in order."""
    parsed = []
    from_dict = MatchingResult.fromDict

    def counting(result_json):
        parsed.append(result_json)
        return from_dict(result_json)

    monkeypatch.setattr(data.MatchingResult, "fromDict", counting)
    return parsed


def cached_files(app):
    results = os.sep.join([app.instance_path, "cache", "results"])
    return sorted(os.sep.join([results, name]) for name in os.listdir(results) if name.endswith(f"-{JOB_ID}.json"))


def memoized_reports(app):
    memo = app_memo(app, "matching_reports", data.MATCHING_REPORT_MEMO_BYTES)
    return [value for value, _ in memo._entries.values()]


#: What differs between two renders of the same page other than the page itself: the
#: script nonce and the CSRF token.
PER_REQUEST = re.compile(r'nonce="[^"]*"|[0-9a-f]{128,}')


def page(client, query=""):
    response = client.get(f"/data/result/{JOB_ID}{query}")
    assert response.status_code == 200
    return PER_REQUEST.sub("", response.get_data(as_text=True))


def test_a_second_view_does_not_parse_the_report_again(client, as_role, parses, fake_mcrit):
    as_role("visitor")
    page(client)
    assert len(parses) == 1
    fake_mcrit.calls.clear()

    page(client, "?funp=2")
    page(client, "?filter_direct_min_score=50")
    page(client, "?famid=1")

    assert len(parses) == 1, "a view of a report already parsed parsed it again"
    assert not [call for call in fake_mcrit.calls if call[0] == "getResultForJob"]


def test_the_diagram_is_drawn_from_the_report_the_page_parsed(client, as_role, parses):
    as_role("visitor")
    page(client)
    response = client.get(f"/data/diagrams/{JOB_ID}.png")
    assert response.status_code == 200
    assert len(parses) == 1


def test_the_memo_is_bounded_by_the_size_of_the_reports_it_holds(client, as_role, parses, app, monkeypatch):
    """A parsed report takes about four times its file's size in memory, so the bound is
    in bytes of cached JSON, not in reports: one over the whole bound is not kept."""
    as_role("visitor")
    page(client)
    (path,) = cached_files(app)
    monkeypatch.setattr(data, "MATCHING_REPORT_MEMO_MIN_BYTES", 1)
    memo = app_memo(app, "matching_reports", data.MATCHING_REPORT_MEMO_BYTES)
    assert memo._weight == os.path.getsize(path)
    monkeypatch.setattr(memo, "_max_weight", os.path.getsize(path) - 1)
    memo.clear()

    page(client, "?funp=2")
    page(client, "?funp=3")

    assert len(parses) == 3, "a report heavier than the bound was kept"

def test_a_report_written_again_is_read_again(client, as_role, parses, app):
    """The key is the cached file's identity, so a rewrite is never answered stale."""
    as_role("visitor")
    assert "win.renamedfamily" not in page(client)
    (path,) = cached_files(app)
    with open(path) as fin:
        report = json.load(fin)
    report["matches"]["samples"][0]["family"] = "win.renamedfamily"
    with open(path, "w") as fout:
        json.dump(report, fout)
    # a rewrite within the same clock tick of a coarse filesystem still has to count
    stat = os.stat(path)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    assert "win.renamedfamily" in page(client)
    assert len(parses) == 2


def test_a_newer_cached_report_replaces_the_remembered_one(client, as_role, parses, app):
    as_role("visitor")
    page(client)
    (path,) = cached_files(app)
    with open(path) as fin:
        report = json.load(fin)
    report["matches"]["samples"][0]["family"] = "win.newerfamily"
    newer = os.sep.join([os.path.dirname(path), f"29991231-235959-{JOB_ID}.json"])
    with open(newer, "w") as fout:
        json.dump(report, fout)

    assert "win.newerfamily" in page(client)


def test_requests_do_not_share_what_they_filter_or_write(client, as_role, app):
    """Every view filters, and the drill-downs write offsets to the matches they show:
    none of it may reach the report the next request is handed."""
    as_role("visitor")
    first = page(client)
    for query in ("?filter_direct_min_score=99", "?famid=1", "?samid=1", "?funid=5", "?filter_exclude_library=on", "?funp=3"):
        page(client, query)

    assert page(client) == first
    (report,) = memoized_reports(app)
    shared = report.matching_result
    assert shared._filtered_function_matches is None and shared._filtered_sample_matches is None
    assert shared.filter_values == {}
    assert all(function_match.matched_offset is None for function_match in shared.function_matches)


def test_a_drill_down_shows_offsets_on_its_own_copy(client, as_role, app):
    as_role("visitor")
    page(client)
    (report,) = memoized_reports(app)
    request_copy = data.own_matching_result(report.matching_result)
    request_copy.filterToSampleId(1)
    request_copy.filtered_function_matches = data.own_function_matches(request_copy.filtered_function_matches)
    request_copy.filtered_function_matches[0].matched_offset = 0x401000

    assert report.matching_result.filtered_function_matches[0].matched_offset is None
    assert [vars_of(match) for match in request_copy.filtered_function_matches[1:]] == \
        [vars_of(match) for match in report.matching_result.function_matches if match.matched_sample_id == 1][1:]


def vars_of(function_match):
    return {name: getattr(function_match, name) for name in type(function_match).__slots__}


def test_a_query_is_named_on_its_own_copy(client, as_role, app, monkeypatch):
    """name_query_sample fills in the uploaded file's name; the shared report keeps
    the backend's empty one."""
    monkeypatch.setattr(data, "get_query_filename", lambda job_id: "upload.exe")
    as_role("visitor")
    query_job_id = job_id_of("matches_for_query")
    response = client.get(f"/data/result/{query_job_id}")
    assert response.status_code == 200
    assert "upload.exe" in response.get_data(as_text=True)
    (report,) = memoized_reports(app)
    assert report.matching_result.reference_sample_entry.filename == ""
