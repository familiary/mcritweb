"""The way in for someone new (#454): the signed-out Home, the way back after signing in,
the 403 and 404 pages, the menus of a pending account and the accounts waiting for an admin."""

import re
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest
import requests
from routePolicy import ROUTE_POLICY, WRITES_ON_GET

from mcritweb import db
from mcritweb.views.authentication import MAX_NEXT_LENGTH

SIGN_IN = "Sign in to continue"


def login_path(response):
    assert response.status_code == 302
    location = urlsplit(response.headers["Location"])
    assert (location.scheme, location.netloc, location.path) == ("", "", "/login")
    return location


def next_of(response):
    return parse_qs(login_path(response).query).get("next", [None])[0]


def sign_in(client, target, username="visitoruser", password="password"):
    url = "/login" + ("?" + urlencode({"next": target}) if target is not None else "")
    return client.post(url, data={"username": username, "inputPassword": password})


def operate_as(app, mode):
    with app.app_context():
        database = db.get_db()
        database.execute("UPDATE server SET operation_mode = ?;", (mode,))
        database.commit()


# --- signed-out Home ---------------------------------------------------------------

@pytest.mark.parametrize("mode", ["multi", "single"])
def test_signed_out_home_says_what_this_is_and_how_to_get_in(app, client, make_user, mode):
    make_user("admin")
    operate_as(app, mode)

    page = client.get("/").get_data(as_text=True)

    content = page.split('<main class="content">')[1]
    assert "Code Relationship" in content
    assert re.search(r'<a class="btn btn-primary" href="/login">Sign in</a>', content)
    assert ('href="/register"' in content) is (mode == "multi")


def test_a_signed_in_home_has_no_sign_in_button(client, as_role):
    as_role("pending")

    assert 'href="/login"' not in client.get("/").get_data(as_text=True)


# --- back to the page after signing in ---------------------------------------------

@pytest.mark.parametrize("path", [
    "/explore/samples",
    "/explore/samples/-3",
    "/explore/search?query=a+b%26c&type=sample",
    "/data/result/abc123?famp=2&q=%0Ax",
    "/settings",
    "/admin/users/pending",
    "/analyze/compare",
])
def test_a_page_is_remembered_and_returned_to(client, make_user, path):
    make_user("admin")

    response = client.get(path)

    assert next_of(response) == path
    login_page = client.get(response.headers["Location"]).get_data(as_text=True)
    assert SIGN_IN in login_page
    # no action: the form posts to the address it was opened at, `next` included
    assert re.search(r"<form class=\"form-signin\" method='POST'>", login_page)
    signed_in = sign_in(client, path, username="adminuser")
    assert signed_in.headers["Location"] == path


def test_a_wrong_password_keeps_the_target(client, make_user):
    make_user("visitor")

    failed = sign_in(client, "/explore/samples", password="wrong")

    assert failed.status_code == 200
    assert failed.request.args["next"] == "/explore/samples"
    assert sign_in(client, "/explore/samples").headers["Location"] == "/explore/samples"


def test_a_session_ended_elsewhere_comes_back_to_the_page(client, make_user):
    user_id = make_user("visitor")
    with client.session_transaction() as session:
        session["user_id"] = user_id
        session["password_mark"] = "stale"

    assert next_of(client.get("/explore/samples")) == "/explore/samples"


@pytest.mark.parametrize("target", [
    "",
    "explore/samples",
    "//evil.example",
    "//evil.example/explore/samples",
    "///evil.example",
    "/\\evil.example",
    "\\\\evil.example",
    "\\/evil.example",
    "/explore\\samples",
    "/explore/samples?q=\\",
    "/%5Cevil.example",
    "/%2Fevil.example",
    "/%2F%2Fevil.example",
    "/\t/evil.example",
    "/\n/evil.example",
    "/explore/samples\r\nSet-Cookie: a=b",
    "/explore/samples\x00",
    "/explore/samples ",
    " /explore/samples",
    "/explore/%0d%0asamples",
    "/profile/%00",
    "/profile/a%5Cb",
    "/explore/s\u00e4mples",
    "/\u2215evil.example",
    "http://evil.example/explore/samples",
    "https:/evil.example",
    "https:evil.example",
    "javascript:alert(1)",
    "data:text/html,x",
    "/profile/../logout",
    "/profile/%2e%2e/analyze/compare/1/2",
    "/profile/./x",
    "/no/such/page",
    "/admin/users//evil.example",
    "/logout",
    "/login",
    "/login?next=//evil.example",
    "/register?token=abcdef",
    "/api/me",
    "/api/samples",
    "/static/style.css",
    "/data/jobs/abc/status",
    "/data/result/abc/download",
    "/data/specific_export/sample/1",
    "/explore/familyNames",
    "/analyze/compare/1",
    "/analyze/compare/1/2",
    "/analyze/start_cross_compare?samples=1,2",
    "/data/jobs/abc/delete",
    "/admin/change_password",
    "/explore/samples?q=" + "a" * MAX_NEXT_LENGTH,
])
def test_login_does_not_follow(client, make_user, target):
    make_user("visitor")

    response = sign_in(client, target)

    assert response.status_code == 302
    assert response.headers["Location"] == "/"


def test_login_without_next_goes_home(client, make_user):
    make_user("visitor")

    assert sign_in(client, None).headers["Location"] == "/"


@pytest.mark.parametrize("target", ["https://evil.example", "//evil.example"])
def test_next_in_the_posted_form_is_not_read(client, make_user, target):
    make_user("visitor")

    response = client.post("/login", data={"username": "visitoruser", "inputPassword": "password", "next": target})

    assert response.headers["Location"] == "/"


def test_a_nested_next_and_secrets_are_dropped_from_the_query(client, make_user):
    make_user("visitor")
    query = ("q=x&next=%2F%2Fevil.example&apitoken=s1&token=s2&Registration_Token=s3&csrf_token=s4"
             "&password=s5&client_secret=s6&api_key=s7&%74oken=s8&page=2")

    response = client.get("/explore/samples?" + query)

    assert next_of(response) == "/explore/samples?q=x&page=2"
    assert not re.search(r"s[1-8]|evil", response.headers["Location"])
    # nor are they let through when the login page's address is written by hand
    assert sign_in(client, "/explore/samples?token=s2").headers["Location"] == "/explore/samples"


@pytest.mark.parametrize("path, expected", [
    ("/explore/search?query=a\\b", "/explore/search?query=a%5Cb"),
    ("/explore/search?query=a b", "/explore/search?query=a%20b"),
    ("/profile/a%3Fb%23c%20d", "/profile/a%3Fb%23c%20d"),
])
def test_an_unusual_address_is_encoded(client, make_user, path, expected):
    make_user("visitor")

    assert next_of(client.get(path)) == expected


def test_a_target_under_a_url_prefix_keeps_it(client, make_user):
    make_user("visitor")
    environ = {"SCRIPT_NAME": "/mcrit"}

    response = client.get("/explore/samples", environ_overrides=environ)
    assert parse_qs(urlsplit(response.headers["Location"]).query)["next"] == ["/mcrit/explore/samples"]

    for target, location in (("/mcrit/explore/samples", "/mcrit/explore/samples"), ("/explore/samples", "/mcrit/")):
        client.delete_cookie("session")
        response = client.post("/login?" + urlencode({"next": target}), environ_overrides=environ,
                               data={"username": "visitoruser", "inputPassword": "password"})
        assert response.headers["Location"] == location


@pytest.mark.parametrize("method, path", [
    ("post", "/data/submit"),
    ("post", "/analyze/query"),
    ("post", "/logout"),
    ("get", "/logout"),
    ("get", "/data/jobs/abc/status"),
    ("get", "/explore/familyNames"),
    ("get", "/analyze/compare/1/2"),
])
def test_what_is_not_a_page_is_not_remembered(client, make_user, method, path):
    make_user("admin")

    response = getattr(client, method)(path)

    assert response.headers["Location"] == "/login"
    with client.session_transaction() as session:
        assert not session.get("_flashes")


def test_no_route_that_queues_a_job_on_a_get_is_a_target(app, client, make_user):
    make_user("admin")
    endpoints = {endpoint for endpoint, (_, writes) in ROUTE_POLICY.items() if writes == WRITES_ON_GET}
    assert endpoints
    for endpoint in endpoints:
        rule = next(app.url_map.iter_rules(endpoint))
        path = re.sub(r"<[^>]+>", "1", rule.rule)
        assert client.get(path).headers["Location"] == "/login", endpoint
        assert sign_in(client, quote(path), username="adminuser").headers["Location"] == "/", endpoint
        client.delete_cookie("session")


# --- 403 and 404 -------------------------------------------------------------------

@pytest.mark.parametrize("role, path, needed", [
    ("pending", "/explore/samples", "visitor"),
    ("visitor", "/data/export", "contributor"),
    ("contributor", "/admin/server", "admin"),
])
def test_403_names_the_role_needed_and_held(client, as_role, role, path, needed):
    as_role(role)

    response = client.get(path)

    page = response.get_data(as_text=True)
    assert response.status_code == 403
    assert f"the <strong>{needed}</strong> role" in page
    assert f"Your role is <strong>{role}</strong>" in page
    assert 'class="navbar' in page


@pytest.mark.parametrize("role", ["visitor", "pending", None])
def test_404_links_on_and_reveals_nothing(client, make_user, as_role, role):
    if role:
        as_role(role)
    else:
        make_user("admin")

    response = client.get("/no/such-thing-here")

    page = response.get_data(as_text=True)
    content = page.split('<main class="content">')[1]
    assert response.status_code == 404
    assert 'class="navbar' in page
    assert '<a href="/">Home</a>' in content
    assert ('href="/explore/search"' in content) is (role == "visitor")
    assert "such-thing-here" not in page
    if role is None:
        assert "adminuser" not in page and "role" not in content


def test_the_pages_render_with_the_backend_down(app, client, as_role, fake_mcrit):
    def down(**kwargs):
        raise requests.ConnectionError("down")
    app.config["MCRIT_CLIENT_FACTORY"] = down
    app.config["MCRIT_SERVER_PROBE"] = lambda: False
    as_role("visitor")

    for path, code in (("/no/such/page", 404), ("/admin/server", 403)):
        response = client.get(path)
        assert response.status_code == code
        assert 'class="navbar' in response.get_data(as_text=True)


def test_404_before_the_instance_is_set_up(client):
    response = client.get("/no/such/page")

    assert response.status_code == 404
    assert "Page not found" in response.get_data(as_text=True)


@pytest.mark.parametrize("path", ["/api", "/api/"])
def test_an_unrouted_api_address_is_not_given_the_page(client, as_role, path):
    as_role("visitor")

    response = client.get(path)

    assert response.status_code == 404
    assert 'class="navbar' not in response.get_data(as_text=True)


@pytest.mark.parametrize("method, path, code", [
    ("get", "/api/me?a=1&a=2", 400),
    ("get", "/api/admin/server", 403),
])
def test_api_errors_stay_json(client, make_user, method, path, code):
    make_user("visitor")

    response = getattr(client, method)(path, headers={"apitoken": "apitoken-visitor"})

    assert response.status_code == code
    assert response.json["status"] == "failed"


def test_other_errors_keep_their_own_answer(client, make_user):
    make_user("admin")

    response = client.delete("/logout")

    assert response.status_code == 405
    assert "GET" in response.headers["Allow"]


# --- a pending account's menus -----------------------------------------------------

MENUS = ("navbarDropdownExplore", "navbarDropdownAnalyze", "navbarDropdownData")


@pytest.mark.parametrize("role, shown", [("pending", False), ("visitor", True)])
def test_a_pending_account_has_no_menus_it_cannot_use(client, as_role, role, shown):
    as_role(role)

    page = client.get("/").get_data(as_text=True)

    assert [menu in page for menu in MENUS] == [shown] * 3
    assert "navbarDropdownUser" in page


# --- accounts waiting --------------------------------------------------------------

@pytest.mark.parametrize("pending, words", [(1, "1 account waiting"), (2, "2 accounts waiting")])
def test_an_admin_is_told_who_is_waiting(client, make_user, as_role, pending, words):
    for number in range(pending):
        make_user("pending", username=f"new{number}")
    as_role("admin")

    home = client.get("/").get_data(as_text=True)
    other = client.get("/settings").get_data(as_text=True)

    assert home.count(words) == 2  # Home and the menu
    assert other.count(words) == 1
    assert f'href="/admin/users/pending">{words}</a>' in home


def test_nothing_is_said_when_nobody_waits(client, as_role):
    as_role("admin")

    assert "waiting" not in client.get("/").get_data(as_text=True).split('<main class="content">')[1]
    assert "accounts waiting" not in client.get("/").get_data(as_text=True)


@pytest.mark.parametrize("role, mode", [("contributor", "multi"), ("visitor", "multi"), ("pending", "multi"), ("admin", "single")])
def test_the_count_is_for_admins_of_a_multi_user_instance(app, client, make_user, as_role, role, mode):
    make_user("pending", username="newcomer")
    as_role(role)
    operate_as(app, mode)

    assert "account waiting" not in client.get("/").get_data(as_text=True)
