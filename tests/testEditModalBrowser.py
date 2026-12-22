#!/usr/bin/python
"""The edit and delete dialogs, in a browser (#452, #453).

One dialog of each kind per page, filled from the button that opens it. The edit dialog only
saves; deleting has a dialog of its own, which names what goes, starts on Cancel and, closed,
gives the focus back to the button that opened it. Both are checked in the light and the dark
theme.

`playwright` is not a dependency of this project and CI does not install it, so this module
skips there rather than failing.
"""

import threading

import pytest
from conftest import session_cookie_for
from fixtureData import job_id_of
from werkzeug.serving import make_server

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

#: a name that would run, or end an attribute, if a dialog did not treat it as text
HOSTILE = "\"><img src=x onerror=\"window.injected=1\">'<b>x</b>"

PAGES = ["/explore/samples", "/explore/samples/0", "cross_compare", "/explore/families", "/explore/families/1"]


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    sample = corpus_mcrit.getSampleById(0)
    sample.version = HOSTILE
    sample.component = "loader"
    corpus_mcrit.getFamily(1).family_name = HOSTILE
    return corpus_mcrit


@pytest.fixture
def live_server(app):
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()


@pytest.fixture(params=["light", "dark"])
def theme(request):
    return request.param


@pytest.fixture
def page(app, make_user, theme):
    cookie = session_cookie_for(app, make_user(role="contributor"))
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            context = browser.new_context(color_scheme=theme)
            context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": cookie, "domain": "127.0.0.1", "path": "/"}])
            page = context.new_page()
            page.problems = []
            page.on("pageerror", lambda error: page.problems.append(str(error)))
            page.on("console", lambda message: message.type == "error" and page.problems.append(message.text))
            yield page
        finally:
            browser.close()


def go(page, live_server, path):
    page.goto(live_server + (f"/data/result/{job_id_of('cross_compare')}" if path == "cross_compare" else path))
    page.wait_for_function("() => window.bootstrap !== undefined")


def open_and_wait_until_shown(page, dialog, opener):
    """Bootstrap 5.0.2 adds `.show` when the show transition starts and ignores Escape until
    it ends, so `.show` alone is too early to press Escape on: wait for `shown.bs.modal`."""
    page.evaluate(
        "(dialog) => { window.mcritDialogShown = false;"
        " document.querySelector(dialog).addEventListener('shown.bs.modal', () => { window.mcritDialogShown = true; }, {once: true}); }",
        dialog,
    )
    opener.click()
    page.wait_for_function("() => window.mcritDialogShown")


def wait_until_closed(page, dialog):
    page.wait_for_function(f"() => !document.querySelector('{dialog}').classList.contains('show') && !document.body.classList.contains('modal-open')")


def assert_readable(page, dialog):
    """Title and text stand out from the dialog behind them, whichever theme is on."""
    contrast = page.evaluate("""(dialog) => {
        const light = (colour) => {
            const [r, g, b] = colour.match(/[\\d.]+/g).slice(0, 3).map(Number).map(v => v / 255)
                .map(v => v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4));
            return 0.2126 * r + 0.7152 * g + 0.0722 * b;
        };
        const back = light(getComputedStyle(document.querySelector(dialog + ' .modal-content')).backgroundColor);
        return [...document.querySelectorAll(dialog + ' .modal-title, ' + dialog + ' .modal-body dd, ' + dialog + ' .modal-body label')].map(element => {
            const front = light(getComputedStyle(element).color);
            return (Math.max(front, back) + 0.05) / (Math.min(front, back) + 0.05);
        });
    }""", dialog)
    assert contrast and min(contrast) >= 4.5, f"{dialog}: {contrast}"


@pytest.mark.parametrize("path", PAGES)
def test_a_delete_dialog_names_what_goes_starts_on_cancel_and_returns_the_focus(page, live_server, theme, path):
    family = path.startswith("/explore/families")
    kind = "family" if family else "sample"
    dialog = "#deleteFamilyModal" if family else "#deleteSampleModal"
    cancel = f"{dialog} .modal-footer [data-bs-dismiss=modal]"
    go(page, live_server, path)
    # a button, so the keyboard reaches and opens it
    selector = f"button[data-bs-target='{dialog}']"
    key = "familyid" if family else "sampleid"
    target = "1" if path == "/explore/families/1" or (family and path == "/explore/families") else "0"
    opener = page.locator(f"{selector}[data-bs-{key}='{target}']").first
    opener.focus()
    page.keyboard.press("Enter")
    page.wait_for_function(f"() => document.activeElement === document.querySelector('{cancel}')")

    assert page.input_value(f"#delete_{kind}_id") == target
    shown = page.locator("#delete_family_name" if family else "#delete_sample_version")
    assert shown.text_content() == HOSTILE
    assert page.locator(f"{dialog} img").count() == 0
    assert page.evaluate("window.injected") is None
    if family:
        assert page.is_checked("#family_keeping_samples")
        page.uncheck("#family_keeping_samples")
    assert_readable(page, dialog)

    page.keyboard.press("Escape")
    wait_until_closed(page, dialog)
    page.wait_for_function("(opener) => document.activeElement === opener", arg=opener.element_handle())
    if family:
        open_and_wait_until_shown(page, dialog, opener)
        assert page.is_checked("#family_keeping_samples"), "keeping the family's samples is no longer the default"
    assert page.problems == []


@pytest.mark.parametrize("path", [path for path in PAGES if "families" not in path])
def test_the_edit_dialog_is_filled_from_its_row_and_cannot_delete(page, live_server, path):
    go(page, live_server, path)
    opener = page.locator("[data-bs-target='#editSampleModal'][data-bs-sampleid='0']").first
    open_and_wait_until_shown(page, "#editSampleModal", opener)

    assert page.locator("#sample_component").input_value() == "loader"
    assert page.locator("#sample_component").get_attribute("maxlength") == "64"
    assert page.locator("#sample_version").input_value() == HOSTILE
    assert page.locator("#editSampleModal [type=submit]").all_inner_texts() == ["Submit Changes"]
    assert page.locator("#editSampleModal input[type=checkbox]").count() == 1
    assert_readable(page, "#editSampleModal")
    assert page.problems == []


def test_deleting_from_a_row_posts_and_lands_on_the_job(page, live_server, corpus_mcrit):
    deleted = []
    corpus_mcrit.deleteSample = lambda sample_id: deleted.append(sample_id) or job_id_of("cross_compare")
    go(page, live_server, "/explore/samples")
    open_and_wait_until_shown(page, "#deleteSampleModal", page.locator("button[data-bs-sampleid='1']"))

    with page.expect_navigation():
        page.click("#deleteSampleModal button[type=submit]")

    assert deleted == [1]
    assert f"/data/jobs/{job_id_of('cross_compare')}" in page.url
