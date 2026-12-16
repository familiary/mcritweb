#!/usr/bin/python
"""Passkeys (#391) in Chromium, with its virtual authenticator standing in for a device.

static/passkeys.js is what testPasskeys.py cannot reach: the base64url conversions, the
calls to navigator.credentials and the buttons it shows. These tests add a passkey on the
settings page, sign in with it on the login page, remove it, and check that the login page
offers nothing to a browser without WebAuthn.

The app is served on localhost, not 127.0.0.1: a browser offers passkeys to localhost over
plain HTTP, but never to an IP address. `playwright` is not a dependency of this project and
CI does not install it, so this module skips there rather than failing.
"""

import os
import threading

import pytest
from conftest import session_cookie_for
from werkzeug.serving import make_server

from mcritweb import db
from mcritweb.csrf import ENABLED_KEY

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

TIMEOUT_MS = 30000
PASSWORD = "password"   # what conftest's make_user gives every account


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


@pytest.fixture
def app(app):
    app.config[ENABLED_KEY] = True
    return app


@pytest.fixture
def live_server(app):
    server = make_server("localhost", 0, app, threaded=True)
    origin = f"http://localhost:{server.server_port}"
    app.config["PASSKEY_ORIGIN"] = origin
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield origin
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()


@pytest.fixture
def user_id(make_user):
    make_user(role="admin", username="keeper")
    return make_user(role="visitor", username="alice")


@pytest.fixture
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(executable_path=os.environ.get("MCRITWEB_CHROMIUM") or None)
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            yield browser
        finally:
            browser.close()


def new_page(browser, app=None, user_id=None, authenticator=True, transport="internal"):
    """A page in a fresh context, signed in as `user_id` if given, with a virtual
    authenticator that verifies its user and holds discoverable credentials, reached over
    `transport`: "internal" is the computer's own, "usb" a security key and "cable" a phone
    through a QR code (CDP's name for hybrid)."""
    context = browser.new_context()
    if user_id is not None:
        context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": session_cookie_for(app, user_id),
                              "domain": "localhost", "path": "/"}])
    page = context.new_page()
    page.set_default_timeout(TIMEOUT_MS)
    page.errors = []
    page.on("pageerror", lambda error: page.errors.append(str(error)))
    if authenticator:
        cdp = context.new_cdp_session(page)
        cdp.send("WebAuthn.enable")
        added = cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
            "protocol": "ctap2", "transport": transport, "hasResidentKey": True,
            "hasUserVerification": True, "isUserVerified": True, "automaticPresenceSimulation": True,
        }})
        page.cdp = cdp
        page.authenticator_id = added["authenticatorId"]
    return page


def add_passkey(page, live_server, name="Virtual", phone=False):
    page.goto(f"{live_server}/settings")
    page.click("#pills-passkeys-tab")
    page.fill("#passkey_name", name)
    page.fill("#passkey_password", PASSWORD)
    with page.expect_navigation(url=f"{live_server}/settings"):
        page.click("#passkey-add button[data-hint=hybrid]" if phone else "#passkey-add button[type=submit]:not([data-hint])")


def passkeys_of(app, user_id):
    with app.app_context():
        return db.get_passkeys(user_id)


def test_a_passkey_is_added_from_the_settings_page(browser, app, live_server, user_id):
    page = new_page(browser, app, user_id)
    add_passkey(page, live_server, name="Virtual key")
    [stored] = passkeys_of(app, user_id)
    assert stored["name"] == "Virtual key"
    assert "Passkey \"Virtual key\" added" in page.text_content(".alert")
    page.click("#pills-passkeys-tab")
    assert page.input_value("#passkey-list input[name=name]") == "Virtual key"
    [credential] = page.cdp.send("WebAuthn.getCredentials", {"authenticatorId": page.authenticator_id})["credentials"]
    assert credential["isResidentCredential"]
    assert credential["credentialId"].rstrip("=").replace("+", "-").replace("/", "_") == stored["credential_id"]
    assert page.errors == []


def test_a_wrong_password_adds_nothing_and_says_so(browser, app, live_server, user_id):
    page = new_page(browser, app, user_id)
    page.goto(f"{live_server}/settings")
    page.click("#pills-passkeys-tab")
    page.fill("#passkey_password", "not the password")
    page.click("#passkey-add button[type=submit]")
    page.wait_for_function("() => document.querySelector('#passkey-add [role=status]').textContent !== ''")
    assert "Incorrect password" in page.text_content("#passkey-add [role=status]")
    assert passkeys_of(app, user_id) == []
    assert page.errors == []


def test_signing_in_with_the_passkey(browser, app, live_server, user_id):
    page = new_page(browser, app, user_id)
    add_passkey(page, live_server)
    # the same browser, and so the same authenticator, signed out
    page.context.clear_cookies()
    page.goto(f"{live_server}/login")
    button = page.get_by_role("button", name="Sign in with a passkey")
    assert button.is_visible()
    with page.expect_navigation(url=f"{live_server}/"):
        button.click()
    page.goto(f"{live_server}/settings")
    assert page.url == f"{live_server}/settings"
    assert "alice" in page.text_content("#pills-info")
    assert page.errors == []


def test_a_removed_passkey_no_longer_signs_in(browser, app, live_server, user_id):
    page = new_page(browser, app, user_id)
    add_passkey(page, live_server)
    page.click("#pills-passkeys-tab")
    with page.expect_navigation():
        page.click("#passkey-list button.btn-outline-danger")
    assert passkeys_of(app, user_id) == []
    assert "You have not added a passkey yet." in page.text_content("#pills-passkeys")
    page.context.clear_cookies()
    page.goto(f"{live_server}/login")
    page.click("#passkey-sign-in button")
    page.wait_for_function("() => document.querySelector('#passkey-sign-in [role=status]').textContent !== ''")
    assert "did not work" in page.text_content("#passkey-sign-in [role=status]")
    assert page.url == f"{live_server}/login"
    assert page.errors == []


#: Replaces the browser's answer to "can you reach a phone?" with yes.
CAN_REACH_A_PHONE = ("PublicKeyCredential.getClientCapabilities = "
                     "() => Promise.resolve({hybridTransport: true});")

#: What getTransports() answers for a virtual authenticator on each transport.
TRANSPORTS_REPORTED = {"usb": ["usb"], "cable": ["ble", "hybrid"]}


@pytest.mark.parametrize("transport, phone", [("usb", False), ("cable", True)],
                         ids=["security key", "phone through a QR code"])
def test_a_passkey_not_built_into_the_computer_adds_and_signs_in(browser, app, live_server, user_id, transport,
                                                                 phone):
    """Nothing asks for the computer's own authenticator, so a security key, or a phone
    reached through the QR code (hybrid), adds a passkey and signs in with it, through the
    plain buttons and through the "Use a phone" ones, which send the hint."""
    page = new_page(browser, app, user_id, transport=transport)
    # a headless browser has no Bluetooth, and says so; this one is told it has
    page.add_init_script(CAN_REACH_A_PHONE)
    hinted = []
    page.on("response", lambda response: hinted.append(response.json().get("hints") == ["hybrid"])
            if response.url.endswith("/options") else None)
    add_passkey(page, live_server, phone=phone)
    [stored] = passkeys_of(app, user_id)
    assert stored["transports"] == TRANSPORTS_REPORTED[transport]
    page.context.clear_cookies()
    page.goto(f"{live_server}/login")
    button = page.locator("#passkey-sign-in button[data-hint=hybrid]" if phone else "#passkey-sign-in button:not([data-hint])")
    button.wait_for(state="visible")
    with page.expect_navigation(url=f"{live_server}/"):
        button.click()
    assert hinted == [phone, phone]
    assert page.errors == []


def test_the_button_stays_hidden_without_webauthn(browser, app, live_server, user_id):
    page = new_page(browser, authenticator=False)
    page.add_init_script("delete window.PublicKeyCredential;")
    page.goto(f"{live_server}/login")
    page.wait_for_load_state("load")
    assert page.locator("#passkey-sign-in").count() == 1
    assert not page.is_visible("#passkey-sign-in")
    signed_in = new_page(browser, app, user_id, authenticator=False)
    signed_in.add_init_script("delete window.PublicKeyCredential;")
    signed_in.goto(f"{live_server}/settings")
    signed_in.wait_for_function("() => window.bootstrap !== undefined")
    signed_in.click("#pills-passkeys-tab")
    signed_in.wait_for_selector("#passkey-unsupported", state="visible")
    assert not signed_in.is_visible("#passkey-add")
    assert page.errors == [] and signed_in.errors == []


@pytest.mark.parametrize("capabilities, shown", [
    (CAN_REACH_A_PHONE, True),
    ("PublicKeyCredential.getClientCapabilities = () => Promise.resolve({hybridTransport: false});", False),
    ("delete PublicKeyCredential.getClientCapabilities;", True),
], ids=["can reach a phone", "cannot", "cannot tell"])
def test_the_phone_buttons_follow_what_the_browser_can_do(browser, app, live_server, user_id, capabilities, shown):
    """A browser that says it cannot reach a phone gets no phone button; one that cannot
    say gets it, since it ignores the hint and offers a phone itself where it can."""
    page = new_page(browser, authenticator=False)
    page.add_init_script(capabilities)
    page.goto(f"{live_server}/login")
    page.wait_for_selector("#passkey-sign-in", state="visible")
    page.wait_for_timeout(200)
    assert page.is_visible("#passkey-sign-in button[data-hint=hybrid]") is shown
    assert page.is_visible("#passkey-sign-in button:not([data-hint])")
    signed_in = new_page(browser, app, user_id, authenticator=False)
    signed_in.add_init_script(capabilities)
    signed_in.goto(f"{live_server}/settings")
    signed_in.wait_for_function("() => window.bootstrap !== undefined")
    signed_in.click("#pills-passkeys-tab")
    signed_in.wait_for_selector("#passkey-add", state="visible")
    signed_in.wait_for_timeout(200)
    assert signed_in.is_visible("#passkey-add button[data-hint=hybrid]") is shown
    assert page.errors == [] and signed_in.errors == []


def test_the_button_is_not_there_while_passkeys_are_off(browser, app, live_server):
    app.config["PASSKEY_ORIGIN"] = None
    page = new_page(browser, authenticator=False)
    page.goto(f"{live_server}/login")
    assert page.locator("#passkey-sign-in").count() == 0
    assert page.get_by_role("button", name="Sign in with a passkey").count() == 0
