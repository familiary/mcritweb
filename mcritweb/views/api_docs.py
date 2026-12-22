"""The API reference: `/api/openapi.json` and the page `/api/docs` rendered from it (#448).

The backend describes its own REST API in an OpenAPI document at `GET /openapi.json`
(familiary/mcrit#335, added by familiary/mcrit#388). MCRITweb's `/api` forwards a subset of that API, sometimes under
another method, adds operations of its own and authenticates by the MCRITweb user's token,
so the backend's document is adapted rather than passed on: its server becomes `/api`, the
operations become exactly those `api.ROUTES` declares, each says the role it needs, and an
operation the backend's document lacks is described from its `ApiRoute` instead, so that
nothing the router answers goes undocumented. A route the router answers with 501, because
the installed `mcrit` lacks its client method, is left out.

A backend without the document (an mcrit before #388) still gets a reference: the same
routes, all described from `api.ROUTES`, which say so (`x-mcritweb-backend-spec: false`).
MCRITweb's other pages keep working against an older backend too.

These are not `api.bp` routes. That blueprint knows no session (`load_logged_in_user`
skips it) and keeps every answer out of the caches, while the page is an ordinary page of
a signed-in user, compressed and cached like the others; it holds no secret, since the
token its "Try it" forms send is fetched on a click from `admin.show_apitoken`.

The page is rendered here, on the server, rather than by Swagger UI or Redoc: those come
from a CDN, which labs running MCRITweb offline cannot reach and the Content-Security-Policy
would refuse. See docs/adr/0021-the-api-reference-is-a-page-of-our-own.md.
"""

import collections
import copy
import functools
import gzip
import hashlib
import inspect
import json
import re
import time

import requests
from flask import Blueprint, Response, current_app, g, render_template, request, url_for
from markupsafe import Markup, escape
from mcrit.client.McritClient import McritClient

from mcritweb import backend_errors, compression
from mcritweb.views import api, api_accounts, api_admin, api_workflows
from mcritweb.views.authentication import API_ROLES, login_required, token_required
from mcritweb.views.client import backend_version, get_client
from mcritweb.views.memo import app_memo
from mcritweb.views.utility import get_server_token, get_server_url

bp = Blueprint('api_docs', __name__, url_prefix='/api')

#: Seconds an adapted spec is used before the backend is asked again: with If-None-Match
#: when it sent an ETag, so that an unchanged document costs a 304 and no adapting.
SPEC_TTL = 300
#: (connect, read) seconds for the backend's document, shorter than the client's own: a
#: page of documentation should not sit out a slow backend, it has a copy to show.
SPEC_TIMEOUT = (3.05, 5)
#: How long the last good copy stands in for a backend that fails to answer, and how
#: long such a failure is remembered before the backend is asked again.
SPEC_STALE = 3600
SPEC_RETRY = 30
#: The largest document read from the backend. mcrit's is about 210 KB; one far past
#: that is not a description of this API, and is refused before it is parsed.
SPEC_MAX_BYTES = 2 * 1024 * 1024
#: The change to mcrit that serves the spec, named to the reader of a backend without one.
SPEC_CHANGE = "familiary/mcrit#388"

METHODS = ("GET", "POST", "PUT", "DELETE")
#: who may call an operation, as ApiRoute.role names it, worded for a reader
ROLE_LABELS = {
    "public": "no token",
    "user": "any account",
    "visitor": "visitor",
    "contributor": "contributor",
    "admin": "admin",
    "management": "management token",
}

#: The path parameter patterns ROUTES uses: the JSON Schema each stands for, and an
#: example value the pattern accepts. A new pattern has to be added here; the spec
#: refuses to describe a path it cannot fill in (testApiDocs.py checks every route).
PARAMETER_PATTERNS = {
    r"-?\d+": ({"type": "integer"}, "1"),
    r"\d+": ({"type": "integer", "minimum": 0}, "1"),
    r"[0-9]{1,18}": ({"type": "integer", "minimum": 0}, "1"),
    r"[0-9a-fA-F]+": ({"type": "string", "pattern": "^[0-9a-fA-F]+$"}, "0123456789abcdef01234567"),
    r"[0-9a-fA-F]{24}": ({"type": "string", "pattern": "^[0-9a-fA-F]{24}$"}, "0123456789abcdef01234567"),
    r"[a-fA-F0-9]{24}": ({"type": "string", "pattern": "^[0-9a-fA-F]{24}$"}, "0123456789abcdef01234567"),
    r"[0-9a-fA-F]{16}": ({"type": "string", "pattern": "^[0-9a-fA-F]{16}$"}, "0123456789abcdef"),
    r"[0-9a-fA-F]{64}": ({"type": "string", "pattern": "^[0-9a-fA-F]{64}$"}, "0123456789abcdef" * 4),
    r"[^/]+": ({"type": "string", "description": "Comma-separated ids."}, "1,2"),
}
LITERAL = re.compile(r"[A-Za-z0-9_./-]+")

#: What the body of an operation the backend's spec lacks is, by the argument builder
#: that reads it; a builder not named here reads no body.
BODY_TYPES = {
    api.report_arguments: "application/json",
    api.batch_arguments: "text/plain",
    api.update_arguments: "application/json",
    api.import_arguments: "application/json",
    api.reset_arguments: "application/json",
    api.tags_arguments: "application/json",
    api.binary_query_arguments: "application/octet-stream",
    api.binary_submission_arguments: "application/octet-stream",
}
#: MCRITweb's own handlers take a JSON object (api_admin.body_fields, which also reads
#: form fields) when they take a body at all, with these exceptions.
LOCAL_BODY_TYPES = {"loops": "text/plain", "delete_self": "application/json"}

#: The tags of MCRITweb's own operations whose first path segment no backend operation
#: shares, with what each covers.
LOCAL_TAGS = {
    "me": "Account", "auth": "Account", "capabilities": "Account",
    "admin": "Administration",
    "graphs": "Workflows", "selections": "Workflows", "uploads": "Workflows", "exports": "Workflows",
}
TAG_DESCRIPTIONS = {
    "Account": "The token owner's own account and preferences, answered by MCRITweb.",
    "Administration": "User and backend settings; these take an admin's management token.",
    "Workflows": "What the web pages compute from backend data, answered by MCRITweb.",
    "Tags": "Tags on families, samples and functions.",
    "MCRITweb": "Operations of MCRITweb's own.",
}

#: The tags of forwarded operations when the backend's document does not give them, by
#: the first segment of the path. Operations for admins are "Maintenance".
FALLBACK_TAGS = {
    "status": "Status", "version": "Status", "samples": "Samples", "families": "Families",
    "functions": "Functions", "jobs": "Jobs", "results": "Results", "matches": "Matching",
    "query": "Query", "search": "Search", "uniqueblocks": "Unique blocks",
    "import": "Import and export", "export": "Import and export",
}

#: The client methods that queue a job. The backend's document says so too (`x-mcrit-job`),
#: but a backend without one must not turn a GET that queues a job into a plain read.
JOB_METHODS = frozenset((
    "addBinarySample", "completeMinhashes", "deleteFamily", "deleteOrphanedQueueFiles",
    "deleteOrphanedSampleBinaries", "deleteSample", "rebuildBandDfIndex", "rebuildFunctionRangeIndex",
    "rebuildIndex", "rebuildPicBlockHashIndex", "recalculateMinHashes", "recalculatePicHashes",
    "recomputeFamilyStats", "repairMinHashes", "requestBandDfCutoffCoverage", "requestJobRerun",
    "requestMatchesCross", "requestMatchesForMappedBinary", "requestMatchesForSample",
    "requestMatchesForSampleVs", "requestMatchesForSmdaReport", "requestMatchesForUnmappedBinary",
    "requestUniqueBlocksForFamily", "requestUniqueBlocksForSamples",
))
#: MCRITweb's own handlers that queue one
JOB_HANDLERS = frozenset((api_workflows.function_analysis, api_workflows.promote_query))
#: those after which the token that was sent no longer works
ENDS_CREDENTIAL = frozenset((api_accounts.password, api_accounts.rotate_token, api_accounts.logout,
                             api_accounts.delete_self))
#: MCRITweb's own handlers that answer 204
EMPTY_HANDLERS = frozenset((api_admin.delete_user, api_accounts.delete_self, api_accounts.logout))

#: (name, JSON Schema type) of the query parameters MCRITweb itself reads, by the argument
#: builder or local handler. They fill in what the backend's document lacks, such as the
#: `confirm` MCRITweb asks of an unfiltered queue deletion, and are all an operation has
#: when the backend has no document.
_MATCHING = (("minhash_threshold", "integer"), ("pichash_size", "integer"), ("band_matches_required", "integer"),
             ("force_recalculation", "boolean"), ("band_df_cutoff", "integer"), ("preset", "string"))
_SHORTLIST = _MATCHING + (("shortlist_size", "integer"),)
_UNIQUE = (("covers_required", "integer"), ("min_instructions", "integer"), ("gentle_length_score", "boolean"),
           ("max_blocks_per_function", "integer"), ("demote_generic_blocks", "boolean"))
_SELECTORS = (("method", "string"), ("filter", "string"), ("state", "string"), ("sample_ids", "string"),
              ("job_ids", "string"), ("username", "string"))
_PAGES = (("funp", "integer"), ("funl", "integer"))
QUERY_PARAMETERS = {
    api.search_arguments: (("query", "string"), ("cursor", "string"), ("sort_by", "string"),
                           ("is_ascending", "boolean"), ("limit", "integer")),
    api.matching_arguments: _SHORTLIST,
    api.cross_arguments: _MATCHING + (("sample_group_only", "boolean"),),
    api.binary_query_arguments: _SHORTLIST,
    api.binary_submission_arguments: (("filename", "string"), ("family", "string"), ("version", "string"),
                                      ("is_dump", "boolean"), ("base_addr", "string"), ("bitness", "integer")),
    api.queue_arguments: (("start", "integer"), ("limit", "integer"), ("ascending", "boolean")) + _SELECTORS,
    api.queue_count_arguments: _SELECTORS,
    api.delete_queue_arguments: (("method", "string"), ("created_before", "string"),
                                 ("finished_before", "string"), ("confirm", "string")),
    api.export_arguments: (("compress", "boolean"),),
    api.tags_listing_arguments: (("entity", "string"),),
    api.unique_samples_arguments: _UNIQUE,
    api.unique_family_arguments: _UNIQUE,
    api.band_df_cutoff_arguments: (("band_df_cutoff", "integer"),),
    api_workflows.diagram: (("famid", "integer"), ("samid", "integer"), ("funid", "integer")),
    api_workflows.diff: (("format", "string"),),
    api_workflows.cross_result: (("order", "string"), ("custom", "string")),
    api_workflows.filtered_result: (("samp", "integer"), ("sampl", "integer")) + _PAGES,
    api_workflows.linkhunt: (("clup", "integer"), ("clul", "integer")) + _PAGES,
    api_workflows.function_analysis: _SHORTLIST,
}
#: What the builders that take a report read besides it (api.report_arguments)
REPORT_PARAMETERS = {"matching": _SHORTLIST, "function": (("exclude_self_matches", "boolean"),)}

FORBIDDEN = {"description": "The `apitoken` header is missing or unknown, its owner's role is below the one this "
                            "operation needs (`x-mcritweb-role`), or it is the wrong kind of token: a management "
                            "operation takes the management token, every other one the regular token."}
MANAGEMENT_NOTE = ("Send an admin's management token in the `apitoken` header; the regular token is refused.")


class SpecUnavailable(Exception):
    """The backend answered its spec with something that is not one."""


# --- the paths ROUTES declares --------------------------------------------------------

def _route_parts(pattern):
    """A ROUTES path split into its literal text and its named groups, as
    ("text", text) and ("group", name, inner pattern, optional)."""
    parts, index = [], 0
    while index < len(pattern):
        if pattern.startswith("(?P<", index):
            name_end = pattern.index(">", index)
            depth, cursor = 1, name_end + 1
            while depth:
                character = pattern[cursor]
                if character == "\\":
                    cursor += 2
                    continue
                depth += {"(": 1, ")": -1}.get(character, 0)
                cursor += 1
            optional = pattern.startswith("?", cursor)
            parts.append(("group", pattern[index + 4:name_end], pattern[name_end + 1:cursor - 1], optional))
            index = cursor + optional
        else:
            literal = LITERAL.match(pattern, index)
            if literal is None:
                raise ValueError(f"Cannot describe the API path {pattern!r}: unexpected {pattern[index:]!r}")
            parts.append(("text", literal.group()))
            index = literal.end()
    return parts


def path_variants(route):
    """The OpenAPI paths one ApiRoute answers: one, or two where an optional literal
    group (`(?P<summary>/summary)?`) adds a suffix. Each is a dict of `path`, its path
    `parameters` as (name, schema, example) and the optional groups it `includes`."""
    variants = [{"path": "/", "parameters": [], "includes": ()}]
    for part in _route_parts(route.path):
        if part[0] == "text":
            for variant in variants:
                variant["path"] += part[1]
            continue
        _, name, inner, optional = part
        if optional:
            if not LITERAL.fullmatch(inner):
                raise ValueError(f"Cannot describe the optional part {inner!r} of {route.path!r}")
            variants += [dict(variant, path=variant["path"] + inner, includes=variant["includes"] + (name,),
                              parameters=list(variant["parameters"])) for variant in variants]
            continue
        alternatives = inner.split("|")
        if len(alternatives) > 1 and all(LITERAL.fullmatch(choice) for choice in alternatives):
            schema, example = {"type": "string", "enum": alternatives}, alternatives[0]
        elif inner in PARAMETER_PATTERNS:
            schema, example = PARAMETER_PATTERNS[inner]
        else:
            raise ValueError(f"Add the path parameter pattern {inner!r} of {route.path!r} to PARAMETER_PATTERNS")
        for variant in variants:
            variant["path"] += "{" + name + "}"
            variant["parameters"].append((name, schema, example))
    for variant in variants:
        if not re.fullmatch(route.path, example_path(variant)[1:]):
            raise ValueError(f"The example path {example_path(variant)!r} does not match {route.path!r}")
    return variants


def example_path(variant):
    path = variant["path"]
    for name, _, example in variant["parameters"]:
        path = path.replace("{" + name + "}", example)
    return path


def skeleton(path):
    """A path with its parameters' names left out, which is what two descriptions of
    one endpoint share."""
    return re.sub(r"\{[^}]*\}", "{}", path.rstrip("/") or "/")


# --- adapting the backend's spec ------------------------------------------------------

def _camel(name):
    head, *rest = name.split("_")
    return head + "".join(word[:1].upper() + word[1:] for word in rest)


def _summary(function):
    """The first sentence of a docstring, without the "GET /path: " it may start with."""
    doc = inspect.getdoc(function) or ""
    paragraph = " ".join(doc.split("\n\n")[0].split())
    paragraph = re.sub(r"^(?:GET|POST|PUT|DELETE)(?:/(?:GET|POST|PUT|DELETE))* [^ ]+: ", "", paragraph)
    sentence = re.split(r"(?<=\.)\s", paragraph, maxsplit=1)[0]
    return sentence[:1].upper() + sentence[1:]


def _resolve(spec, value):
    """A component a `$ref` points at, or the value itself."""
    seen = 0
    while isinstance(value, dict) and isinstance(value.get("$ref"), str) and value["$ref"].startswith("#/") and seen < 8:
        target = spec
        for key in value["$ref"][2:].split("/"):
            target = target.get(key.replace("~1", "/").replace("~0", "~"), {}) if isinstance(target, dict) else {}
        value, seen = target, seen + 1
    return value


def _is_username_header(spec, parameter):
    """The `username` header the backend attributes a job by. MCRITweb sends the token
    owner's name itself and ignores a caller's."""
    if isinstance(parameter, dict) and parameter.get("$ref") == "#/components/parameters/username":
        return True
    resolved = _resolve(spec, parameter)
    return isinstance(resolved, dict) and resolved.get("in") == "header" and str(resolved.get("name", "")).lower() == "username"


def _path_parameters(variant, described=()):
    """The path parameters of a variant, described as the backend described the
    parameter at the same position, when it did."""
    parameters = []
    for position, (name, schema, example) in enumerate(variant["parameters"]):
        parameter = {"name": name, "in": "path", "required": True, "schema": dict(schema), "example": example}
        if position < len(described) and described[position].get("description"):
            parameter["description"] = described[position]["description"]
        parameters.append(parameter)
    return parameters


def _backend_operations(spec):
    """{skeleton: [(method, operation, path item)]} for every operation of the spec."""
    found = {}
    for path, item in (spec.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if method.upper() in METHODS and isinstance(operation, dict):
                found.setdefault(skeleton(path), []).append((method.upper(), path, operation, item))
    return found


def _client_names(route):
    """The client method of a route and its aliases (api.CLIENT_METHOD_ALIASES): the
    names the backend may give the operation."""
    return {route.client_method} | {alias for alias, target in api.CLIENT_METHOD_ALIASES.items()
                                    if target == route.client_method}


def _counterpart(candidates, route, used):
    """The backend operation a route forwards to among those at its path: the one whose
    `x-mcrit-client` or operationId is its client method (or an alias of it), else one
    named with a suffix, as the backend has to make each operationId unique; under the
    route's own method where there are several. The method can differ: the backend
    takes the maintenance operations as GET, MCRITweb only as POST."""
    if not route.client_method:
        return None
    names = _client_names(route)
    unused = [candidate for candidate in candidates if id(candidate[2]) not in used]
    for named in (lambda operation: operation.get("x-mcrit-client") in names,
                  lambda operation: operation.get("operationId") in names,
                  lambda operation: str(operation.get("operationId", "")).startswith(route.client_method)):
        matches = [candidate for candidate in unused if named(candidate[2])]
        if matches:
            return next((candidate for candidate in matches if candidate[0] == route.method), matches[0])
    return None


def _query_parameters(route):
    """The query parameters MCRITweb reads for a route: those its argument builder
    declares, and those of QUERY_PARAMETERS."""
    builder = route.local_handler or route.arguments
    parameters = []
    if builder is api.listing:
        parameters = [{"name": name, "in": "query", "required": False, "schema": {"type": "integer", "default": 0}}
                      for name in ("start", "limit")]
    if isinstance(builder, functools.partial):
        if builder.func is api.query_options:
            for name, default in builder.keywords.items():
                schema = {"type": "boolean" if isinstance(default, bool) else "integer" if isinstance(default, int) else "string"}
                if default is not None:
                    schema["default"] = default
                parameters.append({"name": name, "in": "query", "required": False, "schema": schema})
            return parameters
        extra = tuple(entry for option, entries in REPORT_PARAMETERS.items() if builder.keywords.get(option)
                      for entry in entries) if builder.func is api.report_arguments else ()
        builder = builder.func
    else:
        extra = ()
    return parameters + [{"name": name, "in": "query", "required": False, "schema": {"type": kind}}
                         for name, kind in QUERY_PARAMETERS.get(builder, ()) + extra]


def _request_body(route):
    if route.local_handler is not None:
        name = route.local_handler.__name__
        if route.method not in ("POST", "PUT") and name not in LOCAL_BODY_TYPES:
            return None
        content_type = LOCAL_BODY_TYPES.get(name, "application/json")
    else:
        builder = route.arguments
        builder = builder.func if isinstance(builder, functools.partial) else builder
        content_type = BODY_TYPES.get(builder)
        if builder in (api.unique_samples_arguments, api.unique_family_arguments) and route.method == "POST":
            content_type = "application/json"
        if content_type is None:
            return None
    return {"required": False, "content": {content_type: {}}}


def _described_by_route(route, variant, tag):
    """An operation the backend's spec lacks, from what its ApiRoute declares."""
    operation = {"tags": [tag], "parameters": _path_parameters(variant) + _query_parameters(route)}
    if route.local_handler is not None:
        operation["summary"] = _summary(route.local_handler)
        operation["description"] = "Answered by MCRITweb itself, not forwarded to the MCRIT backend."
        operation["x-mcritweb-local"] = True
    else:
        method = getattr(McritClient, route.client_method, None)
        operation["summary"] = _summary(method) if method is not None else ""
        operation["description"] = (f"The backend's OpenAPI document does not describe this operation; MCRITweb forwards it "
                                    f"to `McritClient.{route.client_method}`.")
    body = _request_body(route)
    if body is not None:
        operation["requestBody"] = body
    status = "204" if route.local_handler in EMPTY_HANDLERS else "200"
    operation["responses"] = {status: {"description": "Done."}}
    return operation


def _adapted_from_backend(spec, route, variant, candidate):
    method, _, operation, item = candidate
    operation = copy.deepcopy(operation)
    parameters = list(item.get("parameters") or []) + list(operation.get("parameters") or [])
    described = [_resolve(spec, parameter) for parameter in parameters if _resolve(spec, parameter).get("in") == "path"]
    kept = [parameter for parameter in parameters
            if _resolve(spec, parameter).get("in") != "path" and not _is_username_header(spec, parameter)]
    named = {_resolve(spec, parameter).get("name") for parameter in kept}
    kept += [parameter for parameter in _query_parameters(route) if parameter["name"] not in named]
    operation["parameters"] = _path_parameters(variant, described) + kept
    operation.pop("x-mcrit-client", None)
    # every /api route takes the token, whatever the backend asks for
    operation.pop("security", None)
    operation.pop("servers", None)
    return operation


def _tag_for(route, variant, backend_tags):
    """The tag of an operation the backend's document lacks."""
    first = variant["path"].strip("/").split("/")[0]
    if first in backend_tags:
        return backend_tags[first]
    if "tags" in variant["path"].split("/"):
        return "Tags"
    if route.client_method and route.role in ("admin", "management"):
        return "Maintenance"
    return LOCAL_TAGS.get(first) or FALLBACK_TAGS.get(first, "MCRITweb")


def _pascal(name):
    camel = _camel(name.replace("-", "_"))
    return camel[:1].upper() + camel[1:]


def _unique(operation_id, taken, method, path):
    """`operation_id`, or a variant of it no other operation has: with the method when
    the one that has it is at the same path, else with what ends the path; then
    numbered. `taken` maps each operationId given so far to its path."""
    last = ([segment for segment in path.strip("/").split("/") if segment] or [""])[-1]
    by_path = "By" + _pascal(last.strip("{}")) if last.startswith("{") else _pascal(last)
    suffixes = [method.capitalize(), by_path]
    if taken.get(operation_id) != path:
        suffixes.reverse()
    for candidate in [operation_id] + [operation_id + suffix for suffix in suffixes]:
        if candidate not in taken:
            return candidate
    number = 2
    while f"{operation_id}{number}" in taken:
        number += 1
    return f"{operation_id}{number}"


def adapt(backend, mcritweb_version):
    """The backend's OpenAPI document as MCRITweb's `/api` answers it, without `servers`,
    which depend on the request."""
    found = _backend_operations(backend)
    used = set()
    # the tag of each first path segment, as the backend's own operations there have it
    backend_tags = {}
    for operations in found.values():
        for _, path, operation, _ in operations:
            first = path.strip("/").split("/")[0]
            if operation.get("tags") and first and not first.startswith("{"):
                backend_tags.setdefault(first, operation["tags"][0])

    entries = []
    for route in api.ROUTES:
        # without its client method the router answers 501
        if not api.route_available(route):
            continue
        for variant in path_variants(route):
            candidate = _counterpart(found.get(skeleton(variant["path"]), []), route, used)
            if candidate is not None:
                used.add(id(candidate[2]))
                operation = _adapted_from_backend(backend, route, variant, candidate)
            else:
                operation = _described_by_route(route, variant, _tag_for(route, variant, backend_tags))
            entries.append((route, variant, operation, candidate))

    # the backend's operationIds first where they name the client method, as they are
    # unique among themselves; then the others, named after their client method or handler
    taken = {}
    for route, variant, operation, candidate in entries:
        operation_id = operation.get("operationId")
        if (candidate is not None and operation_id not in taken and isinstance(operation_id, str)
                and (operation_id in _client_names(route) or operation_id.startswith(route.client_method))):
            taken[operation_id] = variant["path"]
        else:
            operation.pop("operationId", None)
    for route, variant, operation, _ in entries:
        if "operationId" not in operation:
            base = route.client_method or _camel(route.local_handler.__name__)
            base += "".join(_pascal(name) for name in variant["includes"])
            operation["operationId"] = _unique(base, taken, route.method, variant["path"])
            taken[operation["operationId"]] = variant["path"]

    paths = {}
    for route, variant, operation, _ in entries:
        operation["responses"] = dict(operation.get("responses") or {"200": {"description": "Done."}})
        # MCRITweb answers 403 itself, for a token or a role; a 403 of the backend (a browser it
        # refuses) is not one this request can meet, since MCRITweb is the one sending it
        operation["responses"]["403"] = FORBIDDEN
        operation["x-mcritweb-role"] = route.role
        if route.role == "management":
            operation["description"] = " ".join(filter(None, (operation.get("description"), MANAGEMENT_NOTE)))
        if route.client_method in JOB_METHODS or route.local_handler in JOB_HANDLERS:
            operation["x-mcrit-job"] = True
        if route.client_method:
            operation["x-mcrit-client"] = route.client_method
        item = paths.setdefault(variant["path"], {})
        if route.method.lower() in item:
            raise ValueError(f"Two routes describe {route.method} {variant['path']}")
        item[route.method.lower()] = operation

    # the two routes that take no token, outside the router
    for path, handler in (("/auth/token", api_accounts.login), ("/auth/register", api_accounts.register)):
        paths.setdefault(path, {})["post"] = {
            "tags": ["Account"], "operationId": _unique(_camel(handler.__name__), taken, "POST", path),
            "summary": _summary(handler), "description": "Answered by MCRITweb itself. Takes no token; the body must be JSON.",
            "security": [], "requestBody": {"required": True, "content": {"application/json": {}}},
            "responses": {"200": {"description": "Done."}}, "x-mcritweb-role": "public", "x-mcritweb-local": True}
        taken[paths[path]["post"]["operationId"]] = path
    paths["/auth/register"]["post"]["responses"] = {"201": {"description": "The first account: the instance is set up."},
                                                    "202": {"description": "Registration submitted."}}

    # this document itself, which /api answers too (openapi_json, outside the router)
    paths.setdefault("/openapi.json", {})["get"] = {
        "tags": ["MCRITweb"], "operationId": _unique("getOpenApiDocument", taken, "GET", "/openapi.json"),
        "summary": "This reference as an OpenAPI document.",
        "description": "Answered by MCRITweb itself, to a token of any role.", "parameters": [],
        "responses": {"200": {"description": "The document.", "content": {"application/json": {}}}, "403": FORBIDDEN},
        "x-mcritweb-role": "user", "x-mcritweb-local": True}

    components = copy.deepcopy(backend.get("components") or {})
    (components.get("parameters") or {}).pop("username", None)
    unauthorized = (components.get("responses") or {}).get("Unauthorized")
    if isinstance(unauthorized, dict):
        # MCRITweb answers a missing or unknown token with 403; a 401 can only be the
        # backend refusing MCRITweb's own token, which is a fault of the deployment
        unauthorized["description"] = ("The MCRIT backend refused MCRITweb's own token: the deployment is "
                                       "misconfigured. A missing or unknown MCRITweb token is answered with 403.")
    schemes = components.setdefault("securitySchemes", {})
    scheme = schemes.setdefault("apitoken", {"type": "apiKey", "in": "header", "name": "apitoken"})
    scheme["description"] = ("The MCRITweb user's own API token, shown on the Settings page, which carries that user's "
                             "role. Not the MCRIT backend's token: MCRITweb sends that one itself.")

    used_tags = []
    for item in paths.values():
        for operation in item.values():
            for tag in operation.get("tags", []):
                if tag not in used_tags:
                    used_tags.append(tag)
    declared = [tag for tag in backend.get("tags") or [] if isinstance(tag, dict) and tag.get("name")]
    parents = {tag.get("parent") for tag in declared if tag["name"] in used_tags}
    tags = [copy.deepcopy(tag) for tag in declared if tag["name"] in used_tags or tag["name"] in parents]
    named = {tag["name"] for tag in tags}
    tags += [{"name": tag, "description": TAG_DESCRIPTIONS.get(tag, "")} for tag in used_tags if tag not in named]

    info = copy.deepcopy(backend.get("info") or {})
    backend_version = info.get("version", "")
    info.update(title="MCRITweb API", version=mcritweb_version,
                description=("MCRITweb's token API: the operations of the MCRIT backend it forwards, under the role each "
                             "needs, and those it answers itself. Send the `apitoken` header with every request."))
    adapted = {"openapi": backend.get("openapi", "3.2.0"), "info": info}
    if "jsonSchemaDialect" in backend:
        adapted["jsonSchemaDialect"] = backend["jsonSchemaDialect"]
    adapted.update({"security": [{"apitoken": []}], "tags": tags, "paths": paths, "components": components,
                    "x-mcrit-version": backend_version})
    return adapted


# --- fetching it ----------------------------------------------------------------------

#: One backend's document, as kept in the memo `openapi_spec`. `digest` names the adapted spec; `checked_at` is when the
#: backend was last asked and `good_at` when it last answered, both time.monotonic().
CachedSpec = collections.namedtuple("CachedSpec", "spec digest backend_etag version checked_at good_at")


def _body_of(response):
    """The bytes of the backend's answer, refusing one over SPEC_MAX_BYTES before it is
    read whole."""
    try:
        declared = int(response.headers.get("Content-Length", 0))
    except (TypeError, ValueError):
        declared = 0
    if declared > SPEC_MAX_BYTES:
        raise SpecUnavailable(f"{declared} bytes, over the {SPEC_MAX_BYTES} a document may have")
    if hasattr(response, "iter_content"):
        body = bytearray()
        for chunk in response.iter_content(64 * 1024):
            body += chunk
            if len(body) > SPEC_MAX_BYTES:
                raise SpecUnavailable(f"over the {SPEC_MAX_BYTES} bytes a document may have")
        return bytes(body)
    body = response.content or b""
    if len(body) > SPEC_MAX_BYTES:
        raise SpecUnavailable(f"{len(body)} bytes, over the {SPEC_MAX_BYTES} a document may have")
    return body


def _cached(spec, backend_etag, now):
    canonical = json.dumps(spec, separators=(",", ":")).encode()
    return CachedSpec(spec, hashlib.sha256(canonical).hexdigest(), backend_etag,
                      str(spec.get("x-mcrit-version") or ""), now, now), canonical


def _from_routes(now):
    """The reference of a backend without a document: every route, described from
    api.ROUTES alone."""
    version = backend_version(get_client())
    spec = adapt({"info": {"version": version}, "paths": {}}, current_app.config.get("MCRITWEB_VERSION", ""))
    spec["x-mcritweb-backend-spec"] = False
    spec["info"]["description"] += (f" The MCRIT backend (version {version}) serves no OpenAPI document of its own "
                                    f"({SPEC_CHANGE}), so this one lists every operation and its role, but the "
                                    "parameters, bodies and responses of forwarded operations are incomplete.")
    return _cached(spec, None, now)[0]


def _adapted(response, now):
    """A CachedSpec of a backend's 200 or 404, or SpecUnavailable for anything else."""
    if response.status_code == 404:
        return _from_routes(now)
    if response.status_code != 200:
        raise SpecUnavailable(f"status {response.status_code}")
    try:
        backend = json.loads(_body_of(response))
    except (ValueError, RecursionError):
        raise SpecUnavailable("not JSON") from None
    if not isinstance(backend, dict) or not isinstance(backend.get("paths"), dict):
        raise SpecUnavailable("not an OpenAPI document")
    spec = adapt(backend, current_app.config.get("MCRITWEB_VERSION", ""))
    cached, canonical = _cached(spec, response.headers.get("ETag"), now)
    # MCRITweb's own token for the backend goes nowhere a user can read it. The backend
    # has no business putting it in its document, but nothing here takes that on trust
    server_token = get_server_token()
    if server_token and len(server_token) >= 8 and server_token.encode() in canonical:
        raise SpecUnavailable("it contains the token MCRITweb uses for the backend")
    return cached


def adapted_spec():
    """The CachedSpec of the configured backend.

    Reused for SPEC_TTL seconds, then revalidated with the backend's ETag. A backend that
    fails to answer, or answers something unusable, is logged and the last good copy is
    used for up to SPEC_STALE seconds, asking again every SPEC_RETRY; without one, the
    failure is raised."""
    memo = app_memo(current_app, "openapi_spec", 4)
    key = get_server_url()
    cached = memo.lookup(key)
    now = time.monotonic()
    if cached is not None and now - cached.checked_at < SPEC_TTL:
        return cached
    revalidate = cached is not None and cached.backend_etag
    try:
        response = get_client(raw_responses=True).getOpenApiSpec(
            etag=cached.backend_etag if revalidate else None, timeout=SPEC_TIMEOUT)
        try:
            if response.status_code == 304 and revalidate:
                fresh = cached._replace(checked_at=now, good_at=now)
            else:
                fresh = _adapted(response, now)
        finally:
            getattr(response, "close", lambda: None)()
    except (requests.RequestException, SpecUnavailable) as error:
        if cached is None or now - cached.good_at > SPEC_STALE:
            raise
        current_app.logger.warning("The MCRIT backend's OpenAPI document could not be read again (%s); "
                                   "using the copy of %d seconds ago", error, now - cached.good_at)
        memo.store(key, cached._replace(checked_at=now - SPEC_TTL + SPEC_RETRY))
        return cached
    memo.store(key, fresh)
    return fresh


def _served(cached):
    """(body, ETag) of the spec as this request's /api/openapi.json answers it: with the
    server under this deployment's prefix, which is all that differs between requests."""
    script_root = request.script_root
    def serialize():
        body = json.dumps(dict(cached.spec, servers=[{"url": script_root + "/api"}])).encode()
        return body, hashlib.sha256(cached.digest.encode() + b"\0" + script_root.encode()).hexdigest()[:32]
    return app_memo(current_app, "openapi_body", 8).get((cached.digest, script_root), serialize)


def _gzipped(body, etag):
    return app_memo(current_app, "openapi_gzip", 4).get(
        etag, lambda: gzip.compress(body, compresslevel=compression.LEVEL, mtime=0))


UNUSABLE = "The MCRIT backend did not answer a usable OpenAPI document."


# --- the routes -----------------------------------------------------------------------

def session_or_token(view):
    """A signed-in user, or a caller with an API token of any role, pending included.
    The spec describes the API and holds nothing of the instance's data. A management
    token is refused: it opens the management operations and nothing else (#345)."""
    @functools.wraps(view)
    def with_regular_token(**kwargs):
        if g.api_management:
            return Response(status=403)
        return view(**kwargs)

    @functools.wraps(view)
    def wrapped_view(**kwargs):
        if g.user is None and "apitoken" in request.headers:
            return token_required(allow_pending=True)(with_regular_token)(**kwargs)
        return login_required(view)(**kwargs)
    return wrapped_view


@bp.route('/openapi.json')
@session_or_token
def openapi_json():
    try:
        cached = adapted_spec()
    except requests.RequestException as error:
        current_app.logger.warning("MCRIT backend unreachable for its OpenAPI document: %r", error)
        return Response(status=backend_errors.status_for(error))
    except SpecUnavailable as error:
        current_app.logger.warning("MCRIT backend answered no usable OpenAPI document: %s", error)
        return {"status": "failed", "data": {"message": UNUSABLE}}, 502
    # not jsonify, which sorts the keys: the order of the paths and tags is the reading order
    body, etag = _served(cached)
    response = Response(body, mimetype="application/json")
    # gzipped once per document here rather than on every answer by compression.compress,
    # which leaves a body that is already encoded alone
    if (current_app.config.get("MCRITWEB_COMPRESS_RESPONSES", True) and compression.wants_gzip()
            and compression.MIN_SIZE <= len(body) <= compression.MAX_SIZE):
        response.set_data(_gzipped(body, etag))
        response.headers["Content-Encoding"] = "gzip"
        response.headers.add("Vary", "Accept-Encoding")
        etag += "-gzip"
    response.set_etag(etag)
    # kept by the browser, which asks again each time and is answered 304 while it holds
    # the current one; never by a shared cache, since it is behind a sign-in
    response.headers["Cache-Control"] = "private, no-cache"
    return response.make_conditional(request)


@bp.route('/docs')
@login_required
def docs():
    try:
        cached = adapted_spec()
    except requests.RequestException as error:
        current_app.logger.warning("MCRIT backend unreachable for its OpenAPI document: %r", error)
        return render_template("api_docs.html", spec=None, failure="The MCRIT backend could not be reached."), 502
    except SpecUnavailable as error:
        current_app.logger.warning("MCRIT backend answered no usable OpenAPI document: %s", error)
        return render_template("api_docs.html", spec=None, failure=UNUSABLE), 502
    body, etag = _served(cached)
    # the reference is most of the page and the same for everyone of one role, so it is
    # rendered once per document, role and address; the frame around it is not, since it
    # carries the user's name, the CSRF token and the script nonce
    key = (etag, g.user.role, request.host_url)
    def reference():
        model = page_model(json.loads(body))
        return model, Markup(render_template("api_docs_reference.html", **model))
    model, reference_html = app_memo(current_app, "api_docs_page", 8).get(key, reference)
    return render_template("api_docs.html", reference=reference_html, **model)


# --- the page -------------------------------------------------------------------------

#: `code`, ``code`` and [text](#anchor), the Markdown that descriptions use
DESCRIBED = re.compile(r"``(.+?)``|`([^`]+)`|\[([^\]]+)\]\(#([A-Za-z][\w-]*)\)")


def describe(text, inline=False, anchors=frozenset()):
    """A description as markup: escaped, its paragraphs kept (run together when `inline`,
    for a table cell), `code` and ``code`` set as code, and a [link](#anchor) linked when
    the page has that anchor, else left as its text. Nothing else of Markdown is honoured,
    and nothing of HTML."""
    def marked(match):
        if match.group(3) is not None:
            if match.group(4) in anchors:
                return f'<a href="#{match.group(4)}">{match.group(3)}</a>'
            return match.group(3)
        return f"<code>{match.group(1) or match.group(2)}</code>"
    paragraphs = [paragraph.strip() for paragraph in re.split(r"\n\s*\n", str(text or "")) if paragraph.strip()]
    # escaped first, so that every group above is already text, and the anchor a word
    rendered = [DESCRIBED.sub(marked, str(escape(paragraph))) for paragraph in paragraphs]
    if inline:
        return Markup(" ".join(rendered))
    return Markup("".join(f"<p>{paragraph}</p>" for paragraph in rendered))


def _type_of(spec, schema):
    schema = schema or {}
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "enum" in schema:
        return " | ".join(str(value) for value in schema["enum"])
    kind = schema.get("type", "")
    if isinstance(kind, list):
        kind = " | ".join(kind)
    if "allOf" in schema:
        # mcrit's success answers: the envelope, with what its `data` holds
        names = [part["$ref"].rsplit("/", 1)[-1] for part in schema["allOf"] if "$ref" in part]
        fields = [f"{name}: {_type_of(spec, value) or 'any'}" for part in schema["allOf"]
                  for name, value in (part.get("properties") or {}).items()]
        return " with ".join(filter(None, (" and ".join(names), ", ".join(fields))))
    if kind == "array":
        return f"array of {_type_of(spec, schema.get('items')) or 'values'}"
    return kind + (f" ({schema['format']})" if schema.get("format") else "")


def _python(route, variant, operation, base):
    """The McritClient call for an operation, or None for one the client does not make."""
    if not route or not route.client_method:
        return None
    method = getattr(McritClient, route.client_method, None)
    if method is None:
        return None
    signature = inspect.signature(method)
    arguments = [name for name, parameter in signature.parameters.items()
                 if name != "self" and parameter.default is inspect.Parameter.empty
                 and parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)]
    arguments += [f"{name}=True" for name in variant["includes"] if name in signature.parameters]
    call = f"client.{route.client_method}({', '.join(arguments)})"
    lines = ["from mcrit.client.McritClient import McritClient", "",
             f'client = McritClient(mcrit_server="{base}", apitoken=TOKEN)']
    if operation.get("x-mcrit-job"):
        lines += [f"job_id = {call}", "result = client.awaitResult(job_id)"]
    else:
        lines.append(f"answer = {call}")
    return "\n".join(lines)


def _curl(method, path, parameters, body_type, base, public):
    for parameter in parameters or []:
        if parameter["in"] == "path":
            path = path.replace("{" + parameter["name"] + "}", str(parameter.get("example") or parameter["name"]))
    command = ["curl"]
    if method != "GET":
        command.append(f"-X {method}")
    if not public:
        command.append('-H "apitoken: $MCRITWEB_TOKEN"')
    if body_type == "application/octet-stream":
        command.append('-H "Content-Type: application/octet-stream" --data-binary @sample.bin')
    elif body_type == "text/plain":
        command.append('-H "Content-Type: text/plain" --data "1,2,3"')
    elif body_type:
        command.append(f'-H "Content-Type: {body_type}" --data @body.json')
    command.append(f'"{base}{path}"')
    return " \\\n  ".join(command)


def _example_text(value):
    """An example as it is typed into the form: a list as comma-separated items, which is
    how these paths and selectors take several."""
    if isinstance(value, (list, tuple)):
        return ",".join(_example_text(item) for item in value)
    if isinstance(value, (bool, dict)):
        return json.dumps(value)
    return "" if value is None else str(value)


def _parameter_rows(spec, parameters):
    rows = []
    for parameter in parameters or []:
        parameter = _resolve(spec, parameter)
        if not isinstance(parameter, dict) or not parameter.get("name"):
            continue
        schema = parameter.get("schema") or {}
        rows.append({"name": parameter["name"], "in": parameter.get("in", ""), "type": _type_of(spec, schema),
                     "required": bool(parameter.get("required")), "description": parameter.get("description") or schema.get("description", ""),
                     "example": _example_text(parameter.get("example", schema.get("default"))), "enum": schema.get("enum")})
    return rows


def _response_rows(spec, responses):
    rows = []
    for code, response in (responses or {}).items():
        response = _resolve(spec, response)
        if not isinstance(response, dict):
            continue
        content = response.get("content") or {}
        types = [f"{content_type}: {_type_of(spec, (body or {}).get('schema'))}".rstrip(": ") for content_type, body in content.items()]
        rows.append({"code": str(code), "description": response.get("description", ""), "types": types})
    return rows


def _routes_by_operation():
    """{(METHOD, path): (route, variant)} for every path ROUTES answers."""
    found = {}
    for route in api.ROUTES:
        for variant in path_variants(route):
            found.setdefault((route.method, variant["path"]), (route, variant))
    return found


def _can_try(role):
    """Whether the signed-in user can send an operation of `role` from the page, and if
    not, why not."""
    user_role = g.user.role
    if role == "management":
        return False, ("This operation takes an admin's management token, which Settings shows once when it is "
                       "issued; send it from your own client.")
    if role != "public" and user_role not in API_ROLES:
        return False, "Your account is pending: this page has no API token to use until an admin approves it."
    if role in api.ROLE_PERMISSIONS and user_role not in api.ROLE_PERMISSIONS[role]:
        return False, f"This operation needs the {ROLE_LABELS[role]} role; your account is a {user_role}."
    return True, ""


def page_model(spec):
    """What api_docs.html renders: the operations grouped by tag, in the spec's order."""
    server = spec["servers"][0]["url"]
    base = request.host_url.rstrip("/") + server
    routes = _routes_by_operation()
    tag_order = [tag["name"] for tag in spec.get("tags", [])]
    tag_info = {tag["name"]: tag for tag in spec.get("tags", [])}
    groups = {}
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            method = method.upper()
            if method not in METHODS:
                continue
            route, variant = routes.get((method, path), (None, {"includes": ()}))
            parameters = _parameter_rows(spec, operation.get("parameters"))
            body = _resolve(spec, operation.get("requestBody")) or None
            body_types = list((body or {}).get("content") or {})
            role = operation.get("x-mcritweb-role", "")
            enabled, reason = _can_try(role)
            public = operation.get("security") == []
            entry = {
                "id": operation["operationId"], "method": method, "path": path,
                "summary": operation.get("summary", ""), "description": operation.get("description", ""),
                "tags": operation.get("tags") or ["MCRITweb"], "role": role, "role_label": ROLE_LABELS.get(role, role),
                "client_method": operation.get("x-mcrit-client"), "local": bool(operation.get("x-mcritweb-local")),
                "job": bool(operation.get("x-mcrit-job")), "deprecated": bool(operation.get("deprecated")),
                "parameters": parameters, "body": body, "body_types": body_types,
                "responses": _response_rows(spec, operation.get("responses")),
                "curl": _curl(method, path, parameters, body_types[0] if body_types else None, base, public),
                "python": _python(route, variant, operation, base),
                "try_enabled": enabled, "try_reason": reason, "public": public,
                "deletes": method == "DELETE" or bool(route and route.deletes),
                # these replace or revoke the token they are sent with
                "ends_credential": bool(route) and route.local_handler in ENDS_CREDENTIAL,
                # a write, a deletion or a queued job is sent only after a dialog
                "confirm": method != "GET" or bool(operation.get("x-mcrit-job")),
            }
            groups.setdefault(entry["tags"][0], []).append(entry)
    ordered = [tag for tag in tag_order if tag in groups] + [tag for tag in groups if tag not in tag_order]
    sections = []
    for tag in ordered:
        info = tag_info.get(tag, {})
        parent = info.get("parent")
        # the name, not the summary: mcrit's summaries are sentences, too long for the index
        sections.append({"tag": tag, "label": f"{parent} › {tag}" if parent else tag,
                         "description": info.get("description") or info.get("summary", ""), "operations": groups[tag],
                         "anchor": "tag-" + re.sub(r"[^A-Za-z0-9]+", "-", tag).strip("-").lower()})
    result_operation = spec["paths"].get("/jobs/{job_id}/result", {}).get("get", {}).get("operationId")
    anchors = {operation["id"] for section in sections for operation in section["operations"]}
    anchors |= {section["anchor"] for section in sections}
    return {"spec": spec, "backend_spec": spec.get("x-mcritweb-backend-spec", True), "spec_change": SPEC_CHANGE,
            "sections": sections, "server": server, "base": base, "info": spec.get("info", {}),
            "mcrit_version": spec.get("x-mcrit-version", ""), "count": sum(len(group) for group in groups.values()),
            "result_operation": result_operation, "failure": None,
            "describe": functools.partial(describe, anchors=frozenset(anchors)),
            "spec_url": url_for("api_docs.openapi_json"), "show_apitoken_url": url_for("admin.show_apitoken"),
            "can_fetch_token": g.user.role in API_ROLES}
