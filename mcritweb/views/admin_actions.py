"""Administration operations shared by the browser and token API."""

from flask import current_app

from mcritweb import db
from mcritweb.db import generate_apitoken, is_legacy_apitoken
from mcritweb.views.authentication import KNOWN_ROLES
from mcritweb.views.memo import clear_app_memos
from mcritweb.views.utility import ensure_local_data_paths, forget_server_probe


def kept_message(reason, kept):
    """Why db.delete_user or db.change_role left an account as it was, for the users page
    and the token API alike; `kept` says what was refused ("cannot be deleted")."""
    if reason == db.GONE:
        return 'That user no longer exists.'
    if reason == db.KEPT_ROOT:
        return f'The first account registered here {kept}, so that the instance always has an administrator.'
    if reason == db.KEPT_LAST_ADMIN:
        return f'The only administrator {kept}, as the instance needs one. Make another account an administrator first.'
    return f'The only account left {kept}: with none, the next registration would make whoever sends it an administrator.'


def _refuse_kept(reason, kept):
    if reason == db.GONE:
        raise LookupError(kept_message(reason, kept))
    if reason is not None:
        raise PermissionError(kept_message(reason, kept))


def change_role(user_id, role):
    """db.change_role, which keeps the root account and the last admin as they are."""
    if role not in KNOWN_ROLES:
        raise ValueError("Unknown role.")
    _refuse_kept(db.change_role(user_id, role), 'keeps the administrator role')


def delete_account(user_id):
    """db.delete_user, which keeps the root account, the last admin and the last account."""
    _refuse_kept(db.delete_user(user_id), 'cannot be deleted')


def rotate_legacy_tokens():
    database = db.get_db()
    rotated = 0
    with database:
        for user in db.get_all_user_info():
            if is_legacy_apitoken(user.apitoken):
                # Do not overwrite a token its owner rotated since the read.
                rotated += database.execute(
                    "UPDATE user SET apitoken = ? WHERE id = ? AND apitoken = ?;",
                    (generate_apitoken(), user.user_id, user.apitoken),
                ).rowcount
    return rotated


def update_connection(url, token):
    server = db.get_server_info()
    changed = server.url != url or server.server_token != token
    if changed:
        server.url = url
        server.server_token = token
        server.saveToDb()
        forget_server_probe()
    return changed


def clear_reset_state():
    forget_server_probe()
    ensure_local_data_paths(current_app, clear_data=True)
    # A reset restarts the backend's id counters.
    clear_app_memos(current_app)
