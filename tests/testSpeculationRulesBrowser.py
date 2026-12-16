#!/usr/bin/python
"""The prefetch rules of #388, in Chromium: what markup checks cannot see is whether the
browser takes them under the content security policy, and which links it acts on.

On `/explore/samples` a signed-in user rests the pointer on a paging link and then on a
family's link. The family page has to be fetched as a prefetch before any click, under the
nonce, and the paging link, which carries a query string, must not be.

`playwright` is not a dependency of this project and CI does not install it, so this
module skips there rather than failing.
"""

import threading

import pytest
from conftest import session_cookie_for
from werkzeug.serving import make_server

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


@pytest.fixture
def live_server(app):
    """The app on a port, recording the path and query of every request a browser marks
    as speculative (`Sec-Purpose: prefetch`), which a navigation never carries."""
    speculative = []

    def recording(environ, start_response):
        if "prefetch" in environ.get("HTTP_SEC_PURPOSE", ""):
            query = environ.get("QUERY_STRING")
            speculative.append(environ["PATH_INFO"] + ("?" + query if query else ""))
        return app(environ, start_response)

    server = make_server("127.0.0.1", 0, recording, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", speculative
    finally:
        server.shutdown()
        thread.join(timeout=10)
        server.server_close()


def test_a_hovered_detail_link_is_prefetched_and_a_paging_link_is_not(app, live_server, make_user):
    base, speculative = live_server
    cookie = session_cookie_for(app, make_user(role="visitor"))
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": cookie, "domain": "127.0.0.1", "path": "/"}])
            page = context.new_page()
            refused = []
            page.on("console", lambda message: refused.append(message.text) if "Content Security Policy" in message.text else None)
            page.goto(base + "/explore/samples")
            assert page.evaluate("HTMLScriptElement.supports('speculationrules')")

            # a link to a listing, with a query string: never prefetched
            page.locator("li.page-item:not(.disabled) a[href^='/explore/samples?']").first.hover()
            page.wait_for_timeout(800)
            page.locator("a[href='/explore/families/1']").first.hover()
            for _ in range(50):
                if speculative:
                    break
                page.wait_for_timeout(100)
            page.wait_for_timeout(300)
        finally:
            browser.close()

    assert refused == [], refused
    assert speculative == ["/explore/families/1"], speculative


#: (URL, whether a rule matches it). The rules are URL patterns, and how a pattern treats a
#: query string or a further path segment is Chromium's to say, so Chromium is asked.
MATCHES = [
    ("/explore/families/1", True),
    ("/explore/samples/0#jobs", True),
    ("/explore/functions/-5", True),
    ("/data/result/6a7464faf8b8d2c6f836649a", True),
    ("/data/jobs/6a7464faf8b8d2c6f836649a", True),
    # a query string: the job page flashes under ?refresh= and ?forward=, a sort link
    # writes the session
    ("/data/jobs/6a7464faf8b8d2c6f836649a?refresh=1", False),
    ("/data/jobs/6a7464faf8b8d2c6f836649a?forward=1", False),
    ("/explore/families/1?ascending=true&page=1", False),
    # below a detail page, and the job routes that queue work on a GET
    ("/data/result/6a7464faf8b8d2c6f836649a/download", False),
    ("/data/jobs/6a7464faf8b8d2c6f836649a/status", False),
    ("/analyze/blocks/family/1", False),
    ("/analyze/compare/1", False),
    ("/data/specific_export/samples/1", False),
    ("/explore/samples", False),
]


def test_the_rules_match_detail_pages_and_nothing_else(app, live_server):
    from mcritweb.speculation import rules

    base, _speculative = live_server
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            page = browser.new_page()
            page.goto(base + "/login")
            patterns = rules()["prefetch"][0]["where"]["href_matches"]
            matched = page.evaluate("""([patterns, urls]) => urls.map((url) =>
                patterns.some((pattern) => new URLPattern({...pattern, baseURL: location.href}).test(new URL(url, location.href))))""",
                [patterns, [url for url, _ in MATCHES]])
        finally:
            browser.close()

    assert dict(zip([url for url, _ in MATCHES], matched)) == dict(MATCHES)
