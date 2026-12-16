#!/usr/bin/python
"""A page's independent backend calls run side by side (#441).

A page took the sum of its backend calls' latencies, one after the other. Where no call
needs another's answer, `mcritweb.concurrency.concurrently` now runs them at the same
time. Three things have to hold for that to be a speed-up and nothing else:

- the calls overlap: the page takes about one call's latency, not the sum;
- every answer still lands where it belongs, whichever call finishes first;
- a failure ends in the same page as before. A call the serial code did not reach - the
  job read after a failed search, the second queue method after the first answered
  None, the PicHash matches after the sample was not found - now runs anyway, and its
  failure must not replace the page the earlier answer led to.
"""

import re
import threading
import time

import pytest
import requests
from fixtureData import CorpusMcritClient
from mcrit.client.McritClient import McritServerError

from mcritweb.concurrency import concurrently

FUNCTION_ID = sorted(CorpusMcritClient()._functions)[0]

#: how long a held call waits for the call it is held on; only reached when the two do
#: not overlap, i.e. when the test is failing
HOLD = 3

UNREACHABLE = "No connection to the MCRIT server"
SERVER_FAILED = "The MCRIT server could not handle the request"


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


def anything(kwargs):
    return True


def queue_method(method):
    return lambda kwargs: kwargs.get("method") == method


def normalized(response):
    """The page without what differs on every render: the CSRF token, masked afresh
    each time, and the CSP nonce."""
    page = response.get_data(as_text=True)
    page = re.sub(r"[0-9a-f]{128,}", "", page)
    return re.sub(r'nonce="[^"]*"', 'nonce=""', page)


def hold_until_answered(monkeypatch, fake, first, second):
    """Hold the backend call `first` until `second` has answered. Each is a (method,
    kwargs predicate) pair. Called one after the other, `first` waits HOLD seconds in
    vain; side by side, `second` answers first and lets it go - so the two also finish
    in the reverse of the order the page asked for them.

    Answers a list with one entry per held call: whether `second` answered in time."""
    answered = threading.Event()
    waited = []

    def wrap(name, real):
        def wrapper(*args, **kwargs):
            if name == first[0] and first[1](kwargs):
                waited.append(answered.wait(timeout=HOLD))
            result = real(*args, **kwargs)
            if name == second[0] and second[1](kwargs):
                answered.set()
            return result
        return wrapper

    for name in {first[0], second[0]}:
        monkeypatch.setattr(fake, name, wrap(name, getattr(fake, name)))
    return waited


def fail_on(monkeypatch, fake, name, when=anything, error=None, answer=None):
    """Make the backend call `name` raise `error`, or answer `answer`, where `when`
    holds for its kwargs."""
    real = getattr(fake, name)

    def failing(*args, **kwargs):
        if not when(kwargs):
            return real(*args, **kwargs)
        if error is not None:
            raise error
        return answer

    monkeypatch.setattr(fake, name, failing)


# --- the helper ----------------------------------------------------------------------

def test_the_calls_run_at_the_same_time():
    start = time.perf_counter()
    answers = [read() for read in concurrently(*(lambda: time.sleep(0.5) or 1 for _ in range(4)))]
    elapsed = time.perf_counter() - start

    assert answers == [1] * 4
    assert elapsed < 1.5, f"four 500 ms calls took {elapsed:.2f} s - one after the other"


def test_each_reader_answers_its_own_call_whichever_finishes_first():
    second_done = threading.Event()

    def first():
        assert second_done.wait(timeout=HOLD), "the calls ran one after the other"
        return "first"

    def second():
        second_done.set()
        return "second"

    read_first, read_second = concurrently(first, second)

    assert (read_first(), read_second()) == ("first", "second")


def test_a_reader_raises_what_its_call_raised_and_only_it_does():
    def fails():
        raise requests.exceptions.ConnectionError("refused")

    read_fine, read_failed = concurrently(lambda: 1, fails)

    assert read_fine() == 1
    with pytest.raises(requests.exceptions.ConnectionError, match="refused"):
        read_failed()


def test_a_call_that_is_not_read_is_not_waited_for():
    """As the serial code never made a call it did not reach, the page does not wait for
    one it does not read."""
    release = threading.Event()
    read_first, read_held = concurrently(lambda: 1, lambda: release.wait(HOLD) and 2)
    try:
        assert read_first() == 1
        assert not release.is_set()
    finally:
        release.set()
    assert read_held() == 2


def test_a_page_does_not_queue_behind_other_pages_calls():
    """With every pool thread busy on other requests' slow calls, a page's calls run on
    its own thread: it loses the overlap, not the time those calls take."""
    import mcritweb.concurrency as concurrency
    release = threading.Event()
    pool = concurrency._shared_pool()
    busy = [pool.submit(release.wait, HOLD) for _ in range(concurrency.WORKERS)]
    try:
        start = time.perf_counter()
        answers = [read() for read in concurrently(lambda: 1, lambda: 2, lambda: 3)]
        elapsed = time.perf_counter() - start
        assert not release.is_set()
    finally:
        release.set()
        for future in busy:
            future.result()
    assert answers == [1, 2, 3]
    assert elapsed < HOLD / 2, f"the calls waited {elapsed:.2f} s for a pool thread"


def test_a_call_that_runs_calls_of_its_own_runs_them_on_its_own_thread():
    """Were they handed to the pool, then with every worker busy in an outer call the
    inner calls would queue behind the very calls waiting for them, for ever."""
    import mcritweb.concurrency as concurrency

    def outer():
        inner = concurrently(threading.get_ident, threading.get_ident)
        return threading.get_ident(), [read() for read in inner]

    outer_thread, inner_threads = concurrency._shared_pool().submit(outer).result(timeout=HOLD)

    assert inner_threads == [outer_thread, outer_thread]


# --- the pages ------------------------------------------------------------------------

#: (page, the call held, the call that has to answer while it is held)
SIDE_BY_SIDE = [
    ("/", ("getQueueData", anything), ("search_samples", anything)),
    ("/explore/samples", ("getQueueData", queue_method("getMatchesForSample")), ("getQueueData", queue_method("getMatchesForSampleVs"))),
    ("/explore/samples/0", ("search_functions", anything), ("getQueueData", anything)),
    (f"/explore/functions/{FUNCTION_ID}", ("getSampleById", anything), ("getMatchesForPicHash", anything)),
    ("/explore/search?query=citadel", ("search_families", anything), ("search_samples", anything)),
    ("/explore/search?query=citadel&type=family,sample,function", ("search_samples", anything), ("search_functions", anything)),
]


@pytest.mark.parametrize("path, first, second", SIDE_BY_SIDE, ids=[path for path, _, _ in SIDE_BY_SIDE])
def test_independent_calls_overlap_and_their_answers_land_where_they_belong(client, as_role, fake_mcrit, monkeypatch, path, first, second):
    as_role("visitor")
    serial = client.get(path)
    assert serial.status_code == 200

    waited = hold_until_answered(monkeypatch, fake_mcrit, first, second)
    response = client.get(path)

    assert waited == [True], f"{first[0]} waited for {second[0]} in vain: the page made them one after the other"
    # the calls finished in the reverse order, and the page is the one made serially
    assert normalized(response) == normalized(serial)


def test_the_search_takes_one_searchs_time_not_the_sum(client, as_role, fake_mcrit, monkeypatch):
    """Three searches of 1 s each took 3 s one after the other."""
    as_role("visitor")
    for name in ("search_families", "search_samples", "search_functions"):
        real = getattr(fake_mcrit, name)
        monkeypatch.setattr(fake_mcrit, name, lambda *args, _real=real, **kwargs: time.sleep(1) or _real(*args, **kwargs))

    start = time.perf_counter()
    response = client.get("/explore/search?query=citadel&type=family,sample,function")
    elapsed = time.perf_counter() - start

    assert response.status_code == 200
    # one after the other they took 3 s; the bound leaves a second for the page itself
    assert elapsed < 2, f"three 1 s searches took {elapsed:.2f} s"


# --- failures end in the page they ended in before ---------------------------------------

def test_a_call_the_page_made_still_fails_it_as_before(client, as_role, fake_mcrit, monkeypatch):
    as_role("visitor")
    fail_on(monkeypatch, fake_mcrit, "getMatchesForPicHash", error=requests.exceptions.ConnectionError("refused"))

    response = client.get(f"/explore/functions/{FUNCTION_ID}")

    assert response.status_code == 503
    assert UNREACHABLE in response.get_data(as_text=True)


@pytest.mark.parametrize("path, name, when", [
    ("/", "getQueueData", anything),
    ("/explore/samples", "getQueueData", queue_method("getMatchesForSampleVs")),
    ("/explore/samples/0", "getQueueData", anything),
    ("/explore/search?query=citadel", "search_samples", anything),
], ids=["index", "listing", "sample", "search"])
def test_an_unreachable_backend_in_either_call_is_the_unreachable_page(client, as_role, fake_mcrit, monkeypatch, path, name, when):
    as_role("visitor")
    fail_on(monkeypatch, fake_mcrit, name, when, error=requests.exceptions.ConnectionError("refused"))

    response = client.get(path)

    assert response.status_code == 503
    assert UNREACHABLE in response.get_data(as_text=True)


def test_of_two_failures_the_earlier_call_names_the_page(client, as_role, fake_mcrit, monkeypatch):
    """One after the other, the failed sample lookup ended the page before the PicHash
    lookup was made."""
    as_role("visitor")
    fail_on(monkeypatch, fake_mcrit, "getSampleById", error=McritServerError(500, "sample lookup failed"))
    fail_on(monkeypatch, fake_mcrit, "getMatchesForPicHash", error=requests.exceptions.ConnectionError("refused"))

    response = client.get(f"/explore/functions/{FUNCTION_ID}")

    assert response.status_code == 502
    assert SERVER_FAILED in response.get_data(as_text=True)
    assert "sample lookup failed" in response.get_data(as_text=True)


def test_a_sample_not_found_is_still_the_not_found_page(client, as_role, fake_mcrit, monkeypatch):
    """The PicHash lookup used to be made only once the sample was there, so its
    failure cannot be what the reader is shown."""
    as_role("visitor")
    fail_on(monkeypatch, fake_mcrit, "getSampleById", answer=None)
    fail_on(monkeypatch, fake_mcrit, "getMatchesForPicHash", error=requests.exceptions.ConnectionError("refused"))

    response = client.get(f"/explore/functions/{FUNCTION_ID}")

    assert response.status_code == 404
    assert "did not return the sample of this function" in response.get_data(as_text=True)


def test_a_failed_function_search_still_renders_the_sample_page(client, as_role, fake_mcrit, monkeypatch):
    """The job read used to be made only once the function search had answered."""
    as_role("visitor")
    fail_on(monkeypatch, fake_mcrit, "search_functions", answer=None)
    fail_on(monkeypatch, fake_mcrit, "getQueueData", error=requests.exceptions.ConnectionError("refused"))

    response = client.get("/explore/samples/0")

    assert response.status_code == 200
    assert "the backend did not answer" in response.get_data(as_text=True)


def test_a_failed_first_queue_read_still_renders_the_listing(client, as_role, fake_mcrit, monkeypatch):
    """The second method used to be asked only once the first had answered."""
    as_role("visitor")
    fail_on(monkeypatch, fake_mcrit, "getQueueData", queue_method("getMatchesForSample"), answer=None)
    fail_on(monkeypatch, fake_mcrit, "getQueueData", queue_method("getMatchesForSampleVs"), error=requests.exceptions.ConnectionError("refused"))

    response = client.get("/explore/samples")

    assert response.status_code == 200
    assert "job queue failed" in response.get_data(as_text=True)


def test_a_failed_first_call_does_not_wait_for_the_second(client, as_role, fake_mcrit, monkeypatch):
    """The serial code never made the PicHash lookup once the sample lookup had failed;
    the page does not wait for it now either."""
    as_role("visitor")
    fail_on(monkeypatch, fake_mcrit, "getSampleById", error=requests.exceptions.ConnectionError("refused"))
    release = threading.Event()
    real = fake_mcrit.getMatchesForPicHash
    monkeypatch.setattr(fake_mcrit, "getMatchesForPicHash", lambda *args, **kwargs: release.wait(HOLD) and real(*args, **kwargs))
    try:
        response = client.get(f"/explore/functions/{FUNCTION_ID}")
        assert not release.is_set()
    finally:
        release.set()

    assert response.status_code == 503
