"""How common each function of a sample is in the corpus (issue #450).

A function is counted by its exact PicHash. MCRIT's counts include the sample that asks,
so what the sample page shows is one less: the OTHER samples and families. A function
without a PicHash has no count, which is not the same as zero.

A page of the list costs one `getPicHashCounts` call. Sorting by a count and "only in this
sample" have to hold over the whole sample, so they read every function through the
function search, whose entries carry no disassembly. That happens only when one of the two
is asked for, and for at most WHOLE_SAMPLE_LIMIT functions.
"""

import requests
from flask import current_app

from mcritweb.views.pagination import Pagination
from mcritweb.views.search import search_page

#: the most functions a sort or the filter reads: 30 search requests and 30 count requests
WHOLE_SAMPLE_LIMIT = 30000
#: the most functions mcrit answers in one search page
SEARCH_PAGE_SIZE = 1000
#: a column of the sample's function table -> what it sorts by, for a row (function, count or None)
SORT_KEYS = {
    "function_id": lambda function, count: function.function_id,
    "offset": lambda function, count: function.offset,
    "function_name": lambda function, count: function.function_name or "",
    "num_instructions": lambda function, count: function.num_instructions,
    "num_blocks": lambda function, count: function.num_blocks,
    "other_samples": lambda function, count: count and count["samples"],
    "other_families": lambda function, count: count and count["families"],
}
COUNT_COLUMNS = ("other_samples", "other_families")


class WholeSampleUnavailable(Exception):
    """The whole sample could not be sorted or filtered; the message says why."""


def too_many_functions_message():
    return (f"Sorting and filtering by commonness work on up to {WHOLE_SAMPLE_LIMIT:,} functions. "
            "Search by name or offset to narrow the list down.")


def other_holders(client, functions):
    """{function_id: {"samples": n, "families": n}} of the OTHER samples and families with
    the function's PicHash, without the functions that have no count; None if MCRIT did not
    answer."""
    pichashes = list({function.pichash for function in functions if function.pichash})
    try:
        counts = client.getPicHashCounts(pichashes) if pichashes else {}
    except requests.RequestException as error:
        current_app.logger.warning("MCRIT backend call failed: %r", error)
        return None
    if counts is None:
        return None
    others = {}
    for function in functions:
        count = counts.get(function.pichash) if function.pichash else None
        # the asking sample is among the holders, so none at all is no answer about it
        if count and count["samples"] > 0:
            others[function.function_id] = {"samples": count["samples"] - 1, "families": max(count["families"] - 1, 0)}
    return others


def _all_functions(client, query):
    functions = []
    cursor = None
    while True:
        result = search_page(client, "functions", query, cursor=cursor, is_ascending=True, sort_by="function_id", limit=SEARCH_PAGE_SIZE)
        if result is None:
            raise WholeSampleUnavailable("MCRIT did not return the function list, so it is shown unsorted and unfiltered.")
        functions.extend(result.entries)
        if len(functions) > WHOLE_SAMPLE_LIMIT:
            raise WholeSampleUnavailable(too_many_functions_message())
        cursor = result.cursor["forward"]
        if cursor is None:
            return functions


def whole_sample_page(request, client, query, only_here):
    """One page of all functions matching `query`, sorted and possibly filtered over all of them."""
    functions = _all_functions(client, query)
    sort_by = request.args.get("whole_pagesort")
    if sort_by not in SORT_KEYS:
        sort_by = "function_id"
    counts = None
    if only_here or sort_by in COUNT_COLUMNS:
        counts = other_holders(client, functions)
        if counts is None:
            raise WholeSampleUnavailable("MCRIT did not count the functions, so the list is shown unsorted and unfiltered.")
    num_without_pichash = sum(not function.pichash for function in functions)
    if only_here:
        functions = [function for function in functions if function.function_id in counts and counts[function.function_id]["samples"] == 0]
    num_found = len(functions)
    pagination = Pagination(request, num_found, limit=100, query_param="whole_page", limit_param="whole_limit")
    pagination.sort_by = sort_by
    key = SORT_KEYS[sort_by]
    rows = [(key(function, (counts or {}).get(function.function_id)), function) for function in functions]
    ranked = sorted((row for row in rows if row[0] is not None), key=lambda row: row[0], reverse=not pagination.is_ascending)
    # a function without a count goes last in either direction
    ordered = [function for _, function in ranked] + [function for value, function in rows if value is None]
    page = ordered[pagination.start_index:pagination.start_index + pagination.limit]
    if counts is None:
        counts = other_holders(client, page)
        if counts is None:
            raise WholeSampleUnavailable("MCRIT did not count the functions, so the list is shown unsorted and unfiltered.")
    return {
        "functions": page,
        "counts": counts,
        "pagination": pagination,
        "num_found": num_found,
        "num_without_pichash": num_without_pichash,
    }
