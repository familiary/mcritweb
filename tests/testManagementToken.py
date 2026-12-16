"""admin/* and respawn take an admin's management token, and only those do. Issue #345.

An admin's regular token lives in plugin configs and CI secrets; reading one should not be
enough to repoint the backend or wipe the corpus.
"""

import datetime
import re

import pytest
import testApiParity
from conftest import log_in_as
from testApiParity import headers, management_headers
from testAppConfig import build_app

from mcritweb import db
from mcritweb.db import UserInfo
from mcritweb.views import api

wire = testApiParity.wire

MANAGEMENT = [(route.method, route.path) for route in api.ROUTES if route.role == "management"]


def test_exactly_the_admin_and_respawn_routes_take_it():
    assert {path for _, path in MANAGEMENT} == {path for path in (route.path for route in api.ROUTES)
                                                 if path.startswith("admin/") or path == "respawn"}


@pytest.mark.parametrize("method,path", [("GET", "admin/users"), ("GET", "admin/server"), ("POST", "respawn")])
def test_an_admins_regular_token_is_refused_there(client, make_user, wire, method, path):
    make_user("admin")
    body = {"reset_server": "RESET"} if path == "respawn" else None
    assert client.open(f"/api/{path}", method=method, headers=headers("admin"), json=body).status_code == 403
    assert client.open(f"/api/{path}", method=method, headers=management_headers(), json=body).status_code == 200
    assert [call.method for call in wire.calls] == (["POST"] if path == "respawn" else [])


@pytest.mark.parametrize("method,path", [("GET", "status"), ("POST", "rebuild_index"), ("GET", "capabilities"), ("GET", "me")])
def test_the_management_token_opens_nothing_else(client, make_user, wire, method, path):
    make_user("admin")
    assert client.open(f"/api/{path}", method=method, headers=management_headers()).status_code == 403
    assert wire.calls == []


def test_an_expired_or_unknown_management_token_is_refused(app, client, make_user, wire):
    user_id = make_user("admin")
    assert client.get("/api/admin/server", headers={"apitoken": "mgmt_somebody-else"}).status_code == 403
    with app.app_context():
        db.store_management_token(user_id, "mgmt_adminuser", db.utc_now() - datetime.timedelta(seconds=1))
    assert client.get("/api/admin/server", headers=management_headers()).status_code == 403
    with app.app_context():
        db.store_management_token(user_id, "mgmt_adminuser", db.utc_now() + datetime.timedelta(days=1))
    assert client.get("/api/admin/server", headers=management_headers()).status_code == 200


def test_only_the_hash_is_stored(app, make_user):
    user_id = make_user("admin")
    with app.app_context():
        record = db.get_db().execute("SELECT * FROM user WHERE id = ?", (user_id,)).fetchone()
    assert "mgmt_adminuser" not in [value for value in tuple(record)]


@pytest.mark.parametrize("days,expires_in", [(90, datetime.timedelta(days=90)), (0, None)], ids=["default", "never"])
def test_settings_issues_it_once_with_the_configured_lifetime(app, client, make_user, wire, days, expires_in):
    app.config["MCRITWEB_MANAGEMENT_TOKEN_DAYS"] = days
    user_id = make_user("admin")
    log_in_as(client, user_id)
    response = client.post("/settings/management_token")
    assert response.status_code == 200
    token = re.search(rb"mgmt_[0-9a-f]{64}", response.data).group().decode()
    assert "Content-Encoding" not in response.headers
    assert client.get("/api/admin/server", headers={"apitoken": token}).status_code == 200
    # the one made by make_user is replaced
    assert client.get("/api/admin/server", headers=management_headers()).status_code == 403
    page = client.get("/settings").data
    assert token.encode() not in page
    with app.app_context():
        user = UserInfo.fromDb(user_id=user_id)
        has_token, expires = user.has_management_token, user.management_token_expires
    assert has_token
    if expires_in is None:
        assert expires is None and b"Never expires." in page
    else:
        assert abs(expires - (db.utc_now() + expires_in)) < datetime.timedelta(minutes=1)
    assert client.post("/settings/management_token/revoke").status_code == 302
    assert client.get("/api/admin/server", headers={"apitoken": token}).status_code == 403


@pytest.mark.parametrize("role", ["pending", "visitor", "contributor"])
def test_only_an_admin_can_issue_one(app, client, make_user, role):
    log_in_as(client, make_user(role))
    assert client.post("/settings/management_token").status_code == 403
    assert b"management token" not in client.get("/settings").data


@pytest.mark.parametrize("configured,expected", [(30, 30), (0, 0), (-1, 90), ("30", 90), (True, 90), (None, 90)])
def test_the_lifetime_setting_is_checked_at_start(tmp_path, configured, expected):
    app = build_app(tmp_path, MCRITWEB_MANAGEMENT_TOKEN_DAYS=configured)
    assert app.config["MCRITWEB_MANAGEMENT_TOKEN_DAYS"] == expected


def test_a_password_change_revokes_it_with_the_api_token(app, client, make_user, wire):
    log_in_as(client, make_user("admin"))
    client.post("/admin/change_password",
                data={"inputPassword2": "password", "inputPassword3": "new-one", "inputPassword4": "new-one"})
    assert client.get("/api/admin/server", headers=management_headers()).status_code == 403


def test_a_demotion_revokes_it_for_good(client, make_user, wire):
    log_in_as(client, make_user("admin"))
    other = make_user("admin", username="otheradmin")
    assert client.get("/api/admin/server", headers=management_headers("otheradmin")).status_code == 200
    client.post(f"/admin/change_user_role/{other}/contributor/all")
    # promoted again, the account gets the role back but not the token it held before
    client.post(f"/admin/change_user_role/{other}/admin/all")
    assert client.get("/api/admin/server", headers=management_headers("otheradmin")).status_code == 403
