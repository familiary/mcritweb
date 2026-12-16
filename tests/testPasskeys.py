#!/usr/bin/python
"""Signing in with a passkey (#391), against answers made by a software authenticator.

`SoftAuthenticator` below writes what a browser would post after `navigator.credentials`:
a P-256 key, a "none" attestation and ECDSA assertions, over whatever challenge, origin,
flags and sign count a test asks for. That is enough to drive views/passkeys.py through
the real `webauthn` checks without a browser; testPasskeysBrowser.py does the same with
Chromium's virtual authenticator.
"""

import hashlib
import inspect
import json
import logging
import os
import struct

import cbor2
import pytest
import webauthn
from conftest import log_in_as
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from mcritweb import _passkey_origin, db
from mcritweb.db import UserInfo
from mcritweb.views import passkeys
from mcritweb.views.authentication import PASSWORD_MARK

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)

ORIGIN = "https://mcrit.example.org"
RP_ID = "mcrit.example.org"
BASE_URL = ORIGIN
PASSWORD = "password"   # what conftest's make_user gives every account

USER_PRESENT = 0x01
USER_VERIFIED = 0x04
ATTESTED = 0x40


class SoftAuthenticator:
    """One passkey, held in memory."""

    def __init__(self, user_handle, sign_count=0, counting=True):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = os.urandom(16)
        self.user_handle = user_handle
        self.sign_count = sign_count
        self.counting = counting

    def _cose_key(self):
        numbers = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")})

    def _client_data(self, kind, challenge, origin):
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin, "crossOrigin": False}).encode()

    def _auth_data(self, rp_id, flags, sign_count, attested=b""):
        return hashlib.sha256(rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", sign_count) + attested

    def create(self, options, origin=ORIGIN, rp_id=RP_ID, flags=USER_PRESENT | USER_VERIFIED, transports=None):
        attested = bytes(16) + struct.pack(">H", len(self.credential_id)) + self.credential_id + self._cose_key()
        auth_data = self._auth_data(rp_id, flags | ATTESTED, self.sign_count, attested)
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        credential = {
            "id": bytes_to_base64url(self.credential_id),
            "rawId": bytes_to_base64url(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": bytes_to_base64url(self._client_data("webauthn.create", options["challenge"], origin)),
                "attestationObject": bytes_to_base64url(attestation),
            },
        }
        if transports is not None:
            credential["response"]["transports"] = transports
        return credential

    def get(self, options, origin=ORIGIN, rp_id=RP_ID, flags=USER_PRESENT | USER_VERIFIED, sign_count=None,
            user_handle=None):
        if sign_count is None:
            if self.counting:
                self.sign_count += 1
            sign_count = self.sign_count
        auth_data = self._auth_data(rp_id, flags, sign_count)
        client_data = self._client_data("webauthn.get", options["challenge"], origin)
        signature = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        return {
            "id": bytes_to_base64url(self.credential_id),
            "rawId": bytes_to_base64url(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": bytes_to_base64url(client_data),
                "authenticatorData": bytes_to_base64url(auth_data),
                "signature": bytes_to_base64url(signature),
                "userHandle": bytes_to_base64url(user_handle if user_handle is not None else self.user_handle),
            },
        }


@pytest.fixture
def app(app):
    app.config["PASSKEY_ORIGIN"] = ORIGIN
    return app


def post(client, path, **kwargs):
    return client.post(path, base_url=BASE_URL, **kwargs)


def get(client, path, **kwargs):
    return client.get(path, base_url=BASE_URL, **kwargs)


def sign_in_as(client, user_id):
    log_in_as(client, user_id, base_url=BASE_URL)


def register(client, user_id, name="Laptop", **create):
    """Add a passkey to `user_id`'s account through the two views, and return it."""
    authenticator = SoftAuthenticator(str(user_id).encode())
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    response = post(client, "/passkeys/register", json={"credential": authenticator.create(options, **create), "name": name})
    assert response.status_code == 200, response.get_json()
    return authenticator


def sign_out(client):
    with client.session_transaction(base_url=BASE_URL) as test_session:
        test_session.clear()


def sign_in_options(client):
    response = post(client, "/passkeys/sign_in/options")
    assert response.status_code == 200
    return response.get_json()


def stored_passkeys(app, user_id):
    with app.app_context():
        return db.get_passkeys(user_id)


def failures(app):
    with app.app_context():
        return db.count_recent_login_failures("127.0.0.1")


def session_user(client):
    with client.session_transaction(base_url=BASE_URL) as test_session:
        return test_session.get("user_id")


@pytest.fixture
def alice(make_user):
    # the first account is the root admin, which can never be deleted
    make_user(role="admin", username="keeper")
    return make_user(role="visitor", username="alice")


@pytest.fixture
def registered(app, client, alice):
    """alice with a passkey, signed out again."""
    sign_in_as(client, alice)
    authenticator = register(client, alice)
    sign_out(client)
    return authenticator


# --- the setting -----------------------------------------------------------------

@pytest.mark.parametrize("configured, expected", [
    ("https://mcrit.example.org", "https://mcrit.example.org"),
    ("https://MCRIT.example.org:8443/", "https://mcrit.example.org:8443"),
    ("http://localhost:5000", "http://localhost:5000"),
    ("http://mcrit.example.org", None),
    ("https://192.0.2.7", None),
    ("https://[2001:db8::1]", None),
    ("https://mcrit.example.org/mcritweb", None),
    ("mcrit.example.org", None),
    (True, None),
    (None, None),
])
def test_only_an_https_origin_on_a_domain_name_switches_passkeys_on(configured, expected):
    assert _passkey_origin(configured, logging.getLogger("test")) == expected


def test_without_the_setting_there_are_no_passkeys(app, client, alice):
    app.config["PASSKEY_ORIGIN"] = None
    assert "Sign in with a passkey" not in get(client, "/login").get_data(as_text=True)
    assert "passkeys.js" not in get(client, "/login").get_data(as_text=True)
    sign_in_as(client, alice)
    page = get(client, "/settings").get_data(as_text=True)
    assert "pills-passkeys" not in page and "passkeys.js" not in page
    for path in ("/passkeys/register/options", "/passkeys/register", "/passkeys/sign_in/options",
                 "/passkeys/sign_in", "/passkeys/rename/1", "/passkeys/remove/1"):
        assert post(client, path).status_code == 404, path


def test_with_the_setting_the_pages_offer_passkeys(client, alice):
    login = get(client, "/login").get_data(as_text=True)
    assert "Sign in with a passkey" in login and "passkeys.js" in login
    # hidden until the script has seen that the browser can use passkeys
    assert '<div id="passkey-sign-in" hidden' in login
    sign_in_as(client, alice)
    page = get(client, "/settings").get_data(as_text=True)
    assert "pills-passkeys" in page and "passkeys.js" in page
    assert '<form id="passkey-add"' in page


def test_other_pages_do_not_load_the_script(client, alice):
    sign_in_as(client, alice)
    assert "passkeys.js" not in get(client, "/help").get_data(as_text=True)


# --- adding one -----------------------------------------------------------------

def test_a_passkey_is_added_and_listed(app, client, alice):
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    assert options["rp"]["id"] == RP_ID
    assert options["authenticatorSelection"]["userVerification"] == "required"
    assert options["authenticatorSelection"]["residentKey"] == "required"
    # a phone through a QR code, or a security key, is as welcome as the computer itself
    assert "authenticatorAttachment" not in options["authenticatorSelection"]
    assert "hints" not in options
    authenticator = SoftAuthenticator(str(alice).encode())
    response = post(client, "/passkeys/register", json={"credential": authenticator.create(options), "name": "Work <laptop>"})
    assert response.get_json() == {"redirect": "/settings"}
    [stored] = stored_passkeys(app, alice)
    assert stored["name"] == "Work <laptop>"
    assert stored["credential_id"] == bytes_to_base64url(authenticator.credential_id)
    page = get(client, "/settings").get_data(as_text=True)
    assert 'value="Work &lt;laptop&gt;"' in page
    # and its id is handed to the next registration, so the same authenticator is not added twice
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    assert [entry["id"] for entry in options["excludeCredentials"]] == [stored["credential_id"]]


def test_the_offered_algorithms_are_the_ones_the_library_verifies(client, alice):
    """Chrome's passkey-registration guidance: no hardcoded pubKeyCredParams. The library's
    defaults list what it can verify, newer algorithms (EdDSA, later ML-DSA) before the
    ES256 and RS256 fallbacks, and only those."""
    verified = inspect.signature(webauthn.verify_registration_response).parameters["supported_pub_key_algs"].default
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    offered = [entry["alg"] for entry in options["pubKeyCredParams"]]
    assert offered == [algorithm.value for algorithm in verified]
    assert {-7, -257} <= set(offered)


def test_a_key_of_several_kilobytes_is_stored_whole(app, alice):
    """A post-quantum key (ML-DSA) is several KB, an ES256 one under 100 bytes; neither the
    key nor the credential id may be cut to a column size."""
    public_key = os.urandom(4000)
    credential_id = bytes_to_base64url(os.urandom(1023))
    with app.app_context():
        db.add_passkey(alice, credential_id, public_key, 0, "Big")
        stored = db.get_passkey_by_credential_id(credential_id)
    assert stored["public_key"] == public_key and stored["credential_id"] == credential_id


def test_the_passkey_columns_have_no_size(app):
    with app.app_context():
        types = {row["name"]: row["type"] for row in db.get_db().execute("PRAGMA table_info(passkey)")}
    assert types["credential_id"] == "TEXT" and types["public_key"] == "BLOB"


@pytest.mark.parametrize("reported, stored, echoed", [
    (["hybrid", "internal"], ["hybrid", "internal"], ["hybrid", "internal"]),
    (["usb", "usb", "warp-drive", 7], ["usb"], ["usb", "hybrid"]),
    ([], [], None),
    (None, [], None),
], ids=["phone and computer", "security key", "none reported", "not reported"])
def test_the_transports_are_kept_and_told_back_with_hybrid(app, client, alice, reported, stored, echoed):
    """What getTransports() said is stored, and handed back on the next registration with
    "hybrid" added; with none known, the browser is told none, which means every one."""
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    credential = SoftAuthenticator(str(alice).encode()).create(options, transports=reported)
    assert post(client, "/passkeys/register", json={"credential": credential}).status_code == 200
    assert stored_passkeys(app, alice)[0]["transports"] == stored
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    [excluded] = options["excludeCredentials"]
    assert excluded.get("transports") == echoed


@pytest.mark.parametrize("path, data", [
    ("/passkeys/register/options", {"password": PASSWORD}),
    ("/passkeys/sign_in/options", {}),
], ids=["adding", "signing in"])
def test_the_phone_button_hints_at_a_phone(client, alice, path, data):
    """The "Use a phone (QR code)" buttons send hint=hybrid, and the options carry the
    WebAuthn level 3 hint, which sends the browser straight to its QR code. The plain
    buttons carry none, and their options still leave a phone in."""
    sign_in_as(client, alice)
    hinted = post(client, path, data=dict(data, hint="hybrid")).get_json()
    assert hinted["hints"] == ["hybrid"]
    plain = post(client, path, data=dict(data, hint="something else")).get_json()
    assert "hints" not in plain
    assert plain.get("allowCredentials", []) == []


def test_adding_a_passkey_needs_the_password(app, client, alice):
    sign_in_as(client, alice)
    for password in ("wrong", ""):
        response = post(client, "/passkeys/register/options", data={"password": password})
        assert response.status_code == 400
        assert "Incorrect password" in response.get_json()["error"]
    assert failures(app) == 2
    with client.session_transaction(base_url=BASE_URL) as test_session:
        assert passkeys.REGISTRATION_CHALLENGE not in test_session


def test_a_registration_challenge_is_used_once(app, client, alice):
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    authenticator = SoftAuthenticator(str(alice).encode())
    credential = authenticator.create(options)
    assert post(client, "/passkeys/register", json={"credential": credential}).status_code == 200
    authenticator.credential_id = os.urandom(16)
    replayed = post(client, "/passkeys/register", json={"credential": authenticator.create(options)})
    assert replayed.status_code == 400
    assert replayed.get_json()["error"] == passkeys.CHALLENGE_EXPIRED
    assert len(stored_passkeys(app, alice)) == 1


@pytest.mark.parametrize("create", [
    {"origin": "https://evil.example.org"},
    {"rp_id": "evil.example.org"},
    {"flags": USER_PRESENT},
], ids=["wrong origin", "wrong rp id", "no user verification"])
def test_a_registration_that_does_not_verify_adds_nothing_and_uses_up_the_challenge(app, client, alice, create):
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    authenticator = SoftAuthenticator(str(alice).encode())
    response = post(client, "/passkeys/register", json={"credential": authenticator.create(options, **create)})
    assert response.status_code == 400
    assert response.get_json()["error"] == passkeys.NOT_ADDED
    with client.session_transaction(base_url=BASE_URL) as test_session:
        assert passkeys.REGISTRATION_CHALLENGE not in test_session
    # the right answer to the same challenge does not get in afterwards either
    assert post(client, "/passkeys/register", json={"credential": authenticator.create(options)}).status_code == 400
    assert stored_passkeys(app, alice) == []


def test_a_malformed_answer_is_refused_not_a_server_error(client, alice):
    sign_in_as(client, alice)
    post(client, "/passkeys/register/options", data={"password": PASSWORD})
    response = post(client, "/passkeys/register", json={"credential": {"id": "x", "response": "nonsense"}})
    assert response.status_code == 400


def test_a_challenge_issued_to_another_account_is_refused(client, alice, make_user):
    bob = make_user(role="visitor", username="bob")
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    sign_in_as(client, bob)
    response = post(client, "/passkeys/register", json={"credential": SoftAuthenticator(b"1").create(options)})
    assert response.status_code == 400


def test_a_credential_cannot_be_registered_twice(app, client, alice, make_user, registered):
    bob = make_user(role="visitor", username="bob")
    sign_in_as(client, bob)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    response = post(client, "/passkeys/register", json={"credential": registered.create(options)})
    assert response.status_code == 400
    assert stored_passkeys(app, bob) == []


# --- signing in -------------------------------------------------------------------

def test_signing_in_with_a_passkey_ends_like_a_password_login(app, client, alice, registered):
    with app.app_context():
        db.record_failed_login("127.0.0.1", "alice")
    options = sign_in_options(client)
    assert options["rpId"] == RP_ID and options["userVerification"] == "required"
    assert options.get("allowCredentials", []) == []
    response = post(client, "/passkeys/sign_in", json={"credential": registered.get(options)})
    assert response.status_code == 200
    assert response.get_json() == {"redirect": "/"}
    with client.session_transaction(base_url=BASE_URL) as test_session:
        assert test_session["user_id"] == alice
        assert passkeys.SIGN_IN_CHALLENGE not in test_session
        mark = test_session[PASSWORD_MARK]
    with app.app_context():
        user_info = UserInfo.fromDb(user_id=alice)
        from mcritweb.views.authentication import password_mark
        assert mark == password_mark(user_info)
        assert user_info.last_login != "no login"
        assert db.get_passkey_by_credential_id(bytes_to_base64url(registered.credential_id))["sign_count"] == 1
    assert failures(app) == 0
    assert get(client, "/settings").status_code == 200


def test_a_sign_in_challenge_is_used_once(app, client, alice, registered):
    options = sign_in_options(client)
    assert post(client, "/passkeys/sign_in", json={"credential": registered.get(options)}).status_code == 200
    sign_out(client)
    # the same challenge again, signed afresh with a higher count, with no challenge in the session
    replayed = post(client, "/passkeys/sign_in", json={"credential": registered.get(options)})
    assert replayed.status_code == 400
    assert replayed.get_json()["error"] == passkeys.SIGN_IN_FAILED
    assert session_user(client) is None


def test_a_copied_challenge_expires(app, client, alice, registered, monkeypatch):
    options = sign_in_options(client)
    real_time = passkeys.time.time
    monkeypatch.setattr(passkeys.time, "time", lambda: real_time() + passkeys.CHALLENGE_LIFETIME + 1)
    assert post(client, "/passkeys/sign_in", json={"credential": registered.get(options)}).status_code == 400
    assert session_user(client) is None


def saved_session(client):
    with client.session_transaction(base_url=BASE_URL) as test_session:
        return dict(test_session)


def restore_session(client, saved):
    """Put back a copy of the session cookie taken earlier, as someone holding one would."""
    with client.session_transaction(base_url=BASE_URL) as test_session:
        test_session.clear()
        test_session.update(saved)


def challenges(app):
    with app.app_context():
        return db.get_db().execute(
            "SELECT challenge, purpose, user_id, expires_at FROM webauthn_challenge ORDER BY expires_at;").fetchall()


def test_a_copied_cookie_cannot_answer_a_sign_in_challenge_twice(app, client, alice):
    """An authenticator that counts nothing cannot be caught by its sign count: the copy of
    the cookie still names the challenge, but the database no longer holds it."""
    sign_in_as(client, alice)
    authenticator = SoftAuthenticator(str(alice).encode(), counting=False)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    assert post(client, "/passkeys/register", json={"credential": authenticator.create(options)}).status_code == 200
    sign_out(client)
    options = sign_in_options(client)
    copied = saved_session(client)
    answer = authenticator.get(options)
    assert post(client, "/passkeys/sign_in", json={"credential": answer}).status_code == 200
    sign_out(client)
    restore_session(client, copied)
    replayed = post(client, "/passkeys/sign_in", json={"credential": answer})
    assert replayed.status_code == 400
    assert replayed.get_json()["error"] == passkeys.SIGN_IN_FAILED
    assert session_user(client) is None
    assert failures(app) == 1


def test_a_copied_cookie_cannot_answer_a_registration_challenge_twice(app, client, alice):
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    copied = saved_session(client)
    answer = SoftAuthenticator(str(alice).encode()).create(options)
    assert post(client, "/passkeys/register", json={"credential": answer}).status_code == 200
    # gone, so that only the challenge could stop the same answer adding it again
    with app.app_context():
        db.remove_passkey(alice, stored_passkeys(app, alice)[0]["id"])
    restore_session(client, copied)
    replayed = post(client, "/passkeys/register", json={"credential": answer})
    assert replayed.status_code == 400
    assert replayed.get_json()["error"] == passkeys.CHALLENGE_EXPIRED
    assert stored_passkeys(app, alice) == []


def test_a_challenge_is_kept_in_the_database_and_pruned_once_expired(app, client, alice, monkeypatch):
    options = sign_in_options(client)
    [(challenge, purpose, user_id, expires_at)] = challenges(app)
    assert (challenge, purpose, user_id) == (options["challenge"], passkeys.SIGN_IN_CHALLENGE, None)
    assert 0 < expires_at - passkeys.time.time() <= passkeys.CHALLENGE_LIFETIME
    sign_in_as(client, alice)
    post(client, "/passkeys/register/options", data={"password": PASSWORD})
    assert [row[2] for row in challenges(app)] == [None, alice]
    real_time = passkeys.time.time
    monkeypatch.setattr(passkeys.time, "time", lambda: real_time() + passkeys.CHALLENGE_LIFETIME + 1)
    later = sign_in_options(client)
    assert [row[0] for row in challenges(app)] == [later["challenge"]]


@pytest.mark.parametrize("answered", [0, 1], ids=["autofill's", "the button's"])
def test_the_autofill_and_button_challenges_do_not_replace_each_other(app, client, alice, registered, answered):
    """The login page's autofill request asks for options when the page loads, and a button
    asks again when pressed: either can be the one the person ends up answering."""
    issued = [sign_in_options(client), sign_in_options(client)]
    assert len(challenges(app)) == 2
    response = post(client, "/passkeys/sign_in", json={"credential": registered.get(issued[answered])})
    assert response.status_code == 200
    assert session_user(client) == alice


def test_a_failed_button_sign_in_leaves_the_autofill_challenge_answerable(app, client, alice, registered):
    autofill, button = sign_in_options(client), sign_in_options(client)
    failed = post(client, "/passkeys/sign_in", json={"credential": registered.get(button, origin="https://evil.example.org")})
    assert failed.status_code == 400
    assert post(client, "/passkeys/sign_in", json={"credential": registered.get(autofill)}).status_code == 200
    assert session_user(client) == alice


def test_a_browser_holds_only_a_few_challenges(app, client):
    issued = [sign_in_options(client)["challenge"] for _ in range(passkeys.PENDING_CHALLENGES + 1)]
    with client.session_transaction(base_url=BASE_URL) as test_session:
        assert test_session[passkeys.SIGN_IN_CHALLENGE] == issued[1:]
    assert sorted(row[0] for row in challenges(app)) == sorted(issued[1:])


def test_an_answer_to_no_challenge_of_this_browser_ends_them_all(app, client, alice, registered, make_user):
    elsewhere = app.test_client()
    foreign = post(elsewhere, "/passkeys/sign_in/options").get_json()
    sign_in_options(client)
    response = post(client, "/passkeys/sign_in", json={"credential": registered.get(foreign)})
    assert response.status_code == 400
    with client.session_transaction(base_url=BASE_URL) as test_session:
        assert passkeys.SIGN_IN_CHALLENGE not in test_session
    # the other browser's own challenge is untouched
    assert [row[0] for row in challenges(app)] == [foreign["challenge"]]


@pytest.mark.parametrize("get_kwargs", [
    {"origin": "https://evil.example.org"},
    {"rp_id": "evil.example.org"},
    {"flags": USER_PRESENT},
], ids=["wrong origin", "wrong rp id", "no user verification"])
def test_a_sign_in_that_does_not_verify_is_a_failed_login(app, client, alice, registered, get_kwargs):
    options = sign_in_options(client)
    response = post(client, "/passkeys/sign_in", json={"credential": registered.get(options, **get_kwargs)})
    assert response.status_code == 400
    assert response.get_json()["error"] == passkeys.SIGN_IN_FAILED
    assert session_user(client) is None
    assert failures(app) == 1
    with client.session_transaction(base_url=BASE_URL) as test_session:
        assert passkeys.SIGN_IN_CHALLENGE not in test_session


def test_a_malformed_sign_in_answer_is_a_failed_login_not_a_server_error(app, client, alice, registered):
    options = sign_in_options(client)
    credential = registered.get(options)
    credential["response"] = "nonsense"
    response = post(client, "/passkeys/sign_in", json={"credential": credential})
    assert response.status_code == 400
    assert failures(app) == 1


def test_an_unknown_passkey_is_a_failed_login(app, client, alice):
    options = sign_in_options(client)
    response = post(client, "/passkeys/sign_in", json={"credential": SoftAuthenticator(str(alice).encode()).get(options)})
    assert response.status_code == 400
    assert response.get_json()["error"] == passkeys.SIGN_IN_FAILED
    assert failures(app) == 1


def test_another_users_credential_does_not_sign_in_as_this_user(app, client, alice, make_user, registered):
    """alice's passkey, with a user handle saying it is bob's, signs in as nobody."""
    bob = make_user(role="admin", username="bob")
    options = sign_in_options(client)
    credential = registered.get(options, user_handle=str(bob).encode())
    assert post(client, "/passkeys/sign_in", json={"credential": credential}).status_code == 400
    assert session_user(client) is None


def test_another_users_passkey_cannot_be_renamed_or_removed(app, client, alice, make_user, registered):
    bob = make_user(role="admin", username="bob")
    [passkey] = stored_passkeys(app, alice)
    sign_in_as(client, bob)
    post(client, f"/passkeys/rename/{passkey['id']}", data={"name": "mine now"})
    post(client, f"/passkeys/remove/{passkey['id']}")
    assert stored_passkeys(app, alice) == [passkey]


@pytest.mark.parametrize("presented", [0, 3, 5], ids=["zero", "lower", "equal"])
def test_a_sign_count_that_does_not_go_up_is_refused(app, client, alice, registered, presented):
    with app.app_context():
        db.update_passkey_sign_count(stored_passkeys(app, alice)[0]["id"], 5)
    options = sign_in_options(client)
    response = post(client, "/passkeys/sign_in", json={"credential": registered.get(options, sign_count=presented)})
    assert response.status_code == 400
    assert session_user(client) is None


def test_an_authenticator_that_does_not_count_still_signs_in(app, client, alice, make_user):
    """A synced passkey reports 0 every time, which is allowed while the stored count is 0."""
    sign_in_as(client, alice)
    authenticator = SoftAuthenticator(str(alice).encode(), counting=False)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    assert post(client, "/passkeys/register", json={"credential": authenticator.create(options)}).status_code == 200
    for _ in range(2):
        sign_out(client)
        options = sign_in_options(client)
        assert post(client, "/passkeys/sign_in", json={"credential": authenticator.get(options)}).status_code == 200


def test_a_pending_account_gets_what_its_password_gets(app, client, alice, make_user):
    """No passkey check of its own: the account is signed in, and the role decides the rest."""
    pending = make_user(role="pending", username="carol")
    sign_in_as(client, pending)
    authenticator = register(client, pending)
    sign_out(client)
    post(client, "/login", data={"username": "carol", "inputPassword": PASSWORD})
    by_password = (session_user(client), get(client, "/explore/families").status_code)
    sign_out(client)
    options = sign_in_options(client)
    assert post(client, "/passkeys/sign_in", json={"credential": authenticator.get(options)}).status_code == 200
    by_passkey = (session_user(client), get(client, "/explore/families").status_code)
    assert by_passkey == by_password == (pending, 403)


def test_a_deleted_account_cannot_sign_in_and_loses_its_passkeys(app, client, alice, registered):
    with app.app_context():
        assert db.delete_user(alice) is None
        assert db.get_passkey_by_credential_id(bytes_to_base64url(registered.credential_id)) is None
    options = sign_in_options(client)
    assert post(client, "/passkeys/sign_in", json={"credential": registered.get(options)}).status_code == 400
    assert session_user(client) is None


def test_deleting_ones_own_account_removes_its_passkeys(app, client, alice, registered):
    sign_in_as(client, alice)
    post(client, "/delete_account", data={"password": PASSWORD})
    assert stored_passkeys(app, alice) == []


def test_the_throttle_refuses_a_passkey_too(app, client, alice, registered):
    with app.app_context():
        for _ in range(db.LOGIN_ATTEMPT_LIMIT):
            db.record_failed_login("127.0.0.1", "someone")
    options = sign_in_options(client)
    response = post(client, "/passkeys/sign_in", json={"credential": registered.get(options)})
    assert response.status_code == 429
    assert session_user(client) is None


def test_signing_out_everywhere_ends_a_passkey_session(app, client, alice, registered):
    other = app.test_client()
    options = post(other, "/passkeys/sign_in/options").get_json()
    assert post(other, "/passkeys/sign_in", json={"credential": registered.get(options)}).status_code == 200
    assert get(other, "/settings").status_code == 200
    sign_in_as(client, alice)
    post(client, "/logout")
    assert get(other, "/settings").status_code == 302


def test_a_password_change_ends_a_passkey_session(app, client, alice, registered):
    other = app.test_client()
    options = post(other, "/passkeys/sign_in/options").get_json()
    assert post(other, "/passkeys/sign_in", json={"credential": registered.get(options)}).status_code == 200
    sign_in_as(client, alice)
    post(client, "/admin/change_password",
         data={"inputPassword2": PASSWORD, "inputPassword3": "a new one", "inputPassword4": "a new one"})
    assert get(other, "/settings").status_code == 302
    # the passkey itself stays, and signs in afresh
    options = post(other, "/passkeys/sign_in/options").get_json()
    assert post(other, "/passkeys/sign_in", json={"credential": registered.get(options)}).status_code == 200


def test_an_ended_session_cannot_add_a_passkey(client, alice):
    response = post(client, "/passkeys/register/options", data={"password": PASSWORD})
    assert response.status_code == 302 and "/login" in response.headers["Location"]


# --- renaming and removing ---------------------------------------------------------

def test_a_passkey_is_renamed_and_removed(app, client, alice, registered):
    [passkey] = stored_passkeys(app, alice)
    sign_in_as(client, alice)
    response = post(client, f"/passkeys/rename/{passkey['id']}", data={"name": "  Phone\x07  "})
    assert response.status_code == 302 and response.headers["Location"].endswith("/settings")
    assert stored_passkeys(app, alice)[0]["name"] == "Phone"
    post(client, f"/passkeys/rename/{passkey['id']}", data={"name": "x" * 200})
    assert stored_passkeys(app, alice)[0]["name"] == "x" * db.MAX_PASSKEY_NAME_LENGTH
    post(client, f"/passkeys/remove/{passkey['id']}")
    assert stored_passkeys(app, alice) == []
    sign_out(client)
    options = sign_in_options(client)
    assert post(client, "/passkeys/sign_in", json={"credential": registered.get(options)}).status_code == 400


def test_the_routes_need_the_csrf_token(app, client, alice):
    app.config["WTF_CSRF_ENABLED"] = True
    sign_in_as(client, alice)
    for path in ("/passkeys/register/options", "/passkeys/register", "/passkeys/sign_in/options",
                 "/passkeys/sign_in", "/passkeys/rename/1", "/passkeys/remove/1"):
        assert post(client, path).status_code == 400, path


def test_the_user_handle_names_no_person(client, alice):
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    assert base64url_to_bytes(options["user"]["id"]) == str(alice).encode()
    assert options["user"]["name"] == "alice"
