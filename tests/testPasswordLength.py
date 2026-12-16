#!/usr/bin/python
"""A password needs at least MIN_PASSWORD_LENGTH characters to be set, not to be used (#364).

Registration and a password change accepted a one-character password. Both now refuse a
short one; sign-in is deliberately not held to the rule, so an account whose password
predates it keeps working until the password is changed.
"""

import re

import pytest
from werkzeug.security import check_password_hash, generate_password_hash

from mcritweb.db import ServerInfo, UserInfo
from mcritweb.views.authentication import MIN_PASSWORD_LENGTH

OLD_PASSWORD = "old password, long enough"
SHORT = "x" * (MIN_PASSWORD_LENGTH - 1)
EXACT = "y" * MIN_PASSWORD_LENGTH


def make_user(app, username, password, role="contributor"):
    with app.app_context():
        user_info = UserInfo()
        user_info.username = username
        user_info.password = generate_password_hash(password)
        user_info.role = role
        user_info.apitoken = f"apitoken-{username}"
        user_info.saveToDb()


@pytest.fixture
def carol(app):
    make_user(app, "carol", OLD_PASSWORD)


def sign_in(app, username, password):
    client = app.test_client()
    response = client.post("/login", data={"username": username, "inputPassword": password})
    return client, response.status_code == 302 and "/login" not in response.headers.get("Location", "/login")


def register(client, username, password):
    return client.post("/register", data={"username": username, "inputPassword1": password,
                                          "inputPassword2": password, "registrationToken": ""},
                       follow_redirects=True)


@pytest.fixture
def open_instance(app):
    with app.app_context():
        server_info = ServerInfo.fromDb()
        server_info.registration_token = ""
        server_info.saveToDb()
    make_user(app, "alice", OLD_PASSWORD, role="visitor")


def test_registration_refuses_one_character_too_few(client, app, open_instance):
    body = register(client, "bob", SHORT).get_data(as_text=True)
    assert f"at least {MIN_PASSWORD_LENGTH} characters" in body
    with app.app_context():
        assert UserInfo.fromDb(username="bob") is None


def test_registration_accepts_the_minimum(client, app, open_instance):
    register(client, "bob", EXACT)
    with app.app_context():
        assert UserInfo.fromDb(username="bob") is not None


def change(client, new):
    return client.post("/admin/change_password", data={"inputPassword2": OLD_PASSWORD, "inputPassword3": new,
                                                       "inputPassword4": new}, follow_redirects=True)


def test_password_change_refuses_one_character_too_few(app, carol):
    client, ok = sign_in(app, "carol", OLD_PASSWORD)
    assert ok
    assert f"at least {MIN_PASSWORD_LENGTH} characters" in change(client, SHORT).get_data(as_text=True)
    with app.app_context():
        assert check_password_hash(UserInfo.fromDb(username="carol").password, OLD_PASSWORD)


def test_password_change_accepts_the_minimum(app, carol):
    client, ok = sign_in(app, "carol", OLD_PASSWORD)
    assert ok
    change(client, EXACT)
    with app.app_context():
        assert check_password_hash(UserInfo.fromDb(username="carol").password, EXACT)


def test_an_existing_short_password_still_signs_in(app):
    make_user(app, "dave", "pw")
    assert sign_in(app, "dave", "pw")[1] is True


def test_the_forms_carry_minlength_and_the_hint(client, as_role, app):
    hint = f"At least {MIN_PASSWORD_LENGTH} characters"
    as_role("contributor")
    page = client.get("/settings").get_data(as_text=True)
    tag = re.search(r'<input[^>]*id="inputPassword3"[^>]*>', page).group(0)
    assert f'minlength="{MIN_PASSWORD_LENGTH}"' in tag
    assert 'aria-describedby="newPasswordHint"' in tag
    assert hint in page


def test_the_register_form_carries_minlength_and_the_hint(app):
    page = app.test_client().get("/register").get_data(as_text=True)
    tag = re.search(r'<input[^>]*id="inputPassword1"[^>]*>', page).group(0)
    assert f'minlength="{MIN_PASSWORD_LENGTH}"' in tag
    assert 'aria-describedby="passwordHint"' in tag
    assert f"At least {MIN_PASSWORD_LENGTH} characters" in page


def test_the_login_page_says_who_to_ask(app):
    page = app.test_client().get("/login").get_data(as_text=True)
    assert "Forgot your password? Ask an administrator of this instance." in page
