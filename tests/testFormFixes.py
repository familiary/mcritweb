#!/usr/bin/python
"""Small form fixes (#370): double submits, button labels, named forms, fieldsets,
hidden id holders, and a link that is a link.

The double-submit test needs a browser and skips where `playwright` is not installed.
"""

import os
import re
from pathlib import Path

import pytest
from conftest import session_cookie_for
from fixtureData import job_id_of
from testFunctionVsBrowser import live_server  # noqa: F401 - a fixture

from mcritweb.db import ServerInfo

STATIC = Path(__file__).resolve().parent.parent / "mcritweb" / "static"


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


def page(client, path, as_role, role="admin"):
    as_role(role)
    response = client.get(path)
    assert response.status_code == 200, path
    return response.get_data(as_text=True)


def tags(html, name):
    return re.findall(r"<%s\b[^>]*>" % name, html)


def labelled_ids(tag):
    match = re.search(r'aria-labelledby="([^"]*)"', tag)
    return match.group(1).split() if match else []


def assert_forms_are_named(html, forms):
    """Every given form tag has an aria-label, or aria-labelledby ids that exist."""
    assert forms
    for tag in forms:
        if "aria-label=" in tag:
            continue
        ids = labelled_ids(tag)
        assert ids, tag
        for target in ids:
            assert 'id="%s"' % target in html, (target, tag)


# 1. double submits


def test_post_action_disables_the_submitter_of_post_forms_only():
    script = (STATIC / "post_action.js").read_text()

    assert 'addEventListener("submit"' in script
    assert "event.submitter" in script and "defaultPrevented" in script
    assert 'addEventListener("pageshow"' in script and "persisted" in script


def test_the_export_form_keeps_its_button_usable(client, as_role):
    """Its answer is a file download, the page stays, and a disabled Export button
    would not come back until a reload."""
    script = (STATIC / "post_action.js").read_text(encoding="utf-8")
    assert 'form.hasAttribute("data-keeps-page")' in script
    as_role("contributor")
    page = client.get("/data/export").get_data(as_text=True)
    assert re.search(r"<form[^>]*data-keeps-page", page), page


def test_the_admin_forms_keep_their_confirm_and_lose_the_inline_disable(client, as_role):
    html = page(client, "/admin/server", as_role)

    forms = [tag for tag in tags(html, "form") if "schedule_" in tag]
    assert len(forms) == 6
    for tag in forms:
        assert "if (!window.confirm('This schedules a job over the whole corpus. Continue?')) { return false; }" in tag
        assert "disabled" not in tag


# 2. labels


@pytest.mark.parametrize(
    "path, labels",
    [
        ("/settings", ["Change username", "Change password", "Save default filter"]),
        ("/admin/server", ["Change backend server"]),
        ("/explore/families", ["Save family"]),
        ("/explore/samples", ["Save sample"]),
        ("/explore/samples/0", ["Save sample"]),
    ],
)
def test_the_buttons_say_what_they_do(client, as_role, path, labels):
    html = page(client, path, as_role)

    for label in labels:
        assert re.search(r">\s*%s\s*</button>" % label, html), label
    assert "Confirm Change" not in html or path == "/settings"  # the theme form keeps its own
    assert "Submit Changes" not in html


def test_the_cross_result_sample_dialog_says_save_sample(client, as_role):
    html = page(client, f"/data/result/{job_id_of('cross_compare')}", as_role)

    assert ">Save sample</button>" in html
    assert "Submit Changes" not in html


# 3. named forms


def test_the_admin_server_forms_are_named(client, as_role):
    html = page(client, "/admin/server", as_role)

    forms = [tag for tag in tags(html, "form") if 'method=\'post\'' in tag]
    assert len(forms) == 8
    assert_forms_are_named(html, forms)
    assert len({tuple(labelled_ids(tag)) for tag in forms}) == 8


def test_the_settings_forms_are_named(client, as_role):
    html = page(client, "/settings", as_role)

    # username, password, default filter and theme; the account-deletion form is there
    # too unless this account is one the instance keeps (the first one is)
    named = [tag for tag in tags(html, "form") if "aria-labelledby" in tag]
    assert len(named) >= 4
    assert_forms_are_named(html, named)


def test_the_result_forms_are_named(client, as_role):
    html = page(client, f"/data/result/{job_id_of('matches_for_sample')}", as_role)

    filters = [tag for tag in tags(html, "form") if "method='GET'" in tag and "filter" not in tag and "#" in tag]
    assert len(filters) == 2
    assert_forms_are_named(html, filters)


def test_the_promote_form_is_named():
    template = (STATIC.parent / "templates" / "result_compare_all.html").read_text()

    form = next(tag for tag in tags(template, "form") if "promote_query" in tag)
    assert 'aria-label="Promote to sample"' in form


# 4. fieldsets in the default filter


def test_the_default_filter_groups_its_fields_in_fieldsets(client, as_role):
    html = page(client, "/settings", as_role)

    assert "<h3>Family / Sample result filter</h3>" not in html
    assert "<h3>Function result filter</h3>" not in html
    for title in ("Family / Sample result filter", "Function result filter"):
        assert re.search(r'<fieldset[^>]*>\s*<legend class="h3">%s</legend>' % re.escape(title), html), title


# 5. id holders


@pytest.mark.parametrize("path, name", [("/explore/families", "family_id"), ("/explore/samples", "sample_id"), ("/explore/samples/0", "sample_id")])
def test_the_id_holders_are_hidden_inputs(client, as_role, path, name):
    html = page(client, path, as_role)

    holder = next(tag for tag in tags(html, "input") if 'id="%s"' % name in tag)
    assert 'type="hidden"' in holder and " hidden" not in holder.replace('type="hidden"', "")


# 6. the hash list link


def test_initialize_from_hash_list_is_a_link(client, as_role):
    html = page(client, "/analyze/cross_compare", as_role)

    assert "goInitCrossFromHashlist" not in html
    link = next(tag for tag in tags(html, "a") if 'id="btn-hashlist"' in tag)
    assert 'href="/analyze/cross_compare_from_hash_list"' in link
    assert "btn btn-outline-primary" in link
    assert "Initialize from hash list</a>" in html


# 1, in a browser


def test_a_double_click_submits_once_and_the_submitter_still_arrives(app, live_server, make_user, recording_mcrit):  # noqa: F811
    sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")
    app.config["MCRIT_CLIENT_FACTORY"] = lambda **kwargs: recording_mcrit
    with app.app_context():
        server_info = ServerInfo.fromDb()
        server_info.server_token = "s3cr3t"
        server_info.saveToDb()
    cookie = session_cookie_for(app, make_user(role="admin"))

    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(executable_path=os.environ.get("MCRITWEB_CHROMIUM") or None)
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            context = browser.new_context()
            context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": cookie, "domain": "127.0.0.1", "path": "/"}])
            browser_page = context.new_page()
            browser_page.set_default_timeout(20000)
            posts = []
            browser_page.on("request", lambda request: posts.append(request) if request.method == "POST" else None)
            browser_page.on("dialog", lambda dialog: dialog.accept())

            # a confirm()ed form: the double click posts once
            browser_page.goto(f"{live_server}/admin/server")
            with browser_page.expect_request(lambda request: request.method == "POST"):
                browser_page.locator("#maintenance-recalc_pichashes").dblclick()
            browser_page.wait_for_timeout(500)
            assert [request.url.rsplit("/", 1)[1] for request in posts] == ["schedule_recalc_pichashes"]

            # the submitter's own name=value is still sent although the button is disabled
            # after it is clicked. A 204 answer leaves the page where it is, so the button
            # can be looked at afterwards.
            posts.clear()
            sent = []

            def answer(route):
                sent.append(route.request.post_data)
                route.fulfill(status=204)

            browser_page.route("**/admin/change_server", answer)
            browser_page.goto(f"{live_server}/admin/server")
            button = browser_page.locator("button[name=remove_server_token]")
            button.click()
            browser_page.wait_for_function("() => document.querySelector('button[name=remove_server_token]').disabled")
            button.click(force=True, timeout=1000)
            browser_page.wait_for_timeout(300)
            assert len(sent) == 1
            assert "remove_server_token=1" in sent[0]
        finally:
            browser.close()
