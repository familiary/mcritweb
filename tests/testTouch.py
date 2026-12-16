#!/usr/bin/python
"""The app on touch screens (issue #374).

The static checks read `style.css` and `settings.html`; the browser check loads a page with
a touch device and measures the targets the coarse-pointer block grows. The browser half
skips where `playwright` or Chromium is missing, like testDeferredJqueryBrowser.py.
"""

import pathlib
import re

import pytest
from conftest import session_cookie_for
from testDeferredJqueryBrowser import browser, fake_mcrit, live_server  # noqa: F401 (fixtures)

PACKAGE = pathlib.Path(__file__).resolve().parent.parent / "mcritweb"


def stylesheet():
    css = (PACKAGE / "static" / "style.css").read_text(encoding="utf-8")
    return re.sub(r"\s+", " ", re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL))


def coarse_block():
    css = stylesheet()
    start = css.index("@media (pointer: coarse) {")
    depth, end = 0, start
    for end in range(css.index("{", start), len(css)):
        depth += {"{": 1, "}": -1}.get(css[end], 0)
        if depth == 0:
            break
    return css[start : end + 1]


@pytest.mark.parametrize("selector", [".btn-sm", ".page-link", ".dropdown-item", 'input[type="checkbox"]'])
def test_the_coarse_pointer_block_grows_the_small_targets(selector):
    assert selector in coarse_block()


def test_the_coarse_pointer_block_sets_a_44_pixel_button_and_a_24_pixel_check_box():
    block = coarse_block()
    assert "min-block-size: 44px" in block
    assert "inline-size: 24px" in block


def test_the_cross_compare_list_lets_a_swipe_scroll():
    assert "#sortable .ui-sortable-handle { touch-action: auto;" in stylesheet()


def test_draggable_items_show_a_grab_cursor():
    css = stylesheet()
    assert re.search(r"#sortable li, \.list-group-item \{ cursor: grab; \}", css)
    assert re.search(r"\.sortable-chosen, \.ui-sortable-helper \{ cursor: grabbing; \}", css)


def test_every_settings_list_gets_the_touch_options():
    source = (PACKAGE / "templates" / "settings.html").read_text(encoding="utf-8")
    assert "delay: 200, delayOnTouchOnly: true" in source
    assert source.count("new Sortable(") >= 14
    assert source.index("delayOnTouchOnly") < source.index("new Sortable(familyTableActive")


@pytest.fixture
def touch_page(app, browser, make_user):  # noqa: F811
    user_id = make_user(role="admin")
    context = browser.new_context(has_touch=True, is_mobile=True, viewport={"width": 390, "height": 800})
    context.add_cookies(
        [{"name": app.config["SESSION_COOKIE_NAME"], "value": session_cookie_for(app, user_id), "domain": "127.0.0.1", "path": "/"}]
    )
    page = context.new_page()
    yield page
    context.close()


def test_on_a_touch_screen_the_small_targets_are_at_least_24_pixels(touch_page, live_server, fake_mcrit):  # noqa: F811
    touch_page.goto(live_server + "/data/jobs")
    assert touch_page.evaluate("() => matchMedia('(pointer: coarse)').matches")
    sizes = touch_page.evaluate(
        """() => Array.from(document.querySelectorAll('.btn-sm, .page-link, input[type=checkbox]'))
            .filter(el => el.getClientRects().length)
            .map(el => [el.className || el.type, el.getBoundingClientRect().width, el.getBoundingClientRect().height])"""
    )
    assert sizes, "the page has no small targets left to measure"
    small = [size for size in sizes if size[1] < 24 or size[2] < 24]
    assert not small


def test_on_a_touch_screen_a_grown_button_keeps_its_icon_in_the_middle(touch_page, live_server, fake_mcrit):  # noqa: F811
    touch_page.set_viewport_size({"width": 1180, "height": 800})
    touch_page.goto(live_server + "/explore/samples")
    gaps = touch_page.evaluate(
        """() => Array.from(document.querySelectorAll('td .btn-sm'))
            .filter(el => el.getClientRects().length && el.querySelector('i'))
            .map(el => {
                const box = el.getBoundingClientRect(), icon = el.querySelector('i').getBoundingClientRect();
                return [el.tagName, icon.top - box.top, box.bottom - icon.bottom];
            })"""
    )
    assert {tag for tag, _, _ in gaps} >= {"A", "BUTTON"}, gaps
    off_centre = [gap for gap in gaps if abs(gap[1] - gap[2]) > 2]
    assert not off_centre
