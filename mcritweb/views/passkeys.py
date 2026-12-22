"""Passkeys: another way to sign in to an account, beside its password (#391).

The password stays. Every account keeps one, and a session stays tied to it through
`password_mark()`, so a passkey sign-in ends exactly as a password login does
(`authentication.start_session`) and "sign out everywhere" and a password change end its
sessions too. The passkeys themselves outlast a password change, which therefore tells the
account how many it has, to review. Adding one asks for the current password twice, with
the options and with the answer, so that a copy of a session cookie cannot finish a
registration its owner started. The `webauthn` library checks the browser's answers; this
module keeps the challenges and the stored keys, and bounds both.

Each ceremony is two POSTs. The first answers the options for `navigator.credentials`, and
keeps their challenge in the database, with its purpose, its account and when it expires,
and names it in the session, so that only this browser can answer it. The second takes the
challenge the browser's answer signed out of both before looking any further, so that it is
used once whatever the outcome, and has the answer checked against it, PASSKEY_ORIGIN and the
relying party id taken from it. The database is the authority: the session is a signed
cookie, and a copy of it still names the challenge, but the row is gone, taken by a single
DELETE. User verification (a PIN or a fingerprint, not only a touch) is required both times,
and a counting authenticator's sign count has to go up.

A browser can hold a few sign-in challenges at once: the login page asks for one to offer
passkeys in the username field's autofill, and another when a button is pressed. Each is
answered or expires on its own.

A passkey on a phone works from any computer: the browser shows a QR code, the phone scans
it and answers over Bluetooth (WebAuthn's "hybrid" transport). Nothing here draws the code;
the options only leave the phone in - no authenticator attachment, no list of credentials
to sign in with - and the "Use a phone" buttons add the hint that goes straight to it.

Without PASSKEY_ORIGIN (see `mcritweb._passkey_origin`), and in single-user mode, every route
here answers 404 and the pages show no passkey controls (`authentication.passkeys_on`). The origin comes from the setting, never from the
request, so a reverse proxy in front changes nothing.
"""

import json
import sqlite3
import time
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, request, session, url_for
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from mcritweb import db
from mcritweb.db import UserInfo
from mcritweb.views.administration import _password_checks_out
from mcritweb.views.authentication import TOO_MANY_ATTEMPTS, _throttled, login_required, passkeys_on, start_session

bp = Blueprint('passkeys', __name__, url_prefix='/passkeys')

#: The session keys the two ceremonies keep their challenge under.
REGISTRATION_CHALLENGE = 'passkey_registration'
SIGN_IN_CHALLENGE = 'passkey_sign_in'

#: Seconds a sign-in challenge is good for, and what the browser is told to wait at most.
CHALLENGE_LIFETIME = 120

#: The same for adding a passkey, which follows straight on typing the password.
REGISTRATION_LIFETIME = 60

#: The most a passkey request may carry. An answer is a few KB; one with a post-quantum key
#: still well under this.
MAX_REQUEST_BYTES = 64 * 1024

#: WebAuthn's own bound on a credential id, and one on a public key generous enough for
#: post-quantum ones (an ML-DSA-87 key is under 3 KB).
MAX_CREDENTIAL_ID_BYTES = 1023
MAX_PUBLIC_KEY_BYTES = 16 * 1024

#: The most challenges a browser holds for one ceremony: the login page's autofill request
#: and a button's, and one to spare. Handing out another ends the oldest.
PENDING_CHALLENGES = 3

#: What a failed passkey sign-in is told, whatever failed: like LOGIN_FAILED, it names no
#: account and says nothing about whether the passkey is known here.
SIGN_IN_FAILED = 'Signing in with this passkey did not work. Sign in with your password instead.'
CHALLENGE_EXPIRED = 'The passkey request has expired. Please try again.'
NOT_ADDED = 'The passkey could not be verified. No passkey was added.'
ALREADY_ADDED = 'This passkey is on your account already.'
WRONG_PASSWORD = 'Incorrect password. No passkey was added.'
TOO_MANY_PASSKEYS = f'An account can have at most {db.MAX_PASSKEYS} passkeys. Remove one before adding another.'
TOO_LARGE = 'The request is too large.'


@bp.before_request
def _bounded_body():
    """Refuse a body over MAX_REQUEST_BYTES before anything reads it, from its declared
    length; a chunked one declares none, and no browser sends these that way. (Flask's
    per-request `request.max_content_length` would do it while reading, but only from 3.1,
    and requirements.txt allows 3.0.) The CSRF check before this reads no body for the
    routes posted to from passkeys.js (`CsrfProtect.header_only`)."""
    if request.method != 'POST':
        return None
    length = request.content_length
    if length is None and 'chunked' in request.headers.get('Transfer-Encoding', '').lower():
        return _refused(TOO_LARGE, 413)
    if length is not None and length > MAX_REQUEST_BYTES:
        return _refused(TOO_LARGE, 413)
    return None


def _for_log(error):
    """An exception as one bounded line for the log. py_webauthn's messages quote what the
    browser sent, an origin for one, which whoever sends it chooses, newlines included."""
    return f"{type(error).__name__} {repr(error)[:200]}"


def _relying_party():
    """The origin and relying party id passkeys are checked against; 404 while they are off."""
    if not passkeys_on():
        abort(404)
    origin = current_app.config['PASSKEY_ORIGIN']
    return origin, urlsplit(origin).hostname


def _pending(key):
    """The challenges, in base64url, this browser holds for the ceremony under `key`."""
    pending = session.get(key)
    return [challenge for challenge in pending if isinstance(challenge, str)] if isinstance(pending, list) else []


def _keep_challenge(key, challenge, lifetime, user_id=None):
    """Hand out `challenge` for the ceremony under `key`, for `lifetime` seconds, to this
    browser and, for a registration, `user_id`."""
    now = int(time.time())
    challenge = bytes_to_base64url(challenge)
    db.add_webauthn_challenge(challenge, key, user_id, request.remote_addr, now + lifetime, now)
    pending = _pending(key) + [challenge]
    if len(pending) > PENDING_CHALLENGES:
        db.drop_webauthn_challenges(pending[:-PENDING_CHALLENGES])
        pending = pending[-PENDING_CHALLENGES:]
    session[key] = pending


def _drop_challenges(key):
    """End every challenge this browser holds for the ceremony under `key`."""
    pending = _pending(key)
    session.pop(key, None)
    if pending:
        db.drop_webauthn_challenges(pending)


def _signed_challenge(credential):
    """The challenge the browser's answer signed, in base64url, from its client data."""
    try:
        challenge = json.loads(base64url_to_bytes(credential['response']['clientDataJSON']))['challenge']
    # the answer is the browser's to write; one that names no challenge answers none
    except Exception:
        return None
    return challenge if isinstance(challenge, str) else None


def _take_challenge(key, credential, user_id=None):
    """Take the challenge `credential` answers out of the session and the database, and
    return it, as bytes, or None if this browser was not given it, it has expired or it
    was answered already. Taken before the answer is checked, so it is gone however the
    check goes; an answer that names none of this browser's challenges ends them all."""
    pending = _pending(key)
    challenge = _signed_challenge(credential) if credential else None
    if challenge not in pending:
        _drop_challenges(key)
        return None
    pending.remove(challenge)
    if pending:
        session[key] = pending
    else:
        session.pop(key, None)
    if not db.take_webauthn_challenge(challenge, key, user_id, int(time.time())):
        return None
    return base64url_to_bytes(challenge)


def _options(options):
    """The options as JSON, with the WebAuthn level 3 hint `hybrid` when the page's "Use a
    phone (QR code)" button asked for them: the browser then goes straight to the QR code a
    phone scans. Without it the browser still offers a phone among its choices, and one that
    does not know hints ignores them."""
    answer = json.loads(options_to_json(options))
    if request.form.get('hint') == 'hybrid':
        answer['hints'] = ['hybrid']
    return current_app.response_class(json.dumps(answer), mimetype='application/json')


#: Every transport the library knows, by its name in the JSON.
KNOWN_TRANSPORTS = {transport.value: transport for transport in AuthenticatorTransport}


def _transports(credential):
    """The transports the browser reported a new passkey on (`getTransports()`), the ones
    this library knows, in order and once each."""
    reported = credential.get('response', {}).get('transports')
    if not isinstance(reported, list):
        return []
    return list(dict.fromkeys(value for value in reported if isinstance(value, str) and value in KNOWN_TRANSPORTS))


def _descriptor(passkey):
    """A stored passkey as the browser is told about it: with the transports it was added
    on, and "hybrid" too, since a passkey synced to a phone is reachable from there whatever
    the computer that added it reported. A passkey with none reported is sent without any,
    which means every transport."""
    transports = passkey['transports']
    if transports and 'hybrid' not in transports:
        transports = transports + ['hybrid']
    return PublicKeyCredentialDescriptor(
        id=base64url_to_bytes(passkey['credential_id']),
        transports=[KNOWN_TRANSPORTS[value] for value in transports if value in KNOWN_TRANSPORTS] or None,
    )


def _refused(message, status=400):
    return jsonify(error=message), status


def _answer():
    """The browser's answer, as the JSON object the library takes, or None; and the rest
    of the request body."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = {}
    credential = body.get('credential')
    if not isinstance(credential, dict) or not isinstance(credential.get('id'), str):
        credential = None
    return credential, body


def _password_refused(user_info, password):
    """The answer to a wrong or missing current password, or to a caller who has spent
    their attempts, or None if the password is right. Metered as a login is."""
    if _throttled(user_info.username):
        return _refused(TOO_MANY_ATTEMPTS, 429)
    # an empty password is a wrong one, as at /login, whatever the account holds
    if not isinstance(password, str) or not password:
        db.record_failed_login(request.remote_addr, user_info.username)
        return _refused(WRONG_PASSWORD)
    if not _password_checks_out(user_info, password):
        return _refused(WRONG_PASSWORD)
    return None


def _user_handle(user_id):
    """The user handle a passkey of this account carries: its id, which says nothing
    about the person."""
    return str(user_id).encode()


@bp.route('/register/options', methods=('POST',))
@login_required
def registration_options():
    """Start adding a passkey. The current password is asked for first, as for every other
    change to how the account signs in: a stolen session must not be able to add a way in
    of its own that outlives a password change."""
    _origin, rp_id = _relying_party()
    user_info = g.user
    _drop_challenges(REGISTRATION_CHALLENGE)
    if db.count_passkeys(user_info.user_id) >= db.MAX_PASSKEYS:
        return _refused(TOO_MANY_PASSKEYS)
    refused = _password_refused(user_info, request.form.get('password', ''))
    if refused:
        return refused
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name='MCRITweb',
        user_name=user_info.username,
        user_id=_user_handle(user_info.user_id),
        timeout=REGISTRATION_LIFETIME * 1000,
        # discoverable, so that signing in needs no username. No authenticator attachment:
        # "platform" would leave out a phone reached through a QR code, and a security key
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[_descriptor(passkey) for passkey in db.get_passkeys(user_info.user_id)],
        # no supported_pub_key_algs, here or in register(): the library's defaults are the
        # algorithms it can verify, newer ones first, so a new one is offered once it can
    )
    _keep_challenge(REGISTRATION_CHALLENGE, options.challenge, REGISTRATION_LIFETIME, user_info.user_id)
    return _options(options)


@bp.route('/register', methods=('POST',))
@login_required
def register():
    """Finish adding a passkey. The current password comes again with the answer: the
    challenge alone is named in the session cookie, and a copy of the cookie must not be
    able to answer it with a passkey of its own while the owner is at the prompt."""
    origin, rp_id = _relying_party()
    credential, body = _answer()
    challenge = _take_challenge(REGISTRATION_CHALLENGE, credential, g.user.user_id)
    if challenge is None:
        return _refused(CHALLENGE_EXPIRED if credential else NOT_ADDED)
    refused = _password_refused(g.user, body.get('password'))
    if refused:
        return refused
    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id,
            expected_origin=origin,
            require_user_verification=True,
        )
    # the answer is the browser's to write, and the library raises more than its own
    # exceptions on one it cannot read; whatever it is, no passkey is added
    except Exception as error:
        current_app.logger.info("passkey registration for user %s refused: %s", g.user.user_id, _for_log(error))
        return _refused(NOT_ADDED)
    if len(verified.credential_id) > MAX_CREDENTIAL_ID_BYTES or len(verified.credential_public_key) > MAX_PUBLIC_KEY_BYTES:
        current_app.logger.info("passkey registration for user %s refused: id of %d bytes, key of %d", g.user.user_id,
                                len(verified.credential_id), len(verified.credential_public_key))
        return _refused(NOT_ADDED)
    name = db.passkey_name(body.get('name'))
    try:
        added = db.add_passkey(g.user.user_id, bytes_to_base64url(verified.credential_id),
                               verified.credential_public_key, verified.sign_count, name, _transports(credential))
    except sqlite3.IntegrityError:
        # the caller's own, which the browser normally refuses first (exclude_credentials),
        # can be named; another account's is told what an answer that does not verify is,
        # so that this does not say which credentials are known here
        stored = db.get_passkey_by_credential_id(bytes_to_base64url(verified.credential_id))
        return _refused(ALREADY_ADDED if stored and stored['user_id'] == g.user.user_id else NOT_ADDED)
    if not added:
        return _refused(TOO_MANY_PASSKEYS)
    flash(f'Passkey "{name}" added. You can sign in with it from now on.', category='success')
    return jsonify(redirect=url_for('authentication.settings'))


@bp.route('/sign_in/options', methods=('POST',))
def sign_in_options():
    _origin, rp_id = _relying_party()
    # every request for options writes a challenge; an address that has spent its login
    # attempts gets no more of either
    if _throttled():
        return _refused(TOO_MANY_ATTEMPTS, 429)
    # no list of credentials: the passkeys are discoverable, and the browser offers the
    # ones it holds for this site, and a phone through a QR code, so the page needs no
    # username and learns none
    options = generate_authentication_options(
        rp_id=rp_id,
        timeout=CHALLENGE_LIFETIME * 1000,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    _keep_challenge(SIGN_IN_CHALLENGE, options.challenge, CHALLENGE_LIFETIME)
    return _options(options)


@bp.route('/sign_in', methods=('POST',))
def sign_in():
    """Sign in with a passkey, the way login() signs in with a password: the same throttle,
    the same failures recorded, and the same session at the end."""
    origin, rp_id = _relying_party()
    credential, _body = _answer()
    challenge = _take_challenge(SIGN_IN_CHALLENGE, credential)
    if session.get('user_id') is not None and not g.first_user:
        flash('You are logged in.', category='info')
        return jsonify(redirect=url_for('index'))
    if _throttled():
        return _refused(TOO_MANY_ATTEMPTS, 429)
    stored = db.get_passkey_by_credential_id(credential['id']) if credential else None
    user_info = UserInfo.fromDb(user_id=stored['user_id']) if stored else None
    verified = None
    if challenge is None:
        reason = "no challenge, or an expired or used one"
    elif user_info is None:
        reason = "unknown credential"
    else:
        try:
            response = credential.get('response')
            user_handle = response.get('userHandle') if isinstance(response, dict) else None
            if not isinstance(user_handle, str) or base64url_to_bytes(user_handle) != _user_handle(user_info.user_id):
                raise ValueError("the user handle is not the credential owner's")
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=rp_id,
                expected_origin=origin,
                credential_public_key=stored['public_key'],
                credential_current_sign_count=stored['sign_count'],
                require_user_verification=True,
            )
            reason = None
        # as in register(): an answer the library cannot read is a failed sign-in too
        except Exception as error:
            reason = _for_log(error)
    if verified is None:
        username = user_info.username if user_info is not None else ""
        db.record_failed_login(request.remote_addr, username)
        current_app.logger.info("passkey sign-in from %s failed: %s", request.remote_addr, reason)
        return _refused(SIGN_IN_FAILED)
    db.update_passkey_sign_count(stored['id'], verified.new_sign_count)
    start_session(user_info)
    return jsonify(redirect=url_for('index'))


@bp.route('/rename/<int:passkey_id>', methods=('POST',))
@login_required
def rename(passkey_id):
    _relying_party()
    if db.rename_passkey(g.user.user_id, passkey_id, request.form.get('name', '')):
        flash('Passkey renamed.', category='success')
    else:
        flash('There is no such passkey on your account.', category='error')
    return redirect(url_for('authentication.settings'))


@bp.route('/remove/<int:passkey_id>', methods=('POST',))
@login_required
def remove(passkey_id):
    _relying_party()
    if db.remove_passkey(g.user.user_id, passkey_id):
        flash('Passkey removed. It can no longer sign in to this account.', category='success')
    else:
        flash('There is no such passkey on your account.', category='error')
    return redirect(url_for('authentication.settings'))
