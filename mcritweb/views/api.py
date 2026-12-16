import re

import requests
from flask import Blueprint, Response, abort, current_app, g, request

from mcritweb import backend_errors
from mcritweb.views.authentication import token_required
from mcritweb.views.client import get_client
from mcritweb.views.tags import client_has_tags
from mcritweb.views.utility import get_username, mcrit_server_required, read_smda_report

bp = Blueprint('api', __name__, url_prefix='/api')

# an entity's tags (familiary/mcrit#53): POST adds and DELETE removes those a JSON body
# {"tags": [...]} names, as mcrit's own routes of the same path do
TAGS_PATH = re.compile(r"(?P<collection>families|samples|functions)/(?P<entity_id>\d+)/tags$")
TAG_ENTITY_OF_COLLECTION = {"families": "family", "samples": "sample", "functions": "function"}

@bp.errorhandler(requests.RequestException)
def backend_unreachable(error):
    """A backend call that never completed, answered as a gateway: 502, or 504 for a
    timeout. Body-less, as handle_raw_response is for a failure without a JSON body: a caller
    of the API cannot read the page the app-wide handler renders (#43)."""
    current_app.logger.warning("MCRIT backend call failed on the API: %r", error)
    return Response(status=backend_errors.status_for(error))

# Paths that add to the corpus rather than read from it or queue a job against it.
# The web UI puts the same operation behind contributor_required (data.submit), and
# a token must not be the cheaper way in. Everything else the router dispatches is a
# read or a job submission, which the UI grants to visitors.
CONTRIBUTOR_ONLY = [
    (re.compile("samples$"), "POST"),   # addReport
    (re.compile(r"functions/\d+$"), "PUT"),   # modifyFunction (explore.modifyFunction is contributor_required)
    # addTags, removeTags: tags are edited only by contributors in the UI as well
    (TAGS_PATH, "POST"),
    (TAGS_PATH, "DELETE"),
]


def requires_contributor(api_path, method):
    return any(pattern.match(api_path) and method == verb for pattern, verb in CONTRIBUTOR_ONLY)

def exceeds_query_upload_limit():
    """The per-role cap `analyze.query` puts on what may be queried (#19). A token
    carries the same authority as its owner's browser, so the API applies it too.

    The declared Content-Length is checked, so an oversized body is refused without
    being read. The server hands the app no more than that many bytes, so a body that
    claims less cannot be larger. A chunked body declares nothing, and only reading it
    would tell its size, so a capped role is refused one. McritClient always declares a
    length: it sends bytes through `requests`. (Reading it up to the cap would need
    `request.max_content_length` set per request, which Flask allows only from 3.1;
    requirements.txt allows 3.0.)"""
    role_limit = current_app.config.get('QUERY_UPLOAD_LIMITS', {}).get(g.api_user.role)
    if role_limit is None:
        return False
    if request.content_length is None:
        return True
    return request.content_length > role_limit

def nullable_int(x):
    try:
        casted = int(x)
        return casted
    except Exception:
        raise ValueError("Can't cast this to int")

def int_list(x):
    """Comma-separated ints, parsed the way the backend's /jobs parses them: an item
    that isn't one is dropped."""
    ids = []
    for item in x.split(","):
        try:
            ids.append(int(item))
        except ValueError:
            pass
    return ids

def stringified_bool(x):
    if not isinstance(x, str):
        return x
    lowered = x.lower()
    if lowered in ['true', '1']:
        return True
    elif lowered in ['false', '0']:
        return False

def handle_raw_response(response):
    # the backend's JSON goes out as the bytes it sent, error answers included; of its
    # headers only the JSON content type crosses over. A success that is not JSON (a
    # proxy's error page, an empty answer) is a bad gateway, an error keeps its status.
    content_type = response.headers.get("Content-Type", "")
    if content_type.split(";")[0].strip().lower() == "application/json" and response.content:
        return Response(response=response.content, status=response.status_code, content_type=content_type)
    if response.status_code in [200, 202]:
        current_app.logger.warning("api passthrough: backend answered %d with %r, %d bytes", response.status_code, content_type, len(response.content))
        return Response(status=502)
    return Response(status=response.status_code)


@bp.route('/<path:api_path>', methods=['GET','POST','PUT','DELETE'])
@token_required
@mcrit_server_required
def api_router(api_path):
    api_path = api_path.rstrip("/")
    # PUT is routed here for modifyFunction only; every other branch below reads or
    # submits and ignores the method, so a PUT to it would be answered as a GET
    if request.method == "PUT" and not re.match(r"functions/\d+$", api_path):
        abort(405)
    # and DELETE for removeTags only, for the same reason
    if request.method == "DELETE" and not TAGS_PATH.match(api_path):
        abort(405)
    if requires_contributor(api_path, request.method) and g.api_user.role not in ('contributor', 'admin'):
        abort(403)
    username = get_username(request)
    client = get_client(username=username, raw_responses=True)
    current_app.logger.debug("api_router - %s - %s", api_path, username)
    if re.match(r"status$", api_path):
        return handle_raw_response(client.getStatus())
    # addTags by POST, removeTags by DELETE (familiary/mcrit#53)
    elif re_match := TAGS_PATH.match(api_path):
        if request.method not in ("POST", "DELETE"):
            abort(405)
        if not client_has_tags(client):
            abort(501)
        # mcrit takes the tags to add as a JSON body and the tags to remove as ?tags=a,b;
        # what each tag may be is the backend's to judge, only the shape is checked here
        if request.method == "POST":
            body = request.get_json(silent=True)
            tags = body.get("tags") if isinstance(body, dict) else None
            if not isinstance(tags, (list, str)):
                abort(400)
        else:
            given = request.args.getlist("tags")
            if len(given) != 1:
                abort(400)
            tags = given[0].split(",") if given[0] else []
        change = client.addTags if request.method == "POST" else client.removeTags
        entity = TAG_ENTITY_OF_COLLECTION[re_match.group("collection")]
        return handle_raw_response(change(entity, int(re_match.group("entity_id")), tags))
    # getTags
    elif re_match := re.match(r"tags$", api_path):
        if not client_has_tags(client):
            abort(501)
        entity = request.args.get("entity")
        if entity not in TAG_ENTITY_OF_COLLECTION.values():
            abort(400)
        return handle_raw_response(client.getTags(entity))
    # getFunctionsBySampleId
    elif re_match := re.match(r"samples/(?P<sample_id>\d+)/functions$", api_path):
        sample_id = int(re_match.group("sample_id"))
        return handle_raw_response(client.getFunctionsBySampleId(sample_id))
    # getSampleById, isSampleId
    elif re_match := re.match(r"samples/(?P<sample_id>\d+)$", api_path):
        sample_id = int(re_match.group("sample_id"))
        return handle_raw_response(client.getSampleById(sample_id))
    # getSampleBySha256
    elif re_match := re.match(r"samples/sha256/(?P<sample_sha256>[0-9a-fA-F]{64})$", api_path):
        sample_sha256 = re_match.group("sample_sha256")
        return handle_raw_response(client.getSampleBySha256(sample_sha256))
    # getSamples
    elif re_match := re.match(r"samples$", api_path):
        if request.method == "GET":
            forward_start = 0
            forward_limit = 0
            try:
                forward_start = int(request.args.get("start", 0))
                forward_limit = int(request.args.get("limit", 0))
            except Exception:
                pass
            return handle_raw_response(client.getSamples(forward_start, forward_limit))
        elif request.method == 'POST':
            smda_report = read_smda_report(request.get_data())
            if smda_report is None:
                return Response(status=400)
            return handle_raw_response(client.addReport(smda_report))
    # getFamily, isFamilyId
    elif re_match := re.match(r"families/(?P<family_id>\d+)$", api_path):
        family_id = int(re_match.group("family_id"))
        forward_with_samples = request.args.get("with_samples", "").lower() in ["1", "true"]
        return handle_raw_response(client.getFamily(family_id, with_samples=forward_with_samples))
    # getFamilies
    elif re_match := re.match(r"families$", api_path):
        return handle_raw_response(client.getFamilies())
    # getFunctionById, isFunctionId; modifyFunction by PUT (fkie-cad/mcritweb#72)
    elif re_match := re.match(r"functions/(?P<function_id>\d+)$", api_path):
        function_id = int(re_match.group("function_id"))
        if request.method == "PUT":
            if not callable(getattr(client, "modifyFunction", None)):
                abort(501)
            body = request.get_json(silent=True) or request.form
            function_name = body.get("function_name") if hasattr(body, "get") else None
            if not isinstance(function_name, str):
                abort(400)
            return handle_raw_response(client.modifyFunction(function_id, function_name))
        forward_with_xcfg = request.args.get("with_xcfg", "").lower() in ["1", "true"]
        return handle_raw_response(client.getFunctionById(function_id, with_xcfg=forward_with_xcfg))
    # getFunctions
    elif re_match := re.match(r"functions$", api_path):
        if request.method == "GET":
            forward_start = 0
            forward_limit = 0
            try:
                forward_start = int(request.args.get("start", 0))
                forward_limit = int(request.args.get("limit", 0))
            except Exception:
                pass
            return handle_raw_response(client.getFunctions(forward_start, forward_limit))
        elif request.method == 'POST':
            forward_with_label_only = request.args.get("with_label_only", "").lower() in ["1", "true"]
            # the raw body, whatever its content type, as the backend reads it: `request.data`
            # is empty for a form body, which is what `curl --data` sends by default
            function_id_list = request.get_data()
            if re.match(rb"^\d+(?:[\s]*,[\s]*\d+)*$", function_id_list):
                target_function_ids = [int(function_id) for function_id in function_id_list.split(b",")]
                return handle_raw_response(client.getFunctionsByIds(target_function_ids, with_label_only=forward_with_label_only))
            return handle_raw_response(client.getFunctionsByIds([], with_label_only=forward_with_label_only))
    # getSamplesByIds, getFamiliesByIds: a comma-separated id list as the body, as for
    # functions; sample ids may be negative, for query samples
    elif re_match := re.match(r"(?P<collection>samples|families)/ids$", api_path):
        if request.method != "POST":
            return Response(status=405)
        id_list = request.get_data()
        id_pattern = rb"^-?\d+(?:[\s]*,[\s]*-?\d+)*$" if re_match.group("collection") == "samples" else rb"^\d+(?:[\s]*,[\s]*\d+)*$"
        if not re.match(id_pattern, id_list):
            # what the backend answers a body that isn't an id list; the client sends
            # none it could answer that way
            return Response(status=400)
        entry_ids = [int(entry_id) for entry_id in id_list.split(b",")]
        fetch_many = client.getSamplesByIds if re_match.group("collection") == "samples" else client.getFamiliesByIds
        return handle_raw_response(fetch_many(entry_ids))
    # getMatchesForSmdaFunction
    elif re_match := re.match(r"query/function$", api_path):
        if exceeds_query_upload_limit():
            return Response(status=403)
        # not a report, or nested deeper than json can follow: fromDict, or get_json
        # on the nesting, raised and the router answered a 500. After the cap, which
        # reads no further than it needs to
        smda_report = read_smda_report(request.get_data())
        if smda_report is None:
            return Response(status=400)
        return handle_raw_response(client.getMatchesForSmdaFunction(smda_report))
    # getMatchesForPicHash
    elif re_match := re.match(r"query/pichash/(?P<pichash>[0-9a-fA-F]{16})(?P<as_summary>/summary)?$", api_path):
        pichash = int(re_match.group("pichash"), 16)
        forward_as_summary = True if re_match.group("as_summary") is not None else False
        return handle_raw_response(client.getMatchesForPicHash(pichash, summary=forward_as_summary))
    # getMatchesForPicBlockHash
    elif re_match := re.match(r"query/picblockhash/(?P<picblockhash>[0-9a-fA-F]{16})(?P<as_summary>/summary)?$", api_path):
        picblockhash = int(re_match.group("picblockhash"), 16)
        forward_as_summary = True if re_match.group("as_summary") is not None else False
        return handle_raw_response(client.getMatchesForPicBlockHash(picblockhash, summary=forward_as_summary))
    # getQueueData
    elif re_match := re.match(r"jobs$", api_path):
        forward_start = 0
        forward_limit = 0
        forward_method = None
        forward_filter = None
        forward_state = None
        forward_ascending = False
        try:
            forward_start = int(request.args.get("start", 0))
            forward_limit = int(request.args.get("limit", 0))
            forward_method = request.args.get("method", None)
            forward_filter = request.args.get("filter", None)
            forward_state = request.args.get("state", None)
            forward_ascending = request.args.get("ascending", False, stringified_bool)
        except Exception:
            pass
        # the backend's selectors, passed on as lists; an item that isn't an id is
        # dropped, as the backend drops it, and a present but empty list still selects
        # nothing rather than everything
        forward_sample_ids = None
        forward_job_ids = None
        if "sample_ids" in request.args:
            forward_sample_ids = int_list(request.args["sample_ids"])
        if "job_ids" in request.args:
            forward_job_ids = [item.strip() for item in request.args["job_ids"].split(",") if item.strip()]
        return handle_raw_response(
            client.getQueueData(
                start=forward_start, 
                limit=forward_limit, 
                method=forward_method, 
                filter=forward_filter, 
                state=forward_state, 
                ascending=forward_ascending,
                sample_ids=forward_sample_ids,
                job_ids=forward_job_ids
            )
        )
    # getJobData, getResultForJob
    elif re_match := re.match(r"jobs/(?P<job_id>[0-9a-fA-F]+)(?P<result_for_job>/result)?$", api_path):
        job_id = re_match.group("job_id")
        forward_result = True if re_match.group("result_for_job") is not None else False
        compact = request.args.get("compact", default=False, type=stringified_bool)
        if forward_result:
            return handle_raw_response(client.getResultForJob(job_id, compact=compact))
        else:
            return handle_raw_response(client.getJobData(job_id))
    # getResult, getJobForResult
    elif re_match := re.match(r"results/(?P<result_id>[0-9a-fA-F]+)(?P<job_for_result>/job)?$", api_path):
        result_id = re_match.group("result_id")
        forward_job = True if re_match.group("job_for_result") is not None else False
        if forward_job:
            return handle_raw_response(client.getJobForResult(result_id))
        else:
            return handle_raw_response(client.getResult(result_id))
    # requestMatchesForSample, requestMatchesForSampleVs
    elif re_match := re.match(r"matches/sample/(?P<sample_id>\d+)(/(?P<other_sample_id>\d+))?$", api_path):
        sample_id = re_match.group("sample_id")
        other_sample_id = re_match.group("other_sample_id")
        if other_sample_id is not None:
            return handle_raw_response(client.requestMatchesForSampleVs(sample_id, other_sample_id))
        else:
            return handle_raw_response(client.requestMatchesForSample(sample_id))
    # getMatchFunctionVs
    elif re_match := re.match(r"matches/function/(?P<function_id>\d+)(/(?P<other_function_id>\d+))?$", api_path):
        function_id = re_match.group("function_id")
        other_function_id = re_match.group("other_function_id")
        return handle_raw_response(client.getMatchFunctionVs(function_id, other_function_id))
    # getVersion
    elif re_match := re.match(r"version$", api_path):
        return handle_raw_response(client.getVersion())
    # requestMatchesForMappedBinary, requestMatchesForUnmappedBinary
    elif re_match := re.match(r"query/binary(/mapped/\d+)?$", api_path):
        if exceeds_query_upload_limit():
            return Response(status=403)
        binary = request.get_data()
        request_args = request.args
        minhash_threshold = request_args.get("minhash_threshold", default=None, type=nullable_int)
        pichash_size = request_args.get("pichash_size", default=None, type=nullable_int)
        band_matches_required = request_args.get("band_matches_required", default=None, type=nullable_int)
        force_recalculation = request_args.get("force_recalculation", default=False, type=stringified_bool)
        # never disassembly in the server for this as we otherwise can't distinguish the type of matching server-side
        disassemble_locally = False
        if re_match := re.match(r"query/binary/mapped/(?P<base_addr>\d+)$", api_path):
            base_address = re_match.group("base_addr")
            return handle_raw_response(
                client.requestMatchesForMappedBinary(
                    binary=binary,
                    base_address=base_address,
                    minhash_threshold=minhash_threshold,
                    pichash_size=pichash_size,
                    band_matches_required=band_matches_required,
                    disassemble_locally=disassemble_locally,
                    force_recalculation=force_recalculation
                )
            )
        else:
            return handle_raw_response(
                client.requestMatchesForUnmappedBinary(
                    binary=binary,
                    minhash_threshold=minhash_threshold,
                    pichash_size=pichash_size,
                    band_matches_required=band_matches_required,
                    disassemble_locally=disassemble_locally,
                    force_recalculation=force_recalculation
                )
            )
    return Response(status=501)
