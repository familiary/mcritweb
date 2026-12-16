"""Running a page's independent backend calls at the same time - issue #441.

A page that makes its backend calls one after the other takes their latencies added up.
Where none of the calls needs another's answer, `concurrently` runs them side by side,
so the page takes about the slowest one instead.

The calls run on worker threads, where Flask's `g`, `current_app`, `session` and
`request` do not exist. So a call is a closure over what it needs, worked out before it
is handed over - the client, the search parameters - and it only talks to the backend:
nothing that reads or writes the database, the session or `flash`. Sharing the request's
client between two threads is fine for that: McritClient keeps no state per request,
and the requests.Session underneath sends concurrent GETs through urllib3's thread-safe
connection pool.
"""

import threading
from concurrent.futures import Future, ThreadPoolExecutor

#: How many backend calls one server process runs at once on behalf of its pages. A page
#: never waits for one of these threads: a call still queued when the page reads it runs
#: on the page's own thread instead, so a busy pool costs a page its overlap, never more
#: than running its calls one after the other did.
WORKERS = 8

_pool = None
_pool_lock = threading.Lock()
_worker = threading.local()


def _shared_pool():
    # made on first use rather than at import: a pool made before gunicorn forks its
    # workers would have no threads in them
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="mcrit-call", initializer=_mark_worker)
        return _pool


def _mark_worker():
    _worker.active = True


def _settled(call):
    """A future already holding `call`'s outcome, run on this thread."""
    future = Future()
    try:
        future.set_result(call())
    except Exception as error:
        future.set_exception(error)
    return future


def _reader(future, call):
    def read():
        nonlocal future
        # still queued behind other pages' calls: run it here rather than wait for a thread
        if future.cancel():
            future = _settled(call)
        return future.result()
    return read


def concurrently(*calls):
    """Start the zero-argument `calls` at the same time: the first on this thread, the
    others on the shared pool.

    Answers one reader per call, in order: calling it answers what that call returned,
    or raises what it raised, waiting for that call only. Read each one where the serial
    code made its call, and a failure surfaces exactly where and as it did before - the
    error page it leads to is the same, and a call the serial code would not have reached
    (because an earlier answer was None, say) is not waited for, and its failure is
    dropped with its answer. Such a call may still finish after the request; like every
    backend call, it is bounded by the client's timeout.

    From inside one of the calls they all run on the caller's thread, as a worker waiting
    on the pool it belongs to could wait for ever.
    """
    if getattr(_worker, "active", False) or len(calls) < 2:
        return [_settled(call).result for call in calls]
    pool = _shared_pool()
    later = [pool.submit(call) for call in calls[1:]]
    first = _settled(calls[0])
    return [first.result] + [_reader(future, call) for future, call in zip(later, calls[1:])]
