#!/usr/bin/python
"""Deleting a user, changing a role and issuing an API token ask first (#363).

Each of those controls carries data-confirm, which post_action.js turns into a question in
the one <dialog id="confirm-dialog"> of base.html; only its Confirm button posts. The jobs
page's delete dialog says what it deletes and starts on Cancel.
"""

import re
import threading

import pytest
from conftest import session_cookie_for
from werkzeug.serving import make_server

from mcritweb.csrf import ENABLED_KEY
from mcritweb.db import UserInfo

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")


def test_the_dialog_is_on_the_page_and_starts_on_cancel(client, as_role):
    as_role("admin")
    html = client.get("/admin/users/").get_data(as_text=True)
    assert html.count('<dialog id="confirm-dialog"') == 1
    assert re.search(r'<button[^>]*id="confirm-dialog-cancel"[^>]*autofocus', html)


def test_delete_role_and_token_controls_ask_first(client, as_role, make_user):
    as_role("admin")
    make_user(role="contributor", username="carol")
    html = client.get("/admin/users/").get_data(as_text=True)
    buttons = re.findall(r"<button[^>]*data-post=[^>]*>", html)
    risky = [b for b in buttons if re.search(r"/admin/(change_user_role|delete_user|regenerate_legacy)", b)]
    assert risky
    assert all("data-confirm=" in b for b in risky), [b for b in risky if "data-confirm=" not in b]
    assert any("Delete the user carol" in b for b in risky)

    settings = client.get("/settings").get_data(as_text=True)
    regenerate = re.search(r"<button[^>]*regenerate_apitoken[^>]*>", settings, re.S)
    assert regenerate and "data-confirm=" in regenerate.group(0)
    reset = re.search(r"<button[^>]*id=\"resetButton\"[^>]*>", settings)
    assert reset and "data-confirm=" in reset.group(0) and "onclick" not in reset.group(0)


def test_the_jobs_delete_dialog_names_its_target_and_starts_on_cancel(client, as_role):
    as_role("visitor")
    html = client.get("/data/jobs?state=finished").get_data(as_text=True)
    assert re.search(r'<button[^>]*data-bs-dismiss="modal"[^>]*autofocus[^>]*>Cancel', html)
    assert re.search(r'<button id="btnDelete" type="button"', html)
    assert "jobDeleteModalMessage" in html
    assert "all jobs in category" in html and "all jobs in state" in html


@pytest.fixture
def app(app):
    app.config[ENABLED_KEY] = True
    return app


@pytest.fixture
def live_server(app):
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()


@pytest.fixture
def admin_page(app, live_server, make_user):
    admin_id = make_user(role="admin", username="boss")
    make_user(role="contributor", username="carol")
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            context = browser.new_context()
            context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": session_cookie_for(app, admin_id),
                                  "domain": "127.0.0.1", "path": "/"}])
            page = context.new_page()
            page.set_default_timeout(10000)
            page.posts = []
            page.on("request", lambda request: page.posts.append(request.url) if request.method == "POST" else None)
            yield page
        finally:
            browser.close()


def _open_delete_dialog(page, live_server):
    page.goto(f"{live_server}/admin/users/contributors")
    page.wait_for_function("() => window.bootstrap !== undefined")
    page.click("#pills-contributors [aria-label='Actions for user carol']")
    page.click("#pills-contributors button:text('Delete User')")
    page.wait_for_selector("#confirm-dialog[open]")


def test_cancel_posts_nothing_and_confirm_deletes(app, admin_page, live_server):
    page = admin_page
    _open_delete_dialog(page, live_server)
    assert "carol" in page.text_content("#confirm-dialog-message")
    assert page.evaluate("() => document.activeElement.id") == "confirm-dialog-cancel"
    page.click("#confirm-dialog-cancel")
    page.wait_for_selector("#confirm-dialog", state="hidden")
    assert page.posts == []
    with app.app_context():
        assert UserInfo.fromDb(username="carol") is not None

    _open_delete_dialog(page, live_server)
    with page.expect_navigation():
        page.click("#confirm-dialog-ok")
    with app.app_context():
        assert UserInfo.fromDb(username="carol") is None
