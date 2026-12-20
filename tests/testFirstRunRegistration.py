#!/usr/bin/python
"""The form a new instance opens on, and what happens after it is sent.

The first screen asked for an operation mode without saying what either meant, though
single-user closes registration for good as far as the web interface goes. It showed the
registration token, which only matters when others can register, under either mode. It
refused "admin", the name most people try first, with only "Username is reserved.". And
it sent the new admin to /login to type the same name and password again. Issue #457.
"""

import re
from html.parser import HTMLParser

import pytest

from mcritweb.db import RESERVED_USERNAMES, ServerInfo, UserInfo, get_db

PASSWORD = "correct horse battery staple"
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


class Elements(HTMLParser):
    """Every element of a page with its attributes, the element it sits in, the ids of
    the elements around it and the text inside it."""

    def __init__(self):
        super().__init__()
        self.stack = []
        self.elements = []

    def handle_starttag(self, tag, attrs):
        element = {"tag": tag, "attrs": dict(attrs), "parent": self.stack[-1] if self.stack else None, "ancestors": [e["attrs"].get("id") for e in self.stack], "text": ""}
        self.elements.append(element)
        if tag not in VOID:
            self.stack.append(element)

    def handle_endtag(self, tag):
        while self.stack:
            if self.stack.pop()["tag"] == tag:
                break

    def handle_data(self, data):
        for element in self.stack:
            element["text"] += data

    def by_id(self, element_id):
        return next(e for e in self.elements if e["attrs"].get("id") == element_id)


def parse(page):
    elements = Elements()
    elements.feed(page)
    return elements


def first_user_form(username="operator", mode="multi", registration_token="token-operator"):
    return {
        "username": username,
        "inputPassword1": PASSWORD,
        "inputPassword2": PASSWORD,
        "url": "http://127.0.0.1:8001",
        "operationMode": mode,
        "setRegistrationToken": registration_token,
        "mcritServerToken": "",
    }


@pytest.fixture
def setup_page(client):
    """The form an instance nobody has registered on yet shows."""
    page = client.get("/register").get_data(as_text=True)
    assert "Define Operation Mode" in page
    return page


# --- the form ------------------------------------------------------------------------


def test_each_mode_says_what_it_does(setup_page):
    elements = parse(setup_page)
    single = next(e for e in elements.elements if e["tag"] == "label" and e["attrs"].get("for") == "radio_single")
    multi = next(e for e in elements.elements if e["tag"] == "label" and e["attrs"].get("for") == "radio_multi")

    # inside the label, so it is read with the option and clicking it picks the option
    assert "Registration closes for everyone else" in single["text"]
    assert "Others can register too" in multi["text"]


def test_the_registration_token_belongs_to_multi_user(setup_page):
    elements = parse(setup_page)
    token = elements.by_id("set-registration-token")
    setting = elements.by_id("registration-token-setting")
    multi = elements.by_id("radio_multi")

    # under the multi-user option, in the same block as its radio button
    assert "registration-token-setting" in token["ancestors"]
    assert setting["parent"] is multi["parent"]
    # shown in the markup: without scripts the field stays where it can be filled in
    assert "hidden" not in setting["attrs"]
    # and a script hides it while multi-user is not picked
    script = next(s for s in re.findall(r"<script\b[^>]*>(.*?)</script>", setup_page, re.S) if "registration-token-setting" in s)
    assert "radio_multi" in script and ".hidden" in script


def test_the_token_field_and_its_script_are_only_on_the_setup_form(client, make_user):
    make_user(role="admin")
    page = client.get("/register").get_data(as_text=True)

    assert "registration-token-setting" not in page


def test_single_user_mode_takes_no_token_and_closes_registration(app, client):
    """The token is sent either way, as it was before the field could be hidden. Under
    single-user nothing reads it: registration is closed whatever token a caller has."""
    client.post("/register", data=first_user_form(mode="single", registration_token="token-operator"))

    with app.app_context():
        assert ServerInfo.fromDb().operation_mode == "single"
    anonymous = app.test_client()
    response = anonymous.get("/register?token=token-operator")
    assert response.status_code == 302 and "/register" not in response.headers["Location"]
    refused = anonymous.post("/register", data={"username": "bob", "inputPassword1": PASSWORD, "inputPassword2": PASSWORD, "registrationToken": "token-operator"})
    assert refused.status_code == 302
    with app.app_context():
        assert UserInfo.fromDb(username="bob") is None


def test_the_username_hint_names_the_reserved_names(setup_page):
    elements = parse(setup_page)
    username = elements.by_id("username")
    hint = elements.by_id(username["attrs"]["aria-describedby"])

    for name in RESERVED_USERNAMES:
        assert name in hint["text"]


def test_the_hint_is_on_the_ordinary_registration_form_too(client, make_user):
    make_user(role="admin")
    page = client.get("/register").get_data(as_text=True)

    hint = parse(page).by_id("username-reserved")
    assert ", ".join(RESERVED_USERNAMES) in hint["text"]


def test_a_reserved_name_is_refused_with_the_list(app, client):
    page = client.post("/register", data=first_user_form(username="admin"), follow_redirects=True).get_data(as_text=True)

    message = re.search(r"Username is reserved\.[^<]*", page)
    assert message, page
    for name in RESERVED_USERNAMES:
        assert name in message.group()
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM user").fetchone()[0] == 0


# --- after the first registration ------------------------------------------------------


def test_the_first_admin_is_logged_in_straight_away(app, client):
    response = client.post("/register", data=first_user_form())

    assert response.status_code == 302
    # where a fresh login lands, not /login
    assert response.headers["Location"] == "/"
    with client.session_transaction() as session:
        with app.app_context():
            assert session["user_id"] == UserInfo.fromDb(username="operator").user_id

    index = client.get("/")
    assert index.status_code == 200
    assert "you are logged in" in index.get_data(as_text=True)
    settings = client.get("/settings")
    assert settings.status_code == 200
    assert "operator" in settings.get_data(as_text=True)


def test_the_first_admins_login_is_recorded(app, client):
    client.post("/register", data=first_user_form())

    with app.app_context():
        assert UserInfo.fromDb(username="operator").last_login != "no login"


def test_a_later_registration_still_goes_to_login_unauthenticated(client, make_user):
    """Only the first admin is signed in: a later account is pending until approved."""
    make_user(role="admin")
    response = client.post("/register", data={"username": "bob", "inputPassword1": PASSWORD, "inputPassword2": PASSWORD, "registrationToken": ""})

    assert response.status_code == 302 and "/login" in response.headers["Location"]
    with client.session_transaction() as session:
        assert "user_id" not in session
