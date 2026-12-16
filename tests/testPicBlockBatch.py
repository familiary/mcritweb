#!/usr/bin/python
"""The function page's CFG data in fewer requests (#441).

The code panel used to look up each block's PicBlockHash with a GET of its own, 51 of
them for function 945; `POST /explore/getPicBlockMatches` takes them all in one. And
the graph used to travel back to the server once fetched, for findLoops to find its
loops; `fetchDotGraph?loops=1` sends them along with it. These are the routes' halves;
testFunctionPageLookupsBrowser.py watches the page use them.
"""

import json
import logging

import pytest
from mcrit.client.McritClient import McritServerError

from mcritweb.csrf import ENABLED_KEY, FIELD_NAME
from mcritweb.views import cfg_explorer_detector, explore

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)

#: the corpus function with the most lookups after 878: 51 blocks with a PicBlockHash,
#: 49 distinct, so two of its hashes come twice
FUNCTION = 945
BATCH = "/explore/getPicBlockMatches"


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


def block_hashes(corpus_mcrit, function_id=FUNCTION):
    """The hashes as the page sends them: what follows `0x` in each block's comment."""
    return [f'{block["hash"]:x}' for block in corpus_mcrit._functions[function_id].picblockhashes]


def lookups(corpus_mcrit):
    return [call for call in corpus_mcrit.calls if call[0] == "getMatchesForPicBlockHash"]


def post_hashes(client, hashes, **kwargs):
    return client.post(BATCH, data=json.dumps(hashes), content_type="application/json", **kwargs)


# --- the batch lookup ----------------------------------------------------------------

def test_the_batch_answers_what_each_lookup_answers(client, as_role, corpus_mcrit):
    as_role("visitor")
    hashes = sorted(set(block_hashes(corpus_mcrit)))
    assert len(hashes) > 40

    response = post_hashes(client, hashes)

    assert response.status_code == 200
    assert response.mimetype == "application/json"
    answer = response.get_json()
    assert sorted(answer) == hashes
    for picblockhash in hashes:
        single = client.get(f"{BATCH}/{picblockhash}")
        assert single.status_code == 200
        assert answer[picblockhash] == single.get_json()
    # some of them match elsewhere, so the comparison is not all zeroes
    assert any(summary["functions"] > 1 for summary in answer.values())


def test_the_backend_is_asked_once_per_distinct_hash(client, as_role, corpus_mcrit):
    as_role("visitor")
    hashes = block_hashes(corpus_mcrit)
    assert len(set(hashes)) < len(hashes), "945 has repeated hashes; the corpus changed"
    # the same hash spelled three ways, as the GET route also takes it
    first = hashes[0]
    spellings = hashes + [first.upper(), "0x" + first, "000" + first if len(first) < 14 else first]

    response = post_hashes(client, spellings)

    assert response.status_code == 200
    asked = [call[1][0] for call in lookups(corpus_mcrit)]
    assert sorted(asked) == sorted({int(value, 16) for value in hashes})
    answer = response.get_json()
    assert set(answer) == set(spellings)
    assert len({json.dumps(answer[value], sort_keys=True) for value in spellings if int(value, 16) == int(first, 16)}) == 1


def test_an_empty_list_asks_nothing(client, as_role, corpus_mcrit):
    as_role("visitor")
    response = post_hashes(client, [])
    assert response.status_code == 200
    assert response.get_json() == {}
    assert lookups(corpus_mcrit) == []


def test_too_many_hashes_are_refused(client, as_role, corpus_mcrit):
    as_role("visitor")
    limit = explore.MAX_PICBLOCK_BATCH
    assert post_hashes(client, [f"{value:x}" for value in range(limit)]).status_code == 200
    corpus_mcrit.calls.clear()

    response = post_hashes(client, [f"{value:x}" for value in range(limit + 1)])

    assert response.status_code == 400
    assert lookups(corpus_mcrit) == []


def test_a_body_past_the_byte_bound_is_not_read(client, as_role, corpus_mcrit):
    as_role("visitor")
    body = json.dumps(["1"] * 10 + [" " * explore.MAX_PICBLOCK_BATCH_BYTES])
    response = client.post(BATCH, data=body, content_type="application/json")
    assert response.status_code == 400
    assert lookups(corpus_mcrit) == []


def test_the_page_asks_for_no_more_than_the_route_takes():
    """main.js splits a large function's hashes into lookups of PICBLOCK_HASHES_PER_LOOKUP."""
    import os
    import re
    for script in ("main.js", "main_duo.js"):
        path = os.path.join(os.path.dirname(__file__), "..", "mcritweb", "static", "trace_CFG", script)
        with open(path) as f:
            per_lookup = int(re.search(r"var PICBLOCK_HASHES_PER_LOOKUP = (\d+);", f.read()).group(1))
        assert 0 < per_lookup <= explore.MAX_PICBLOCK_BATCH


@pytest.mark.parametrize("body", [
    '["zz"]',                       # not hex
    '["12345678901234567"]',        # 17 digits: past 64 bits
    '["-1"]',                       # int() takes a sign, mcrit does not
    '["0x"]',
    '[""]',
    '[" 1f"]',
    '[31]',                         # a number: JSON loses precision past 2**53
    '[["1f"]]',
    '{"1f": true}',                 # not a list
    '"1f"',
    'not json',
    '["1f", "1g"]',                 # one bad hash refuses the lot
    pytest.param('[' * 30000, id='nested'),  # past json's recursion limit, under the byte bound
])
def test_anything_but_a_list_of_hashes_is_refused(client, as_role, corpus_mcrit, body):
    as_role("visitor")
    response = client.post(BATCH, data=body, content_type="application/json")
    assert response.status_code == 400
    assert lookups(corpus_mcrit) == []


def test_the_largest_hash_is_taken(client, as_role, corpus_mcrit):
    as_role("visitor")
    response = post_hashes(client, ["f" * 16, "0"])
    assert response.status_code == 200
    assert [call[1][0] for call in lookups(corpus_mcrit)] == [2**64 - 1, 0]


def test_a_hash_the_backend_fails_on_maps_to_null(client, as_role, corpus_mcrit, monkeypatch):
    """The GET route answers a 502 or a 404 for such a hash, which the page took as no match
    line for that block; the rest of the batch still gets its answers."""
    as_role("visitor")
    hashes = sorted(set(block_hashes(corpus_mcrit)))[:3]
    answer_for = corpus_mcrit.getMatchesForPicBlockHash

    def failing(picblockhash, summary=False):
        if picblockhash == int(hashes[0], 16):
            raise McritServerError(500, "boom")
        if picblockhash == int(hashes[1], 16):
            return None
        return answer_for(picblockhash, summary=summary)
    monkeypatch.setattr(corpus_mcrit, "getMatchesForPicBlockHash", failing)

    response = post_hashes(client, hashes)

    assert response.status_code == 200
    answer = response.get_json()
    assert answer[hashes[0]] is None and answer[hashes[1]] is None
    assert answer[hashes[2]] == answer_for(int(hashes[2], 16), summary=True)


def test_an_unreachable_backend_fails_the_batch(client, as_role, corpus_mcrit, monkeypatch):
    import requests

    as_role("visitor")
    calls = []

    def unreachable(picblockhash, summary=False):
        calls.append(picblockhash)
        raise requests.ConnectionError("down")
    monkeypatch.setattr(corpus_mcrit, "getMatchesForPicBlockHash", unreachable)

    response = post_hashes(client, sorted(set(block_hashes(corpus_mcrit))))

    assert response.status_code == 503
    assert len(calls) == 1, "every further lookup would wait out the same failure"


@pytest.mark.parametrize("role", [None, "pending", "visitor", "contributor"])
def test_the_batch_admits_whom_the_lookup_admits(app, client, make_user, corpus_mcrit, role):
    from conftest import log_in_as
    make_user("admin", username="someone")
    if role:
        log_in_as(client, make_user(role))
    picblockhash = block_hashes(corpus_mcrit)[0]

    single = client.get(f"{BATCH}/{picblockhash}")
    batch = post_hashes(client, [picblockhash])

    assert batch.status_code == single.status_code
    assert batch.headers.get("Location") == single.headers.get("Location")
    assert (batch.status_code == 200) is (role in ("visitor", "contributor"))


# --- CSRF ----------------------------------------------------------------------------

@pytest.fixture
def protected(app):
    app.config[ENABLED_KEY] = True
    return app


def csrf_token(client):
    client.get("/")
    with client.session_transaction() as test_session:
        return test_session[FIELD_NAME]


def test_the_batch_needs_the_token(protected, client, as_role, corpus_mcrit):
    as_role("visitor")
    token = csrf_token(client)
    hashes = block_hashes(corpus_mcrit)[:2]

    assert post_hashes(client, hashes).status_code == 400
    assert post_hashes(client, hashes, headers={"X-CSRFToken": "a" * 64}).status_code == 400
    assert lookups(corpus_mcrit) == []
    assert post_hashes(client, hashes, headers={"X-CSRFToken": token}).status_code == 200


def test_the_batch_takes_the_token_from_a_header_only(protected, client, as_role, corpus_mcrit):
    """The body is JSON; a token in a form field is not looked for (`csrf.header_only`)."""
    as_role("visitor")
    token = csrf_token(client)
    response = client.post(BATCH, data={FIELD_NAME: token, "hashes": "1f"})
    assert response.status_code == 400
    assert "CSRF" in response.get_data(as_text=True)
    assert lookups(corpus_mcrit) == []


def test_main_js_sends_the_token_with_the_batch():
    import os
    path = os.path.join(os.path.dirname(__file__), "..", "mcritweb", "static", "trace_CFG", "main.js")
    with open(path) as f:
        source = f.read()
    start = source.index("function fetchPicBlockMatches(")
    call = source[start:source.index("})", start)]
    assert 'fetch("../getPicBlockMatches", {' in call
    assert 'method: "POST"' in call and '"X-CSRFToken": csrfToken()' in call


# --- the graph with its loops --------------------------------------------------------

def dot_for_loops(dot_graph):
    """What main.js posts to findLoops: Graphviz's \\l line breaks as newlines."""
    return dot_graph.replace("\\l", "\n")


@pytest.mark.parametrize("function_id", [FUNCTION, 878, 84, 943])
def test_the_graph_comes_with_what_findloops_answers(client, as_role, function_id):
    as_role("visitor")
    plain = client.get(f"/explore/fetchDotGraph/{function_id}")
    with_loops = client.get(f"/explore/fetchDotGraph/{function_id}?loops=1")

    assert with_loops.status_code == 200
    assert with_loops.mimetype == "application/json"
    answer = with_loops.get_json()
    assert answer["dot"] == plain.get_data(as_text=True)
    posted = client.post("/explore/findLoops/", data=dot_for_loops(answer["dot"]), content_type="text/plain")
    assert answer["loops"] == json.loads(posted.data)
    assert "X-Loop-Analysis" not in with_loops.headers


def test_some_of_those_graphs_have_loops(client, as_role):
    as_role("visitor")
    assert client.get(f"/explore/fetchDotGraph/{FUNCTION}?loops=1").get_json()["loops"]


def test_the_graph_says_when_its_loops_were_not_analysed(app, client, as_role, monkeypatch):
    """As findLoops does: no loops, and the bound in X-Loop-Analysis, which the page shows."""
    as_role("visitor")
    monkeypatch.setattr(cfg_explorer_detector, "MAX_BLOCKS", 3)
    response = client.get(f"/explore/fetchDotGraph/{FUNCTION}?loops=1")
    posted = client.post("/explore/findLoops/", data=dot_for_loops(response.get_json()["dot"]), content_type="text/plain")
    assert response.get_json()["loops"] == [] == json.loads(posted.data)
    assert response.headers["X-Loop-Analysis"] == posted.headers["X-Loop-Analysis"] == "skipped; max-blocks=3"

    app.config["FIND_LOOPS_MAX_BYTES"] = 1000
    response = client.get(f"/explore/fetchDotGraph/{FUNCTION}?loops=1")
    assert response.get_json()["loops"] == []
    assert response.headers["X-Loop-Analysis"] == "skipped; max-bytes=1000"


def test_a_failed_analysis_leaves_the_loops_to_findloops(client, as_role, monkeypatch):
    """null, so the page posts the graph to findLoops as before and fails as it always did."""
    as_role("visitor")

    def broken(dot_content):
        raise AssertionError("Must have exactly one root to perform analysis")
    monkeypatch.setattr(cfg_explorer_detector, "run", broken)
    response = client.get(f"/explore/fetchDotGraph/{FUNCTION}?loops=1")
    assert response.status_code == 200
    assert response.get_json()["loops"] is None
    assert response.get_json()["dot"].startswith('digraph "CFG for 0x')


@pytest.mark.parametrize("function_id, dot", [(99999999, ""), (None, explore.NO_XCFG_DOT_GRAPH)])
def test_a_graph_without_blocks_has_no_loops(client, as_role, corpus_mcrit, function_id, dot):
    as_role("visitor")
    if function_id is None:
        function_id = next(fid for fid, entry in corpus_mcrit._functions.items() if not entry.xcfg)
    answer = client.get(f"/explore/fetchDotGraph/{function_id}?loops=1").get_json()
    assert answer["dot"] == dot
    assert answer["loops"] == []


def test_main_js_takes_the_loops_from_the_graph():
    import os
    path = os.path.join(os.path.dirname(__file__), "..", "mcritweb", "static", "trace_CFG", "main.js")
    with open(path) as f:
        source = f.read()
    assert 'd3.xhr("../fetchDotGraph/" + function_id + "?loops=1")' in source
    start = source.index("function findLoopsAndShowGraph(")
    draw = source[start:source.index("\n  function ", start + 1)]
    shortcut = draw.index("if (loopsWithGraph) {")
    assert shortcut < draw.index('d3.xhr("../findLoops/")')
    assert "showGraphWithLoops(null, loopsWithGraph);\n      return;" in draw[shortcut:]


# --- one backend call for the page and its graph -------------------------------------

def function_fetches(corpus_mcrit, function_id):
    return [call for call in corpus_mcrit.calls if call[0] == "getFunctionById" and call[1][0] == function_id]


def test_the_graph_reuses_the_entry_the_page_fetched(client, as_role, corpus_mcrit):
    as_role("visitor")
    assert client.get(f"/explore/functions/{FUNCTION}").status_code == 200
    graph = client.get(f"/explore/fetchDotGraph/{FUNCTION}?loops=1")

    assert graph.status_code == 200
    assert len(function_fetches(corpus_mcrit, FUNCTION)) == 1
    corpus_mcrit.calls.clear()
    assert graph.get_json()["dot"] == client.get(f"/explore/fetchDotGraph/{FUNCTION}").get_data(as_text=True)


def test_the_entry_is_kept_only_briefly(client, as_role, corpus_mcrit, monkeypatch):
    as_role("visitor")
    client.get(f"/explore/functions/{FUNCTION}")
    monkeypatch.setattr(explore, "FUNCTION_GRAPH_MEMO_SECONDS", 0)
    client.get(f"/explore/fetchDotGraph/{FUNCTION}?loops=1")
    assert len(function_fetches(corpus_mcrit, FUNCTION)) == 2


def test_a_graph_fetched_on_its_own_asks_the_backend(client, as_role, corpus_mcrit):
    as_role("visitor")
    client.get(f"/explore/fetchDotGraph/{FUNCTION}")
    client.get(f"/explore/fetchDotGraph/{FUNCTION}")
    assert len(function_fetches(corpus_mcrit, FUNCTION)) == 2


def test_an_entry_without_a_graph_is_not_kept(app, client, as_role, corpus_mcrit):
    as_role("visitor")
    function_id = next(fid for fid, entry in corpus_mcrit._functions.items() if not entry.xcfg)
    client.get(f"/explore/functions/{function_id}")
    with app.app_context():
        assert explore.recalled_function_graph(function_id) is None


def test_a_reset_forgets_the_kept_entries(app, client, as_role, corpus_mcrit):
    from mcritweb.views.memo import clear_app_memos
    as_role("visitor")
    client.get(f"/explore/functions/{FUNCTION}")
    with app.app_context():
        assert explore.recalled_function_graph(FUNCTION) is not None
        clear_app_memos(app)
        assert explore.recalled_function_graph(FUNCTION) is None


def test_the_kept_entry_belongs_to_the_backend_it_came_from(app, client, as_role, corpus_mcrit):
    """After the server is changed, a graph is not answered from the previous backend's entry."""
    from mcritweb.db import get_server_info
    as_role("visitor")
    client.get(f"/explore/functions/{FUNCTION}")
    with app.app_context():
        server_info = get_server_info()
        server_info.url = server_info.url.rstrip("/") + "/elsewhere"
        server_info.saveToDb()
    client.get(f"/explore/fetchDotGraph/{FUNCTION}?loops=1")
    assert len(function_fetches(corpus_mcrit, FUNCTION)) == 2
