"""The pages a signed-in browser may fetch before the click that opens them (#388).

A listing links to detail pages whose answers wait on the backend. With these rules,
Chromium starts that request when the pointer rests on a link (`moderate`: about 200 ms
of hover, or the pointer going down), so the page is under way before the click. Other
browsers ignore the script.

Only what is safe to ask for twice and to throw away is listed:

- a detail page of a family, sample, function, job or result, and nothing below one:
  `:id` takes one path segment, so `/data/result/<id>/download` is not matched, nor is
  anything that deletes, which takes a POST anyway, nor any `/analyze/` route, which
  queues a job on a plain GET (`tests/routePolicy.py`);
- without a query string. The job page flashes a message under `?refresh=` and
  `?forward=`, and a sort link writes the sort to the session, so either would set a
  cookie for a page nobody opened. A detail page without parameters reads only.

The paths carry the script root, so a deployment under a prefix matches its own links.
"""

#: Detail pages, as URL patterns relative to the application's root.
PREFETCHED_PATHS = (
    "/explore/families/:id",
    "/explore/samples/:id",
    "/explore/functions/:id",
    "/data/result/:id",
    "/data/jobs/:id",
)


def rules(script_root=""):
    """The rule set, for base.html to write with `|tojson`."""
    patterns = [{"pathname": script_root + path, "search": ""} for path in PREFETCHED_PATHS]
    return {"prefetch": [{"where": {"href_matches": patterns}, "eagerness": "moderate"}]}
