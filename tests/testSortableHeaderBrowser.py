#!/usr/bin/python
"""A sortable column heading keeps its sort icon on the line of its label.

`sortable_header_col` (table/pagination_widget.html) used to float the icon right of
the label. A float is laid out apart from the line it sits beside, so when the table's
automatic layout gave a column less than label + icon, the icon dropped under the label:
at 1000px on /explore/samples, SHA256, Version and Functions grew a second line and the
other headings did not, and the heading row went ragged. The label and the icon are now
the two items of a flex row (`.sort-heading` in style.css), which the table has to make
room for, with the icon pushed to the inline end as the float had it.

The harness is the offline one of tests/testLiveSearchBrowser.py. `playwright` is not a
dependency of this project and CI does not install it, so this module skips there.
"""

import os
import threading

import pytest
from conftest import session_cookie_for
from werkzeug.serving import make_server

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

TIMEOUT_MS = 20000

#: How far the icon's top may sit from the label's: the two are on one line, but an icon
#: glyph and a word of text do not start at the same pixel.
SAME_LINE_PX = 4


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
def page(app, live_server, make_user):
    """A Chromium page logged in as an admin, whose sample table has every column."""
    user_id = make_user(role="admin")
    cookie = session_cookie_for(app, user_id)
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(executable_path=os.environ.get("MCRITWEB_CHROMIUM") or None)
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            context = browser.new_context(viewport={"width": 1000, "height": 800})
            context.add_cookies([{"name": app.config["SESSION_COOKIE_NAME"], "value": cookie,
                                  "domain": "127.0.0.1", "path": "/"}])
            page = context.new_page()
            page.set_default_timeout(TIMEOUT_MS)
            yield page
        finally:
            browser.close()


def headings(page):
    """Each sortable heading's text, with the top of its label and of its sort icon."""
    return page.eval_on_selector_all(
        "table.table thead th.pointer",
        """cells => cells.map(cell => {
            const icon = cell.querySelector('i');
            const label = cell.querySelector('span');
            return {text: cell.textContent.trim(),
                    label: label.getBoundingClientRect().top,
                    icon: icon.getBoundingClientRect().top,
                    lines: Math.round(cell.getBoundingClientRect().height)};
        })""",
    )


def test_every_sort_icon_is_on_the_line_of_its_label(page, live_server):
    page.goto(f"{live_server}/explore/samples")
    found = headings(page)
    assert len(found) >= 5, f"the sample table lost its sortable headings: {found}"

    dropped = [heading["text"] for heading in found if abs(heading["icon"] - heading["label"]) > SAME_LINE_PX]
    assert dropped == [], f"the sort icon wrapped under the label of {dropped}"
    heights = {heading["lines"] for heading in found}
    assert len(heights) == 1, f"the heading row is ragged: {found}"


def test_a_right_aligned_heading_stays_right_aligned(page, live_server):
    """A wide numeric column keeps its label against the icon at the cell's right edge,
    as the float had it, rather than at the left edge across the gap."""
    page.goto(f"{live_server}/explore/samples")
    gaps = page.eval_on_selector_all(
        "table.table thead th.pointer",
        """cells => cells.filter(cell => getComputedStyle(cell).textAlign === 'right').map(cell => {
            const label = cell.querySelector('span > span') || cell.querySelector('span');
            const range = document.createRange();
            range.selectNodeContents(label);
            const text = range.getBoundingClientRect();
            const icon = cell.querySelector('i').getBoundingClientRect();
            return {text: cell.textContent.trim(), gap: icon.left - text.right,
                    end: cell.getBoundingClientRect().right - icon.right};
        })""",
    )
    assert gaps, "the sample table has no right-aligned sortable heading to check"
    for heading in gaps:
        assert 0 <= heading["gap"] <= 8, f"{heading['text']}: label and icon {heading['gap']}px apart"
