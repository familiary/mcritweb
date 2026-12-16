#!/usr/bin/python
"""Run axe-core over a representative set of pages in a real browser (#389).

tests/testAccessibility.py parses markup and settles what a parser can see. Colour
contrast, the accessible name a control ends up with, landmark structure and the like
are computed from the rendered page, so one browser test runs axe, the engine most
audits use, over the pages and keeps those bug classes from coming back.

axe is vendored at tests/vendor/axe.min.js (version and MPL-2.0 header intact) so the
test never fetches it, and it stays out of the `mcritweb` package. The harness is the
offline one the rest of the browser tests use, on a loopback port.

The pages carry violations that are already filed. Each is listed in KNOWN_VIOLATIONS
as one `(path, rule id)` pair with the issue tracking it: the test passes today and
fails on any violation not listed. Fixing an issue means deleting its entries, and
`test_known_violations_still_occur` fails on an entry that no longer matches anything.

`playwright` is not a dependency of this project and CI does not install it, so this
module skips there rather than failing.
"""

import pathlib
import threading
from urllib.parse import urlsplit

import pytest
from conftest import session_cookie_for
from fixtureData import job_id_of
from werkzeug.serving import make_server

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

AXE_PATH = pathlib.Path(__file__).parent / "vendor" / "axe.min.js"
SCRIPT_TIMEOUT_MS = 20000

#: What WCAG 2.x A and AA cover; axe's "best-practice" rules are not a conformance level.
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]

PAGES = {
    "anonymous": ["/login"],
    "visitor": [
        "/",
        "/explore/families",
        "/explore/samples",
        "/explore/functions",
        "/explore/families/0",
        "/explore/samples/0",
        "/explore/functions/0",
        "/data/jobs",
        "/settings",
        "/help",
        f"/data/result/{job_id_of('matches_for_sample')}",
        f"/data/result/{job_id_of('matches_for_sample_vs')}",
    ],
    "admin": ["/admin/users/"],
}

#: (path, axe rule id) -> the open issue that tracks it. Narrow on purpose: a rule is
#: allowed on the page it was seen on and nowhere else, never disabled globally.
KNOWN_VIOLATIONS = {}  # empty: every page below is clean under A/AA as of 91ef28e


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    """Wire the app in this module to the captured corpus (see conftest)."""
    return corpus_mcrit


@pytest.fixture
def live_server(app):
    """The app under test on a loopback port, for the seconds a test needs it."""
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
def scan(app, live_server, make_user):
    """`scan(role)` -> {path: [rule ids axe reported]} for that role's PAGES."""
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            axe_source = AXE_PATH.read_text(encoding="utf-8")

            def _scan(role):
                context = browser.new_context()
                try:
                    if role != "anonymous":
                        user_id = make_user(role=role)
                        context.add_cookies([{
                            "name": app.config["SESSION_COOKIE_NAME"],
                            "value": session_cookie_for(app, user_id),
                            "domain": "127.0.0.1",
                            "path": "/",
                        }])
                    page = context.new_page()
                    page.set_default_timeout(SCRIPT_TIMEOUT_MS)
                    found = {}
                    for path in PAGES[role]:
                        page.goto(live_server + path, wait_until="load")
                        assert urlsplit(page.url).path == urlsplit(path).path, f"{path} redirected to {page.url}"
                        page.evaluate(axe_source)
                        results = page.evaluate("axe.run(document, {runOnly: {type: 'tag', values: %s}})" % AXE_TAGS)
                        found[path] = sorted({violation["id"] for violation in results["violations"]})
                    return found
                finally:
                    context.close()

            yield _scan
        finally:
            browser.close()


@pytest.mark.parametrize("role", list(PAGES))
def test_no_new_axe_violations(scan, role):
    unexpected = {
        path: [rule for rule in rules if (path, rule) not in KNOWN_VIOLATIONS]
        for path, rules in scan(role).items()
    }
    unexpected = {path: rules for path, rules in unexpected.items() if rules}
    assert not unexpected, f"axe violations not in KNOWN_VIOLATIONS: {unexpected}"


def test_known_violations_still_occur(scan):
    seen = set()
    for role in PAGES:
        seen |= {(path, rule) for path, rules in scan(role).items() for rule in rules}
    stale = sorted(set(KNOWN_VIOLATIONS) - seen)
    assert not stale, f"fixed, so delete them from KNOWN_VIOLATIONS: {stale}"
