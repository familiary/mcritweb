#!/usr/bin/python
"""Signing in with a passkey (#391), against answers made by a software authenticator.

`SoftAuthenticator` below writes what a browser would post after `navigator.credentials`:
a P-256 key, a "none" attestation and ECDSA assertions, over whatever challenge, origin,
flags and sign count a test asks for. That is enough to drive views/passkeys.py through
the real `webauthn` checks without a browser; testPasskeysBrowser.py does the same with
Chromium's virtual authenticator.
"""

import dataclasses
import hashlib
import importlib.metadata
import inspect
import io
import json
import logging
import os
import struct
import tomllib

import cbor2
import flask
import pytest
import webauthn
from conftest import log_in_as
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from mcritweb import _passkey_origin, db
from mcritweb.db import ServerInfo, UserInfo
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
    response = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": authenticator.create(options, **create), "name": name})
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
    ("https://mcrit.example.org:443", "https://mcrit.example.org"),
    ("http://localhost:80", "http://localhost"),
    ("https://mcrit.example.org:80", "https://mcrit.example.org:80"),
    ("https://xn--bcher-kva.example", "https://xn--bcher-kva.example"),
    ("https://mcrit.example.org.", None),
    ("https://mcrit example.org", None),
    ("https://mcrit_web.example.org", None),
    ("https://bücher.example", None),
    ("https://2130706433", None),
    ("https://0x7f.1", None),
    ("https://127.1", None),
    ("https://mcrit.example.0x1", None),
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


def set_operation_mode(app, mode):
    with app.app_context():
        server = ServerInfo.fromDb()
        server.operation_mode = mode
        server.saveToDb()


def test_in_single_user_mode_there_are_no_passkeys(app, client, alice, registered):
    """The setting alone does not switch them on: the pages show nothing and every route
    answers 404, for a passkey added while the instance was multi-user too."""
    set_operation_mode(app, "single")
    login = get(client, "/login").get_data(as_text=True)
    assert "passkey" not in login and "webauthn" not in login
    assert post(client, "/passkeys/sign_in/options").status_code == 404
    assert post(client, "/passkeys/sign_in", json={"credential": {"id": "x"}}).status_code == 404
    assert challenges(app) == [] and failures(app) == 0
    sign_in_as(client, alice)
    page = get(client, "/settings").get_data(as_text=True)
    assert "pills-passkeys" not in page and "passkeys.js" not in page
    [stored] = stored_passkeys(app, alice)
    for path in ("/passkeys/register/options", "/passkeys/register", f"/passkeys/rename/{stored['id']}",
                 f"/passkeys/remove/{stored['id']}"):
        assert post(client, path, data={"password": PASSWORD, "name": "x"}).status_code == 404, path
    assert stored_passkeys(app, alice) == [stored]
    post(client, "/admin/change_password", data={"inputPassword2": PASSWORD, "inputPassword3": "another password",
                                                 "inputPassword4": "another password"})
    assert not any("passkey" in message for _category, message in flashed(client))
    # and back on, the passkey signs in again
    set_operation_mode(app, "multi")
    sign_out(client)
    options = sign_in_options(client)
    assert post(client, "/passkeys/sign_in", json={"credential": registered.get(options)}).status_code == 200


def test_before_the_first_account_there_are_no_passkeys(app, client):
    assert "passkey" not in get(client, "/login", follow_redirects=True).get_data(as_text=True)
    assert post(client, "/passkeys/sign_in/options").status_code == 404
    assert post(client, "/passkeys/sign_in", json={}).status_code == 404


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
    response = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": authenticator.create(options), "name": "Work <laptop>"})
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
    assert post(client, "/passkeys/register", json={"password": PASSWORD, "credential": credential}).status_code == 200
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
    assert post(client, "/passkeys/register", json={"password": PASSWORD, "credential": credential}).status_code == 200
    authenticator.credential_id = os.urandom(16)
    replayed = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": authenticator.create(options)})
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
    response = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": authenticator.create(options, **create)})
    assert response.status_code == 400
    assert response.get_json()["error"] == passkeys.NOT_ADDED
    with client.session_transaction(base_url=BASE_URL) as test_session:
        assert passkeys.REGISTRATION_CHALLENGE not in test_session
    # the right answer to the same challenge does not get in afterwards either
    assert post(client, "/passkeys/register", json={"password": PASSWORD, "credential": authenticator.create(options)}).status_code == 400
    assert stored_passkeys(app, alice) == []


def test_a_malformed_answer_is_refused_not_a_server_error(client, alice):
    sign_in_as(client, alice)
    post(client, "/passkeys/register/options", data={"password": PASSWORD})
    response = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": {"id": "x", "response": "nonsense"}})
    assert response.status_code == 400


def test_a_challenge_issued_to_another_account_is_refused(client, alice, make_user):
    bob = make_user(role="visitor", username="bob")
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    sign_in_as(client, bob)
    response = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": SoftAuthenticator(b"1").create(options)})
    assert response.status_code == 400


def test_a_credential_cannot_be_registered_twice(app, client, alice, make_user, registered):
    bob = make_user(role="visitor", username="bob")
    sign_in_as(client, bob)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    response = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": registered.create(options)})
    assert response.status_code == 400
    assert stored_passkeys(app, bob) == []
    # told what an answer that does not verify is told: nothing about another account's passkey
    assert response.get_json() == {"error": passkeys.NOT_ADDED}


def test_adding_ones_own_passkey_again_says_it_is_there(app, client, alice, registered):
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    response = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": registered.create(options)})
    assert (response.status_code, response.get_json()) == (400, {"error": passkeys.ALREADY_ADDED})
    assert len(stored_passkeys(app, alice)) == 1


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
            "SELECT challenge, purpose, user_id, expires_at, remote_addr FROM webauthn_challenge ORDER BY rowid;").fetchall()


def test_a_copied_cookie_cannot_answer_a_sign_in_challenge_twice(app, client, alice):
    """An authenticator that counts nothing cannot be caught by its sign count: the copy of
    the cookie still names the challenge, but the database no longer holds it."""
    sign_in_as(client, alice)
    authenticator = SoftAuthenticator(str(alice).encode(), counting=False)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    assert post(client, "/passkeys/register", json={"password": PASSWORD, "credential": authenticator.create(options)}).status_code == 200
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
    assert post(client, "/passkeys/register", json={"password": PASSWORD, "credential": answer}).status_code == 200
    # gone, so that only the challenge could stop the same answer adding it again
    with app.app_context():
        db.remove_passkey(alice, stored_passkeys(app, alice)[0]["id"])
    restore_session(client, copied)
    replayed = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": answer})
    assert replayed.status_code == 400
    assert replayed.get_json()["error"] == passkeys.CHALLENGE_EXPIRED
    assert stored_passkeys(app, alice) == []


def test_a_challenge_is_kept_in_the_database_and_pruned_once_expired(app, client, alice, monkeypatch):
    options = sign_in_options(client)
    [(challenge, purpose, user_id, expires_at, remote_addr)] = challenges(app)
    assert (challenge, purpose, user_id, remote_addr) == (options["challenge"], passkeys.SIGN_IN_CHALLENGE, None,
                                                          "127.0.0.1")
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


def test_a_browser_holds_only_a_few_challenges(app, client, alice):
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


def test_a_challenge_answers_only_the_ceremony_it_was_handed_out_for(app, client, alice, registered):
    """A sign-in challenge adds no passkey and a registration challenge signs nobody in,
    by the session's own lists and, for a session that names it under the other ceremony,
    by the purpose kept with the row."""
    sign_in_as(client, alice)
    for move_in_session in (False, True):
        for_sign_in = sign_in_options(client)
        for_registration = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
        if move_in_session:
            with client.session_transaction(base_url=BASE_URL) as test_session:
                test_session[passkeys.REGISTRATION_CHALLENGE] = [for_sign_in["challenge"]]
                test_session[passkeys.SIGN_IN_CHALLENGE] = [for_registration["challenge"]]
        added = post(client, "/passkeys/register", json={
            "password": PASSWORD, "credential": SoftAuthenticator(str(alice).encode()).create(for_sign_in)})
        assert added.status_code == 400
        assert len(stored_passkeys(app, alice)) == 1
        saved = saved_session(client)
        sign_out(client)
        with client.session_transaction(base_url=BASE_URL) as test_session:
            test_session[passkeys.SIGN_IN_CHALLENGE] = saved.get(passkeys.SIGN_IN_CHALLENGE, [])
        assert post(client, "/passkeys/sign_in", json={"credential": registered.get(for_registration)}).status_code == 400
        assert session_user(client) is None
        sign_in_as(client, alice)


def test_the_host_header_decides_nothing(app, client, alice, registered):
    """The relying party id and the origin an answer is held to are the setting's, whatever
    host the request names for itself, directly or as a proxy would."""
    evil = {"base_url": "https://evil.example.org", "headers": {"X-Forwarded-Host": "evil.example.org"}}
    with client.session_transaction(**evil) as test_session:
        test_session.clear()
    options = client.post("/passkeys/sign_in/options", **evil).get_json()
    assert options["rpId"] == RP_ID
    answer = registered.get(options, origin="https://evil.example.org", rp_id="evil.example.org")
    assert client.post("/passkeys/sign_in", json={"credential": answer}, **evil).status_code == 400
    with client.session_transaction(**evil) as test_session:
        assert "user_id" not in test_session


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
    assert post(client, "/passkeys/register", json={"password": PASSWORD, "credential": authenticator.create(options)}).status_code == 200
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


def test_a_deleted_account_leaves_no_registration_challenge(app, client, alice):
    sign_in_as(client, alice)
    assert post(client, "/passkeys/register/options", data={"password": PASSWORD}).status_code == 200
    sign_in_options(client)
    assert [row["user_id"] for row in challenges(app)] == [alice, None]
    with app.app_context():
        assert db.delete_user(alice) is None
    assert [row["user_id"] for row in challenges(app)] == [None]


def test_deleting_ones_own_account_removes_its_passkeys(app, client, alice, registered):
    sign_in_as(client, alice)
    post(client, "/delete_account", data={"password": PASSWORD})
    assert stored_passkeys(app, alice) == []


def test_the_throttle_refuses_a_passkey_too(app, client, alice, registered):
    options = sign_in_options(client)
    with app.app_context():
        for _ in range(db.LOGIN_ATTEMPT_LIMIT):
            db.record_failed_login("127.0.0.1", "someone")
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
    # the passkeys outlast it, so the account is told they are there, with a link to them
    assert flashed(client)[-1] == (
        "warning", '1 passkey can still sign in to this account. <a href="/settings#passkeys">Review them under Passkeys</a>.')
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


def flashed(client):
    with client.session_transaction(base_url=BASE_URL) as test_session:
        return [(category, str(message)) for category, message in test_session.get("_flashes", [])]


def test_a_password_change_without_passkeys_says_nothing_of_them(app, client, alice):
    sign_in_as(client, alice)
    post(client, "/admin/change_password",
         data={"inputPassword2": PASSWORD, "inputPassword3": "a new one", "inputPassword4": "a new one"})
    assert [category for category, _message in flashed(client)] == ["success"]


def test_the_passkey_count_after_a_password_change_is_plural_and_escaped(app, client, alice, registered):
    sign_in_as(client, alice)
    register(client, alice, name="<b>second</b>")
    post(client, "/admin/change_password",
         data={"inputPassword2": PASSWORD, "inputPassword3": "a new one", "inputPassword4": "a new one"})
    category, message = flashed(client)[-1]
    assert message.startswith("2 passkeys can still sign in") and "<b>" not in message


# --- bounds -------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/passkeys/sign_in", "/passkeys/register", "/passkeys/sign_in/options",
                                  "/passkeys/register/options"])
def test_a_body_over_the_limit_is_refused_before_it_is_read(app, client, alice, path):
    sign_in_as(client, alice)
    body = json.dumps({"credential": {"id": "x" * passkeys.MAX_REQUEST_BYTES}})
    response = post(client, path, data=body, content_type="application/json")
    assert response.status_code == 413
    assert response.get_json() == {"error": passkeys.TOO_LARGE}
    assert failures(app) == 0 and challenges(app) == []


@pytest.mark.parametrize("path", ["/passkeys/sign_in", "/passkeys/register", "/passkeys/sign_in/options",
                                  "/passkeys/register/options"])
def test_the_csrf_check_does_not_parse_a_passkey_body(app, client, alice, monkeypatch, path):
    """passkeys.js sends its token as a header; looking for one in the form would parse the
    body before its size is checked."""
    app.config["WTF_CSRF_ENABLED"] = True
    sign_in_as(client, alice)

    def parsed(self):
        raise AssertionError("the body was parsed")
    monkeypatch.setattr(flask.Request, "_load_form_data", parsed)
    response = post(client, path, data={"csrf_token": "x", "password": PASSWORD})
    assert response.status_code == 400


def test_a_chunked_body_is_refused(app, client):
    response = post(client, "/passkeys/sign_in", input_stream=io.BytesIO(b"{}"),
                    headers={"Transfer-Encoding": "chunked", "Content-Type": "application/json"})
    assert response.status_code == 413


@pytest.mark.parametrize("id_bytes, added", [(1023, True), (1024, False)])
def test_a_credential_id_longer_than_webauthn_allows_is_not_added(app, client, alice, id_bytes, added):
    sign_in_as(client, alice)
    authenticator = SoftAuthenticator(str(alice).encode())
    authenticator.credential_id = os.urandom(id_bytes)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    response = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": authenticator.create(options)})
    assert (response.status_code == 200) is added
    assert len(stored_passkeys(app, alice)) == (1 if added else 0)


@pytest.mark.parametrize("credential_id, public_key", [
    (bytes(passkeys.MAX_CREDENTIAL_ID_BYTES + 1), b"k"),
    (b"short", bytes(passkeys.MAX_PUBLIC_KEY_BYTES + 1)),
], ids=["id", "key"])
def test_what_the_authenticator_attested_is_bounded_too(app, client, alice, monkeypatch, credential_id, public_key):
    """The id and key stored are the ones in the attestation, which the library returns."""
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    answer = SoftAuthenticator(str(alice).encode()).create(options)
    verified = webauthn.verify_registration_response
    monkeypatch.setattr(passkeys, "verify_registration_response", lambda **kwargs: dataclasses.replace(
        verified(**kwargs), credential_id=credential_id, credential_public_key=public_key))
    response = post(client, "/passkeys/register", json={"password": PASSWORD, "credential": answer})
    assert response.status_code == 400
    assert response.get_json()["error"] == passkeys.NOT_ADDED
    assert stored_passkeys(app, alice) == []


def fill_with_passkeys(app, user_id, count):
    with app.app_context():
        for number in range(count):
            assert db.add_passkey(user_id, bytes_to_base64url(os.urandom(16)), b"key", 0, f"Key {number}")


def test_an_account_has_at_most_twenty_passkeys(app, client, alice):
    assert db.MAX_PASSKEYS == 20
    fill_with_passkeys(app, alice, db.MAX_PASSKEYS)
    sign_in_as(client, alice)
    response = post(client, "/passkeys/register/options", data={"password": PASSWORD})
    assert response.status_code == 400
    assert response.get_json()["error"] == passkeys.TOO_MANY_PASSKEYS
    with app.app_context():
        assert db.add_passkey(alice, "one-more", b"key", 0, "One more") is False
    assert len(stored_passkeys(app, alice)) == db.MAX_PASSKEYS


def test_the_cap_holds_for_a_passkey_added_while_another_was_being_added(app, client, alice):
    fill_with_passkeys(app, alice, db.MAX_PASSKEYS - 1)
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    fill_with_passkeys(app, alice, 1)
    response = post(client, "/passkeys/register", json={
        "password": PASSWORD, "credential": SoftAuthenticator(str(alice).encode()).create(options)})
    assert response.status_code == 400
    assert response.get_json()["error"] == passkeys.TOO_MANY_PASSKEYS
    assert len(stored_passkeys(app, alice)) == db.MAX_PASSKEYS


def test_a_copied_cookie_cannot_pile_up_challenges_beyond_its_address_share(app, client, alice):
    """Each copy of an empty cookie holds a few challenges, but the address holds no more
    than CHALLENGES_PER_ADDRESS in all."""
    empty = saved_session(client)
    issued = []
    for _ in range(db.CHALLENGES_PER_ADDRESS + 5):
        restore_session(client, empty)
        issued.append(sign_in_options(client)["challenge"])
    assert [row[0] for row in challenges(app)] == issued[-db.CHALLENGES_PER_ADDRESS:]


def test_all_addresses_together_hold_no_more_than_the_global_cap(app, alice, monkeypatch):
    monkeypatch.setattr(db, "CHALLENGES_IN_ALL", 5)
    issued = []
    for number in range(8):
        caller = app.test_client()
        issued.append(post(caller, "/passkeys/sign_in/options",
                           environ_base={"REMOTE_ADDR": f"192.0.2.{number}"}).get_json()["challenge"])
    assert [row[0] for row in challenges(app)] == issued[-5:]


def test_a_throttled_address_gets_no_sign_in_options(app, client, alice):
    with app.app_context():
        for _ in range(db.LOGIN_ATTEMPT_LIMIT):
            db.record_failed_login("127.0.0.1", "someone")
    response = post(client, "/passkeys/sign_in/options")
    assert response.status_code == 429
    assert challenges(app) == []
    with client.session_transaction(base_url=BASE_URL) as test_session:
        assert passkeys.SIGN_IN_CHALLENGE not in test_session


# --- the log --------------------------------------------------------------------------

@pytest.fixture
def passkey_log(app, caplog):
    """What views/passkeys.py logs, with this module's blanket logging.disable lifted."""
    logging.disable(logging.NOTSET)
    caplog.set_level(logging.INFO, logger=app.logger.name)
    try:
        yield lambda: [record.getMessage() for record in caplog.records if "passkey" in record.getMessage()]
    finally:
        logging.disable(logging.CRITICAL)


INJECTED_ORIGIN = "https://evil.example.org\n2026-01-01 00:00:00 INFO forged line " + "x" * 400


def test_a_refused_registration_logs_one_bounded_line(app, client, alice, passkey_log):
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    answer = SoftAuthenticator(str(alice).encode()).create(options, origin=INJECTED_ORIGIN)
    assert post(client, "/passkeys/register", json={"password": PASSWORD, "credential": answer}).status_code == 400
    [line] = passkey_log()
    assert "\n" not in line and "\r" not in line and len(line) < 300
    assert "forged line" in line


def test_a_failed_sign_in_logs_one_bounded_line(app, client, alice, registered, passkey_log):
    options = sign_in_options(client)
    answer = registered.get(options, origin=INJECTED_ORIGIN)
    assert post(client, "/passkeys/sign_in", json={"credential": answer}).status_code == 400
    [line] = passkey_log()
    assert "\n" not in line and "\r" not in line and len(line) < 300
    assert "forged line" in line


# --- a copied cookie and a registration in progress -------------------------------------

@pytest.mark.parametrize("password", [None, "", "wrong"], ids=["none", "empty", "wrong"])
def test_a_copied_cookie_cannot_finish_a_registration_without_the_password(app, client, alice, password):
    """alice has typed her password and is at the browser's prompt; whoever holds a copy of
    her cookie answers her challenge first, with a passkey of their own."""
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    copy = app.test_client()
    restore_session(copy, saved_session(client))
    body = {"credential": SoftAuthenticator(str(alice).encode()).create(options)}
    if password is not None:
        body["password"] = password
    response = post(copy, "/passkeys/register", json=body)
    assert response.status_code == 400
    assert response.get_json()["error"] == passkeys.WRONG_PASSWORD
    assert stored_passkeys(app, alice) == []
    assert failures(app) == 1


def test_the_password_with_the_answer_is_throttled(app, client, alice):
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    with app.app_context():
        for _ in range(db.LOGIN_ATTEMPT_LIMIT):
            db.record_failed_login("127.0.0.1", "someone")
    response = post(client, "/passkeys/register", json={
        "password": PASSWORD, "credential": SoftAuthenticator(str(alice).encode()).create(options)})
    assert response.status_code == 429
    assert stored_passkeys(app, alice) == []


def test_a_registration_challenge_lasts_a_minute(app, client, alice, monkeypatch):
    sign_in_as(client, alice)
    options = post(client, "/passkeys/register/options", data={"password": PASSWORD}).get_json()
    assert options["timeout"] == passkeys.REGISTRATION_LIFETIME * 1000 == 60000
    real_time = passkeys.time.time
    monkeypatch.setattr(passkeys.time, "time", lambda: real_time() + passkeys.REGISTRATION_LIFETIME + 1)
    response = post(client, "/passkeys/register", json={
        "password": PASSWORD, "credential": SoftAuthenticator(str(alice).encode()).create(options)})
    assert response.get_json()["error"] == passkeys.CHALLENGE_EXPIRED


# --- the dependency -------------------------------------------------------------------

def test_webauthn_is_pinned_below_the_next_major_version_in_both_places():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "pyproject.toml"), "rb") as handle:
        dependencies = tomllib.load(handle)["project"]["dependencies"]
    with open(os.path.join(root, "requirements.txt")) as handle:
        requirements = [line.strip() for line in handle]
    assert [line for line in dependencies if line.startswith("webauthn")] == ["webauthn>=2.0,<4"]
    assert [line for line in requirements if line.startswith("webauthn")] == ["webauthn>=2.0,<4"]
    assert 2 <= int(importlib.metadata.version("webauthn").split(".")[0]) < 4
