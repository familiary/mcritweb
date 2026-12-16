#!/usr/bin/python
"""No template writes an event handler attribute; `base.html`'s listeners drive the controls.

`script-src-attr 'none'` refuses `onclick=` and its kind, so an injected one is as dead as
an injected `<script>` (issue #367). That holds only while the templates have none of their
own: one that slips back in would be refused by the browser and its control would go dead.
The static check below reads every template under mcritweb/templates, so one added later
is held to it too. The browser checks drive the controls that used to carry a handler:
the paging links, the rows-per-page select and the sort headers (their URLs stay in data
attributes, a quote in a query value included), the picker's buttons and slider, and the
maintenance forms that ask first.

`playwright` is not a dependency and CI does not install it, so the browser half skips
there; the static half is what CI keeps.
"""

import os
import re
from urllib.parse import parse_qs, urlsplit

import pytest
import testContentSecurityPolicyBrowser as browser_harness
from fixtureData import job_id_of
from testContentSecurityPolicyBrowser import Watched

#: the harness's fixtures, which pytest finds here by name
browser = browser_harness.browser
live_server = browser_harness.live_server

TEMPLATES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcritweb", "templates")

#: An `on*=` attribute: not the `.` of a property assignment such as `script.onload = settled`,
#: and followed at once by a quoted or an unquoted value (`onclick=go()`), which keeps out a
#: comment's "onclick= attributes".
HANDLER_ATTRIBUTE = re.compile(r"""(?<![.\w-])on[a-z]+\s*=\s*["']|(?<![.\w-])on[a-z]+=[\w(]""")

#: The same inside a tag that a script or Python source builds as a string.
BUILT_HANDLER = re.compile(r"""<[a-zA-Z][^<>]*\son[a-z]+\s*=""")

PACKAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcritweb")
#: Vendored files, whose markup is not ours to change (and which build none of the page's).
VENDORED = ("jquery", "bootstrap", "dropzone", "sortablejs", "trace_CFG", "jquery-ui")

#: Templates allowed to keep a handler attribute, each with the reason. None needs one.
ALLOWED = {}


def templates():
    for folder, _, names in os.walk(TEMPLATES):
        for name in sorted(names):
            if name.endswith((".html", ".jinja", ".txt")):
                yield os.path.join(folder, name)


def test_no_template_writes_an_event_handler_attribute():
    found = {}
    for path in templates():
        relative = os.path.relpath(path, TEMPLATES).replace(os.sep, "/")
        with open(path, encoding="utf-8") as template:
            hits = [f"{number}: {line.strip()[:100]}" for number, line in enumerate(template, 1)
                    if HANDLER_ATTRIBUTE.search(line)]
        if hits and relative not in ALLOWED:
            found[relative] = hits
    assert found == {}, (
        "`script-src-attr 'none'` refuses these, so the control would do nothing: put the "
        "behaviour behind a data-* attribute and a listener (see base.html)")


def first_party_sources():
    for folder, _, names in os.walk(PACKAGE):
        relative = os.path.relpath(folder, PACKAGE)
        if relative.startswith("templates") or "__pycache__" in relative:
            continue
        for name in names:
            path = os.path.join(folder, name)
            if name.endswith(".py") or (name.endswith(".js") and relative.startswith("static")):
                if relative.startswith("static") and name.startswith(VENDORED) or "trace_CFG" in relative \
                        or any(part in VENDORED for part in relative.split(os.sep)):
                    continue
                yield path


def test_no_script_or_python_source_builds_an_event_handler_attribute():
    found = {}
    for path in first_party_sources():
        with open(path, encoding="utf-8") as source:
            hits = [f"{number}: {line.strip()[:100]}" for number, line in enumerate(source, 1)
                    if BUILT_HANDLER.search(line)]
        if hits:
            found[os.path.relpath(path, PACKAGE)] = hits
    assert found == {}


def test_the_source_scan_sees_a_built_handler():
    assert BUILT_HANDLER.search("""el.innerHTML = '<button onclick="go()">x</button>'""")
    assert not BUILT_HANDLER.search("script.onload = settled;")
    assert HANDLER_ATTRIBUTE.search("<button onclick=go()>")


def test_the_check_sees_a_handler_and_ignores_a_property_assignment():
    assert HANDLER_ATTRIBUTE.search('<button onclick="go()">')
    assert HANDLER_ATTRIBUTE.search("<input type='range' oninput='f(this.value)'>")
    assert HANDLER_ATTRIBUTE.search('<form method="post"\n onsubmit = "return ok()">')
    assert not HANDLER_ATTRIBUTE.search("script.onload = settled;")
    assert not HANDLER_ATTRIBUTE.search("window.onload = function() {")
    assert not HANDLER_ATTRIBUTE.search("// called from onclick=, which")
    assert not HANDLER_ATTRIBUTE.search("replaces onclick= attributes")
    assert not HANDLER_ATTRIBUTE.search('<button data-onclick="x" data-confirm-submit="Continue?">')


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


def test_a_rendered_page_has_no_handler_attribute(client, as_role):
    as_role("admin")
    for path in ("/explore/samples", "/analyze/compare?selected=0", "/admin/server",
                 f"/data/result/{job_id_of('cross_compare')}", "/settings"):
        body = client.get(path, follow_redirects=True).get_data(as_text=True)
        assert not re.search(r"""<[a-z][^<>]*\son[a-z]+=""", body), path


# --- in a browser ------------------------------------------------------------------------

@pytest.fixture
def admin(browser, app, live_server, make_user):
    return Watched(browser, app, make_user, "admin")


def test_an_injected_handler_attribute_does_not_run(admin, live_server):
    page = admin.page
    admin.open(live_server + "/explore/samples")
    page.evaluate("""() => {
        window.ran = false;
        document.body.insertAdjacentHTML("beforeend", '<button id="injected" onclick="window.ran = true">x</button>');
    }""")
    page.click("#injected")
    assert page.evaluate("() => window.ran") is False
    assert any("script-src-attr" in violation for violation in admin.violations())


def carried(url):
    return {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}


def test_the_paging_links_carry_the_pickers_state(admin, live_server):
    """Paging on a picker adds what the page's fetchState returns to the link's URL."""
    page = admin.page
    admin.open(live_server + "/analyze/compare?selected=0")
    page.check("#force_rematch")
    page.evaluate("""() => {
        const slider = document.getElementById("minhashBandRange");
        slider.value = "1";
        slider.dispatchEvent(new Event("input", {bubbles: true}));
    }""")
    assert "&nbsp;" not in page.inner_text("#minhashBandRange-currentSelection")
    link = page.locator("ul.pagination li.active a.page-link")
    assert link.get_attribute("data-page-state") == "fetchState"
    with page.expect_navigation(wait_until="commit"):
        link.click()
    arguments = carried(page.url)
    assert arguments["rematch"] == "true" and arguments["minhashBandRange"] == "1" and arguments["selected"] == "0", page.url
    admin.assert_clean()


def test_the_rows_per_page_select_keeps_the_pickers_state(admin, live_server):
    """The select under the selected samples of the cross compare adds fetchState's too."""
    page = admin.page
    admin.open(live_server + "/analyze/cross_compare?samples=0,1")
    page.check("#force_rematch")
    select = page.locator("select[aria-label='Rows per page'][data-page-state]").first
    with page.expect_navigation(wait_until="commit"):
        select.select_option("50")
    arguments = carried(page.url)
    assert arguments["rematch"] == "true" and arguments.get("psl") == "50", page.url
    assert arguments["samples"] == "0,1", page.url
    admin.assert_clean()


def test_the_rows_per_page_select_of_the_one_vs_n_picker_keeps_its_state(admin, live_server):
    page = admin.page
    admin.open(live_server + "/analyze/compare?selected=0")
    page.check("#force_rematch")
    with page.expect_navigation(wait_until="commit"):
        page.select_option("select[aria-label='Rows per page']", "50")
    arguments = carried(page.url)
    assert arguments["rematch"] == "true" and arguments["selected"] == "0" and arguments["limit"] == "50", page.url
    assert "_js_argument_provider" not in page.url
    admin.assert_clean()


@pytest.mark.parametrize("path", ["/explore/samples", "/explore/families", "/data/jobs"])
def test_the_rows_per_page_select_of_a_plain_widget_navigates(admin, live_server, path):
    page = admin.page
    admin.open(live_server + path)
    select = page.locator("select[aria-label='Rows per page']")
    assert select.get_attribute("data-limit-url")
    with page.expect_navigation(wait_until="commit"):
        select.select_option("100")
    assert carried(page.url).get("limit") == "100" or "100" in page.url, page.url
    admin.assert_clean()


def test_a_quote_in_a_query_value_stays_in_the_data_attribute(admin, live_server):
    """The paging and sort URLs are attribute values, never script, whatever they hold."""
    page = admin.page
    # alert is noted in sessionStorage, which outlives the navigation the select starts
    page.add_init_script("window.alert = () => sessionStorage.setItem('alerted', '1');")
    admin.open(live_server + "/explore/samples?zz=%27%2Calert(1)%2C%27")
    select = page.locator("select[aria-label='Rows per page']")
    assert "alert(1)" in select.get_attribute("data-limit-url")
    with page.expect_navigation(wait_until="commit"):
        select.select_option("50")
    assert carried(page.url)["zz"] == "',alert(1),'" and carried(page.url)["limit"] == "50", page.url
    assert page.evaluate("() => sessionStorage.getItem('alerted')") is None
    admin.assert_clean()


@pytest.mark.parametrize("path", ["/explore/functions", "/analyze/compare?selected=0"])
def test_a_sort_header_sorts_by_click_and_by_keyboard(admin, live_server, path):
    page = admin.page
    admin.open(live_server + path)
    header = page.locator("th.pointer[data-sort-url]").first
    assert header.get_attribute("role") == "button"
    with page.expect_navigation(wait_until="commit"):
        header.click()
    first = page.url
    assert "sort" in first.lower(), first
    page.wait_for_selector("th.pointer[data-sort-url]")
    header = page.locator("th.pointer[data-sort-url]").first
    header.focus()
    with page.expect_navigation(wait_until="commit"):
        page.keyboard.press("Enter")
    assert page.url != first
    admin.assert_clean()


def test_the_pickers_buttons_and_slider_work(admin, live_server):
    page = admin.page
    admin.open(live_server + "/analyze/compare?selected=0")
    page.evaluate("""() => {
        const slider = document.getElementById("minhashBandRange");
        slider.value = "0";
        slider.dispatchEvent(new Event("input", {bubbles: true}));
    }""")
    assert page.inner_text("#minhashBandRange-currentSelection").strip() == "Off"
    with page.expect_request(lambda request: "/analyze/compare/0" in request.url) as request:
        page.click("#button_match")
    assert "minhashBandRange=0" in request.value.url, request.value.url
    admin.assert_clean()


@pytest.mark.parametrize("picker", ["cross_compare", "unique_blocks"])
def test_removing_a_selected_sample_works(admin, live_server, picker):
    page = admin.page
    admin.open(live_server + f"/analyze/{picker}?samples=0,1")
    with page.expect_navigation(wait_until="commit"):
        page.locator("button[aria-label='Remove sample']").first.click()
    assert "samples=1" in page.url and "samples=0" not in page.url, page.url
    admin.assert_clean()


def test_a_maintenance_form_asks_first_and_then_posts_once(admin, live_server):
    # a page of its own: the Watched one dismisses every dialog, this one answers each
    page = admin.context.new_page()
    posted, asked, answer = [], [], [False]

    def stub(route):
        posted.append(route.request.url)
        route.fulfill(status=200, content_type="text/html", body="<p>scheduled</p>")

    def reply(dialog):
        asked.append(dialog.message)
        dialog.accept() if answer[0] else dialog.dismiss()

    page.on("dialog", reply)
    page.route("**/admin/schedule_*", stub)
    page.goto(live_server + "/admin/server")
    form = page.locator("form[data-confirm-submit]").first
    button = form.locator("button[type=submit]")
    question = form.get_attribute("data-confirm-submit")

    button.click()
    page.wait_for_timeout(300)
    assert asked == [question]
    assert posted == [] and button.is_enabled(), "a dismissed question still posted"

    answer[0] = True
    with page.expect_request("**/admin/schedule_*"):
        button.click()
    assert len(posted) == 1 and len(asked) == 2
    admin.assert_clean()


def test_a_page_registers_the_functions_its_markup_names(client, as_role):
    """A data-click can only reach what a page put in mcritActions."""
    as_role("admin")
    body = client.get("/analyze/compare?selected=0").get_data(as_text=True)
    for name in re.findall(r'data-(?:click|input|page-state)="(\w+)"', body):
        assert f"mcritActions.{name} = {name}" in body, name


@pytest.mark.parametrize("name", ["postTo", "mcritLoadDropzone", "alert", "csrfToken"])
def test_an_injected_data_click_cannot_call_an_unregistered_global(admin, live_server, name):
    page = admin.page
    admin.open(live_server + "/explore/samples")
    page.evaluate("""(name) => {
        window.calls = [];
        for (const global of ["postTo", "mcritLoadDropzone", "alert", "csrfToken"]) {
            window[global] = function () { window.calls.push(global); };
        }
        document.body.insertAdjacentHTML("beforeend",
            '<button id="injected" data-click="' + name + '" data-click-arg="/admin/server">x</button>' +
            '<select id="injected-input" data-input="' + name + '"><option>a</option></select>');
        document.getElementById("injected-input").dispatchEvent(new Event("input", {bubbles: true}));
    }""", name)
    page.click("#injected")
    assert page.evaluate("() => window.calls") == []
    admin.assert_clean()


def test_a_page_whose_state_function_is_missing_still_pages(admin, live_server):
    """The link was dead: the helper threw after preventDefault. It is a plain link then."""
    page = admin.page
    admin.open(live_server + "/analyze/compare?selected=0")
    page.evaluate("""() => document.querySelectorAll("[data-page-state]").forEach(
        (el) => el.setAttribute("data-page-state", "missing"))""")
    link = page.locator("ul.pagination li.active a.page-link")
    with page.expect_navigation(wait_until="commit"):
        link.click()
    assert carried(page.url)["selected"] == "0"
    admin.assert_clean()


def test_a_confirmed_post_asks_first_and_posts_once(admin, live_server):
    page = admin.page.context.new_page()
    posted, answer = [], [False]

    def reply(dialog):
        dialog.accept() if answer[0] else dialog.dismiss()

    page.on("dialog", reply)
    page.route("**/admin/regenerate_legacy_apitokens", lambda route: (
        posted.append(route.request.method), route.fulfill(status=200, content_type="text/html", body="<p>ok</p>")))
    page.goto(live_server + "/admin/server")
    page.evaluate("""() => document.body.insertAdjacentHTML("beforeend",
        '<button id="legacy" data-confirm-post="/admin/regenerate_legacy_apitokens" data-confirm-message="Sure?">x</button>')""")
    page.click("#legacy")
    page.wait_for_timeout(300)
    assert posted == []
    answer[0] = True
    with page.expect_request("**/admin/regenerate_legacy_apitokens"):
        page.click("#legacy")
    assert posted == ["POST"]


def test_a_goto_button_navigates(admin, live_server):
    page = admin.page
    admin.open(live_server + f"/data/result/{job_id_of('cross_compare')}")
    button = page.locator("button[data-goto*='order=']").first
    target = button.get_attribute("data-goto")
    with page.expect_navigation(wait_until="commit"):
        button.click()
    assert page.url.endswith(target), (page.url, target)
    admin.assert_clean()
