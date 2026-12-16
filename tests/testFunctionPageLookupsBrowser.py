#!/usr/bin/python
"""The requests the function page's CFG viewer sends, counted in a browser (#441).

The code panel used to send one getPicBlockMatches request per block, 51 for function
945, and the graph went back to the server once fetched, for findLoops. Now the panel
sends its hashes in one POST and the loops come with the graph. Only a browser runs
main.js, so it is watched here, on the offline harness of testFunctionVsBrowser.py;
testPicBlockBatch.py covers the routes.

Like testFunctionVsBrowser.py this skips where playwright is not installed, CI among them.
"""

import re

import pytest

pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

import testFunctionVsBrowser as harness  # noqa: E402

fake_mcrit = harness.fake_mcrit
live_server = harness.live_server
browser_page = harness.browser_page

#: 155 blocks, 51 of them with a PicBlockHash, 49 distinct
FUNCTION = 945

#: a block of the dot graph fetchDotGraph serves: its address, its hash, its first instruction
BLOCK_RE = re.compile(r'Node0x([0-9a-f]+) \[shape=record,comment="(?:0x([0-9a-f]+))?",label="([^"\\]*)')


def expected_first_lines(dot_graph, corpus_mcrit):
    """What each paragraph of the code panel starts with, in address order: the block's
    matches where it has a PicBlockHash, as main.js has always written them, else its first
    instruction."""
    lines = []
    for address, picblockhash, first_instruction in sorted(BLOCK_RE.findall(dot_graph), key=lambda b: int(b[0], 16)):
        if picblockhash:
            summary = corpus_mcrit.getMatchesForPicBlockHash(int(picblockhash, 16), summary=True)
            lines.append(f">>> Matches: {summary['families']} families, {summary['samples']} samples, "
                         f"{summary['functions']} functions.")
        else:
            lines.append(first_instruction)
    return lines


def test_the_code_panel_looks_its_blocks_up_in_one_request(browser_page, live_server, corpus_mcrit):
    requests, errors = [], []
    browser_page.on("request", lambda request: requests.append((request.method, request.url)))
    browser_page.on("pageerror", lambda error: errors.append(str(error)))
    entry = corpus_mcrit._functions[FUNCTION]
    num_blocks = len(entry.xcfg["blocks"])

    browser_page.goto(f"{live_server}/explore/functions/{FUNCTION}")
    browser_page.evaluate("document.getElementById('xcfg_top').scrollIntoView()")
    browser_page.wait_for_selector("#graphContainer g.node", state="attached")
    browser_page.wait_for_function(f"() => document.querySelectorAll('#text_code p').length === {num_blocks}")
    browser_page.wait_for_load_state("networkidle")

    lookups = [(method, url) for method, url in requests if "getPicBlockMatches" in url]
    assert lookups == [("POST", f"{live_server}/explore/getPicBlockMatches")], \
        f"{len(lookups)} lookups for {len(entry.picblockhashes)} blocks with a PicBlockHash"
    assert [url for _, url in requests if "findLoops" in url] == []
    assert [url for _, url in requests if "fetchDotGraph" in url] == [f"{live_server}/explore/fetchDotGraph/{FUNCTION}?loops=1"]

    dot_graph = browser_page.evaluate(f"fetch('/explore/fetchDotGraph/{FUNCTION}').then(r => r.text())")
    panel = browser_page.evaluate("[...document.querySelectorAll('#text_code p')].map(p => p.textContent.split('\\n')[0])")
    expected = expected_first_lines(dot_graph, corpus_mcrit)
    assert len(expected) == num_blocks
    assert panel == expected
    assert sum(line.startswith(">>> Matches:") for line in panel) == len(entry.picblockhashes)
    # the loops that came with the graph were drawn
    assert browser_page.locator("#graphContainer #bgFill path").count() > 0
    assert errors == []
