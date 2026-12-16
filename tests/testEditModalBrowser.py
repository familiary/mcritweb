#!/usr/bin/python
"""The delete dialogs open filled and safe, in a browser.

Deleting is its own button and dialog since #452. Each opening fills the dialog from the button
that opened it, starts with the samples of a family kept, and puts the focus on Cancel.

`playwright` is not a dependency of this project and CI does not install it, so this module
skips there rather than failing.
"""

import threading

import pytest
from conftest import session_cookie_for
from werkzeug.serving import make_server

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

#: page -> (dialog, the button that opens it)
PAGES = {
    "/explore/families": "#deleteFamilyModal",
    "/explore/families/1": "#deleteFamilyModal",
    "/explore/samples": "#deleteSampleModal",
    "/explore/samples/0": "#deleteSampleModal",
}


@pytest.fixture
def fake_mcrit(corpus_mcrit):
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


@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_delete_dialog_opens_filled_with_the_focus_on_cancel_and_the_samples_kept(app, live_server, make_user, path):
    dialog = PAGES[path]
    user_id = make_user(role="contributor")
    cookie = session_cookie_for(app, user_id)
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            context = browser.new_context()
            context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": cookie, "domain": "127.0.0.1", "path": "/"}])
            page = context.new_page()
            page.goto(live_server + path)
            page.wait_for_function("() => window.bootstrap !== undefined")
            openers = page.locator(f"[data-bs-target='{dialog}']")
            assert openers.count() >= 1, f"{path} has no button opening {dialog}"

            if dialog == "#deleteFamilyModal":
                # untick it once, to see that the next opening ticks it again
                open_and_wait_until_shown(page, dialog, openers.nth(0))
                page.uncheck("#family_keeping_samples")
                page.keyboard.press("Escape")
                page.wait_for_function(f"() => !document.querySelector('{dialog}').classList.contains('show') && !document.body.classList.contains('modal-open')")
            open_and_wait_until_shown(page, dialog, openers.nth(0))
            focused = page.evaluate("() => document.activeElement.textContent.trim()")
            keeps_samples = page.is_checked("#family_keeping_samples") if dialog == "#deleteFamilyModal" else True
            target_id = page.input_value("#delete_family_id" if dialog == "#deleteFamilyModal" else "#delete_sample_id")
        finally:
            browser.close()

    assert focused == "Cancel"
    assert keeps_samples, "keeping the family's samples is no longer the default"
    assert target_id != ""
