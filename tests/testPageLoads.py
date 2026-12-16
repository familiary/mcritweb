#!/usr/bin/python
"""Issue #388: what a page load still paid for that it did not need.

- A static file read the session and ran the user, mode and theme queries, and reading the
  session made Flask send `Vary: Cookie`, so a shared cache kept a copy per user. Pages
  still read it, end a stale session and refresh the password mark.
- `navbar.css` was a render-blocking request of its own, for 735 bytes; it is the end of
  `style.css` now.
- The manual's screenshots and the navbar logo were PNGs; they are lossless WebPs of the
  same pixels.
- A signed-in page tells Chromium which detail pages it may prefetch on hover
  (`mcritweb/speculation.py`; `testSpeculationRulesBrowser.py` checks the browser's side).
"""

import json
import logging
import pathlib
import re

import pytest
from conftest import log_in_as
from PIL import Image

from mcritweb import manual, speculation
from mcritweb.views.authentication import PASSWORD_MARK

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATIC = ROOT / "mcritweb" / "static"
TEMPLATES = ROOT / "mcritweb" / "templates"

SPECULATION_RULES = re.compile(r'<script type="speculationrules" nonce="([^"]+)">(.*?)</script>', re.S)


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


def is_lossless_webp(path):
    head = path.read_bytes()[:16]
    return head[:4] == b"RIFF" and head[8:16] == b"WEBPVP8L"


# --- static files leave the session alone -------------------------------------------------

@pytest.mark.parametrize("path", ["/static/style.css", "/static/d20_mcrit_cabaret.webp", "/static/jquery.js"])
def test_a_static_file_neither_reads_nor_sets_the_session(client, as_role, path):
    as_role("visitor")
    response = client.get(path)
    assert response.status_code == 200
    assert "Cookie" not in response.headers.get("Vary", ""), response.headers.get("Vary")
    assert "Set-Cookie" not in response.headers


def test_a_static_file_runs_no_database_query(client, as_role, monkeypatch):
    as_role("visitor")
    from mcritweb import db
    from mcritweb.views import authentication

    def refuse(*args, **kwargs):
        raise AssertionError("a static file asked the database")

    monkeypatch.setattr(db, "is_first_user", refuse)
    monkeypatch.setattr(db, "get_server_info", refuse)
    monkeypatch.setattr(authentication.UserInfo, "fromDb", refuse)
    assert client.get("/static/style.css").status_code == 200


def test_a_page_still_reads_the_session(client, as_role):
    as_role("visitor")
    page = client.get("/explore/families")
    assert page.status_code == 200
    assert "Cookie" in page.headers.get("Vary", "")


def test_a_stale_session_is_ended_by_the_next_page_not_by_a_static_file(app, client, make_user):
    log_in_as(client, make_user(role="visitor"))
    with client.session_transaction() as session:
        session[PASSWORD_MARK] = "a mark from before the password changed"

    assert "Set-Cookie" not in client.get("/static/style.css").headers
    with client.session_transaction() as session:
        assert "user_id" in session

    page = client.get("/explore/families")
    assert page.status_code == 302 and "/login" in page.headers["Location"]
    with client.session_transaction() as session:
        assert "user_id" not in session


def test_a_page_still_gives_a_session_without_a_mark_the_current_one(app, client, make_user):
    """after_app_request refreshes the mark from g.user, which a static file no longer sets."""
    user_id = make_user(role="visitor")
    log_in_as(client, user_id)
    with client.session_transaction() as session:
        mark = session[PASSWORD_MARK]
    assert "Set-Cookie" not in client.get("/static/style.css").headers
    assert client.get("/explore/families").status_code == 200
    with client.session_transaction() as session:
        assert session["user_id"] == user_id and session[PASSWORD_MARK] == mark


def test_a_missing_static_file_is_still_a_404(client, as_role):
    as_role("visitor")
    response = client.get("/static/nothing.css")
    assert response.status_code == 404
    assert "Set-Cookie" not in response.headers


# --- one stylesheet fewer -----------------------------------------------------------------

def test_navbar_css_is_part_of_style_css(client, as_role):
    as_role("visitor")
    page = client.get("/").get_data(as_text=True)
    sheets = re.findall(r'<link[^>]*rel="stylesheet"[^>]*href="/static/([^"?]+)', page)
    sheets += re.findall(r'<link[^>]*href="/static/([^"?]+)"[^>]*rel="stylesheet"', page)
    assert "navbar.css" not in sheets and "style.css" in sheets, sheets
    assert not (STATIC / "navbar.css").exists()
    css = (STATIC / "style.css").read_text()
    # last in the file, where its <link> after style.css's used to put it
    assert css.rindex(".navbar-brand img") > css.rindex(".status-message")
    assert ".navbar .right-logo img" in css


# --- smaller images -----------------------------------------------------------------------

def test_every_screenshot_of_the_manual_is_a_lossless_webp():
    referenced = set(re.findall(r"images/([^\s\"')]+)", manual.MANUAL_PATH.read_text()))
    assert len(referenced) >= 23
    on_disk = {path.name for path in manual.IMAGE_DIRECTORY.iterdir()}
    assert referenced == on_disk, referenced ^ on_disk
    not_webp = sorted(name for name in on_disk if not is_lossless_webp(manual.IMAGE_DIRECTORY / name))
    assert not_webp == [], not_webp


@pytest.mark.parametrize("name", ["d20_mcrit_cabaret.webp", "d20_mcrit_cabaret_dark.webp"])
def test_the_navbar_logo_is_a_lossless_webp_of_its_old_size(name):
    """459x150, as the PNG was: shown 60px high, that is 2.5 pixels per CSS pixel, which a
    phone at 3x still draws sharp from 48px up."""
    assert is_lossless_webp(STATIC / name)
    assert Image.open(STATIC / name).size == (459, 150)
    base = (TEMPLATES / "base.html").read_text()
    assert "d20_mcrit_cabaret.png" not in base and "d20_mcrit_cabaret_dark.png" not in base


# --- prefetch rules -----------------------------------------------------------------------

@pytest.mark.parametrize("role", ["visitor", "contributor", "admin"])
def test_a_signed_in_page_carries_the_prefetch_rules_under_its_nonce(client, as_role, role):
    as_role(role)
    response = client.get("/explore/samples")
    found = SPECULATION_RULES.findall(response.get_data(as_text=True))
    assert len(found) == 1
    nonce, body = found[0]
    assert f"'nonce-{nonce}'" in response.headers["Content-Security-Policy"]
    assert json.loads(body) == speculation.rules()


@pytest.mark.parametrize("role", [None, "pending"])
def test_no_prefetch_rules_for_a_visitor_without_a_role(client, as_role, make_user, role):
    if role is None:
        make_user(role="admin")
    else:
        as_role(role)
    page = client.get("/login" if role is None else "/", follow_redirects=True).get_data(as_text=True)
    assert "speculationrules" not in page


def test_the_rules_prefetch_only_what_reads_and_never_a_query_string():
    patterns = speculation.rules()["prefetch"][0]["where"]["href_matches"]
    assert speculation.rules()["prefetch"][0]["eagerness"] == "moderate"
    assert set(speculation.rules()) == {"prefetch"}, "prefetch only, never prerender"
    for pattern in patterns:
        assert pattern["search"] == ""
        assert not pattern["pathname"].startswith("/analyze/")
        assert pattern["pathname"].endswith("/:id")


def test_the_rules_follow_the_script_root():
    patterns = speculation.rules("/mcrit")["prefetch"][0]["where"]["href_matches"]
    assert {pattern["pathname"] for pattern in patterns} == {"/mcrit" + path for path in speculation.PREFETCHED_PATHS}


def test_every_prefetched_path_is_a_read_only_route():
    from routePolicy import READ_ONLY, ROUTE_POLICY

    endpoints = {
        "/explore/families/:id": "explore.family_by_id",
        "/explore/samples/:id": "explore.sample_by_id",
        "/explore/functions/:id": "explore.function_by_id",
        "/data/result/:id": "data.result",
        "/data/jobs/:id": "data.job_by_id",
    }
    assert set(endpoints) == set(speculation.PREFETCHED_PATHS)
    for endpoint in endpoints.values():
        assert ROUTE_POLICY[endpoint][1] == READ_ONLY, endpoint
