import functools
import json
import re
import time

import requests
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from mcrit.client.McritClient import McritServerError
from mcrit.queue.JobCollection import JobCollection
from mcrit.storage.FamilyEntry import FamilyEntry
from mcrit.storage.SampleEntry import SampleEntry

import mcritweb.views.cfg_explorer_detector as cfg_explorer_detector
from mcritweb.autocomplete import autocomplete_items
from mcritweb.backend_errors import BACKEND_FAILURES, require_result, with_server_errors
from mcritweb.statistics import statistics_page
from mcritweb.views.authentication import contributor_required, visitor_required
from mcritweb.views.client import backend_version, get_client, get_sample_entries, remember_samples
from mcritweb.views.cursor_pagination import CursorPagination
from mcritweb.views.data import JOB_ID_PATTERN
from mcritweb.views.functiondiff import get_combined_dot_graph
from mcritweb.views.memo import app_memo
from mcritweb.views.pagination import request_args_for_link_building
from mcritweb.views.search import search_page
from mcritweb.views.utility import describable_jobs, get_server_url, get_user_column_setup, mcrit_server_required

bp = Blueprint('explore', __name__, url_prefix='/explore')

#: what `?type=` may name on the search page. The page defaults to all three when the
#: parameter is absent, and anything else in it is a hand-written URL rather than
#: something the form can produce.
SEARCHABLE_TYPES = ("family", "sample", "function")


# Row decorations for the two exact hits mcrit reports alongside a search (#53, #56). See
# templates/table/row_decoration.html for the shape; the variant names a Bootstrap
# badge colour, which is why it is a name and not a class.
ID_MATCH_DECORATION = {"badges": [{"text": "ID match", "variant": "success"}]}
SHA_MATCH_DECORATION = {"badges": [{"text": "SHA256 match", "variant": "success"}]}


def exact_match_decorations(results, id_field):
    """The row decorations for the records the backend answered as an exact hit on an
    identifier, keyed by the id the table macro renders.

    `id_match` and `sha_match` arrive beside the page's entries, and once they are folded
    into the same table a row that is there because the query *was* its id reads as an
    ordinary text hit. The row macros badge the ones named here, through the row
    decoration convention of issue #53. See issue #56.
    """
    decorations = {}
    # `is None`, not `not results`: a SearchPage is as long as its text hits, so the
    # page that found nothing but the exact id is falsy - and that is the page the
    # badge is for
    if results is None:
        return decorations
    # sha first, so the id wins if one record somehow came back as both - which is also
    # the order the samples view folds them in
    for key, decoration in (("sha_match", SHA_MATCH_DECORATION), ("id_match", ID_MATCH_DECORATION)):
        match = getattr(results, key)
        if match is not None:
            decorations[getattr(match, id_field)] = decoration
    return decorations


def exact_matches_to_prepend(results, pagination):
    """The exact identifier hits that belong at the top of *this* page: the first
    page's, and none at all on any page after it.

    mcrit derives `id_match` (and `sha_match`) from the search term alone, before the
    cursor is applied, and attaches them to every page it answers - in
    `MinHashIndex.getFamilySearchResults` and its two siblings the lookup runs at the
    top of the method and the assignment happens after `_getSearchResultTemplate` has
    already windowed the text hits, so the value is cursor-independent. Prepending it
    unconditionally therefore repeated one row, exact-match badge and all, on page 2,
    3, 4 ... of a listing.

    First page only, rather than de-duplicating: a view renders a single page and has
    no memory of the ones before it, so there is nothing here to de-duplicate against
    - the check would have to live in the browser or in a session. And the placement
    only means anything on the first page anyway: "the record you named, at the top"
    is a statement about the top of the listing, not about the top of whichever page
    the reader happened to walk to.

    The prepended row is over and above `limit`, so a first page can carry limit+1
    rows. Dropping a text hit to make room would hide that hit for good: mcrit builds
    the forward cursor from the last entry it returned (`_getSearchResultTemplate`),
    so the next page resumes *after* the row we dropped rather than at it. Issue #56
    is about a listing hiding a record that exists; trading one hidden record for
    another would be no fix. The exact hit is an answer to the query rather than a
    member of the paged result set, so it sits outside the page budget.

    All four places that list search results use this: the three listings and the
    three tables of /explore/search.
    """
    if results is None or not pagination.is_first_page:
        return []
    # sha first, so the id wins if one record came back as both - the order the
    # samples view has always folded them in, and the order exact_match_marks uses
    return [match for match in (results.sha_match, results.id_match) if match is not None]

#: A search term that is exactly a SHA-256. Its own case, because a person pasting one
#: is asking "is this sample in the collection?" and deserves that answer. See #79.
SHA256_PATTERN = re.compile(r"[a-fA-F0-9]{64}")


def flash_search_failed(query, collection):
    """Report a search the backend did not answer.

    `search_*` returns None only when the call itself failed - a search that matched
    nothing is a well-formed result with no rows, and the pages say so themselves
    (issue #54). So this is an error about the backend, and wording it as "no results"
    would send the reader looking for the wrong thing. Issue #79.
    """
    # the family page composes its own query ("family_id:3 <what the user typed>") and
    # passes only the typed half, so no message quotes MCRIT's query syntax back at
    # someone who never wrote it. That leaves the empty case, which needs no quoting.
    subject = f" for '{query}'" if query else ""
    flash(
        f"Could not search MCRIT's {collection}{subject} - the backend did not answer. "
        "It may be unreachable, or unable to handle this search term; check the server "
        "settings and the backend's log.",
        category="error",
    )


def sha256_second_opinion(sha256):
    """Ask the backend directly about one hash. Returns a SampleEntry, "absent", or None.

    `getSampleBySha256` in its ordinary mode cannot answer this question. Its return
    passes through `handle_response`, which maps 400/404/410 and 500/501 to None alike
    and falls through to None for every status it does not enumerate - 401, 403, 502,
    503. So a plain None means "not in the collection, or the call failed, and I cannot
    tell you which". Reporting that as absence would state as fact something we do not
    know, and would replace a backend-failure notice with a reassuring one - the exact
    error issue #79 is about, pointed the other way.

    Raw mode returns the response instead, so the status can be read. Only 404 is
    absence; anything else is a second failure and gets the generic message.
    """
    response = get_client(raw_responses=True).getSampleBySha256(sha256)
    if response.status_code == 404:
        return "absent"
    if response.status_code in (200, 202):
        payload = response.json()
        if payload.get("status") == "successful" and payload.get("data") is not None:
            return SampleEntry.fromDict(payload["data"])
    return None


def flash_sample_search_failed(client, query):
    """As above, but a SHA-256 can get a real answer rather than an apology.

    That is what issue #79 asks for: someone pastes a hash to find out whether the
    sample is known, and "search failed" tells them nothing. `getSampleBySha256` is a
    different endpoint from the search, so it can still answer when the search could
    not. One extra round-trip, only on a path that has already failed - and only when
    it can answer definitively, see sha256_second_opinion.
    """
    if SHA256_PATTERN.fullmatch(query or ""):
        try:
            # samples store their hash lowercase (it is an SMDA hexdigest) and the
            # backend's lookup is an exact match - `find_one({"sha256": ...})` - so an
            # uppercase paste would come back 404 and be reported as absence. The
            # message still quotes what the reader typed.
            answer = sha256_second_opinion(query.lower())
        except Exception:
            # the lookup is a best-effort second opinion; if it fails too, the generic
            # message below is still true
            current_app.logger.exception("SHA-256 lookup failed after a failed sample search")
        else:
            if answer == "absent":
                flash(f"No sample with SHA-256 {query} is in the collection.", category="info")
                return
            if answer is not None:
                flash(
                    f"Could not search MCRIT's samples for '{query}' - the backend did not "
                    f"answer. A sample with that SHA-256 does exist, as sample {answer.sample_id}.",
                    category="error",
                )
                return
            # answer is None: the direct lookup failed too, so nothing is known about
            # this hash. Fall through to the generic message rather than inventing one.
    flash_search_failed(query, "samples")


#: The queue methods a sample listing can show. `table/sample_row.html` asks the
#: collection for `matching_only=True` and for `method="getMatchesForSample"`, and
#: `Job.has_sample_id` answers only for the methods that carry a sample id as an
#: argument - so of the matching methods even `combineMatchesToCross` never reaches a
#: row. Everything else in the queue used to be fetched, deserialised into a `Job` and
#: dropped again on every listing view. mcrit's `/jobs` takes one method per request
#: and applies it as a mongo query *before* start/limit, so naming them costs two
#: requests and leaves submissions, minhashing and block jobs on the server. See #77.
SAMPLE_ROW_JOB_METHODS = ("getMatchesForSample", "getMatchesForSampleVs")

#: How many names `family_names` offers a type-ahead. The widget shows five of them;
#: the slack is there so a prefix with near-duplicates still reaches five.
FAMILY_NAME_SUGGESTIONS = 10

#: What `/explore/search` searches when the caller named nothing. See `search()`.
DEFAULT_SEARCH_TYPES = ["family", "sample"]


def sample_row_job_collection(client, samples):
    """The jobs a sample listing annotates its rows with.

    Each request names the page's sample ids, and mcrit selects the jobs whose first
    argument is one of them in its query, so what comes back scales with the jobs of
    the samples on the page rather than with the installation's whole matching history.
    `filterToSampleIds` is what makes the result exact: it keeps only jobs whose own
    `sample_id` - their first argument - is on the page, which is the same set the row
    macro would have found in a collection built from the whole queue. It also keeps a
    backend that does not know `sample_ids` correct: that one ignores the parameter and
    answers the whole method, as it did before. An empty page has nothing to annotate,
    so it asks the backend for nothing.

    A failed queue read used to take the whole page down (`JobCollection(None)`), so
    say what was lost and render the rows without their annotations instead.

    All or nothing across the two requests. Keeping the half that answered would
    render badges that count some of a sample's matching jobs and not others, and the
    "Last 1:N Job" link comes from only one of the two methods - so a partial result
    is not a smaller true answer, it is a wrong one, shown with no indication that it
    is wrong. An empty collection at least matches what the message says.

    Concatenating the per-method answers would leave the result newest-first only
    *within* a method, so the merge is sorted back into one order. `Job.number` is the
    queue's own submission counter - `MongoQueue.put` takes it from a mongo counter,
    `LocalQueue.put` from an instance one - so descending `number` is the newest-first
    order an unqualified `getQueueData()` answered in. A job old enough to predate the
    counter carries no number, which `Job.number` reports as -1; those sort last, as
    the oldest, and python's stable sort leaves them in the order the backend listed
    them.

    Neither read takes a `limit`: the badge counts all of a sample's matching jobs, so
    the newest N would undercount it. The page's sample ids bound them instead.
    """
    if not samples:
        return JobCollection([])
    sample_ids = [sample.sample_id for sample in samples]
    jobs = []
    for method in SAMPLE_ROW_JOB_METHODS:
        jobs_for_method = client.getQueueData(method=method, sample_ids=sample_ids)
        if jobs_for_method is None:
            flash("Ups, reading MCRIT's job queue failed - rows are shown without their job annotations.", category="error")
            return JobCollection([])
        jobs.extend(jobs_for_method)
    jobs.sort(key=lambda job: job.number if isinstance(job.number, int) else -1, reverse=True)
    # filterToSampleIds reads each job's sample_id, which mcrit rebuilds from the payload
    # and raises on for one it cannot read - so a single such job would take the whole
    # listing down rather than its own annotation (#51)
    job_collection = JobCollection(describable_jobs(jobs))
    job_collection.filterToSampleIds(sample_ids)
    return job_collection


##############################################################
### Unfiltered Collections: Families, Samples, Function
##############################################################

#: How long a modify request waits for its change to become visible, and how often it
#: looks. See await_modification. Issue #189.
MODIFICATION_TIMEOUT = 0.3
MODIFICATION_POLL_INTERVAL = 0.05


def await_modification(description, is_applied):
    """Wait until `is_applied()` holds, for at most MODIFICATION_TIMEOUT seconds.

    mcrit queues modifySample and modifyFamily as worker jobs and answers before they
    have run, with no job id to follow (`SampleResource.on_put`, `FamilyResource.on_put`),
    so the only way to know the change has landed is to read it back. A read that fails
    counts as not confirmed: the modification has been sent by then, and a failed check
    is no reason to answer with an error page.

    Returns whether the change was seen.
    """
    deadline = time.monotonic() + MODIFICATION_TIMEOUT
    while True:
        try:
            if is_applied():
                return True
        except requests.RequestException:
            current_app.logger.warning("Could not read back the modification of %s to confirm it.", description, exc_info=True)
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(MODIFICATION_POLL_INTERVAL, remaining))


def flash_modification(kind, sent, is_applied, client, entry_id, **requested):
    """Tell the user what became of a modification: not accepted, applied, or unconfirmed.

    `sent` is what the client answered for the request - None for anything but a 200/202.
    `is_applied(client, entry_id, **requested)` is the check that confirms it.
    """
    if sent is None:
        flash(f"MCRIT did not accept the {kind} modification.", category="error")
    elif await_modification(f"{kind} {entry_id}", functools.partial(is_applied, client, entry_id, **requested)):
        flash(f"{kind.capitalize()} modified.", category="success")
    else:
        flash(f"The {kind} modification was sent, but MCRIT has not confirmed it yet - reload in a moment to check.", category="info")


def is_sample_modified(client, sample_id, family_name=None, version=None, is_library=None):
    """Whether the sample shows every value that was asked for (None: not asked for)."""
    sample = client.getSampleById(sample_id)
    if sample is None:
        return False
    requested = {"family": family_name, "version": version, "is_library": is_library}
    return all(getattr(sample, field) == value for field, value in requested.items() if value is not None)


def family_read_back(family_id):
    """Read one family back. Returns a FamilyEntry, "absent", or None if the read failed.

    As with `sha256_second_opinion`: `getFamily` in its ordinary mode maps a 404 and a
    500 to the same None, and raw mode returns the response so the status can be read.
    """
    response = get_client(raw_responses=True).getFamily(family_id, with_samples=False)
    if response.status_code == 404:
        return "absent"
    if response.status_code in (200, 202):
        payload = response.json()
        if payload.get("status") == "successful" and payload.get("data") is not None:
            return FamilyEntry.fromDict(payload["data"])
    return None


def is_family_modified(client, family_id, family_name=None, is_library=None):
    """Whether the family shows the modification, following `MongoDbStorage.modifyFamily`.

    A rename moves the samples to the family carrying the new name - a new one, or an
    existing one they merge into - and deletes this family's row. Family 0 is the
    exception: its row stays, keeping its name, with its counters zeroed. is_library
    is written by the same job before the rename, so a finished rename implies it.

    is_library alone sets num_library_samples to num_samples, so a family without
    samples reads as not a library whatever was asked for.

    A rename is confirmed by the row being gone, so it is read back in raw mode: only
    a 404 is a deleted row. The ordinary getFamily answers None for a failed read as
    well, and taking that for a finished rename would report one that never landed.
    """
    if family_name is not None:
        family = family_read_back(family_id)
        if family == "absent":
            return True
        return family is not None and family_id == 0 and family.num_samples == 0
    family = client.getFamily(family_id, with_samples=False)
    if family is None:
        return False
    return family.is_library == (is_library and family.num_samples > 0)


@bp.route('/modifyFamily', methods=['POST'])
@contributor_required
@mcrit_server_required
def modifyFamily():
    if request.method=='POST':
        data = request.data
        data = data.decode("utf-8")
        if not request.form.to_dict(flat=False):
            # returning None from a view is a TypeError inside Flask, so an empty
            # form submission answered with a 500 rather than saying what was wrong
            flash("Nothing to change - the form arrived empty.", category="error")
            return redirect(url_for('explore.families'))
        client = get_client()
        family_id = request.form.get("family_id", None)
        if family_id is None: 
            flash("No valid family_id received.", category="error")
            return redirect(url_for('explore.families'))
        family_entry = None
        try:
            family_id = int(family_id)
            family_entry = with_server_errors(client).getFamily(family_id)
            if family_entry is None:
                raise ValueError
        except BACKEND_FAILURES:
            # a backend that failed says nothing about the id; its own page says what happened
            raise
        except Exception:
            flash("No valid family_id received.", category="error")
            return redirect(url_for('explore.families'))
        # check if we want ot keep samples
        is_family_keeping_samples = True if request.form.get("family_keeping_samples", None) is not None else False
        is_family_delete = True if request.form.get("family_delete", None) is not None else False
        # delete family
        if is_family_delete:
            job_id = require_result(with_server_errors(client).deleteFamily(family_id, keep_samples=is_family_keeping_samples), "a job for the family deletion")
            flash("Job to delete family was scheduled.", category="info")
            return redirect(url_for('data.job_by_id', job_id=job_id, refresh=5))
        # check if sample_entry should be modified
        new_family_name = request.form.get("family_new_name", None)
        new_is_library = True if request.form.get("family_is_library", None) is not None else False
        if new_family_name is None or new_family_name == family_entry.family:
            new_family_name = None
        if new_is_library is None or new_is_library == family_entry.is_library:
            new_is_library = None
        if any([item is not None for item in [new_family_name, new_is_library]]):
            sent = client.modifyFamily(family_id, family_name=new_family_name, is_library=new_is_library)
            flash_modification("family", sent, is_family_modified, client, family_id,
                               family_name=new_family_name, is_library=new_is_library)
        else:
            flash("Nothing to change.", category="info")
    return redirect(url_for('explore.families'))

@bp.route('/familyNames')
@visitor_required
@mcrit_server_required
def family_names():
    """Names for the family type-ahead, as JSON: the edit modals and, since #192, the
    family field of the submit form and of the drop overlay.

    Every page carrying one of those modals used to embed the complete list of family
    names in its source. mcrit answers `getFamilies()` with one storage lookup per
    family (`MinHashIndex.getFamilies`), so a listing paid for the whole family table
    on every view whether or not anyone opened a modal, and the cost grew with the
    corpus. A prefix needs a handful of names, and `search_families` is the bounded way
    to ask for them. Visitors already read every family name off `/explore/families`,
    so this exposes nothing new. See issue #77.

    A backend that cannot answer costs the suggestions, not the modal - the field is a
    free-text input and stays usable without them.

    Answers `{label, value}` pairs rather than bare names, escaped by
    `mcritweb.autocomplete.autocomplete_items`. This is the only way family names reach
    the type-ahead, and the vendored autocomplete.js renders every suggestion through
    innerHTML, so escaping here is what keeps a family name from executing (#168).
    `jsonify` protects the transport, not the sink.
    """
    query = request.args.get('q', "")
    client = get_client()
    results = search_page(client, "families", query, limit=FAMILY_NAME_SUGGESTIONS)
    if results is None:
        return {"suggestions": []}
    names = [entry.family_name for entry in results.entries]
    return {"suggestions": autocomplete_items(names)}


@bp.route('/families')
@visitor_required
@mcrit_server_required
def families():
    family_id = request.args.get('family_id')
    if family_id is not None:
        return redirect(url_for('explore.family_by_id', family_id=family_id, p=request.args.get('p')))
    query = request.args.get('query', "")
    client = get_client()
    families = []
    row_decorations = {}
    pagination = CursorPagination(request, default_sort="family_id", limit=25, sort_memory="family")
    results = search_page(client, "families", query, **pagination.getSearchParams(), limit=pagination.limit)
    pagination.read_cursor_from_result(results)
    if results is None:
        flash_search_failed(query, "families")
    else:
        # the exact-id hit arrives beside the text results, not among them, and this
        # page used to read only the latter - so searching a family page for an id
        # rendered "No families available" for a family that exists, while the search
        # page found it. It is answered with every page, so it is prepended to the
        # first one only - see exact_matches_to_prepend. Issue #56.
        by_id = {}
        for entry in exact_matches_to_prepend(results, pagination):
            by_id[entry.family_id] = entry
        for entry in results.entries:
            # the id match can also come back as a text hit; keep its position, not a copy
            by_id.setdefault(entry.family_id, entry)
        families = list(by_id.values())
        row_decorations = exact_match_decorations(results, 'family_id')
    user_column_setup = get_user_column_setup("family_table")
    return render_template("families.html", families=families, pagination=pagination, query=query, user_column_setup=user_column_setup, row_decorations=row_decorations)

@bp.route('/modifySample', methods=['POST'])
@contributor_required
@mcrit_server_required
def modifySample():
    if request.method=='POST':
        data = request.data
        data = data.decode("utf-8")
        if not request.form.to_dict(flat=False):
            flash("Nothing to change - the form arrived empty.", category="error")
            return redirect(url_for('explore.samples'))
        client = get_client()
        sample_id = request.form.get("sample_id", None)
        redirection_job_id = request.form.get("redirection_job_id", None)
        if redirection_job_id is not None and (
                not JOB_ID_PATTERN.fullmatch(redirection_job_id) or client.getJobData(redirection_job_id.lower()) is None):
            flash("Trying to redirect from invalid job_Id.", category="error")
            return redirect(url_for('explore.samples'))
        sample_entry = None
        if sample_id is None: 
            flash("No valid sample_id received.", category="error")
            return redirect(url_for('explore.samples'))
        sample_entry = None
        try:
            sample_id = int(sample_id)
            sample_entry = with_server_errors(client).getSampleById(sample_id)
            if sample_entry is None:
                raise ValueError
        except BACKEND_FAILURES:
            # a backend that failed says nothing about the id; its own page says what happened
            raise
        except Exception:
            flash("No valid sample_id received.", category="error")
            return redirect(url_for('explore.samples'))
        is_sample_delete = True if request.form.get("sample_delete", None) is not None else False
        # delete sample
        if is_sample_delete:
            job_id = require_result(with_server_errors(client).deleteSample(sample_id), "a job for the sample deletion")
            flash("Job to delete sample was scheduled.", category="info")
            return redirect(url_for('data.job_by_id', job_id=job_id, refresh=5))
        # check if sample_entry should be modified
        new_family_name = request.form.get("sample_family_name", None)
        new_version = request.form.get("sample_version", None)
        new_is_library = True if request.form.get("sample_is_library", None) is not None else False
        if new_family_name is None or new_family_name == sample_entry.family:
            new_family_name = None
        if new_version is None or new_version == sample_entry.version:
            new_version = None
        if new_is_library is None or new_is_library == sample_entry.is_library:
            new_is_library = None
        if any([item is not None for item in [new_family_name, new_version, new_is_library]]):
            sent = client.modifySample(sample_id, family_name=new_family_name, version=new_version, is_library=new_is_library)
            flash_modification("sample", sent, is_sample_modified, client, sample_id,
                               family_name=new_family_name, version=new_version, is_library=new_is_library)
        else:
            flash("Nothing to change.", category="info")
        if redirection_job_id:
            return redirect(url_for('data.result', job_id=redirection_job_id))
    return redirect(url_for('explore.samples'))


@bp.route('/samples')
@visitor_required
@mcrit_server_required
def samples():
    sample_id = request.args.get('sample_id')
    if sample_id is not None:
        return redirect(url_for('explore.sample_by_id', sample_id=sample_id, p=request.args.get('p')))

    query = request.args.get('query', "")
    client = get_client()
    samples = []
    row_decorations = {}
    pagination = CursorPagination(request, default_sort="sample_id", limit=25, sort_memory="sample")
    results = search_page(client, "samples", query, **pagination.getSearchParams(), limit=pagination.limit)
    pagination.read_cursor_from_result(results)
    if results is None:
        flash_sample_search_failed(client, query)
    else:
        # as in families above: the exact id, and for samples the exact sha256, arrive
        # beside the text results rather than among them, and belong to the first page
        # only. See issue #56.
        by_id = {}
        for entry in exact_matches_to_prepend(results, pagination):
            by_id[entry.sample_id] = entry
        for entry in results.entries:
            by_id.setdefault(entry.sample_id, entry)
        samples = list(by_id.values())
        row_decorations = exact_match_decorations(results, 'sample_id')

    job_collection = sample_row_job_collection(client, samples)

    user_column_setup = get_user_column_setup("samples_table")
    return render_template("samples.html", samples=samples, job_collection=job_collection, pagination=pagination, query=query, user_column_setup=user_column_setup, row_decorations=row_decorations)


@bp.route('/functions')
@visitor_required
@mcrit_server_required
def functions():
    function_id = request.args.get('function_id')
    if function_id is not None:
        return redirect(url_for('explore.function_by_id', function_id=function_id, p=request.args.get('p')))
    query = request.args.get('query', "")
    client = get_client()
    functions = []
    row_decorations = {}
    pagination = CursorPagination(request, default_sort="function_id", limit=25, sort_memory="function")
    results = search_page(client, "functions", query, **pagination.getSearchParams(), limit=pagination.limit)
    pagination.read_cursor_from_result(results)
    if results is None:
        flash_search_failed(query, "functions")
    else:
        # as in families and samples above: keyed by id, so an exact hit that is also
        # a text hit is one row (issue #56) - and entry objects, as explore.search
        # hands the same macro (issue #64). This page used to hand function_table raw
        # dicts off the wire: invisible only because Jinja falls back from attribute to
        # item lookup and the keys happen to equal the attribute names. A renamed key,
        # or any derived property, would break this page while leaving the search page
        # working. `search_page` deserialises every value, so neither page can.
        by_id = {}
        for entry in exact_matches_to_prepend(results, pagination):
            by_id[entry.function_id] = entry
        for entry in results.entries:
            by_id.setdefault(entry.function_id, entry)
        functions = list(by_id.values())
        row_decorations = exact_match_decorations(results, 'function_id')
    user_column_setup = get_user_column_setup("functions_table")
    return render_template("functions.html", functions=functions, pagination=pagination, query=query, user_column_setup=user_column_setup, row_decorations=row_decorations)

##############################################################
### Single Entries: Families, Samples, Function
##############################################################

@bp.route('/families/<int:family_id>')
@visitor_required
@mcrit_server_required
def family_by_id(family_id):
    client = get_client()
    family_info = with_server_errors(client).getFamily(family_id, with_samples=False)
    if family_info:
        original_query = request.args.get('query', "")
        query = f"family_id:{family_id} {original_query}"
        client = get_client()
        samples = []
        pagination = CursorPagination(request, default_sort="sample_id", limit=25, sort_memory="sample")
        results = search_page(client, "samples", query, **pagination.getSearchParams(), limit=pagination.limit)
        pagination.read_cursor_from_result(results)
        if results is None:
            # original_query, not query: the latter carries the family_id: prefix this
            # view added, and quoting it back reads as though the user typed it
            flash_sample_search_failed(client, original_query)
        else:
            samples = results.entries
        job_collection = sample_row_job_collection(client, samples)
        user_column_setup = get_user_column_setup("samples_table")
        return render_template("single_family.html", family=family_info, samples=samples, job_collection=job_collection, pagination=pagination, query=original_query, user_column_setup=user_column_setup)
    else:
        flash("The given Family ID doesn't exist", category='error')
        return redirect(url_for('explore.families'))


# On a sample's page a function is looked up by its name or its offset. A typed name
# already works, as a bare term matches function names; a bare hex number was matched
# against names too and found nothing, so it is taken as the offset it is.
SAMPLE_OFFSET_TERM = re.compile(r"0[xX][0-9a-fA-F]+")


def sample_function_query(sample_id, typed):
    if SAMPLE_OFFSET_TERM.fullmatch(typed.strip()):
        typed = f"offset:{typed.strip()}"
    return f"sample_id:{sample_id} {typed}"


@bp.route('/samples/<int(signed=True):sample_id>')
@visitor_required
@mcrit_server_required
def sample_by_id(sample_id):
    client = get_client()
    sample_entry = with_server_errors(client).getSampleById(sample_id)
    if sample_entry:
        if sample_id < 0:
            return render_template("single_query_sample.html", entry=sample_entry)
        original_query = request.args.get('query', "")
        query = sample_function_query(sample_id, original_query)
        functions = []
        # bound up front: the job table below is read outside the branch that fills it,
        # and a failed function search left the name undefined - a 500 on the page that
        # was meant to report the failure. A failed queue read is the same story one
        # level down, since `JobCollection(None)` is only a TypeError waiting to happen.
        job_collection = JobCollection([])
        pagination = CursorPagination(request, default_sort="function_id", limit=100, sort_memory="function")
        results = search_page(client, "functions", query, **pagination.getSearchParams(), limit=pagination.limit)
        pagination.read_cursor_from_result(results)
        if results is None:
            flash_search_failed(query, "functions")
        else:
            # `McritClient.getQueueData` only forwards a `filter` that is a str, so
            # this used to be dropped on the floor and the whole queue came back. The
            # server matches it as a substring of the job's `method(args...)` string
            # *after* paging (`QueueRemoteCalls.getQueueData`), which is unusable with
            # a `limit` - but there is none here, and every job whose own `sample_id`
            # is this one renders that id into its parameters, so the narrowed set is
            # a superset of what `filterToSampleIds` keeps below. See #77.
            jobs = client.getQueueData(filter=str(sample_id))
            if jobs is None:
                # the backend tests `filter` against every job's rendered parameters, so a
                # single job whose payload cannot be read fails the whole narrowed request.
                # The unfiltered queue renders nothing and survives it; narrowed here
                # instead, that job costs only itself (#51). Slower, so only taken when the
                # narrow request has already failed.
                jobs = client.getQueueData()
            if jobs is None:
                flash("Ups, reading MCRIT's job queue failed - this sample's jobs are not shown.", category="error")
            else:
                # a job whose payload cannot be read raises on the sample_id this filters by
                job_collection = JobCollection(describable_jobs(jobs))
                job_collection.filterToSampleIds([sample_id])
            functions = results.entries
        # every job listed here names this sample, which the page already holds
        remember_samples([sample_entry])
        samples_by_id = get_sample_entries(sid for job in job_collection.getJobs() for sid in job.sample_ids or [])
        user_column_setup = get_user_column_setup("functions_table")
        return render_template("single_sample.html", entry=sample_entry, functions=functions, pagination=pagination, query=original_query, samples=samples_by_id, job_collection=job_collection, user_column_setup=user_column_setup)
    else:
        flash("The given Sample ID doesn't exist", category='error')
        return redirect(url_for('explore.samples'))


#: what the backend accepts as a function name (FunctionResource.on_put): printable ASCII, empty clears the name
FUNCTION_NAME_PATTERN = re.compile(r"^[ -~]{0,256}$")


#: the first mcrit release with PUT /functions/{id} and McritClient.modifyFunction; an
#: older backend cannot rename, whatever the installed McritClient offers
FIRST_MCRIT_WITH_FUNCTION_RENAME = (1, 10, 0)


def _version_tuple(version):
    try:
        return tuple(int(part) for part in str(version).split("-")[0].split(".")[:3])
    except (TypeError, ValueError):
        return None


def can_modify_functions(client):
    """Renaming a function needs McritClient.modifyFunction and a backend that serves
    PUT /functions/{id}; both arrived in mcrit 1.10.0, and an up-to-date client can well
    be talking to an older server, so the server's own version decides.

    `getVersion()` answers with the dict mcrit builds, `{"version": "1.10.0"}`, as
    `administration.backend_version` describes; the bare string is accepted as well."""
    if not callable(getattr(client, "modifyFunction", None)):
        return False
    try:
        version = client.getVersion()
    except Exception:
        return False
    if isinstance(version, dict):
        version = version.get("version")
    version = _version_tuple(version) if version else None
    return version is not None and version >= FIRST_MCRIT_WITH_FUNCTION_RENAME


@bp.route('/modifyFunction', methods=['POST'])
@contributor_required
@mcrit_server_required
def modifyFunction():
    """Set a function's name (fkie-cad/mcritweb#72). The backend records the name as a
    label by the user MCRITweb acts for, so the function page shows who named it when."""
    client = get_client()
    try:
        function_id = int(request.form.get("function_id", ""))
        function_entry = client.getFunctionById(function_id)
        if function_entry is None:
            raise ValueError
    except (TypeError, ValueError):
        flash("No valid function_id received.", category="error")
        return redirect(url_for('explore.functions'))
    if not can_modify_functions(client):
        flash("The connected MCRIT backend cannot rename functions - it needs version 1.10.0 or newer.", category="error")
        return redirect(url_for('explore.function_by_id', function_id=function_id))
    new_name = request.form.get("function_name", "").strip()
    if not FUNCTION_NAME_PATTERN.match(new_name):
        flash("A function name may be up to 256 printable ASCII characters.", category="error")
        return redirect(url_for('explore.function_by_id', function_id=function_id))
    if new_name == (function_entry.function_name or ""):
        flash("The function already has that name.", category="info")
        return redirect(url_for('explore.function_by_id', function_id=function_id))
    if client.modifyFunction(function_id, new_name) is None:
        flash("The backend did not accept the new function name.", category="error")
    elif new_name:
        flash(f"Function {function_id} is now named '{new_name}'.", category="info")
    else:
        flash(f"The name of function {function_id} was cleared.", category="info")
    return redirect(url_for('explore.function_by_id', function_id=function_id))


def function_api_refs(function_entry):
    """The API references of a function as (offset, library, api) rows, sorted by offset.

    SMDA stores them in the function's xcfg as `{instruction offset: "library!api"}`; JSON
    turns the offsets into strings. None when the entry carries no xcfg (it was fetched
    without one, or the backend drops disassembly), since then nothing is known about its
    API references, as opposed to an empty list for a function that references none."""
    xcfg = function_entry.xcfg
    if not xcfg:
        return None
    rows = []
    for offset, api_ref in (xcfg.get("apirefs") or {}).items():
        try:
            offset = int(offset)
        except (TypeError, ValueError):
            continue
        library, separator, api = str(api_ref).partition("!")
        if not separator:
            library, api = "", library
        rows.append((offset, library, api))
    return sorted(rows)


@bp.route('/functions/<int(signed=True):function_id>')
@visitor_required
@mcrit_server_required
def function_by_id(function_id):
    client = get_client()
    # with its xcfg, which holds the function's API references
    function_entry = with_server_errors(client).getFunctionById(function_id, with_xcfg=True)
    if function_entry:
        remember_function_graph(function_entry)
        # the page links and describes the function through its sample throughout
        sample_entry = require_result(with_server_errors(client).getSampleById(function_entry.sample_id), "the sample of this function")
        pichash_match_summary = client.getMatchesForPicHash(function_entry.pichash, summary=True)
        return render_template(
            "single_function.html",
            entry=function_entry,
            sample_entry=sample_entry,
            pichash_match_summary=pichash_match_summary,
            can_modify_function=can_modify_functions(client),
            api_refs=function_api_refs(function_entry),
        )
    else:
        flash("The given Function ID doesn't exist", category="error")
        return redirect(url_for('explore.functions'))

#: how long, and up to how many instructions in all, the function page keeps the entries it
#: fetched with their xcfg, for the graph that the page fetches next (#441)
FUNCTION_GRAPH_MEMO_SECONDS = 60
FUNCTION_GRAPH_MEMO_INSTRUCTIONS = 100000


def _function_graph_memo():
    return app_memo(current_app, "function_graph", FUNCTION_GRAPH_MEMO_INSTRUCTIONS,
                    weigh=lambda kept: 1 + sum(len(block) for block in (kept[1].xcfg.get("blocks") or {}).values()))


def remember_function_graph(function_entry):
    """Keep the entry the function page fetched for the page's own fetch of its graph, so that
    the largest payload the backend serves is not asked for twice within seconds (#441).

    Kept briefly, by backend and id: a function's xcfg and PicBlockHashes do not change, but a
    reset of the backend outside MCRITweb restarts its ids. A reset from the admin page clears it."""
    if function_entry.xcfg:
        _function_graph_memo().store((get_server_url(), function_entry.function_id), (time.monotonic(), function_entry))


def recalled_function_graph(function_id):
    """The entry remember_function_graph() kept for `function_id`, or None once it is too old."""
    kept = _function_graph_memo().lookup((get_server_url(), function_id))
    if kept is not None and time.monotonic() - kept[0] < FUNCTION_GRAPH_MEMO_SECONDS:
        return kept[1]
    return None


# Served in place of a control flow graph when the backend holds no xcfg for a function
# (see #67). It is a valid dot graph, so the existing front end renders it as a single
# block and the user is told why the view is empty instead of being shown a blank panel.
# The text is fixed and interpolates nothing from the analysed binary; `comment` is left
# empty so the front end does not look up a picblockhash for it.
NO_XCFG_DOT_GRAPH = (
    'digraph "No CFG" {\n'
    '  label="No control flow graph stored";\n'
    '  NodeNoXcfg [shape=record,comment="",label="No disassembly stored for this function.'
    '\\lThe backend discards the control flow graph when it is configured not to keep '
    'disassembly, and there is nothing left to draw.\\l"];\n'
    '}\n'
)


# Matches the start of a block node's label attribute, as SmdaFunction.toDotGraph
# writes it: `Node0x<addr> [shape=record,label="<addr>: <mnemonic> ...`. The label
# always opens with the block's own offset in hex (the first instruction's address),
# and this is the only place `,label="` occurs - edges carry no label - so each match
# corresponds to exactly one block, in one left-to-right pass over the text.
BLOCK_LABEL_RX = re.compile(r',label="([0-9a-f]+)')


# helper for @bp.route('/functions/<int:function_id>')
@bp.route('/fetchDotGraph/<int(signed=True):function_id>', methods=['GET'])
@visitor_required
@mcrit_server_required
def fetchDotGraph(function_id):
    """The function's control flow graph in dot, as text. With `?loops=1`, JSON instead:
    the graph as `dot` and what findLoops answers for it as `loops`, so that the page need
    not post the graph back (#441). `loops` is null where the analysis failed, and the page
    then asks findLoops, which fails the way it always did."""
    dot_graph = function_dot_graph(function_id)
    if request.args.get("loops") != "1":
        # plain text, not Flask's default text/html: the graph carries API names out of
        # the sample's import table, and opened as a page one of those can be markup
        return current_app.response_class(dot_graph, mimetype="text/plain")
    loops, skipped = loops_in(dot_graph)
    response = jsonify(dot=dot_graph, loops=loops)
    if skipped:
        response.headers["X-Loop-Analysis"] = f"skipped; {skipped}"
    return response


def loops_in(dot_text):
    """(the loops of a dot graph as findLoops finds them, None) for a graph of this
    application's, or ([], the bound it is past) as findLoops answers past one, or (None, None)
    where the analysis failed. Analysed as the page posts the graph to findLoops, with the
    Graphviz line breaks (\\l) as newlines."""
    dot_for_loops = dot_text.replace("\\l", "\n")
    max_bytes = current_app.config["FIND_LOOPS_MAX_BYTES"]
    if len(dot_for_loops.encode("utf-8")) > max_bytes:
        return [], f"max-bytes={max_bytes}"
    try:
        return json.loads(cfg_explorer_detector.run(dot_for_loops)), None
    except cfg_explorer_detector.LoopAnalysisTooLarge as exc:
        return [], exc.limit
    except Exception:
        current_app.logger.warning("fetchDotGraph: loops not analysed", exc_info=True)
        return None, None


def function_dot_graph(function_id):
    """fetchDotGraph's graph, as text: empty for an unknown function."""
    client = get_client()
    function_entry = recalled_function_graph(function_id) or client.getFunctionById(function_id, with_xcfg=True)
    # An entry can reach us without its control flow graph: mcrit deletes the xcfg after
    # minhashing when STORAGE_DROP_DISASSEMBLY is set, and an export copies that empty
    # graph on to whoever imports it (see
    # docs/adr/0011-export-import-is-a-faithful-copier.md and the NotImplemented
    # getFunctionGraph in mcrit's MinHashIndex). toSmdaFunction() raises on that, which
    # took the whole request down with a 500 and left the CFG panel blank without ever
    # saying why. picblockhashes can come back empty or null for the same reason.
    if function_entry and function_entry.xcfg:
        smda_function = function_entry.toSmdaFunction()
        dot_graph = smda_function.toDotGraph(with_api=True)
        # TODO can possibly do this fixup in a better place
        # Prefixes every block's label with a `comment` carrying its picblockhash, so
        # the front end can look up per-block matches (getPicBlockMatches). One
        # re.sub pass over the whole graph rather than one dot_graph.replace() per
        # block - each replace() used to rescan the entire (already-grown) string,
        # which made this O(blocks x graph size); see issue #204.
        pbh_by_offset = {pbh["offset"]: pbh for pbh in function_entry.picblockhashes or []}

        def _add_block_comment(match):
            offset = int(match.group(1), 16)
            pbh = pbh_by_offset.get(offset)
            comment = f'0x{pbh["hash"]:x}' if pbh else ""
            return f',comment="{comment}"{match.group(0)}'

        return BLOCK_LABEL_RX.sub(_add_block_comment, dot_graph)
    if function_entry:
        # the entry exists but carries no graph - say so, rather than rendering nothing
        return NO_XCFG_DOT_GRAPH
    return ""

# helper for @bp.route('/matches/function/<function_id_a>/<function_id_b>') in data.py:
# the bindiff-style "combined" view of issue #74, both functions merged into one graph
@bp.route('/fetchCombinedDotGraph/<int(signed=True):function_id_a>/<int(signed=True):function_id_b>', methods=['GET'])
@visitor_required
@mcrit_server_required
def fetchCombinedDotGraph(function_id_a, function_id_b):
    client = get_client()
    if client.isFunctionId(function_id_a) and client.isFunctionId(function_id_b):
        # a function without disassembly yields an empty graph
        # text/plain for the same reason as fetchDotGraph
        return current_app.response_class(get_combined_dot_graph(function_id_a, function_id_b), mimetype="text/plain")
    return ""

# helper for @bp.route('/functions/<int:function_id>')
@bp.route('/findLoops/', methods=['GET', 'POST'])
@visitor_required
@mcrit_server_required
def findLoops():
    out_str = ""
    if request.method=='POST':
        # Capped before it is read: the bounds in cfg_explorer_detector can only be
        # checked on a parsed graph, and MAX_CONTENT_LENGTH lets 1 GiB through. A body
        # that declares no length is read only as far as the cap.
        max_bytes = current_app.config["FIND_LOOPS_MAX_BYTES"]
        if request.content_length is not None and request.content_length > max_bytes:
            current_app.logger.warning("findLoops: body of %d bytes not read", request.content_length)
            return loops_not_analysed(f"max-bytes={max_bytes}")
        body = read_at_most(request.stream, max_bytes + 1)
        if len(body) > max_bytes:
            current_app.logger.warning("findLoops: body of more than %d bytes not read", max_bytes)
            return loops_not_analysed(f"max-bytes={max_bytes}")
        # a body that is not UTF-8 is not a dot graph this app produced either; decoded
        # with replacement it parses to whatever blocks it has, or to none
        data = body.decode("utf-8", errors="replace")
        try:
            out_str = cfg_explorer_detector.run(data)
        except cfg_explorer_detector.LoopAnalysisTooLarge as exc:
            current_app.logger.warning("findLoops: graph of %d bytes not analysed: %s", len(body), exc)
            return loops_not_analysed(exc.limit)
    return out_str


def loops_not_analysed(limit):
    """findLoops' answer for a graph it did not analyse: still JSON and still a 200, so
    the page draws the graph without loops rather than nothing, and a header saying
    why there are none, which the page shows (main.js, main_duo.js)."""
    response = current_app.response_class("[]")
    response.headers["X-Loop-Analysis"] = f"skipped; {limit}"
    return response


def read_at_most(stream, limit):
    """Up to `limit` bytes of `stream`. One read() of a socket may answer with fewer
    bytes than were asked for, and with none only at the end, so it is read in turns."""
    chunks = []
    remaining = limit
    while remaining > 0:
        chunk = stream.read(min(remaining, 2**16))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


# helper for @bp.route('/functions/<int:function_id>')
@bp.route('/getPicBlockMatches/<picblockhash>', methods=['GET'])
@visitor_required
@mcrit_server_required
def getPicBlockMatches(picblockhash):
    client = get_client()
    return require_result(with_server_errors(client).getMatchesForPicBlockHash(int(picblockhash, 16), summary=True), "the matches of this block")


#: the most PicBlockHashes one batch lookup takes. The page asks for fewer at a time
#: (PICBLOCK_HASHES_PER_LOOKUP in static/trace_CFG/main.js); this bounds what one request
#: can make the backend do, at about the blocks of a large function
MAX_PICBLOCK_BATCH = 1000
#: the most bytes of such a request that are read: MAX_PICBLOCK_BATCH hashes of 16 hex
#: digits, quoted and separated, with room to spare
MAX_PICBLOCK_BATCH_BYTES = 32 * 1024
#: a PicBlockHash as getPicBlockMatches takes it, in hex: mcrit's are 64 bits
PICBLOCKHASH_RX = re.compile(r"(0x)?[0-9a-f]{1,16}", re.IGNORECASE)


# helper for @bp.route('/functions/<int:function_id>'): the code panel's lookups in one
# request, rather than one getPicBlockMatches per block (#441)
@bp.route('/getPicBlockMatches', methods=['POST'])
@visitor_required
@mcrit_server_required
def getPicBlockMatchesBatch():
    """What getPicBlockMatches answers for each of a JSON list of PicBlockHashes, in hex, as
    {hash as sent: summary}. The backend is asked once per distinct hash. A hash it has no
    answer for, or fails on, maps to null, where getPicBlockMatches would answer a 404 or a
    502; a backend that cannot be reached fails the whole request, as it would every lookup.
    A body that is not such a list, or holds more than MAX_PICBLOCK_BATCH hashes, is a 400."""
    if request.content_length is not None and request.content_length > MAX_PICBLOCK_BATCH_BYTES:
        abort(400, description=f"At most {MAX_PICBLOCK_BATCH} PicBlockHashes are looked up at a time.")
    body = read_at_most(request.stream, MAX_PICBLOCK_BATCH_BYTES + 1)
    if len(body) > MAX_PICBLOCK_BATCH_BYTES:
        abort(400, description=f"At most {MAX_PICBLOCK_BATCH} PicBlockHashes are looked up at a time.")
    try:
        hashes = json.loads(body)
    except (ValueError, RecursionError):
        # RecursionError: a body of deeply nested lists, which json.loads gives up on
        abort(400, description="Expected a JSON list of PicBlockHashes.")
    if isinstance(hashes, list) and len(hashes) > MAX_PICBLOCK_BATCH:
        abort(400, description=f"At most {MAX_PICBLOCK_BATCH} PicBlockHashes are looked up at a time.")
    if not isinstance(hashes, list) or not all(isinstance(value, str) and PICBLOCKHASH_RX.fullmatch(value) for value in hashes):
        abort(400, description="Expected a JSON list of PicBlockHashes in hex.")
    by_value = {value: int(value, 16) for value in hashes}
    client = with_server_errors(get_client())
    matches = {}
    for picblockhash in by_value.values():
        if picblockhash in matches:
            continue
        try:
            matches[picblockhash] = client.getMatchesForPicBlockHash(picblockhash, summary=True)
        except McritServerError as exc:
            current_app.logger.warning("MCRIT backend failed the lookup of PicBlockHash %x: %s", picblockhash, exc)
            matches[picblockhash] = None
    return jsonify({value: matches[picblockhash] for value, picblockhash in by_value.items()})

##############################################################
### Statistics + Search
##############################################################

@bp.route('/statistics')
@visitor_required
@mcrit_server_required
def statistics():
    client = get_client()
    # with_pichash stays on (the client's default): the distinct PicHash count is one of
    # the corpus figures, and mcrit can answer it from its pichash_counts collection
    page = statistics_page(
        client.getStatus(),
        mcritweb_version=current_app.config.get("MCRITWEB_VERSION"),
        mcrit_version=backend_version(client),
    )
    return render_template("statistics.html", page=page)


@bp.route('/search')
@visitor_required
@mcrit_server_required
def search():
    query = request.args.get('query', None)
    types = request.args.getlist("type")
    if len(types) > 1:
        # the same collision the pagination classes have, one step worse: this URL
        # goes out in a Location header, so an unfiltered `?_external=1` redirected
        # the visitor to whatever the Host header said.
        args = request_args_for_link_building(request)
        args["type"] = ",".join(types)
        return redirect(url_for("explore.search", **args))
    if "type" not in request.args:
        # Functions are deliberately not in the default. A function search scans the
        # whole function collection and takes ~30 seconds on a large instance when it
        # finds nothing (issue #76), and running it unasked charged that to every
        # search from the navbar and to every pagination click on the other two
        # tables. It is one tick away, and search.html says so where the function
        # results would have been - this narrows who pays for the scan, it does not
        # make the scan faster. That part is mcrit's.
        types = list(DEFAULT_SEARCH_TYPES)
    else:
        types = request.args["type"].split(",")
    if not query:
        return render_template("search.html", search_types=types)
    client = get_client()

    # a backend that answered None is a failed search, not an empty one, and the two
    # have to look different on the page - see issue #54
    # per category, not one flag for all three: they are independent searches, and a
    # single flag suppressed the "nothing matched" message for the categories that had
    # answered perfectly well just because a different one failed
    search_failed = set()

    #TODO: show id/sha matches in extra place
    families = []
    family_decorations = {}
    family_pagination = None
    if 'family' in types:
        family_pagination = CursorPagination(request, query_param_prefix="family", default_sort="family_id", limit=25, sort_memory="family")
        results = search_page(client, "families", query, **family_pagination.getSearchParams(), limit=family_pagination.limit)
        family_pagination.read_cursor_from_result(results)
        if results is None:
            search_failed.add("family")
            flash_search_failed(query, "families")
        else:
            # the exact hit belongs to the first page and is folded in by id, as on
            # the listings - see exact_matches_to_prepend. Keying by id is what stops
            # a record that is both the exact hit and a text hit rendering twice in
            # the same table, which this branch used to do. Issue #56.
            by_id = {}
            for family in exact_matches_to_prepend(results, family_pagination):
                by_id[family.family_id] = family
            for family in results.entries:
                by_id.setdefault(family.family_id, family)
            families = list(by_id.values())
            family_decorations = exact_match_decorations(results, 'family_id')

    samples = {}
    sample_decorations = {}
    sample_pagination = None
    if 'sample' in types:
        sample_pagination = CursorPagination(request, query_param_prefix="sample", default_sort="sample_id", limit=25, sort_memory="sample")
        results = search_page(client, "samples", query, **sample_pagination.getSearchParams(), limit=sample_pagination.limit)
        sample_pagination.read_cursor_from_result(results)
        if results is None:
            search_failed.add("sample")
            flash_sample_search_failed(client, query)
        else:
            # sha256 first, then id, and only on the first page - see
            # exact_matches_to_prepend. Issue #56.
            for sample_entry in exact_matches_to_prepend(results, sample_pagination):
                samples[sample_entry.sample_id] = sample_entry
            for sample_entry in results.entries:
                samples[sample_entry.sample_id] = sample_entry
            sample_decorations = exact_match_decorations(results, 'sample_id')
    # deduplicate in case we have cases such as filename == sha256
    samples = list(samples.values())

    functions = []
    function_decorations = {}
    function_pagination = None
    if 'function' in types:
        function_pagination = CursorPagination(request, query_param_prefix="function", default_sort="function_id", limit=25, sort_memory="function")
        results = search_page(client, "functions", query, **function_pagination.getSearchParams(), limit=function_pagination.limit)
        function_pagination.read_cursor_from_result(results)
        if results is None:
            search_failed.add("function")
            flash_search_failed(query, "functions")
        else:
            # as in the families branch above: first page only, and keyed by id so
            # an exact hit that is also a text hit is one row. Issue #56.
            by_id = {}
            for function_entry in exact_matches_to_prepend(results, function_pagination):
                by_id[function_entry.function_id] = function_entry
            for function_entry in results.entries:
                by_id.setdefault(function_entry.function_id, function_entry)
            functions = list(by_id.values())
            function_decorations = exact_match_decorations(results, 'function_id')

    family_column_setup = get_user_column_setup("family_table")
    sample_column_setup = get_user_column_setup("samples_table")
    function_column_setup = get_user_column_setup("functions_table")
    return render_template(
        "search.html",
        families=families,
        samples=samples,
        functions=functions,
        family_pagination=family_pagination,
        sample_pagination=sample_pagination,
        function_pagination=function_pagination,
        query=query,
        search_types=types,
        search_failed=search_failed,
        # the categories that were asked and did answer; "nothing matched" is only a
        # true statement about those
        # filtered to categories that exist: `?type=` (empty) splits to [""], which is
        # truthy, and would let the page say nothing matched when nothing was searched
        answered_types=[t for t in types if t in SEARCHABLE_TYPES and t not in search_failed],
        family_column_setup=family_column_setup,
        sample_column_setup=sample_column_setup,
        function_column_setup=function_column_setup,
        family_decorations=family_decorations,
        sample_decorations=sample_decorations,
        function_decorations=function_decorations
    )
