#!/usr/bin/python
"""The sign-in, registration and settings forms in a browser: static/form_fields.js.

What a field says about itself to a screen reader has to follow what the page shows, and
neither can be read off the HTML the server sends.

`playwright` is not a dependency of this project and CI does not install it, so this module
skips there rather than failing.
"""

import os
import threading

import pytest
from werkzeug.serving import make_server

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

WAIT_FOR_THE_QUEUE = ("() => new Promise((resolve, reject) => { whenReady(() => resolve(true));"
                      " setTimeout(() => reject(new Error('the queued scripts did not run')), 10000); })")


@pytest.fixture
def live_server(app, make_user):
    make_user(role="visitor", username="walker")
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()


@pytest.fixture
def page(live_server):
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(executable_path=os.environ.get("MCRITWEB_CHROMIUM") or None)
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            page = browser.new_page()
            page.errors = []
            page.on("pageerror", lambda error: page.errors.append(str(error)))
            page.live_server = live_server
            yield page
        finally:
            browser.close()


def open_ready(page, path):
    page.goto(page.live_server + path)
    page.evaluate(WAIT_FOR_THE_QUEUE)


def invalid(page, selector):
    return page.get_attribute(selector, "aria-invalid")


def test_a_field_is_announced_invalid_when_it_is_shown_invalid(page):
    """:user-invalid paints a field once the user has left it in a state its constraints
    refuse; aria-invalid now says the same, at the same moment, and not before."""
    open_ready(page, "/register")
    page.fill("#username", "a")
    assert invalid(page, "#username") == "false", "invalid before the user left the field"
    page.press("#username", "Tab")
    assert invalid(page, "#username") == "true"
    assert page.evaluate("() => document.getElementById('username').matches(':user-invalid')")

    page.fill("#username", "alice")
    assert invalid(page, "#username") == "false"
    assert page.errors == []


def test_a_field_shown_invalid_says_why_in_words(page):
    """The red border alone said something was wrong only in colour. The browser's reason
    stands beside it, with an icon, describes the field, and goes once the field is right."""
    open_ready(page, "/register")
    page.fill("#username", "a")
    assert not page.is_visible("#username-check")
    page.press("#username", "Tab")

    reason = page.evaluate("() => document.getElementById('username').validationMessage")
    assert reason and page.inner_text("#username-check").strip() == reason
    assert page.is_visible("#username-check .fa-triangle-exclamation")
    assert "username-check" in page.get_attribute("#username", "aria-describedby").split()

    page.fill("#username", "alice")
    assert not page.is_visible("#username-check")
    assert "username-check" not in (page.get_attribute("#username", "aria-describedby") or "").split()
    assert page.errors == []


def test_editing_a_refused_field_withdraws_the_verdict(page):
    """The server's message and mark describe what was sent, and stop being true as soon
    as the field is edited; a sign-in refusal concerns both fields, so both are cleared."""
    open_ready(page, "/login")
    page.fill("#username", "walker")
    page.fill("#current-password", "not the password")
    with page.expect_navigation():
        page.click("button[type=submit]")
    page.evaluate(WAIT_FOR_THE_QUEUE)
    assert page.evaluate("() => document.activeElement.id") == "current-password"
    assert invalid(page, "#username") == invalid(page, "#current-password") == "true"
    assert page.is_visible("#current-password-error")

    page.keyboard.type("password")
    assert invalid(page, "#current-password") == invalid(page, "#username") == "false"
    assert not page.is_visible("#current-password-error")
    assert page.get_attribute("#username", "aria-describedby") is None
    assert page.errors == []



@pytest.mark.parametrize("path, field", [("/login", "#current-password"), ("/register", "#inputPassword2")])
def test_the_show_password_button_shows_and_hides_the_password(page, path, field):
    """Without it, the only way to check a password typed on a phone keyboard was to type
    it again."""
    open_ready(page, path)
    page.fill(field, "a secret")
    toggle = f".password-toggle[aria-controls='{field[1:]}']"
    assert page.get_attribute(toggle, "aria-pressed") == "false"

    page.click(toggle)
    assert page.get_attribute(field, "type") == "text"
    assert page.get_attribute(toggle, "aria-pressed") == "true"
    assert page.input_value(field) == "a secret"

    page.click(toggle)
    assert page.get_attribute(field, "type") == "password"
    assert page.get_attribute(toggle, "aria-pressed") == "false"
    assert page.errors == []


def test_a_shown_password_is_hidden_again_when_the_form_is_sent(page):
    """A password manager offers to save what it finds in a password field."""
    open_ready(page, "/login")
    page.fill("#username", "walker")
    page.fill("#current-password", "not the password")
    page.click(".password-toggle")
    sent = page.evaluate("""() => new Promise((resolve) => {
        const form = document.querySelector("form.form-signin");
        form.addEventListener("submit", (event) => { event.preventDefault();
            resolve(document.getElementById("current-password").type); });
        form.requestSubmit();
    })""")
    assert sent == "password"
