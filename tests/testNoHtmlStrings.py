#!/usr/bin/python
"""Our own scripts build no HTML from strings for the type-ahead and the sliders (#368).

Static checks first, then a browser test that a family name which *is* markup shows
literally in the suggestion list and creates no element. Trusted Types are reported, not
enforced: jQuery and the vendored libraries still write `innerHTML`.
"""

import os
import re
import threading

import pytest
from conftest import session_cookie_for
from mcrit.storage.FamilyEntry import FamilyEntry

PACKAGE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcritweb")
STATIC_ROOT = os.path.join(PACKAGE_ROOT, "static")
TEMPLATE_ROOT = os.path.join(PACKAGE_ROOT, "templates")

SLIDER_TEMPLATES = (
    "compare.html",
    "compare_versus.html",
    "cross_compare.html",
    os.path.join("table", "submit_or_query_dropzone.html"),
)
NAME = "<b>&amp;\"x"


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as handle:
        return handle.read()


def test_the_type_ahead_builds_nodes_not_strings():
    source = read(STATIC_ROOT, "autocomplete.js")
    for sink in ("innerHTML", "insertAdjacentHTML", "outerHTML"):
        assert sink not in source, f"static/autocomplete.js still uses {sink}"
    assert "textContent" in source


@pytest.mark.parametrize("template", SLIDER_TEMPLATES)
def test_slider_labels_are_text(template):
    source = read(TEMPLATE_ROOT, template)
    assert "currentSelection" in source
    assert not re.search(r"currentSelection[^\n]*innerHTML", source)
    assert re.search(r"currentSelection[^\n]*textContent", source)


def test_trusted_types_are_reported_not_enforced(client):
    response = client.get("/login")
    assert response.mimetype == "text/html"
    assert response.headers["Content-Security-Policy-Report-Only"] == "require-trusted-types-for 'script'"
    assert "trusted-types" not in response.headers["Content-Security-Policy"]


def test_the_report_only_header_is_for_html_pages_only(client):
    response = client.get("/static/autocomplete.js")
    assert "Content-Security-Policy-Report-Only" not in response.headers


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


@pytest.fixture
def live_url(app):
    from werkzeug.serving import make_server

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.port}"
    finally:
        server.shutdown()
        thread.join(timeout=10)


def test_a_family_name_that_is_markup_shows_literally(app, fake_mcrit, live_url, make_user):
    sync_api = pytest.importorskip("playwright.sync_api")
    entry = fake_mcrit._families[1]
    fake_mcrit._families[1] = FamilyEntry.fromDict(dict(entry.toDict(), family_name=NAME))
    user_id = make_user("admin")
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as exc:  # noqa: BLE001 - a missing browser is a skip, not a failure
            pytest.skip(f"playwright has no chromium installed: {exc}")
        try:
            context = browser.new_context()
            context.add_cookies([{"name": "session", "value": session_cookie_for(app, user_id), "url": live_url}])
            page = context.new_page()
            page.goto(live_url + "/explore/families")
            page.wait_for_selector("#family_new_name", state="attached", timeout=15000)
            page.evaluate(
                "() => { const f = document.querySelector('#family_new_name');"
                " f.value = '<b>'; f.dispatchEvent(new Event('input')); }"
            )
            page.wait_for_function(
                "() => document.querySelectorAll('#family_new_name + .dropdown-menu .dropdown-item').length > 0",
                timeout=10000,
            )
            texts = page.evaluate(
                "() => [...document.querySelectorAll('#family_new_name + .dropdown-menu .dropdown-item')]"
                ".map(i => i.textContent)"
            )
            children = page.evaluate(
                "() => document.querySelectorAll('#family_new_name + .dropdown-menu b').length"
            )
            # a click on the highlighted part of a suggestion still picks it
            page.evaluate("() => document.querySelector('#family_new_name + .dropdown-menu .dropdown-item span').click()")
            picked = page.evaluate("() => document.querySelector('#family_new_name').value")
        finally:
            browser.close()
    assert NAME in texts, texts
    assert children == 0
    assert picked == NAME
