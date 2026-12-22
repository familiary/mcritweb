#!/usr/bin/python
"""Clicking the delete button in a job table, in a browser. Issue #456.

`playwright` is not a dependency of this project and CI does not install it, so this module
skips there rather than failing.
"""

import os
import threading

import pytest
from conftest import session_cookie_for
from fixtureData import job_id_of
from werkzeug.serving import make_server

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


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
def browser_page(app, live_server, make_user):
    cookie = session_cookie_for(app, make_user(role="contributor"))
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(executable_path=os.environ.get("MCRITWEB_CHROMIUM") or None)
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            context = browser.new_context()
            context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": cookie,
                                  "domain": "127.0.0.1", "path": "/"}])
            page = context.new_page()
            page.set_default_timeout(20000)
            yield page
        finally:
            browser.close()


@pytest.mark.parametrize("path", ["/data/jobs?active=addBinarySample", "/explore/samples/0",
                                  f"/data/jobs/{job_id_of('cross_compare')}"])
def test_the_trash_button_asks_then_deletes_and_comes_back(browser_page, live_server, fake_mcrit, monkeypatch, path):
    deleted = []
    monkeypatch.setattr(fake_mcrit, "deleteJob", deleted.append, raising=False)
    browser_page.goto(live_server + path)
    button = browser_page.locator(".job-row .confirm-delete").first
    job_id = button.get_attribute("id").replace("job_id_", "")

    button.click()
    browser_page.wait_for_selector("#jobDeleteModal.show")
    assert deleted == [], "deleted without asking"
    with browser_page.expect_navigation():
        browser_page.click("#btnDelete")

    assert deleted == [job_id]
    assert browser_page.url == live_server + path
