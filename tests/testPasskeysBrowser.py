#!/usr/bin/python
"""Passkeys (#391) in Chromium, with its virtual authenticator standing in for a device.

static/passkeys.js is what testPasskeys.py cannot reach: the base64url conversions, the
calls to navigator.credentials and the buttons it shows. These tests add a passkey on the
settings page, sign in with it on the login page, from a button or from the username field's
autofill, remove it, and check that the login page offers nothing to a browser without
WebAuthn.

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


#: Records every navigator.credentials.get() of the tab in its sessionStorage, which outlives
#: the navigation a sign-in ends with: its mediation, its challenge, and whether each earlier
#: request of the page had been aborted by then. A conditional (autofill) request is held open
#: until it is aborted, as when no passkey is picked from the autofill; Chromium's virtual
#: authenticator would otherwise answer it at once and sign in.
AUTOFILL_WAITS = """
const signals = [];
const realGet = navigator.credentials.get.bind(navigator.credentials);
navigator.credentials.get = function (request) {
    const made = JSON.parse(sessionStorage.getItem("requests") || "[]");
    made.push({
        mediation: request.mediation || "",
        challenge: btoa(String.fromCharCode.apply(null, new Uint8Array(request.publicKey.challenge))),
        earlierAborted: signals.map(signal => signal ? signal.aborted : null),
    });
    sessionStorage.setItem("requests", JSON.stringify(made));
    signals.push(request.signal);
    if (request.mediation === "conditional") {
        return new Promise((resolve, reject) => request.signal.addEventListener("abort", () => reject(request.signal.reason)));
    }
    return realGet(request);
};
"""

#: For page.wait_for_function: true once the tab has made `count` requests.
REQUESTS_MADE = "(count) => JSON.parse(sessionStorage.getItem('requests') || '[]').length === count"


def requests_made(page):
    return page.evaluate("() => JSON.parse(sessionStorage.getItem('requests') || '[]')")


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
    page.add_init_script(AUTOFILL_WAITS)
    page.goto(f"{live_server}/login")
    page.wait_for_function(REQUESTS_MADE, arg=1)
    button = page.get_by_role("button", name="Sign in with a passkey")
    assert button.is_visible()
    with page.expect_navigation(url=f"{live_server}/"):
        button.click()
    # the autofill request was aborted before the button's started
    first, second = requests_made(page)
    assert (first["mediation"], second["mediation"]) == ("conditional", "")
    assert second["earlierAborted"] == [True]
    assert first["challenge"] != second["challenge"]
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
    page.add_init_script(AUTOFILL_WAITS)
    page.goto(f"{live_server}/login")
    page.wait_for_function(REQUESTS_MADE, arg=1)
    page.click("#passkey-sign-in button")
    page.wait_for_function("() => document.querySelector('#passkey-sign-in [role=status]').textContent !== ''")
    assert "did not work" in page.text_content("#passkey-sign-in [role=status]")
    assert page.url == f"{live_server}/login"
    # and the autofill request starts again, with a challenge of its own
    page.wait_for_function(REQUESTS_MADE, arg=3)
    autofill, button, again = requests_made(page)
    assert [request["mediation"] for request in (autofill, button, again)] == ["conditional", "", "conditional"]
    assert button["earlierAborted"] == [True]
    assert len({autofill["challenge"], button["challenge"], again["challenge"]}) == 3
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
    # Chromium offers no autofill for passkeys with only a security key or a phone to ask, so
    # the button's options are the only ones asked for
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


def test_nothing_is_offered_at_another_address(browser, app, live_server, user_id):
    """Opened at an IP address or an alias, the browser refuses every passkey request, and
    the one for the autofill put its error on the login page as soon as that had loaded."""
    app.config["PASSKEY_ORIGIN"] = "https://mcrit.example.org"
    page = new_page(browser)
    page.goto(f"{live_server}/login")
    page.wait_for_load_state("networkidle")
    assert not page.is_visible("#passkey-sign-in")
    assert page.text_content("#passkey-sign-in [role=status]") == ""
    signed_in = new_page(browser, app, user_id)
    signed_in.goto(f"{live_server}/settings")
    signed_in.click("#pills-passkeys-tab")
    signed_in.wait_for_selector("#passkey-unsupported", state="visible")
    assert "https://mcrit.example.org" in signed_in.text_content("#passkey-unsupported")
    assert not signed_in.is_visible("#passkey-add")
    assert page.errors == signed_in.errors == []


def test_nothing_is_offered_in_single_user_mode(browser, app, live_server, user_id):
    """With the setting, and in a browser that can use passkeys."""
    with app.app_context():
        server = db.ServerInfo.fromDb()
        server.operation_mode = "single"
        server.saveToDb()
    page = new_page(browser)
    page.goto(f"{live_server}/login")
    assert page.locator("#passkey-sign-in").count() == 0
    assert page.get_attribute("#username", "autocomplete") == "username"
    signed_in = new_page(browser, app, user_id)
    signed_in.goto(f"{live_server}/settings")
    assert signed_in.locator("#pills-passkeys-tab").count() == 0
    assert signed_in.locator("#passkey-add").count() == 0
    assert page.errors == [] and signed_in.errors == []


def test_a_passkey_picked_from_the_autofill_signs_in(browser, app, live_server, user_id):
    """The username field offers passkeys in its autofill. Chromium's virtual authenticator
    answers a conditional request at once, as a person picking the passkey there would."""
    page = new_page(browser, app, user_id)
    add_passkey(page, live_server)
    page.context.clear_cookies()
    with page.expect_navigation(url=f"{live_server}/"):
        page.goto(f"{live_server}/login")
    page.goto(f"{live_server}/settings")
    assert page.url == f"{live_server}/settings"
    assert "alice" in page.text_content("#pills-info")
    assert page.errors == []


def test_the_username_field_offers_passkeys_only_while_they_are_on(browser, app, live_server, user_id):
    page = new_page(browser, authenticator=False)
    page.goto(f"{live_server}/login")
    assert page.get_attribute("#username", "autocomplete") == "username webauthn"
    app.config["PASSKEY_ORIGIN"] = None
    page.goto(f"{live_server}/login")
    assert page.get_attribute("#username", "autocomplete") == "username"


@pytest.mark.parametrize("detect", [
    "delete PublicKeyCredential.isConditionalMediationAvailable;",
    "PublicKeyCredential.isConditionalMediationAvailable = () => Promise.resolve(false);",
], ids=["cannot tell", "says no"])
def test_without_autofill_for_passkeys_only_the_buttons_ask(browser, app, live_server, user_id, detect):
    page = new_page(browser, app, user_id)
    add_passkey(page, live_server)
    page.context.clear_cookies()
    page.add_init_script(detect + AUTOFILL_WAITS)
    page.goto(f"{live_server}/login")
    page.wait_for_selector("#passkey-sign-in", state="visible")
    page.wait_for_timeout(500)
    assert requests_made(page) == []
    with page.expect_navigation(url=f"{live_server}/"):
        page.click("#passkey-sign-in button:not([data-hint])")
    assert page.errors == []


def test_the_link_after_a_password_change_opens_the_passkeys_tab(browser, app, live_server, user_id):
    page = new_page(browser, app, user_id, authenticator=False)
    page.goto(f"{live_server}/settings#passkeys")
    page.wait_for_selector("#pills-passkeys", state="visible")
    assert page.get_attribute("#pills-passkeys-tab", "aria-selected") == "true"
    assert not page.is_visible("#pills-info")
    assert page.errors == []
