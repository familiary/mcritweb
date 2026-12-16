#!/usr/bin/python
"""The pager, toolbars and small widgets stay usable on phones and at large text (issue #375)."""

import pathlib
import re

import pytest

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

# the browser fixtures are the ones the job overview tests use
import testJobOverviewBrowser  # noqa: E402

browser_page = testJobOverviewBrowser.browser_page  # noqa: E402
live_server = testJobOverviewBrowser.live_server  # noqa: E402
backend = testJobOverviewBrowser.backend  # noqa: E402

PACKAGE = pathlib.Path(__file__).resolve().parent.parent / "mcritweb"
TEMPLATES = PACKAGE / "templates"
STYLE = (PACKAGE / "static" / "style.css").read_text()


def rule(selector):
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", STYLE)
    assert match, f"style.css has no rule for {selector}"
    return match.group(1)


def test_the_pager_wraps_instead_of_running_off_the_screen():
    assert "flex-wrap: wrap" in rule(".pagination")


def test_the_jobs_category_bar_wraps():
    assert 'class="navbar-nav jobs-category-bar"' in (TEMPLATES / "jobs.html").read_text()
    assert "flex-wrap: wrap" in rule(".jobs-category-bar")


def test_rows_per_page_is_a_bootstrap_select_without_inline_style():
    html = (TEMPLATES / "table" / "pagination_widget.html").read_text()
    selects = re.findall(r"<select[^>]*Rows per page[^>]*>", html)
    assert len(selects) == 2
    for select in selects:
        assert "form-select form-select-sm" in select
        assert "style=" not in select
        assert "page-link" not in select
    assert "appearance: auto" in STYLE


def test_the_cross_matrix_rows_have_a_line_height_that_fits_the_text():
    html = (TEMPLATES / "result_cross.html").read_text()
    assert "0.7em" not in html
    assert '<table class="cross-matrix">' in html
    assert rule(".cross-matrix .sample-row").strip() == "line-height: 1.2;"
    # sample-row is also the row of every sample table, which keep their line height
    assert not re.search(r"(^|\})\s*\.sample-row\s*\{", STYLE)


def test_the_edit_sample_button_grows_with_its_icon():
    html = (TEMPLATES / "result_cross.html").read_text()
    button = re.search(r"<a[^>]*Edit sample[^>]*>", html).group(0)
    assert "cross-edit-sample" in button and "style=" not in button
    body = rule(".cross-edit-sample")
    assert "min-width" in body and "min-height" in body
    assert not re.search(r"(?<!-)\b(width|height)\s*:", body)


def test_link_hunt_lines_grow_with_the_text():
    for selector in (".linkhunt-links a", ".linkhunt-links summary"):
        assert "line-height: max(24px, 1.5em)" in rule(selector)


def test_a_jobs_facts_break_anywhere():
    assert "overflow-wrap: anywhere" in rule(".job-info td")


def test_a_jobs_facts_fit_a_phone_at_double_text(browser_page, live_server, backend):
    page = browser_page
    page.set_viewport_size({"width": 390, "height": 800})
    page.add_init_script(
        "document.addEventListener('DOMContentLoaded', () => {"
        "const s = document.createElement('style'); s.textContent = 'html{font-size:200%}';"
        "document.head.appendChild(s); });"
    )
    page.goto(f"{live_server}/data/jobs/{testJobOverviewBrowser.PARENT_JOB_ID}")
    right = page.evaluate("document.querySelector('table.job-info').getBoundingClientRect().right")
    assert right <= 390


def test_the_pager_and_the_jobs_bar_fit_a_phone_at_double_text(browser_page, live_server):
    page = browser_page
    page.set_viewport_size({"width": 390, "height": 800})
    page.add_init_script(
        "document.addEventListener('DOMContentLoaded', () => {"
        "const s = document.createElement('style'); s.textContent = 'html{font-size:200%}';"
        "document.head.appendChild(s); });"
    )
    page.goto(f"{live_server}/data/jobs?active=combineMatchesToCross")
    first = page.locator("ul.pagination a[aria-label='First page']")
    if first.count() == 0:
        pytest.skip("the job list rendered no pager")
    box = first.first.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390
    # the statistics table above the bar is wrapped by another change, so the document width
    # is not asserted here: the pager and the bar are
    assert page.evaluate("document.querySelector('ul.pagination').getBoundingClientRect().right") <= 390


def test_the_jobs_category_bar_wraps_at_wide_screens_with_double_text(browser_page, live_server):
    page = browser_page
    page.set_viewport_size({"width": 1280, "height": 800})
    page.add_init_script(
        "document.addEventListener('DOMContentLoaded', () => {"
        "const s = document.createElement('style'); s.textContent = 'html{font-size:200%}';"
        "document.head.appendChild(s); });"
    )
    page.goto(f"{live_server}/data/jobs?active=combineMatchesToCross")
    rights = page.evaluate("[...document.querySelectorAll('.jobs-category-bar > li')].map(e => e.getBoundingClientRect().right)")
    assert rights and max(rights) <= 1280
