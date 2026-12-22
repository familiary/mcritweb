"""The API reference's page script (#448), driven in a browser: the filter, the token
fetched on a click and kept in memory, the "Try it" forms and their confirmation dialog, and the
URL a form builds.

The requests go to the account's own operations (/api/me), which MCRITweb answers itself,
so no backend has to answer them. CSRF protection is on, as a deployment has it.

`playwright` is not a dependency of this project and CI does not install it, so this module
skips there rather than failing.
"""

import os
import threading

import pytest
from conftest import session_cookie_for
from werkzeug.serving import make_server

from mcritweb.csrf import ENABLED_KEY
from mcritweb.db import UserInfo, generate_apitoken

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

TIMEOUT_MS = 30000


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
def docs(app, make_user, live_server):
    """The reference open for a visitor with a real token: (page, token, the /api requests
    the page sent)."""
    user_id = make_user(role="visitor")
    with app.app_context():
        user_info = UserInfo.fromDb(user_id=user_id)
        user_info.apitoken = generate_apitoken()
        user_info.saveToDb()
        token = user_info.apitoken
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(executable_path=os.environ.get("MCRITWEB_CHROMIUM") or None)
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            context = browser.new_context(reduced_motion="reduce")
            context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": session_cookie_for(app, user_id),
                                  "domain": "127.0.0.1", "path": "/"}])
            page = context.new_page()
            page.set_default_timeout(TIMEOUT_MS)
            page.errors = []
            page.on("pageerror", lambda error: page.errors.append(str(error)))
            sent = []
            page.on("request", lambda request: sent.append(request) if "/api/" in request.url and "/api/docs" not in request.url else None)
            page.goto(f"{live_server}/api/docs")
            page.wait_for_selector(".api-try:not([hidden])", state="attached")
            yield page, token, sent
        finally:
            browser.close()


def open_form(page, operation_id):
    page.click(f"#{operation_id} .api-try summary")
    return f"#{operation_id} form"


def status_of(page, form):
    return page.text_content(f"{form} .api-try-status")


def test_the_filter_narrows_the_operations_and_the_index(docs):
    page, _token, _sent = docs

    page.fill("#api-filter", "rebuild index")
    assert page.is_visible("#rebuildIndex")
    assert not page.is_visible("#getStatus")
    assert not page.is_visible('[data-api-op="getStatus"]')
    assert not page.is_visible('section[id="tag-status"]')
    assert "of" in page.text_content("[data-api-filter-status]")
    page.fill("#api-filter", "")
    assert page.is_visible("#getStatus")
    assert page.errors == []


def test_nothing_is_sent_without_the_token_and_it_is_fetched_only_on_a_click(docs):
    page, token, sent = docs
    form = open_form(page, "profile")

    page.click(f"{form} [data-api-send]")
    assert "Use my API token" in status_of(page, form)
    assert sent == []
    assert token not in page.content()


def test_a_read_is_sent_on_the_first_press_with_the_token_and_no_cookie(docs):
    page, token, sent = docs
    page.click("[data-api-token]")
    page.wait_for_function("() => document.querySelector('[data-api-token]').hidden")
    form = open_form(page, "profile")

    page.click(f"{form} [data-api-send]")
    page.wait_for_selector(f"{form} .api-result:not([hidden])")
    assert page.text_content(f"{form} .api-result-status").startswith("200 ")
    assert '"username": "visitoruser"' in page.text_content(f"{form} .api-result-body")
    request = sent[-1]
    assert request.headers.get("apitoken") == token
    assert "cookie" not in {name.lower() for name in request.all_headers()}
    # kept in the script, not in the page or the browser's storage
    assert token not in page.content()
    assert token not in page.evaluate("JSON.stringify(localStorage) + JSON.stringify(sessionStorage) + document.cookie")
    assert page.errors == []


def use_token(page):
    page.click("[data-api-token]")
    page.wait_for_function("() => document.querySelector('[data-api-token]').hidden")


def test_a_write_asks_in_a_dialog_that_defaults_to_cancel(docs):
    page, _token, sent = docs
    use_token(page)
    form = open_form(page, "setTheme")
    page.fill(f"{form} [data-body]", '{"theme": "dark"}')

    page.click(f"{form} [data-api-send]")
    page.wait_for_selector(".api-confirm[open]")
    assert "PUT /api/me/theme changes" in page.text_content("[data-api-confirm-text]")
    assert page.evaluate("document.activeElement.value") == "cancel"
    # Enter takes the default, and Escape closes: neither sends
    page.keyboard.press("Enter")
    page.wait_for_selector(".api-confirm[open]", state="detached")
    assert sent == []
    page.click(f"{form} [data-api-send]")
    page.click(".api-confirm button[value=send]")
    page.wait_for_selector(f"{form} .api-result:not([hidden])")
    assert [request.method for request in sent] == ["PUT"]
    # a "send" given once does not carry over to an Escape
    page.click(f"{form} [data-api-send]")
    page.wait_for_selector(".api-confirm[open]")
    page.keyboard.press("Escape")
    page.wait_for_selector(".api-confirm[open]", state="detached")
    assert status_of(page, form) == "Not sent."
    assert len(sent) == 1
    assert page.errors == []


def test_a_new_token_is_not_shown_and_the_old_one_is_dropped(app, docs):
    page, token, _sent = docs
    use_token(page)
    form = open_form(page, "rotateToken")

    page.click(f"{form} [data-api-send]")
    page.click(".api-confirm button[value=send]")
    page.wait_for_selector(f"{form} .api-result:not([hidden])")
    with app.app_context():
        fresh = UserInfo.fromDb(username="visitoruser").apitoken
    assert fresh != token
    assert "not shown here" in page.text_content(f"{form} .api-result-body")
    assert fresh not in page.content()
    assert page.is_visible("[data-api-token]")


def test_a_path_parameter_is_encoded_into_its_place_and_cannot_leave_it(docs):
    page, _token, sent = docs
    page.click("[data-api-token]")
    page.wait_for_function("() => document.querySelector('[data-api-token]').hidden")
    form = open_form(page, "getSampleById")

    page.fill(f"{form} input[name='sample_id']", "..")
    page.click(f"{form} [data-api-send]")
    assert "Fill in sample_id" in status_of(page, form)
    assert sent == []
    page.fill(f"{form} input[name='sample_id']", "../../admin/users?x=1")
    page.click(f"{form} [data-api-send]")
    page.wait_for_selector(f"{form} .api-result:not([hidden])")
    assert sent[-1].url.endswith("/api/samples/..%2F..%2Fadmin%2Fusers%3Fx%3D1")


def test_a_form_beyond_the_role_says_why_and_sends_nothing(docs):
    page, _token, sent = docs
    form = open_form(page, "rebuildIndex")

    assert page.is_disabled(f"{form} [data-api-send]")
    assert "admin" in page.text_content(f"{form} .api-try-reason")
    assert sent == []
