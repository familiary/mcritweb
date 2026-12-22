#!/usr/bin/python
"""What the pages say about themselves, and the shortcuts past a detour (issue #454).

The browser tests need playwright with a chromium build; without either they skip, as in CI.
"""

import os
import re

import pytest
from conftest import session_cookie_for
from fixtureData import job_id_of
from testDropzoneBrowser import live_url  # noqa: F401 - the app on a real socket

from mcritweb import manual


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


def text_of(response):
    assert response.status_code == 200
    return response.get_data(as_text=True)


@pytest.mark.parametrize("path, anchor", [
    ("/analyze/compare", "compare-1vsn"),
    ("/analyze/compare_versus", "compare-1vs1"),
    ("/analyze/cross_compare", "cross-compare"),
])
def test_a_compare_picker_explains_itself_and_its_options(client, as_role, path, anchor):
    as_role("visitor")

    page = text_of(client.get(path))

    assert f'href="/help#{anchor}"' in page
    assert "Force rematch runs the job again" in page
    assert "at least 4, 2 or 1 index bands" in page


@pytest.mark.parametrize("anchor", ["compare-1vsn", "compare-1vs1", "cross-compare", "query", "result-columns"])
def test_the_manual_has_every_section_the_pages_link_to(app, anchor):
    assert f'id="{anchor}"' in manual.render("")


def test_home_offers_a_search_and_the_shortcuts_of_the_role(client, as_role):
    as_role("visitor")

    page = text_of(client.get("/"))

    assert 'action="/explore/search"' in page
    assert 'href="/data/ingest/query"' in page
    assert 'href="/data/ingest/submit"' not in page


def test_a_contributor_can_submit_from_home(client, as_role):
    as_role("contributor")

    assert 'href="/data/ingest/submit"' in text_of(client.get("/"))


def test_a_pending_account_gets_no_search_or_shortcuts(client, as_role):
    as_role("pending")

    page = text_of(client.get("/"))

    assert 'action="/explore/search"' not in page


def test_the_sample_page_offers_to_find_similar_samples(client, as_role):
    as_role("visitor")

    page = text_of(client.get("/explore/samples/0"))

    assert re.search(r'id="button_find_similar" href="/analyze/compare\?[^"]*selected=0', page)
    assert "Next: " not in page


def test_a_sample_reached_from_a_submission_says_what_is_next(client, as_role):
    as_role("contributor")

    assert "find similar samples</a> for this sample" in text_of(client.get("/explore/samples/0?submitted=1"))


@pytest.mark.parametrize("report", ["matches_for_sample", "matches_for_sample_vs"])
def test_a_result_leads_back_to_its_job_and_explains_its_columns(client, as_role, report):
    as_role("contributor")
    job_id = job_id_of(report)

    page = text_of(client.get(f"/data/result/{job_id}"))

    assert f'href="/data/jobs/{job_id}"' in page
    assert f'data-post="/data/jobs/{job_id}/rerun"' in page
    assert "Modify configuration" in page
    assert 'href="/help#result-columns"' in page
    assert '<abbr title="MinHash (fuzzy) matches">Min#</abbr>' in page


def test_a_visitor_is_offered_no_rerun_on_a_result(client, as_role):
    as_role("visitor")

    page = text_of(client.get(f"/data/result/{job_id_of('matches_for_sample')}"))

    assert "Modify configuration" in page
    assert "/rerun" not in page


def test_a_job_page_links_the_samples_it_is_about(client, as_role):
    as_role("visitor")

    page = text_of(client.get(f"/data/jobs/{job_id_of('matches_for_sample_vs')}"))

    assert re.search(r'Samples:</td>\s*<td valign="middle"><a href="/explore/samples/\d+">', page)


def test_the_upload_form_explains_its_file_kinds_and_states_the_cap(client, as_role):
    as_role("visitor")

    page = text_of(client.get("/data/ingest/query"))

    assert "Unmapped: a file as it is on disk" in page
    assert "Up to 1.0 MiB for your account." in page
    assert 'data-query-limit="1048576"' in page


def test_no_cap_is_stated_where_none_applies(client, as_role):
    as_role("contributor")

    page = text_of(client.get("/data/ingest/query"))

    assert "for your account" not in page
    assert "data-query-limit" not in page


def test_the_query_cap_says_nothing_about_adding_a_sample(app, client, as_role):
    app.config["QUERY_UPLOAD_LIMITS"] = {"contributor": 1024}
    as_role("contributor")

    assert "data-query-limit" not in text_of(client.get("/data/ingest/submit"))


@pytest.fixture
def browser_page(app, live_url, make_user):  # noqa: F811
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(executable_path=os.environ.get("MCRITWEB_CHROMIUM") or None)
        except Exception as exc:  # noqa: BLE001 - a missing browser is a skip, not a failure
            pytest.skip(f"playwright has no chromium installed: {exc}")

        def open_as(role):
            context = browser.new_context()
            context.add_cookies([{"name": "session", "value": session_cookie_for(app, make_user(role)), "url": live_url}])
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            return page, errors

        yield open_as
        browser.close()


def choose_file(page, content):
    page.wait_for_function("() => window.Dropzone && document.getElementById('myDropzone').dropzone")
    # the file name fills the form in from the server's answer, which sets the radios
    with page.expect_response("**/data/request_filename_info"):
        page.set_input_files("input.dz-hidden-input", files=[{"name": "sample.bin", "mimeType": "application/octet-stream", "buffer": content}])
    page.wait_for_timeout(200)


def test_a_dump_without_a_base_address_is_not_uploaded(browser_page, live_url):  # noqa: F811
    page, errors = browser_page("contributor")
    uploads = []
    page.on("request", lambda request: uploads.append(request.url) if request.method == "POST" and request.url.endswith("/data/submit") else None)
    page.goto(live_url + "/data/ingest/submit")
    choose_file(page, b"MZ" * 16)
    page.check("#dumped")

    assert page.is_visible("#base_addr")
    page.fill("#base_addr", "")
    page.click("#submit-dropzone")

    page.wait_for_selector("#dropzone-refusal:has-text('base address')")
    page.fill("#base_addr", "0x400000")
    page.click("#submit-dropzone")
    page.wait_for_selector("#dropzone-refusal:has-text('bitness')")
    assert uploads == []
    assert errors == []


def test_a_query_over_the_cap_is_said_on_choosing_it_and_not_uploaded(browser_page, live_url):  # noqa: F811
    page, errors = browser_page("visitor")
    uploads = []
    page.on("request", lambda request: uploads.append(request.url) if request.method == "POST" and request.url.endswith("/analyze/query") else None)
    page.goto(live_url + "/data/ingest/query")
    choose_file(page, b"M" * (2**20 + 1))

    page.wait_for_selector("#dropzone-refusal:has-text('up to 1.0 MiB')")
    page.click("#submit-dropzone")
    page.wait_for_timeout(500)

    assert uploads == []
    assert errors == []


def datalist(page):
    return page.eval_on_selector_all("#recent_functions option", "options => options.map(option => option.value)")


def test_compare_with_function_suggests_the_functions_opened_before(browser_page, live_url, corpus_mcrit):  # noqa: F811
    first, second = [function_id for function_id in sorted(corpus_mcrit._functions) if function_id >= 0][:2]
    page, errors = browser_page("visitor")

    page.goto(f"{live_url}/explore/functions/{first}")
    page.wait_for_load_state("load")
    assert datalist(page) == []
    page.goto(f"{live_url}/explore/functions/{second}")
    page.wait_for_load_state("load")

    assert datalist(page) == [str(first)]
    assert errors == []


@pytest.mark.parametrize("break_storage", [
    "Object.defineProperty(window, 'localStorage', {get() { throw new Error('blocked'); }})",
    "localStorage.getItem = () => 'not json'",
])
def test_the_function_page_does_without_storage(browser_page, live_url, corpus_mcrit, break_storage):  # noqa: F811
    function_id = [function_id for function_id in sorted(corpus_mcrit._functions) if function_id >= 0][0]
    page, errors = browser_page("visitor")
    page.add_init_script(break_storage)

    page.goto(f"{live_url}/explore/functions/{function_id}")
    page.wait_for_load_state("load")

    assert datalist(page) == []
    assert errors == []
