#!/usr/bin/python
"""The control flow graphs zoom and pan from the keyboard and the toolbar, in a browser (#383).

They were panned and zoomed only by a drag, the wheel or a pinch. graph_navigation.js drives
the same d3 zoom from the zoom buttons and from the keys on the focused graph. On the offline
harness of testFunctionVsBrowser.py; like it, this skips where playwright is not installed.
"""

import pytest

pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

import testFunctionPageDeferredBrowser as deferred  # noqa: E402
import testFunctionVsBrowser as harness  # noqa: E402

fake_mcrit = harness.fake_mcrit
live_server = harness.live_server
browser_page = harness.browser_page
thrown = harness.thrown
comparison_page = harness.comparison_page
FUNCTION_A = harness.FUNCTION_A
FUNCTION_B = harness.FUNCTION_B

VIEW = {"width": 1350, "height": 940}


def transform(page, svg):
    """The scale and the translation the zoom gave the graph inside `svg`."""
    return page.evaluate(
        """svg => {
            const m = document.querySelector(svg + ' g').transform.baseVal.consolidate().matrix;
            return {scale: m.a, x: m.e, y: m.f};
        }""",
        svg,
    )


@pytest.fixture
def function_page(browser_page, live_server, fake_mcrit):
    browser_page.set_viewport_size(VIEW)
    browser_page.goto(f"{live_server}/explore/functions/{FUNCTION_A}")
    browser_page.evaluate("document.getElementById('xcfg_top').scrollIntoView()")
    browser_page.wait_for_selector("#graphContainer g.node", state="attached")
    browser_page.wait_for_function("() => !document.getElementById('zoomIn').disabled")
    return browser_page


def test_the_keys_on_the_focused_graph_zoom_and_pan_it(function_page, thrown):
    page = function_page
    page.focus("#graphContainer")
    fitted = transform(page, "#graphContainer")
    # what reaches the window after the graph's own listener
    page.evaluate("window.__prevented = []; window.addEventListener('keydown', e => window.__prevented.push(e.defaultPrevented))")

    page.keyboard.press("+")
    zoomed_in = transform(page, "#graphContainer")
    assert zoomed_in["scale"] > fitted["scale"]
    page.keyboard.press("-")
    zoomed_out = transform(page, "#graphContainer")
    assert zoomed_out["scale"] < zoomed_in["scale"]
    assert zoomed_out["scale"] == pytest.approx(fitted["scale"])

    page.keyboard.press("ArrowLeft")
    after_left = transform(page, "#graphContainer")
    assert after_left["x"] > zoomed_out["x"] and after_left["y"] == pytest.approx(zoomed_out["y"])
    page.keyboard.press("ArrowRight")
    assert transform(page, "#graphContainer")["x"] == pytest.approx(zoomed_out["x"])
    page.keyboard.press("ArrowUp")
    after_up = transform(page, "#graphContainer")
    assert after_up["y"] > zoomed_out["y"]
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert transform(page, "#graphContainer")["y"] < after_up["y"]
    # the keys move the graph, not the page
    assert page.evaluate("window.__prevented") == [True] * 7

    page.keyboard.press("0")
    assert transform(page, "#graphContainer") == pytest.approx(fitted)
    assert thrown == []


def test_the_toolbar_buttons_zoom_and_fit_the_graph(function_page, thrown):
    page = function_page
    fitted = transform(page, "#graphContainer")
    page.click("#zoomIn")
    assert transform(page, "#graphContainer")["scale"] > fitted["scale"]
    page.click("#zoomOut")
    page.click("#zoomOut")
    assert transform(page, "#graphContainer")["scale"] < fitted["scale"]
    page.click("#zoomFit")
    assert transform(page, "#graphContainer") == pytest.approx(fitted)
    assert thrown == []


def test_only_the_drawn_graph_is_a_tab_stop(browser_page, live_server, fake_mcrit):
    """Until the graph is drawn the pane has nothing to pan, so it is no tab stop announcing keys."""
    browser_page.goto(f"{live_server}/explore/functions/{FUNCTION_A}")
    browser_page.wait_for_load_state("networkidle")
    assert browser_page.get_attribute("#graphContainer", "tabindex") is None
    browser_page.evaluate("document.getElementById('xcfg_top').scrollIntoView()")
    browser_page.wait_for_function("() => !document.getElementById('zoomIn').disabled")
    assert browser_page.get_attribute("#graphContainer", "tabindex") == "0"
    assert "Arrow keys" in browser_page.get_attribute("#graphContainer", "aria-label")


def test_a_graph_that_failed_to_draw_leaves_the_keys_to_the_page(browser_page, live_server, fake_mcrit):
    """A layout failing after the zoom was set up empties the pane; it gives up its keys too."""
    errors = []
    deferred._with_threshold(browser_page, fail_at=deferred.AFTER_CODE_PANEL)
    deferred._open(browser_page, live_server, errors)
    browser_page.wait_for_function("() => document.getElementById('cfgDeferredNote').textContent.includes('not drawn')")
    assert browser_page.get_attribute("#graphContainer", "tabindex") is None
    assert browser_page.get_attribute("#graphContainer", "aria-label") is None
    handled = browser_page.evaluate("""() => ['ArrowDown', '0', '+'].map(key => !document.getElementById('graphContainer')
        .dispatchEvent(new KeyboardEvent('keydown', {key: key, bubbles: true, cancelable: true})))""")
    assert handled == [False, False, False]


def test_held_keys_stop_at_the_zoom_limits_and_come_back(function_page, thrown):
    """The zoom is bounded around the fitted scale: a held key neither shrinks the graph to
    nothing nor past where `+` can bring it back."""
    page = function_page
    fitted = transform(page, "#graphContainer")
    page.focus("#graphContainer")
    for _ in range(40):
        page.keyboard.press("-")
    smallest = transform(page, "#graphContainer")["scale"]
    assert smallest == pytest.approx(min(fitted["scale"], 1) / 20)
    page.keyboard.press("+")
    assert transform(page, "#graphContainer")["scale"] == pytest.approx(smallest * 1.25)
    for _ in range(60):
        page.keyboard.press("+")
    assert transform(page, "#graphContainer")["scale"] == pytest.approx(max(fitted["scale"], 1) * 20)
    page.keyboard.press("0")
    assert transform(page, "#graphContainer") == pytest.approx(fitted)
    assert thrown == []


def test_the_highlight_toggles_are_one_at_a_time(function_page, thrown):
    """Show Cycles and Show Loops paint the same blocks. Turning one on turns the other off,
    button included, so no button says pressed over a graph that shows nothing of it."""
    page = function_page

    def state():
        return page.evaluate("""() => ({
            cycles: document.getElementById('showCycles').getAttribute('aria-pressed'),
            loops: document.getElementById('showLoops').getAttribute('aria-pressed'),
            painted: [...document.querySelectorAll('#graphContainer g.node.enter rect')].filter(r => r.style.fill).length,
        })""")
    page.click("#showCycles")
    # the first press loads graphlib, and the button reads as pressed once it has painted (#384)
    page.wait_for_function("() => document.getElementById('showCycles').getAttribute('aria-pressed') === 'true'")
    cycles = state()
    assert (cycles["cycles"], cycles["loops"]) == ("true", "false")
    page.click("#showLoops")
    loops = state()
    assert (loops["cycles"], loops["loops"]) == ("false", "true") and loops["painted"] > 0
    page.click("#showCycles")
    assert state() == cycles
    page.click("#showCycles")
    assert state() == {"cycles": "false", "loops": "false", "painted": 0}
    assert thrown == []


@pytest.mark.parametrize("width,font", [(390, "100%"), (1350, "200%"), (390, "200%")])
def test_the_toolbar_grows_rather_than_going_under_the_graph(browser_page, live_server, fake_mcrit, width, font):
    """Wrapped onto more lines, on a phone or with larger text, the toolbar was painted over by
    the graph below its fixed height (#375)."""
    browser_page.set_viewport_size({"width": width, "height": 844})
    browser_page.goto(f"{live_server}/explore/functions/{FUNCTION_A}")
    browser_page.evaluate("font => document.documentElement.style.fontSize = font", font)
    browser_page.evaluate("document.getElementById('xcfg_top').scrollIntoView()")
    browser_page.wait_for_function("() => !document.getElementById('zoomIn').disabled")
    covered = browser_page.evaluate("""() => {
        const graph = document.getElementById('xcfg_left').getBoundingClientRect().top;
        return [...document.querySelectorAll('#xcfg_top [role=toolbar] button, #xcfg_top [role=toolbar] label')]
            .filter(control => {
                control.scrollIntoView({block: 'center'});
                const box = control.getBoundingClientRect();
                const top = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
                return box.bottom > graph + 1 || !(top && (control.contains(top) || top.contains(control)));
            })
            .map(control => control.id || control.textContent.trim());
    }""")
    assert covered == []


def test_the_toggles_say_whether_they_are_on(function_page, thrown):
    page = function_page
    for toggle in ("#showCycles", "#showLoops"):
        label = page.inner_text(toggle)
        assert page.get_attribute(toggle, "aria-pressed") == "false"
        page.click(toggle)
        # Show Cycles' first press waits for graphlib (#384)
        page.wait_for_function("t => document.querySelector(t).getAttribute('aria-pressed') === 'true'", arg=toggle)
        assert page.get_attribute(toggle, "aria-pressed") == "true"
        page.click(toggle)
        assert page.get_attribute(toggle, "aria-pressed") == "false"
        assert page.inner_text(toggle) == label
    assert thrown == []


def test_the_compare_zoom_buttons_wait_for_both_graphs(browser_page, live_server, fake_mcrit):
    """A press before there is a graph would be replayed onto nothing, so they start disabled."""
    browser_page.goto(f"{live_server}/data/matches/function/{FUNCTION_A}/{FUNCTION_B}")
    browser_page.wait_for_load_state("networkidle")
    assert browser_page.is_disabled("#zoomIn") and browser_page.is_disabled("#zoomOut")
    assert browser_page.get_attribute("#graphContainer_a", "tabindex") is None
    harness.scroll_to_the_graphs(browser_page)
    browser_page.wait_for_function("() => !document.getElementById('zoomIn').disabled")
    assert browser_page.is_enabled("#zoomOut")
    for panel in "ab":
        assert browser_page.get_attribute(f"#graphContainer_{panel}", "tabindex") == "0", panel


def test_the_keys_on_a_compared_graph_move_both_while_synced(comparison_page, thrown):
    page = comparison_page
    page.wait_for_function("() => !document.getElementById('viewCombined').disabled")
    fitted = {panel: transform(page, f"#graphContainer_{panel}") for panel in "ab"}

    page.focus("#graphContainer_a")
    page.keyboard.press("+")
    for panel in "ab":
        assert transform(page, f"#graphContainer_{panel}")["scale"] > fitted[panel]["scale"], panel
    page.keyboard.press("ArrowUp")
    zoomed = {panel: transform(page, f"#graphContainer_{panel}") for panel in "ab"}

    page.click("#zoomOut")
    for panel in "ab":
        assert transform(page, f"#graphContainer_{panel}")["scale"] < zoomed[panel]["scale"], panel
    page.focus("#graphContainer_b")
    page.keyboard.press("0")
    for panel in "ab":
        assert transform(page, f"#graphContainer_{panel}") == pytest.approx(fitted[panel]), panel
    assert thrown == []


def test_without_the_sync_the_zoom_buttons_still_zoom_both_graphs(comparison_page, thrown):
    page = comparison_page
    page.wait_for_function("() => !document.getElementById('viewCombined').disabled")
    page.uncheck("#syncGraphs")
    fitted = {panel: transform(page, f"#graphContainer_{panel}") for panel in "ab"}
    page.click("#zoomIn")
    for panel in "ab":
        assert transform(page, f"#graphContainer_{panel}")["scale"] == pytest.approx(fitted[panel]["scale"] * 1.25), panel
    page.focus("#graphContainer_a")
    page.keyboard.press("-")
    assert transform(page, "#graphContainer_a")["scale"] == pytest.approx(fitted["a"]["scale"])
    assert transform(page, "#graphContainer_b")["scale"] == pytest.approx(fitted["b"]["scale"] * 1.25)
    assert thrown == []
