#!/usr/bin/python
"""The pair counts and the "Only in A" / "Only in B" tables of the 1-vs-1 page (issue #451).

The report is the captured one of samples 1 and 3. The function lists are made up here:
every function the report matched, plus a few that it did not.
"""

import copy
import re

import pytest
from fixtureData import CorpusMcritClient, job_id_of, load
from mcrit.storage.MatchingResult import MatchingResult

from mcritweb.db import UserFilters
from mcritweb.views.compare_vs_functions import matching_settings, pair_counts, was_comparable

REPORT = "matches_for_sample_vs"
JOB_ID = job_id_of(REPORT)
URL = f"/data/result/{JOB_ID}"
SHOW = f"{URL}?unmatched=show"

# unmatched functions added to each list: id, offset, instructions, minhash, pichash, name
EXTRA = {
    1: [(900001, 0x500000, 80, "ab", 11, "only_a_large"), (900002, 0x500100, 3, "", 0, "only_a_tiny"),
        (900003, 0x500200, 12, "", 12, "only_a_pichash")],
    3: [(910001, 0x600000, 40, "ab", 21, "only_b_large")],
}


def function_dict(sample_id, function_id, offset=0x401000, instructions=20, minhash="ab", pichash=1, name=""):
    return {
        "architecture": "intel", "binweight": instructions * 3.0, "family_id": 1, "function_id": function_id,
        "function_name": name, "function_labels": [], "matches": {}, "minhash": minhash,
        "minhash_shingle_composition": {}, "num_blocks": 2, "num_instructions": instructions, "offset": offset,
        "pichash": pichash, "picblockhashes": [], "sample_id": sample_id,
    }


def report_matches():
    return MatchingResult.fromDict(load(f"{REPORT}.result")).function_matches


class Backend(CorpusMcritClient):
    """The corpus, answering `sample_id:N` searches a page of two hundred at a time."""

    def __init__(self):
        super().__init__()
        matches = report_matches()
        matched = {1: {match.function_id for match in matches}, 3: {match.matched_function_id for match in matches}}
        self.lists = {
            sample_id: [function_dict(sample_id, function_id) for function_id in sorted(matched[sample_id])]
            + [function_dict(sample_id, *extra) for extra in EXTRA[sample_id]]
            for sample_id in (1, 3)
        }

    def search_functions(self, search_term="", cursor=None, **kwargs):
        self._record("search_functions", search_term, cursor=cursor, **kwargs)
        entries = self.lists.get(int(search_term.split(":")[1]))
        if entries is None:
            return None
        start = int(cursor or 0)
        following = str(start + 200) if start + 200 < len(entries) else None
        page = {str(entry["function_id"]): entry for entry in entries[start:start + 200]}
        return {"search_results": page, "cursor": {"forward": following, "backward": None}, "id_match": None}


@pytest.fixture
def fake_mcrit():
    return Backend()


@pytest.fixture
def visitor(client, as_role):
    as_role("visitor")
    return client


def page(client, url=SHOW):
    response = client.get(url)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def side(html, label):
    """The part of the page under "Only in <label>"."""
    return re.split(r'<h\d[^>]*>(?=Only in|Matching Method)', html.split(f'id="only-{label}">')[1])[0]


def listed(html, label):
    return re.findall(r"only_[ab]_\w+", side(html, label))


def searches(fake):
    return [call for call in fake.calls if call[0] == "search_functions"]


def test_counts_without_fetching_the_lists(visitor, fake_mcrit):
    html = page(visitor, URL)
    matches = report_matches()
    identical = sum(match.match_is_pichash for match in matches)
    changed = sum(not match.match_is_pichash and match.matched_score < 100 for match in matches)
    assert identical and changed
    assert f"<strong>{identical}</strong> identical" in html
    assert f"<strong>{changed}</strong> changed" in html
    assert "unmatched=show#unmatched" in html
    assert 'id="only-a"' not in html
    assert not searches(fake_mcrit)


def test_lists_what_neither_side_matched(visitor, fake_mcrit):
    html = page(visitor)
    assert listed(html, "a") == ["only_a_large", "only_a_tiny", "only_a_pichash"]
    assert listed(html, "b") == ["only_b_large"]
    assert "3 of " in side(html, "a")
    assert "1 of them not compared" in side(html, "a")
    assert side(html, "a").count("no counterpart</td>") == 2
    assert "/explore/functions/900001" in html
    assert "no MinHash score of" in html
    # both lists are longer than one search page
    assert len(searches(fake_mcrit)) > 2


@pytest.mark.parametrize("query", [
    "&filter_function_min_score=100", "&filter_function_max_score=1",
    "&filter_exclude_pic=on", "&filter_exclude_library=on",
])
def test_page_filters_change_neither_counts_nor_lists(visitor, query):
    plain = page(visitor)
    filtered = page(visitor, SHOW + query)
    for label in ("a", "b"):
        assert listed(filtered, label) == listed(plain, label)
    assert re.findall(r"<strong>\d+</strong>", filtered) == re.findall(r"<strong>\d+</strong>", plain)


def test_saved_filters_change_nothing(app, client, as_role):
    user_id = as_role("visitor")
    plain = page(client)
    with app.app_context():
        UserFilters.fromDict(user_id, {"filter_function_min_score": 100, "filter_exclude_pic": True}).saveToDb()
    assert listed(page(client), "a") == listed(plain, "a")
    assert re.findall(r"<strong>\d+</strong>", page(client)) == re.findall(r"<strong>\d+</strong>", plain)


def test_sorting_and_paging(visitor, fake_mcrit):
    html = page(visitor, SHOW + "&oapsort=num_instructions&oapasc=false")
    assert listed(html, "a") == ["only_a_large", "only_a_pichash", "only_a_tiny"]
    fake_mcrit.lists[1] += [function_dict(1, 920000 + i, 0x700000 + i, name=f"only_a_{i:02}") for i in range(30)]
    first = page(visitor, SHOW + "&oal=10")
    second = page(visitor, SHOW + "&oal=10&oap=2")
    assert len(listed(first, "a")) == len(listed(second, "a")) == 10
    assert not set(listed(first, "a")) & set(listed(second, "a"))
    assert "unmatched=show" in side(first, "a")


@pytest.mark.parametrize("query", ["&oap=x&oal=7&oapsort=nonsense", "&oap=999&obp=-1&obpsort=offset&obpasc=maybe"])
def test_bad_parameters(visitor, query):
    assert listed(page(visitor, SHOW + query), "b") == ["only_b_large"]


def test_deleted_sample(visitor, fake_mcrit):
    del fake_mcrit._samples[1]
    html = page(visitor)
    assert "no longer in the collection" in side(html, "a")
    assert listed(html, "b") == ["only_b_large"]


def test_replaced_functions_are_not_reported_as_missing(visitor, fake_mcrit):
    fake_mcrit.lists[1] = [function_dict(1, 930000, name="only_a_new")]
    html = page(visitor)
    assert "have changed since the job ran" in side(html, "a")
    assert not listed(html, "a")


def test_failed_function_search(visitor, fake_mcrit):
    del fake_mcrit.lists[3]
    assert "did not return the function list" in side(page(visitor), "b")


def altered_report(fake_mcrit, change):
    job, result = fake_mcrit._jobs[JOB_ID]
    result = copy.deepcopy(result)
    change(result)
    fake_mcrit._jobs[JOB_ID] = (job, result)


def test_query_side_has_no_list(visitor, fake_mcrit):
    altered_report(fake_mcrit, lambda result: result["other_sample_info"].update(sample_id=-3))
    # the report's matches name sample 3, which is no longer the other side
    html = page(visitor)
    assert "This side is a query" in side(html, "b")
    assert "sample_id:-3" not in [call[1][0] for call in searches(fake_mcrit)]


def test_same_sample_on_both_sides(visitor, fake_mcrit):
    altered_report(fake_mcrit, lambda result: result["other_sample_info"].update(sample_id=1))
    html = page(visitor)
    assert "Both sides are the same sample" in side(html, "a")
    assert not searches(fake_mcrit)


def test_job_thresholds_are_the_ones_named(visitor, fake_mcrit):
    applied = {"minhash_threshold": 85, "pichash_size": 30, "band_matches_required": 2}
    altered_report(fake_mcrit, lambda result: result["info"].update(matching={"applied": applied}))
    html = page(visitor)
    assert "no MinHash score of 85 or more" in html
    assert "compared from 30 instructions" in html
    assert "does not record its settings" not in html


def test_job_without_minhash_matching(visitor, fake_mcrit):
    applied = {"minhash_threshold": 50, "pichash_size": 10, "band_matches_required": 0}
    altered_report(fake_mcrit, lambda result: result["info"].update(matching={"applied": applied}))
    html = page(visitor)
    assert "MinHash matching was off" in html
    assert "3 of them not compared" not in side(html, "a")
    assert side(html, "a").count("no counterpart</td>") == 2


def test_different_architectures_are_named(visitor, fake_mcrit):
    altered_report(fake_mcrit, lambda result: result["other_sample_info"].update(architecture="arm"))
    assert "different architectures" in page(visitor, URL)


def test_settings_fall_back_to_the_job_parameters_and_then_mcrit():
    result = MatchingResult.fromDict(load(f"{REPORT}.result"))
    assert matching_settings(result, {"pichash_size": 25})["pichash_size"] == 25
    assert matching_settings(result, None)["pichash_size"] == 10
    assert not matching_settings(result, None)["is_recorded"]


def test_comparable_functions():
    settings = {"band_matches_required": 2, "pichash_size": 10}

    def entry(instructions, minhash, pichash):
        from mcrit.storage.FunctionEntry import FunctionEntry
        return FunctionEntry.fromDict(function_dict(1, 1, instructions=instructions, minhash=minhash, pichash=pichash))

    assert was_comparable(entry(3, "ab", 0), settings)
    assert was_comparable(entry(10, "", 5), settings)
    assert not was_comparable(entry(9, "", 5), settings)
    assert not was_comparable(entry(50, "", 0), settings)


def test_pairs_with_full_minhash_score_but_no_pichash_are_neither():
    result = MatchingResult.fromDict(load(f"{REPORT}.result"))
    match = next(match for match in result.function_matches if not match.match_is_pichash)
    before = pair_counts(result)
    match.matched_score = 100
    assert pair_counts(result)["same_minhash"] == before["same_minhash"] + 1


@pytest.mark.parametrize("role", [None, "pending"])
def test_permissions(client, make_user, as_role, fake_mcrit, role):
    if role is None:
        make_user("admin")
    else:
        as_role(role)
    response = client.get(SHOW)
    assert response.status_code in (302, 403)
    assert not searches(fake_mcrit)
