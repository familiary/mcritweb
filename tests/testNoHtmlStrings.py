#!/usr/bin/python
"""Our own scripts build no HTML from strings (#368).

Static checks first - no first-party script and no inline script writes a string into
`innerHTML` or another markup or script sink - then a browser test that a family name
which *is* markup shows literally in the suggestion list and creates no element.
testNoHtmlStringsBrowser.py does the same for the CFG viewers' highlighters. Trusted Types
are reported, not enforced: jQuery, Bootstrap and Dropzone still write `innerHTML`.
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


#: Files under static/ that are vendored and not ours to change; every other script is.
VENDORED = (
    "bootstrap-5.0.2-dist/", "sortablejs/", "trace_CFG/lib/", "jquery.js", "jquery-ui.js",
    "jquery-ui-sortable.js", "dropzone.js", "dropzone.min.js", "dropzone-patched.min.js",
)

#: Writing a string where the browser parses it as markup or runs it as script. Reading
#: `innerHTML`, as the CFG viewers' SVG export does, is no sink.
SINKS = re.compile(
    r"\.(?:innerHTML|outerHTML)\s*\+?=(?!=)"
    r"|\binsertAdjacentHTML\s*\("
    r"|\bdocument\.write(?:ln)?\s*\("
    r"|\bcreateContextualFragment\s*\("
    r"|\.html\s*\(\s*[^)\s]"
    r"|\.(?:append|prepend|after|before|replaceWith|wrap|wrapAll|wrapInner)\s*\(\s*[\"'`]\s*<"
    r"|\$\(\s*[\"'`]\s*<"
    r"|\b(?:setTimeout|setInterval)\s*\(\s*[\"'`]"
    r"|\bnew\s+Function\s*\("
    r"|\beval\s*\("
    r"|javascript:",
    re.IGNORECASE,
)

#: A line that is only a comment: commented-out code cannot run, and the CFG viewers
#: carry a lot of it.
COMMENT = re.compile(r"^\s*(?://|/\*|\*)")

INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE)


def sinks_in(source, where):
    return [f"{where}:{number}: {line.strip()}"
            for number, line in enumerate(source.split("\n"), start=1)
            if not COMMENT.match(line) and SINKS.search(line)]


def first_party_scripts():
    for directory, _, files in os.walk(STATIC_ROOT):
        for name in sorted(files):
            path = os.path.relpath(os.path.join(directory, name), STATIC_ROOT).replace(os.sep, "/")
            if name.endswith(".js") and not path.startswith(VENDORED):
                yield path


def test_no_script_of_ours_writes_a_string_into_a_sink():
    scripts = list(first_party_scripts())
    assert "trace_CFG/main.js" in scripts and "page_loading.js" in scripts
    found = [hit for path in scripts for hit in sinks_in(read(STATIC_ROOT, path), path)]
    assert found == [], "build nodes with createElement and textContent instead: " + "; ".join(found)


def test_no_inline_script_writes_a_string_into_a_sink():
    found = []
    for directory, _, files in os.walk(TEMPLATE_ROOT):
        for name in sorted(files):
            path = os.path.join(directory, name)
            where = os.path.relpath(path, TEMPLATE_ROOT)
            source = read(path)
            for script in INLINE_SCRIPT.findall(source):
                found += sinks_in(script, where)
            if re.search(r"=\s*[\"']\s*javascript:", source, re.IGNORECASE):
                found.append(f"{where}: a javascript: URL")
    assert found == []


@pytest.mark.parametrize("line, sink", [
    ("el.innerHTML = s;", True),
    ("el.innerHTML += s;", True),
    ("el.outerHTML = s;", True),
    ("el.insertAdjacentHTML('beforeend', s);", True),
    ("$(row).html(s);", True),
    ("$(row).append('<td>' + s + '</td>');", True),
    ("setTimeout('go()', 10);", True),
    ("text += svg.node().innerHTML;", False),
    ("if (el.innerHTML == s) {}", False),
    ("el.textContent = s;", False),
    ("// el.innerHTML = s;", False),
    ("setTimeout(search, 300);", False),
])
def test_the_scan_tells_a_sink_from_a_read(line, sink):
    assert bool(sinks_in(line, "x")) is sink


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
