#!/usr/bin/python
"""The CFG viewers' taint highlighters show block text as text (#368).

`main.js` and `main_duo.js` each carry three highlighters from CFGExplorer that wrap
lines of a block's text, or the matched part of a line, in a span. They built that as
markup and assigned it to `innerHTML`, so the block text - which carries the API names
read out of the analysed binary - was parsed as HTML (`main_duo.js` escaped it first,
`main.js` did not). They build nodes now. None of their controls is on either page, so
these call them directly, with a block whose text is markup, and check that the
highlight is drawn, that the markup stays text and that no Trusted Types report is
raised by it.

The harness is the offline one of testFunctionVsBrowser.py, which skips without
playwright.
"""

import json

import pytest

pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

import testFunctionVsBrowser as harness  # noqa: E402

live_server = harness.live_server
browser_page = harness.browser_page
fake_mcrit = harness.fake_mcrit

PAYLOAD = "<img src=x onerror='window.__highlightScript = 1'>"
ADDRESS = "0xfeed1"
BLOCK_TEXT = f"{ADDRESS} mov eax, {PAYLOAD}\n0xfeed2 ret"

#: The Trusted Types reports of the page, which are not enforced and so only reported.
RECORD_TRUSTED_TYPES = """
window.trustedTypesReports = [];
document.addEventListener("securitypolicyviolation", function (event) {
  if (event.violatedDirective === "require-trusted-types-for") {
    window.trustedTypesReports.push(event.sample + " at " + event.sourceFile + ":" + event.lineNumber);
  }
});
"""

#: One block of the drawn graph with BLOCK_TEXT as its text in the code panel, and the
#: graph's label for it carrying ADDRESS. The function page has a code panel and a
#: graph `g`; the comparison page has neither, so it gets a paragraph and a stand-in.
PREPARE_A_BLOCK = """
(text) => {
  const nodeId = Object.keys(nodesAll).find(id => nodeToTextGroups[id]) || Object.keys(nodesAll)[0];
  if (!nodeToTextGroups[nodeId]) {
    const paragraph = document.createElement("p");
    document.body.append(paragraph);
    nodeToTextGroups[nodeId] = [d3.select(paragraph)];
  }
  if (g) {
    g.node(nodeId).label += "\\n" + text.split(" ")[0];
  } else {
    g = {nodes: () => [nodeId], node: () => ({label: text.split(" ")[0]})};
  }
  isTraceSupplied = true;
  window.highlightedBlock = nodeToTextGroups[nodeId][0].node();
  window.highlightedBlock.textContent = text;
  return nodeId;
}
"""

BLOCK_STATE = """
() => {
  const block = window.highlightedBlock;
  return {
    text: block.textContent,
    elements: [...block.querySelectorAll("*")].map(element => element.tagName),
    spans: [...block.querySelectorAll("span")].map(span => ({
      text: span.textContent,
      className: span.className,
      background: span.style.backgroundColor,
      color: span.style.color,
    })),
    ran: window.__highlightScript,
    reports: window.trustedTypesReports.length,
  };
}
"""

PAGES = {
    "function": lambda: f"/explore/functions/{harness.FUNCTION_A}",
    "comparison": lambda: f"/data/matches/function/{harness.FUNCTION_A}/{harness.FUNCTION_B}",
}


def open_a_viewer(page, live_server, which):
    page.add_init_script(RECORD_TRUSTED_TYPES)
    page.goto(live_server + PAGES[which]())
    page.evaluate("document.getElementById('xcfg_top').scrollIntoView()")
    page.wait_for_selector("svg g.node", state="attached")
    if which == "function":
        page.wait_for_selector("#text_code p", state="attached")
    # the graph is drawn once its worker has answered, and the highlighters read nodesAll
    page.wait_for_function("() => typeof nodesAll === 'object' && Object.keys(nodesAll).length > 0")


@pytest.mark.parametrize("which", ["function", "comparison"])
def test_a_line_highlighted_by_address_keeps_its_markup_as_text(browser_page, live_server, which):
    """`updateTaint` (also the shape of the backtaint answer) colours each whole line that
    holds a tainted address."""
    page = browser_page
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    open_a_viewer(page, live_server, which)
    page.evaluate(PREPARE_A_BLOCK, BLOCK_TEXT)
    before = page.evaluate("() => window.trustedTypesReports.length")
    page.evaluate(f"() => {{ taintOutputList = [{json.dumps(ADDRESS)}]; updateTaint(1); }}")
    page.wait_for_timeout(300)
    state = page.evaluate(BLOCK_STATE)
    assert errors == []
    assert state["text"] == BLOCK_TEXT
    assert state["elements"] == ["SPAN"], "the block text built elements"
    assert state["ran"] is None, "the block text ran as script"
    [span] = state["spans"]
    assert span["text"] == BLOCK_TEXT.split("\n")[0]
    assert span["background"] and span["color"] == "white"
    assert state["reports"] == before, "the highlight raised a Trusted Types report"


@pytest.mark.parametrize("which", ["function", "comparison"])
def test_the_part_of_a_line_an_analysis_names_is_highlighted_as_text(browser_page, live_server, which):
    """`highlightUERs` puts the part of a line the analysis names in a `taint` span. Its
    service is not part of MCRITweb, so its answer is given here."""
    page = browser_page
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    open_a_viewer(page, live_server, which)
    node_id = page.evaluate(PREPARE_A_BLOCK, BLOCK_TEXT)
    page.route("**/getUERs/", lambda route: route.fulfill(
        content_type="application/json", body=json.dumps({node_id: [[ADDRESS, PAYLOAD]]})))
    before = page.evaluate("() => window.trustedTypesReports.length")
    page.evaluate("() => highlightUERs('allUERs')")
    page.wait_for_function("() => window.highlightedBlock.querySelector('span') !== null")
    page.wait_for_timeout(300)
    state = page.evaluate(BLOCK_STATE)
    assert errors == []
    assert state["text"] == BLOCK_TEXT
    assert state["elements"] == ["SPAN"], "the block text built elements"
    assert state["ran"] is None, "the block text ran as script"
    assert state["spans"] == [{"text": PAYLOAD, "className": "taint", "background": "", "color": ""}]
    assert state["reports"] == before, "the highlight raised a Trusted Types report"
