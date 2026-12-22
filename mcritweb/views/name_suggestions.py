"""The "Suggested names" view of a sample (#449).

The backend proposes a name for each unnamed function of a matched sample
(familiary/mcrit#337); this is where a contributor reviews them and writes the ones
they accept. A module of its own that hangs its route on the explore blueprint.

Nothing the browser posts is written except a name the reviewer edited. The suggestions
are read again on every POST, and a row is only written if its name, source function,
and the source label's user and time still are what the page showed (`fingerprint`).
"""

import hashlib
import inspect
import json
import re
import time

import requests
from flask import current_app, flash, g, redirect, render_template, request, url_for
from mcrit.client.McritClient import McritClient

from mcritweb.backend_errors import message_for, require_result, with_server_errors
from mcritweb.views.authentication import contributor_required
from mcritweb.views.client import get_client
from mcritweb.views.explore import FUNCTION_NAME_PATTERN, _version_tuple, bp
from mcritweb.views.pagination import Pagination
from mcritweb.views.utility import mcrit_server_required

#: the first mcrit release with GET /samples/{id}/label_suggestions and label_source
FIRST_MCRIT_WITH_LABEL_SUGGESTIONS = (1, 19, 0)

#: the most names one "accept all" writes, each being a backend call of its own
ACCEPT_BATCH = 100
#: and the seconds after which it starts no further one, well inside a worker's timeout
ACCEPT_SECONDS = 30
#: rejected rows travel in the URL, which a server caps at a few thousand bytes
MAX_REJECTED = 300
ROWS_PER_PAGE = 100


def client_suggests_names():
    """Whether the installed McritClient can read suggestions and send a label's source."""
    if not callable(getattr(McritClient, "getLabelSuggestions", None)):
        return False
    return "label_source" in inspect.signature(McritClient.modifyFunction).parameters


def backend_suggests_names(client):
    try:
        version = client.getVersion()
    except Exception:
        return False
    if isinstance(version, dict):
        version = version.get("version")
    version = _version_tuple(version) if version else None
    return version is not None and version >= FIRST_MCRIT_WITH_LABEL_SUGGESTIONS


@bp.app_template_global()
def name_suggestions_offered():
    """Whether the sample page links to the view. Asks nothing of the backend unless the
    installed client has the feature and the reader may use it."""
    if g.user is None or g.user.role not in ("contributor", "admin") or not client_suggests_names():
        return False
    return backend_suggests_names(get_client())


def fingerprint(suggestion):
    """What the reviewer saw of a suggestion, to compare with what is suggested now."""
    source = suggestion["source"]
    seen = [suggestion["function_label"], source["function_id"], source["username"], source["timestamp"]]
    return hashlib.sha256(json.dumps(seen).encode()).hexdigest()


def parse_min_score(value):
    try:
        score = float(value)
    except (TypeError, ValueError):
        return None
    # also refuses nan
    return score if 0 <= score <= 100 else None


def parse_rejected(value):
    ids = [int(part) for part in (value or "").split(",") if re.fullmatch(r"[0-9]{1,18}", part)]
    return list(dict.fromkeys(ids))[:MAX_REJECTED]


def acceptable_in_bulk(suggestions, min_score, rejected):
    """The set "accept all" applies to. A row whose source was relabelled after the match
    is left to be looked at on its own."""
    return [suggestion for suggestion in suggestions
            if suggestion["score"] >= min_score
            and suggestion["function_id"] not in rejected
            and suggestion["source_label_changed"] is not True]


def write_name(client, suggestion, name):
    """True if the backend took it. An edited name is the reviewer's own, so a manual label."""
    label_source = suggestion["label_source"] if name == suggestion["function_label"] else None
    return client.modifyFunction(suggestion["function_id"], name, label_source=label_source) is not None


def new_report():
    return {"written": [], "skipped": [], "unseen": 0}


def skip(report, function_id, reason):
    report["skipped"].append({"function_id": function_id, "reason": reason})


NO_LONGER_SUGGESTED = "it has a name by now, or no match offers one any more"


def changed_reason(suggestion):
    return (f"the suggestion changed since you saw it: it is now '{suggestion['function_label']}' "
            f"from function {suggestion['source']['function_id']}")


def accept_one(client, suggestions):
    report = new_report()
    function_id = request.form.get("function_id", type=int)
    if function_id is None:
        flash("No valid function_id received.", category="error")
        return report
    current = next((suggestion for suggestion in suggestions if suggestion["function_id"] == function_id), None)
    if current is None:
        skip(report, function_id, NO_LONGER_SUGGESTED)
        return report
    if request.form.get("seen", "") != fingerprint(current):
        skip(report, function_id, changed_reason(current))
        return report
    name = request.form.get("function_name", "").strip()
    if not name or not FUNCTION_NAME_PATTERN.match(name):
        skip(report, function_id, "a name is 1 to 256 printable ASCII characters")
        return report
    write_all(client, [(current, name)], report)
    return report


def accept_all(client, suggestions, min_score, rejected):
    report = new_report()
    seen = {}
    for value in request.form.getlist("seen")[:ACCEPT_BATCH]:
        function_id, _, token = value.partition(":")
        if re.fullmatch(r"[0-9]{1,18}", function_id):
            seen[int(function_id)] = token
    eligible = acceptable_in_bulk(suggestions, min_score, rejected)
    by_id = {suggestion["function_id"]: suggestion for suggestion in suggestions}
    eligible_ids = {suggestion["function_id"] for suggestion in eligible}
    accepted = []
    for function_id, token in seen.items():
        current = by_id.get(function_id)
        if current is None:
            skip(report, function_id, NO_LONGER_SUGGESTED)
        elif token != fingerprint(current):
            skip(report, function_id, changed_reason(current))
        elif function_id not in eligible_ids:
            skip(report, function_id, "it is no longer among the suggestions this button accepts")
        else:
            accepted.append((current, current["function_label"]))
    report["unseen"] = sum(1 for suggestion in eligible[:ACCEPT_BATCH] if suggestion["function_id"] not in seen)
    write_all(client, accepted, report)
    return report


def write_all(client, accepted, report):
    """One backend call per name. Stops, and says so, when the backend stops answering
    or the batch has taken its time."""
    deadline = time.monotonic() + ACCEPT_SECONDS
    for position, (suggestion, name) in enumerate(accepted):
        function_id = suggestion["function_id"]
        stopped = None
        if time.monotonic() > deadline:
            stopped = "not tried, the batch took too long; accept again for the rest"
            remaining = accepted[position:]
        else:
            try:
                if write_name(client, suggestion, name):
                    report["written"].append({"function_id": function_id, "name": name})
                else:
                    skip(report, function_id, "MCRIT did not accept the name")
            except requests.RequestException as error:
                current_app.logger.warning("Writing a suggested name failed: %r", error)
                skip(report, function_id, f"{message_for(error)}; this name may or may not have been written")
                stopped = "not tried after that failure"
                remaining = accepted[position + 1:]
        if stopped:
            for left, _ in remaining:
                skip(report, left["function_id"], stopped)
            break


@bp.route('/samples/<int:sample_id>/suggested_names', methods=['GET', 'POST'])
@contributor_required
@mcrit_server_required
def suggested_names(sample_id):
    client = get_client()
    if not client_suggests_names() or not backend_suggests_names(client):
        flash("Name suggestions need MCRIT 1.19.0 or newer, both the backend and the installed client.", category="error")
        return redirect(url_for('explore.sample_by_id', sample_id=sample_id))
    answer = require_result(with_server_errors(client).getLabelSuggestions(sample_id), "name suggestions for this sample")
    suggestions = answer["suggestions"]
    min_score = parse_min_score(request.args.get("min_score"))
    rejected = parse_rejected(request.args.get("rejected"))

    report = None
    if request.method == "POST" and answer["match_status"] != "finished":
        flash("Nothing was written: this sample has no finished match any more.", category="error")
    elif request.method == "POST":
        if request.form.get("action") == "accept":
            report = accept_one(client, suggestions)
        elif request.form.get("action") == "accept_all" and min_score is not None:
            report = accept_all(client, suggestions, min_score, set(rejected))
        else:
            flash("Nothing was written: the request names no suggestion.", category="error")
    if report is not None:
        written = {row["function_id"] for row in report["written"]}
        suggestions = [suggestion for suggestion in suggestions if suggestion["function_id"] not in written]

    if min_score is None:
        rows = [suggestion for suggestion in suggestions if suggestion["function_id"] not in rejected]
        relabelled = 0
    else:
        # the table is then exactly what "accept all" writes, a batch per page
        rows = acceptable_in_bulk(suggestions, min_score, set(rejected))
        relabelled = sum(1 for suggestion in suggestions if suggestion["source_label_changed"] is True
                         and suggestion["score"] >= min_score and suggestion["function_id"] not in rejected)
    pagination = Pagination(request, len(rows), limit=ROWS_PER_PAGE)
    start = (pagination.page - 1) * pagination.limit
    # what every link and form on the page carries along
    state = {"sample_id": sample_id}
    if min_score is not None:
        state["min_score"] = f"{min_score:g}"
    if rejected:
        state["rejected"] = ",".join(str(function_id) for function_id in rejected)
    for name in (pagination.query_param, pagination.limit_param):
        if name in request.args:
            state[name] = request.args[name]
    return render_template(
        "suggested_names.html", sample_id=sample_id, answer=answer, rows=rows[start:start + pagination.limit],
        num_rows=len(rows), batch=rows[:ACCEPT_BATCH] if min_score is not None else [], pagination=pagination,
        min_score=min_score, relabelled=relabelled, rejected=rejected, max_rejected=MAX_REJECTED, state=state,
        report=report, fingerprint=fingerprint)
