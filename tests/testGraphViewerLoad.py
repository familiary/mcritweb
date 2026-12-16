#!/usr/bin/python
"""How the graph viewer sets a graph up and what it downloads for it (#384).

Setting up a function's graph ran as a few long tasks: the loop answer read, the blocks
measured, the layout read, the graph drawn and what works on it set up, each straight after
the other. `yieldToMain()` in main.js and main_duo.js now ends the task between them, so that
a click or a key pressed meanwhile is answered sooner. The graph's controls are still enabled
only once all of it is in place.

graphlib.min.js (155 KB, 38 KB gzipped) is used by Show Cycles alone: graphlib-dot and
dagre-d3 bundle graphlibs of their own. The viewer no longer loads it; the first press of
Show Cycles does.

The source checks run everywhere. The browser tests skip where playwright is not installed,
CI among them, and run on the offline harness of testFunctionVsBrowser.py.
"""

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1] / "mcritweb"
TRACE_CFG = ROOT / "static" / "trace_CFG"
TEMPLATES = ("single_function.html", "result_compare_function_vs.html")
SCRIPTS = ("main.js", "main_duo.js")


def read(path):
    return path.read_text(encoding="utf8")


def function_source(source, name):
    """`function <name>(...)`, or an async one, up to the next function at its indentation."""
    start = re.search(r"\n(\s*)(?:async )?function " + re.escape(name) + r"\(", source)
    assert start, name
    end = re.compile(r"\n" + start.group(1) + r"(?:async )?function ").search(source, start.end())
    return source[start.start():end.start() if end else len(source)]


# --- the page's sources -------------------------------------------------------------


@pytest.mark.parametrize("name", TEMPLATES)
def test_the_viewer_no_longer_loads_graphlib(name):
    template = read(ROOT / "templates" / name)
    viewer = re.search(r"var viewer = \[(.*?)\];", template, re.S).group(1)
    assert "trace_CFG/lib/graphlib.min.js" not in viewer
    assert "trace_CFG/lib/graphlib-dot.min.js" in viewer
    # the one place the page names it: where the script that loads it reads it from
    assert template.count("trace_CFG/lib/graphlib.min.js") == 1
    button = re.search(r'<button\b[^>]*\bid="showCycles"[^>]*>', template).group(0)
    assert "data-graphlib=\"{{ url_for('static', filename='trace_CFG/lib/graphlib.min.js') }}\"" in button


def test_nothing_but_show_cycles_uses_the_global_graphlib():
    """graphlib-dot and dagre-d3 bundle their own graphlib and do not read the global one;
    in the project's scripts only showCycles() does."""
    for bundle in ("graphlib-dot.min.js", "dagre-d3.min.js"):
        source = read(TRACE_CFG / "lib" / bundle)
        assert not re.search(r"(window|self|globalThis)\.graphlib\b", source), bundle
        assert not re.search(r"typeof graphlib\b", source), bundle
    scripts = [path for path in (ROOT / "static").rglob("*.js") if "lib" not in path.parts and not path.name.endswith(".min.js")]
    users = {}
    for path in scripts:
        source = re.sub(r"(?m)//.*$", "", read(path))
        uses = re.findall(r"\bgraphlib\.(?!min\.js)\w+", source)
        if uses:
            users[path.name] = sorted(set(uses))
    assert users == {"main.js": ["graphlib.alg"], "main_duo.js": ["graphlib.alg"]}
    for script in SCRIPTS:
        show = function_source(read(TRACE_CFG / script), "showCycles")
        assert "graphlib.alg.findCycles(" in show


@pytest.mark.parametrize("script", SCRIPTS)
def test_both_viewers_yield_with_scheduler_yield_or_a_timeout(script):
    source = read(TRACE_CFG / script)
    helper = function_source(source, "yieldToMain")
    assert re.search(r'typeof scheduler !== "undefined" && typeof scheduler\.yield === "function"', helper)
    assert "return scheduler.yield();" in helper
    assert "setTimeout(resolve, 0);" in helper
    # the layout is read in one task and drawn in the next
    assert re.search(r"worker\.onmessage = async function\(event\) \{.*?layout\.graph\(answer\.value\);"
                     r"\s*//[^\n]*\n\s*await yieldToMain\(\);\s*laidOut\(layout\);", source, re.S)


def test_the_function_page_sets_its_graph_up_a_task_at_a_time():
    source = read(TRACE_CFG / "main.js")
    draw = function_source(source, "findLoopsAndShowGraph")
    # the loop answer and the parse, then the measuring, then the layout
    assert re.search(r"graphlibDot\.parse\(modifiedDotFile\);.*?await yieldToMain\(\);\s*"
                     r"var measured = measureGraph\(graph_to_display\);", draw, re.S)
    assert re.search(r"\}\s*await yieldToMain\(\);\s*layOutInWorker\(measured,", draw)
    assert re.search(r"showGraph\(isTraceSupplied, laidOut\);.*?setUpDrawnGraph\(isDeferred\);", draw, re.S)
    set_up = function_source(source, "setUpDrawnGraph")
    steps = re.findall(r"await yieldToMain\(\);\s*([\w.]+)\(\);", set_up)
    assert steps == ["loopify_dagre.addBackground", "fnManip.init", "loopCollapser.init"]
    # enabled once all of it is in place, and also when a part of it throws, as before
    finally_block = set_up[set_up.index("} finally {"):]
    assert 'd3.selectAll(".cfg-graph-control").property("disabled", false);' in finally_block
    assert '.cfg-graph-control' not in draw


def test_the_comparison_sets_its_graphs_up_a_task_at_a_time():
    source = read(TRACE_CFG / "main_duo.js")
    for panel in ("a", "b"):
        assert re.search(rf"await yieldToMain\(\);\s*//[^\n]*\n\s*layOutGraph\(cfgPanels\.{panel}\.rendered,", source), panel
        assert re.search(rf'reapplyHighlight\(\);\s*yieldToMain\(\)\.then\(function\(\) \{{\s*renderLoopBoundaries\("{panel}"\);', source), panel


@pytest.mark.parametrize("script", SCRIPTS)
def test_graphlib_is_loaded_once_with_the_page_s_nonce(script):
    loader = function_source(read(TRACE_CFG / script), "loadGraphlib")
    assert 'if (typeof graphlib !== "undefined") {' in loader
    assert "if (!graphlibLoading) {" in loader
    assert 'script.src = d3.select("#showCycles").attr("data-graphlib");' in loader
    assert 'script.nonce = (document.querySelector("script[nonce]") || {}).nonce || "";' in loader
    # a failed download is forgotten, so the next press tries again
    failed = re.search(r"function failed\(\) \{(.*?)\}", loader, re.S).group(1)
    assert "graphlibLoading = null;" in failed and "reject(" in failed
    assert 'script.addEventListener("error", failed);' in loader
    assert re.search(r'addEventListener\("load", function\(\) \{\s*if \(typeof graphlib === "undefined"\) \{\s*failed\(\);', loader)


def test_show_cycles_waits_for_graphlib():
    """Until graphlib is in, a press of Show Cycles is a wish, marked busy, that the next press
    takes back; the highlight on screen is cleared only once the cycles are to be painted, and
    a graphlib that does not load is reported where the page reports a viewer script that did
    not (#384)."""
    main = read(TRACE_CFG / "main.js")
    press = re.search(r'd3\.select\("#showCycles"\)\s*\.on\("click", function\(\)\{(.*?)\n\s*\}\s*\);', main, re.S).group(1)
    assert re.search(r"if \(isCycleWanted\) \{\s*setCycleWanted\(false\);\s*return;", press)
    assert "loadGraphlib" not in press and "wantCycles();" in press
    want = function_source(main, "wantCycles")
    assert re.search(r"var paint = function\(\) \{\s*clearCfgHighlights\(\);\s*showCycles\(\);", want)
    assert "setCycleWanted(false);" in function_source(main, "clearCfgHighlights")
    duo_source = read(TRACE_CFG / "main_duo.js")
    duo_press = re.search(r'd3\.select\("#showCycles"\)\s*\.on\("click", function\(\)\{(.*?)\n\s*\}\s*\);', duo_source, re.S).group(1)
    assert re.search(r"if \(isCycleWanted\) \{\s*setCycleWanted\(false\);\s*return;", duo_press)
    mode = function_source(duo_source, "setHighlightMode")
    assert mode.index("wantCycles();") < mode.index("resetNodeFills();")
    for source in (main, duo_source):
        want = function_source(source, "wantCycles")
        assert want.count("if (!isCycleWanted) {") == 2
        assert 'document.getElementById("viewer_error")' in want and "console.error(" in want
        assert 'button.attr("aria-busy", "true");' in function_source(source, "setCycleWanted")


# --- in a browser -------------------------------------------------------------------

try:
    pytest.importorskip("playwright.sync_api", reason="playwright is not installed")
    import testFunctionVsBrowser as harness
except pytest.skip.Exception:
    harness = None

needs_playwright = pytest.mark.skipif(harness is None, reason="playwright is not installed")

if harness is not None:
    # the offline app, its loopback server and a logged-in page, as testFunctionVsBrowser.py has them
    fake_mcrit = harness.fake_mcrit
    live_server = harness.live_server
    browser_page = harness.browser_page

GRAPHLIB = "/static/trace_CFG/lib/graphlib.min.js"


def graphlib_requests(page):
    requests = []
    page.on("request", lambda request: requests.append(request.url) if request.url.endswith(GRAPHLIB) else None)
    return requests


def errors_on(page):
    """What the page threw, and what it logged as an error, but Chromium's own note of a
    request a test failed on purpose."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text)
            if message.type == "error" and not message.text.startswith("Failed to load resource") else None)
    return errors


def open_function_page(page, live_server):
    page.goto(f"{live_server}/explore/functions/{harness.FUNCTION_A}")
    page.evaluate("document.getElementById('xcfg_top').scrollIntoView()")
    page.wait_for_selector("#graphContainer g.node", state="attached")
    page.wait_for_function("() => !document.getElementById('showCycles').disabled")


def pressed(page):
    """Show Cycles reads as pressed once graphlib is in and the cycles are painted."""
    page.wait_for_function("() => document.getElementById('showCycles').getAttribute('aria-pressed') === 'true'")


def highlighted(page, container="#graphContainer"):
    return page.locator(f'{container} g.node[fill="white"]').count()


@needs_playwright
def test_show_cycles_loads_graphlib_once_on_its_first_press(browser_page, live_server):
    requests, errors = graphlib_requests(browser_page), errors_on(browser_page)
    open_function_page(browser_page, live_server)
    assert requests == [] and browser_page.evaluate("typeof graphlib") == "undefined"

    browser_page.click("#showCycles")
    pressed(browser_page)
    assert len(requests) == 1
    assert highlighted(browser_page) > 0, "no cycle was highlighted, so nothing was proven"
    assert browser_page.inner_text("#showCycles") == "Show Cycles"
    nonce = browser_page.evaluate("""() => [document.querySelector(`script[src$="graphlib.min.js"]`).nonce,
                                            document.querySelector('script[nonce]').nonce]""")
    assert nonce[0] and nonce[0] == nonce[1]

    browser_page.click("#showCycles")
    assert browser_page.get_attribute("#showCycles", "aria-pressed") == "false"
    assert highlighted(browser_page) == 0
    browser_page.click("#showCycles")
    assert browser_page.get_attribute("#showCycles", "aria-pressed") == "true"
    assert highlighted(browser_page) > 0
    assert len(requests) == 1
    assert errors == []


def open_comparison_page(page, live_server):
    page.goto(f"{live_server}/data/matches/function/{harness.FUNCTION_A}/{harness.FUNCTION_B}")
    page.evaluate("document.getElementById('xcfg_container').scrollIntoView()")
    page.wait_for_function("() => document.querySelectorAll('g.bgFill').length == 2")


PAGES = {"function": open_function_page, "comparison": open_comparison_page}


def hold_graphlib(page):
    """Holds graphlib's download until released. Returns a function that lets it through."""
    held = []
    page.route("**" + GRAPHLIB, lambda route: held.append(route))

    def release():
        for _ in range(100):
            if held:
                break
            page.wait_for_timeout(50)
        assert len(held) == 1, "graphlib was requested more than once, or never"
        held[0].continue_()
    return release


def toggles(page):
    return page.evaluate("""() => ['showCycles', 'showLoops'].map(id => {
        const button = document.getElementById(id);
        return [button.getAttribute('aria-pressed'), button.getAttribute('aria-busy')];
    })""")


@needs_playwright
@pytest.mark.parametrize("which", PAGES)
@pytest.mark.parametrize("presses,cycles,loops", [
    (["#showCycles", "#showCycles"], "false", "false"),
    (["#showCycles", "#showCycles", "#showCycles"], "true", "false"),
    (["#showCycles", "#showLoops"], "false", "true"),
    (["#showCycles", "#showLoops", "#showCycles"], "true", "false"),
], ids=["on-off", "on-off-on", "cycles-loops", "cycles-loops-cycles"])
def test_presses_while_graphlib_is_on_its_way_end_as_the_last_one_says(browser_page, live_server, which, presses, cycles, loops):
    """One download, whatever is pressed meanwhile, and each press counts: a second press
    of Show Cycles takes the first back, as it does once graphlib is in."""
    requests, errors = graphlib_requests(browser_page), errors_on(browser_page)
    release = hold_graphlib(browser_page)
    PAGES[which](browser_page, live_server)

    browser_page.click(presses[0])
    assert toggles(browser_page)[0] == ["false", "true"], "Show Cycles does not say it is busy"
    for press in presses[1:]:
        browser_page.click(press)
    release()
    browser_page.wait_for_function("() => typeof graphlib !== 'undefined'")
    browser_page.wait_for_timeout(200)
    assert toggles(browser_page) == [[cycles, None], [loops, None]]
    assert (highlighted(browser_page, "svg") > 0) == (cycles == "true" or loops == "true")
    assert len(requests) == 1
    assert errors == []


@needs_playwright
def test_presses_on_the_comparison_before_its_viewer_is_in_end_as_the_last_one_says(browser_page, live_server):
    """The page replays what was pressed before the viewer was in, back to back: on, off."""
    errors = errors_on(browser_page)
    browser_page.add_init_script(harness.SILENT_OBSERVER)
    browser_page.goto(f"{live_server}/data/matches/function/{harness.FUNCTION_A}/{harness.FUNCTION_B}")
    browser_page.wait_for_load_state("networkidle")
    browser_page.click("#showCycles")
    browser_page.click("#showCycles")
    browser_page.wait_for_function("() => document.querySelectorAll('g.bgFill').length == 2")
    browser_page.wait_for_function("() => typeof graphlib !== 'undefined'")
    browser_page.wait_for_timeout(200)
    assert toggles(browser_page)[0] == ["false", None]
    assert highlighted(browser_page, "svg") == 0
    assert errors == []


@needs_playwright
@pytest.mark.parametrize("which", PAGES)
def test_a_graphlib_that_does_not_load_says_so_and_leaves_the_loops(browser_page, live_server, which):
    """The page says that part of the viewer did not load, Show Cycles is off and no longer
    busy, the loops shown before the press are still shown, and the next press tries again."""
    requests, errors = graphlib_requests(browser_page), errors_on(browser_page)
    console = []
    browser_page.on("console", lambda message: console.append(message.text) if message.type == "error" else None)
    browser_page.route("**" + GRAPHLIB, lambda route: route.fulfill(status=404, body="gone"))
    PAGES[which](browser_page, live_server)
    fills = "() => [...document.querySelectorAll('svg g.node.enter rect')].map(r => r.style.fill)"
    browser_page.click("#showLoops")
    loops = browser_page.evaluate(fills)
    assert any(loops)
    assert browser_page.is_hidden("#viewer_error")

    browser_page.click("#showCycles")
    browser_page.wait_for_selector("#viewer_error", state="visible")
    assert "could not be loaded" in browser_page.inner_text("#viewer_error")
    assert toggles(browser_page) == [["false", None], ["true", None]]
    assert browser_page.evaluate(fills) == loops
    assert browser_page.is_enabled("#showCycles")
    assert any(text.startswith("Show Cycles: graphlib could not be loaded") for text in console), console
    # the error, logged on purpose, and nothing thrown or left unhandled
    assert [error for error in errors if not error.startswith("Show Cycles:")] == []

    browser_page.unroute("**" + GRAPHLIB)
    browser_page.click("#showCycles")
    pressed(browser_page)
    assert toggles(browser_page) == [["true", None], ["false", None]]
    assert browser_page.is_hidden("#viewer_error")
    assert len(requests) == 2 and highlighted(browser_page, "svg") > 0


@needs_playwright
def test_a_deferred_graph_leaves_focus_where_the_user_moved_it(browser_page, live_server):
    """The controls are enabled, and focus is moved to them after a click on "Draw the graph",
    some tasks after the graph appears. Focus the user has moved into the graph by then stays
    there."""
    from testFunctionPageDeferredBrowser import _with_threshold
    browser_page.add_init_script("""new MutationObserver(function (changes, observer) {
        const graph = document.getElementById('graphContainer');
        if (graph && graph.querySelector('g.node') && document.getElementById('showCycles').disabled) {
            observer.disconnect();
            graph.focus();
            window.__focusedEarly = document.activeElement && document.activeElement.id;
        }
    }).observe(document, {childList: true, subtree: true});""")
    _with_threshold(browser_page, 3)
    browser_page.goto(f"{live_server}/explore/functions/{harness.FUNCTION_A}")
    browser_page.evaluate("document.getElementById('xcfg_top').scrollIntoView()")
    browser_page.wait_for_load_state("networkidle")
    browser_page.click("#drawGraph")
    browser_page.wait_for_function("() => !document.getElementById('showCycles').disabled")
    browser_page.wait_for_timeout(100)
    assert browser_page.evaluate("window.__focusedEarly") == "graphContainer", "the graph took no focus before the controls were on"
    assert browser_page.evaluate("document.activeElement.id") == "graphContainer"


@needs_playwright
@pytest.mark.parametrize("scheduler", ["scheduler.yield", "setTimeout"])
def test_the_controls_are_enabled_once_what_they_act_on_is_set_up(browser_page, live_server, scheduler):
    """Show Loops is bound by loopCollapser.init(), the last step of the set-up, and the loop
    boundaries are added by an earlier one: both are there as soon as the controls are."""
    if scheduler == "setTimeout":
        browser_page.add_init_script("delete window.scheduler;")
    errors = errors_on(browser_page)
    open_function_page(browser_page, live_server)
    assert browser_page.evaluate("typeof scheduler !== 'undefined' && typeof scheduler.yield === 'function'") == (scheduler == "scheduler.yield")
    assert browser_page.locator("#graphContainer #bgFill path").count() > 0
    browser_page.click("#showLoops")
    assert browser_page.get_attribute("#showLoops", "aria-pressed") == "true"
    assert highlighted(browser_page) > 0
    assert errors == []


@needs_playwright
def test_the_comparison_loads_graphlib_on_show_cycles(browser_page, live_server):
    requests, errors = graphlib_requests(browser_page), errors_on(browser_page)
    browser_page.goto(f"{live_server}/data/matches/function/{harness.FUNCTION_A}/{harness.FUNCTION_B}")
    browser_page.evaluate("document.getElementById('xcfg_container').scrollIntoView()")
    browser_page.wait_for_function("() => document.querySelectorAll('g.bgFill').length == 2")
    assert requests == [] and browser_page.evaluate("typeof graphlib") == "undefined"

    browser_page.click("#showCycles")
    for panel in ("a", "b"):
        browser_page.wait_for_selector(f'#graphContainer_{panel} g.node[fill="white"]', state="attached")
    pressed(browser_page)
    assert browser_page.inner_text("#showCycles") == "Show Cycles"
    browser_page.click("#showCycles")
    browser_page.click("#showCycles")
    assert all(highlighted(browser_page, f"#graphContainer_{panel}") for panel in ("a", "b"))
    assert len(requests) == 1
    assert errors == []
