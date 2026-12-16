#!/usr/bin/python
"""Motion the page makes on its own or on a click stops under prefers-reduced-motion (#382).

Static checks read the shipped sources; one browser check loads the real stylesheets and
needs `playwright`, which CI does not install, so that test skips there.
"""

import os
import re

import pytest

ROOT = os.path.join(os.path.dirname(__file__), os.pardir, "mcritweb")
STATIC = os.path.join(ROOT, "static")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


def test_style_css_stops_queued_upload_pulse():
    css = read("static", "style.css")
    assert re.search(
        r":root \.dropzone \.dz-preview:not\(\.dz-processing\) \.dz-progress\s*\{\s*animation:\s*none;",
        css,
    )


def test_settings_sortable_animation_follows_reduced_motion():
    html = read("templates", "settings.html")
    assert "animation: 100" not in html
    assert "prefers-reduced-motion: reduce" in html
    assert html.count("animation: sortAnimation") == html.count("new Sortable(") == 14


@pytest.mark.parametrize("name", ["main.js", "main_duo.js", "fnManip.js"])
def test_cfg_edge_transitions_consult_reduced_motion(name):
    js = read("static", "trace_CFG", name)
    assert "prefers-reduced-motion: reduce" in js
    code = "\n".join(x for x in js.splitlines() if not x.lstrip().startswith("//"))
    # the two legs of the edge flight jump instead of flying; the return still waits its
    # second, so the two blocks are shown where the edge was clicked
    assert not re.search(r"nodesAll\[[uv]\]\.transition\(\)\.duration\((250|500)\)", code)
    assert code.count(".duration(motionMs(500))") == 2
    assert code.count(".duration(motionMs(250)).delay(1000)") == 2


def test_dropzone_pulse_is_off_in_a_browser(tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")
    page_file = tmp_path / "p.html"
    page_file.write_text(
        '<link rel="stylesheet" href="file://%s/dropzone.min.css">'
        '<link rel="stylesheet" href="file://%s/style.css">'
        '<div class="dropzone"><div class="dz-preview dz-file-preview">'
        '<div class="dz-progress"></div></div></div>' % (STATIC, STATIC)
    )
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(page_file.as_uri())
            name = page.eval_on_selector(".dz-progress", "e => getComputedStyle(e).animationName")
            assert name == "none"
            page.emulate_media(reduced_motion="reduce")
            assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
        finally:
            browser.close()
