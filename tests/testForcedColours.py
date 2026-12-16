#!/usr/bin/python
"""Forced colours (Windows high contrast) keep icons, spinner, tooltips and logos (#379).

The CSS is checked as text, with the whitespace taken out, and the logo markup is rendered.
The browser check needs `playwright` and Chromium, and skips without them.
"""

import re
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

STATIC = Path(__file__).resolve().parent.parent / "mcritweb" / "static"
TEMPLATES = Path(__file__).resolve().parent.parent / "mcritweb" / "templates"
FORCED_DARK = "(forced-colors: active) and (prefers-color-scheme: dark)"


def squeezed(path):
    return re.sub(r"\s+", "", path.read_text(encoding="utf-8"))


def forced_block():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    start = css.index("@media (forced-colors: active)")
    return re.sub(r"\s+", "", re.sub(r"/\*.*?\*/", "", css[start:], flags=re.S))


def test_icons_become_masks_painted_in_buttontext():
    block = forced_block()
    assert ".navbar-toggler-icon,.accordion-button::after{background-image:none!important;filter:none!important;background-color:ButtonText;" in block
    for selector in (".navbar-toggler-icon{", ".accordion-button::after{-webkit-mask-image:"):
        assert selector in block
    assert block.count("mask-image:url(") == 4


def test_the_spinner_keeps_its_open_ring():
    assert ".spinner-border{forced-color-adjust:none;border-color:CanvasText;border-right-color:transparent;}" in forced_block()


def test_the_loop_label_keeps_its_colour():
    assert ".loop-boundary-label{forced-color-adjust:none;color:var(--text-strong);}" in forced_block()
    html = (TEMPLATES / "single_function.html").read_text(encoding="utf-8")
    label = re.search(r"<label[^>]*>(?=<input[^>]*id=\"loopBgFill\")", html)
    assert label and 'class="loop-boundary-label"' in label.group(0)


def test_tooltips_have_a_border_that_only_forced_colours_show():
    assert "#tooltip_c{position:absolute;padding:3px;background-color:var(--cfg-tooltip-bg);border:1pxsolidtransparent;" in squeezed(STATIC / "style.css")
    assert "border:1pxsolidtransparent" in squeezed(STATIC / "hint.css").split("[data-hint]:after{content")[1].split("}")[0]


def test_themed_img_always_offers_the_dark_file_to_forced_dark_colours(app):
    for media, expect_theme_source in ((None, False), ("(prefers-color-scheme: dark)", True)):
        with app.test_request_context("/"):
            template = app.jinja_env.from_string(
                "{% from 'table/themed_image.html' import themed_img with context %}{{ themed_img('/a.png', '/a_dark.png', alt='x') }}"
            )
            html = template.render(theme_dark_media=media)
        sources = re.findall(r"<source [^>]*>", html)
        assert sources[0] == f'<source srcset="/a_dark.png" media="{FORCED_DARK}">'
        assert len(sources) == (2 if expect_theme_source else 1)
        assert html.index("<source") < html.index("<img")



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


def test_a_dark_forced_palette_picks_the_dark_logo_in_a_browser(live_server):
    sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as error:
            pytest.skip(f"no Chromium for playwright to drive: {error}")
        try:
            page = browser.new_context().new_page()
            page.emulate_media(forced_colors="active", color_scheme="dark")
            page.goto(live_server + "/")
            page.wait_for_selector(".navbar-brand img", state="attached")
            sources = page.evaluate("() => Array.from(document.querySelectorAll('.navbar-brand img')).map((i) => i.currentSrc)")
            assert sources and all(src.split("?")[0].endswith("_dark.png") for src in sources)
        finally:
            browser.close()
