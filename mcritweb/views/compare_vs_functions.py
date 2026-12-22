"""What the 1-vs-1 result page says beyond the matched pairs (issue #451).

Everything here is worked out from the unfiltered job result: `function_matches`, never
the `filtered_` lists, so that neither the page's filters nor a user's saved ones can turn
a matched function into one "without a counterpart".

The function lists come from the function search rather than `getFunctionsBySampleId`,
whose entries carry every function's disassembly. It answers a page at a time, and only
the page view that was asked for the lists pays for it.
"""

from flask import url_for
from mcrit.config.MinHashConfig import MinHashConfig
from mcrit.storage.FunctionEntry import FunctionEntry

from mcritweb.backend_errors import with_server_errors
from mcritweb.views.pagination import Pagination, request_args_for_link_building
from mcritweb.views.result_sorting import UNMATCHED_FUNCTION_SORT_KEYS, sorted_page

#: the most functions mcrit answers in one search page
SEARCH_PAGE_SIZE = 1000


def pair_counts(matching_result):
    """The matched function pairs of the two samples, by how alike they are.

    `identical` share a PicHash. `changed` matched by MinHash with a score below 100.
    `same_minhash` scored 100 by MinHash without sharing a PicHash, which is neither.
    """
    other_id = matching_result.other_sample_entry.sample_id
    counts = {"identical": 0, "changed": 0, "same_minhash": 0}
    for match in matching_result.function_matches:
        if match.matched_sample_id != other_id:
            continue
        if match.match_is_pichash:
            counts["identical"] += 1
        elif match.matched_score < 100:
            counts["changed"] += 1
        else:
            counts["same_minhash"] += 1
    return counts


def matching_settings(matching_result, params):
    """The thresholds the job matched with.

    A report made before mcrit recorded them (#217 there) leaves the job's own
    parameters, and behind those mcrit's defaults.
    """
    applied = (matching_result.matching_info or {}).get("applied") or {}
    defaults = MinHashConfig()
    settings = {}
    for name, default in (
        ("minhash_threshold", defaults.MINHASH_MATCHING_THRESHOLD),
        ("pichash_size", defaults.PICHASH_SIZE),
        ("band_matches_required", defaults.BAND_MATCHES_REQUIRED),
    ):
        value = applied.get(name)
        if value is None:
            value = (params or {}).get(name)
        settings[name] = default if value is None else value
    settings["is_recorded"] = bool(applied)
    return settings


def was_comparable(function_entry, settings):
    """Whether the job had anything to match this function by.

    A function without a MinHash (too small for one, or not hashed yet) can only be
    matched by PicHash, and only from `pichash_size` instructions up.
    """
    if function_entry.minhash and settings["band_matches_required"] > 0:
        return True
    return bool(function_entry.pichash) and function_entry.num_instructions >= settings["pichash_size"]


def sample_functions(client, sample_id):
    """Every function of a sample, without disassembly; None if mcrit did not answer."""
    functions = []
    cursor = None
    while True:
        result = with_server_errors(client).search_functions(
            f"sample_id:{sample_id}", cursor=cursor, sort_by="function_id", limit=SEARCH_PAGE_SIZE
        )
        if result is None:
            return None
        functions.extend(FunctionEntry.fromDict(entry) for entry in result["search_results"].values())
        cursor = result["cursor"]["forward"]
        if cursor is None:
            return functions


def unmatched_rows(function_entries, matched_ids, settings):
    """The functions not in `matched_ids`, as table rows in offset order."""
    return [
        {
            "function_id": entry.function_id,
            "offset": entry.offset,
            "function_name": entry.function_name or "",
            "num_instructions": entry.num_instructions,
            "num_blocks": entry.num_blocks,
            "num_bytes": entry.binweight,
            "is_comparable": was_comparable(entry, settings),
        }
        for entry in sorted(function_entries, key=lambda entry: entry.offset)
        if entry.function_id not in matched_ids
    ]


def one_side(request, client, matching_result, sample_entry, matched_ids, settings, prefix):
    """One of the "Only in ..." tables: its page of rows, or why there is none."""
    sample_id = sample_entry.sample_id
    if matching_result.reference_sample_entry.sample_id == matching_result.other_sample_entry.sample_id:
        return {"reason": "Both sides are the same sample, and MCRIT leaves a sample's matches against itself out of the result."}
    # a queried file has negative ids and is no part of the collection
    if sample_id < 0:
        return {"reason": "This side is a query, which has no function list to compare with."}
    if with_server_errors(client).getSampleById(sample_id) is None:
        return {"reason": "This sample is no longer in the collection, so its functions cannot be listed."}
    function_entries = sample_functions(client, sample_id)
    if function_entries is None:
        return {"reason": "MCRIT did not return the function list of this sample."}
    # subtracting from a list that has since been replaced would report matched code as missing
    if not matched_ids <= {entry.function_id for entry in function_entries}:
        return {"reason": "The functions of this sample have changed since the job ran. Run the comparison again to list them."}
    rows = unmatched_rows(function_entries, matched_ids, settings)
    # the parameters end in "p", "l", "psort" and "pasc", like those of the other result tables
    pagination = Pagination(request, len(rows), limit=25, query_param=f"{prefix}p", limit_param=f"{prefix}l")
    page = sorted_page(
        pagination, UNMATCHED_FUNCTION_SORT_KEYS, matching_result,
        all_rows=lambda: rows,
        page_rows=lambda: rows[pagination.start_index:pagination.start_index + pagination.limit],
    )
    return {
        "reason": None,
        "rows": page,
        "pagination": pagination,
        "num_functions": len(function_entries),
        "num_not_comparable": sum(not row["is_comparable"] for row in rows),
    }


def compare_vs_context(request, client, matching_result, params):
    """What `table/unmatched_functions.html` renders.

    The pair counts come with the result. The lists cost backend calls, so they are only
    made for `?unmatched=show`.
    """
    settings = matching_settings(matching_result, params)
    sample_a = matching_result.reference_sample_entry
    sample_b = matching_result.other_sample_entry
    context = {
        "counts": pair_counts(matching_result),
        "settings": settings,
        "architectures_differ": bool(sample_a.architecture and sample_b.architecture and sample_a.architecture != sample_b.architecture),
        "sides": None,
    }
    if request.args.get("unmatched") != "show":
        args = dict(request_args_for_link_building(request), unmatched="show")
        context["show_url"] = url_for(request.endpoint, _anchor="unmatched", **args)
        return context
    matches = [match for match in matching_result.function_matches if match.matched_sample_id == sample_b.sample_id]
    context["sides"] = [
        ("A", sample_a, one_side(request, client, matching_result, sample_a, {match.function_id for match in matches}, settings, "oa")),
        ("B", sample_b, one_side(request, client, matching_result, sample_b, {match.matched_function_id for match in matches}, settings, "ob")),
    ]
    return context
