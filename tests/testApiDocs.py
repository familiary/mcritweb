"""The API reference (#448): /api/openapi.json, adapted from the backend's OpenAPI document
(familiary/mcrit#388), and the page /api/docs rendered from it.

The backend's document is tests/fixtures/openapi.json, which the fakes answer
getOpenApiSpec with. A test that needs another answer sets `getOpenApiSpec` on the fake,
which every raw variant of it copies.
"""

import copy
import dataclasses
import gzip
import html
import json
import logging
import pathlib
import re
import types

import pytest
import requests
import themeCss
from fixtureData import RawResponse, load
from flask import Response

from mcritweb import db
from mcritweb.views import api, api_accounts, api_docs

SPEC_URL = "/api/openapi.json"
TEMPLATES = pathlib.Path(__file__).resolve().parent.parent / "mcritweb" / "templates"


def answering(document=None, status=200, backend_etag=None, calls=None):
    """A getOpenApiSpec that answers `document` (the fixture by default), and 304 to a
    request that revalidates `backend_etag`; `calls` gets the ETag each call sent."""
    def getOpenApiSpec(etag=None, timeout=None):
        if calls is not None:
            calls.append(etag)
        if backend_etag is not None and etag == backend_etag:
            return RawResponse(304)
        response = RawResponse(status, load("openapi") if document is None else document)
        if backend_etag is not None:
            response.headers["ETag"] = backend_etag
        return response
    return getOpenApiSpec


def served_spec(client):
    response = client.get(SPEC_URL)
    assert response.status_code == 200, response.data
    return response.get_json()


def available_variants():
    """(route, variant) of everything the router answers with the installed mcrit."""
    return [(route, variant) for route in api.ROUTES if api.route_available(route)
            for variant in api_docs.path_variants(route)]


#: the operations /api answers outside api.ROUTES
OUTSIDE_THE_ROUTER = {("POST", "/auth/token"), ("POST", "/auth/register"), ("GET", "/openapi.json")}


def operations(spec):
    return {(method.upper(), path): operation for path, item in spec["paths"].items() for method, operation in item.items()}


@pytest.fixture
def logged(caplog):
    """caplog at WARNING, with logging on: other modules of the suite turn it off."""
    disabled = logging.root.manager.disable
    logging.disable(logging.NOTSET)
    with caplog.at_level(logging.WARNING):
        yield caplog
    logging.disable(disabled)


class Clock:
    """time.monotonic for api_docs, moved on by hand."""

    def __init__(self, monkeypatch):
        self.now = 1000.0
        monkeypatch.setattr(api_docs, "time", types.SimpleNamespace(monotonic=lambda: self.now))


# --- 1. the document ---------------------------------------------------------------------

def test_the_server_is_this_deployment_s_api(client, as_role):
    as_role("visitor")

    assert served_spec(client)["servers"] == [{"url": "/api"}]
    under_a_prefix = client.get(SPEC_URL, base_url="http://localhost/mcritweb/")
    assert under_a_prefix.get_json()["servers"] == [{"url": "/mcritweb/api"}]


def test_the_document_holds_exactly_what_api_answers_under_its_roles(client, as_role):
    as_role("visitor")
    described = operations(served_spec(client))

    routed = {(route.method, variant["path"]): route for route, variant in available_variants()}
    assert set(described) == set(routed) | OUTSIDE_THE_ROUTER
    for key, route in routed.items():
        assert described[key]["x-mcritweb-role"] == route.role, key
        if route.client_method:
            assert described[key]["x-mcrit-client"] == route.client_method
    for path in ("/auth/token", "/auth/register"):
        assert described[("POST", path)]["security"] == []
        assert described[("POST", path)]["x-mcritweb-role"] == "public"
    assert described[("GET", "/openapi.json")]["x-mcritweb-role"] == "user"


def test_every_url_rule_under_api_is_accounted_for(app):
    """A new /api route outside the router has to be described, or named here as a page."""
    rules = {(rule.endpoint, rule.rule) for rule in app.url_map.iter_rules() if rule.rule.startswith("/api/")}

    assert rules == {("api.api_router", "/api/<path:api_path>"), ("api.login_api", "/api/auth/token"),
                     ("api.register_api", "/api/auth/register"), ("api_docs.openapi_json", "/api/openapi.json"),
                     ("api_docs.docs", "/api/docs")}


def test_an_operation_the_installed_client_cannot_serve_is_left_out(client, as_role, monkeypatch):
    monkeypatch.setattr(api, "route_available", lambda route: route.client_method != "getStatus")
    as_role("visitor")

    paths = served_spec(client)["paths"]
    assert "/status" not in paths and "/version" in paths


def test_what_the_router_does_not_forward_is_left_out(client, as_role):
    as_role("visitor")
    paths = served_spec(client)["paths"]

    for path in ("/", "/config", "/samples/{sample_id}/functions/{function_id}"):
        assert path in load("openapi")["paths"]
        assert path not in paths


def test_a_path_example_fills_in_a_path_the_router_accepts(client, as_role):
    as_role("visitor")
    for (method, path), operation in operations(served_spec(client)).items():
        concrete = path
        for parameter in operation.get("parameters", []):
            if parameter.get("in") == "path":
                concrete = concrete.replace("{" + parameter["name"] + "}", str(parameter["example"]))
        assert "{" not in concrete, path
        if (method, path) in OUTSIDE_THE_ROUTER:
            continue
        assert any(re.fullmatch(route.path, concrete.strip("/")) and route.method == method for route in api.ROUTES), path


def test_operation_ids_are_unique_and_name_the_client_method(client, as_role):
    as_role("visitor")
    described = operations(served_spec(client))
    ids = [operation["operationId"] for operation in described.values()]

    assert len(ids) == len(set(ids))
    assert described[("GET", "/matches/sample/{sample_id}")]["operationId"] == "requestMatchesForSample"
    # the backend calls this one get_export, which is not a client method
    assert described[("GET", "/export/{sample_ids}")]["operationId"] == "getExportDataBySampleIds"
    assert described[("GET", "/query/pichash/{hash}/summary")]["operationId"] == "getMatchesForPicHashSummary"


def test_a_maintenance_operation_is_the_backend_s_under_mcritweb_s_method(client, as_role):
    """mcrit takes /rebuild_index as GET; MCRITweb forwards it as POST only."""
    as_role("visitor")
    backend = load("openapi")["paths"]["/rebuild_index"]["get"]
    described = operations(served_spec(client))

    assert ("GET", "/rebuild_index") not in described
    operation = described[("POST", "/rebuild_index")]
    assert operation["description"] == backend["description"]
    assert operation["x-mcrit-job"] is True
    assert operation["x-mcritweb-role"] == "admin"


def test_an_operation_the_backend_lacks_is_described_from_its_route(client, as_role, fake_mcrit):
    document = load("openapi")
    del document["paths"]["/samples/sha256/{sample_sha256}"]
    fake_mcrit.getOpenApiSpec = answering(document)
    as_role("visitor")

    operation = operations(served_spec(client))[("GET", "/samples/sha256/{sample_sha256}")]
    assert operation["operationId"] == "getSampleBySha256"
    assert "does not describe this operation" in operation["description"]
    assert operation["summary"]
    assert operation["parameters"][0]["name"] == "sample_sha256"


def test_the_token_is_mcritweb_s_and_the_backend_s_username_header_is_gone(client, as_role):
    as_role("visitor")
    spec = served_spec(client)

    assert "Settings" in spec["components"]["securitySchemes"]["apitoken"]["description"]
    assert spec["security"] == [{"apitoken": []}]
    assert "username" not in spec["components"].get("parameters", {})
    for operation in operations(spec).values():
        for parameter in operation.get("parameters", []):
            assert parameter.get("$ref") != "#/components/parameters/username"
            assert not (parameter.get("in") == "header" and parameter.get("name") == "username")
        if operation["x-mcritweb-role"] != "public":
            assert operation["responses"]["403"] == api_docs.FORBIDDEN


def test_the_document_names_both_versions(client, as_role, app):
    as_role("visitor")
    spec = served_spec(client)

    assert spec["info"]["title"] == "MCRITweb API"
    assert spec["info"]["version"] == app.config.get("MCRITWEB_VERSION", "")
    assert spec["x-mcrit-version"] == load("openapi")["info"]["version"]


# --- 2. a backend without the document, or with a broken one -----------------------------

def test_a_backend_without_a_document_gets_the_routes_and_is_told(client, as_role, fake_mcrit):
    fake_mcrit.getOpenApiSpec = answering(status=404)
    as_role("admin")

    spec = served_spec(client)
    assert spec["x-mcritweb-backend-spec"] is False
    assert "familiary/mcrit#388" in spec["info"]["description"]
    described = operations(spec)
    assert set(described) == {(route.method, variant["path"]) for route, variant in available_variants()} | OUTSIDE_THE_ROUTER
    # a GET that queues a job is still one, and the proxy's own requirements are there
    assert described[("GET", "/matches/sample/{sample_id}")]["x-mcrit-job"] is True
    assert "confirm" in {parameter["name"] for parameter in described[("DELETE", "/jobs")]["parameters"]}
    assert "query" in {parameter["name"] for parameter in described[("GET", "/search/samples")]["parameters"]}
    assert described[("GET", "/samples")]["tags"] == ["Samples"]
    page = client.get("/api/docs")
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    assert "does not describe its API yet (familiary/mcrit#388)" in text
    assert 'data-confirm="queues a job"' in text


def test_a_backend_with_a_document_gets_no_such_notice(client, as_role):
    as_role("visitor")

    assert "x-mcritweb-backend-spec" not in served_spec(client)
    assert "does not describe its API" not in client.get("/api/docs").get_data(as_text=True)


def test_every_job_the_backend_names_is_known_without_its_document():
    """JOB_METHODS stands in for x-mcrit-job when a backend has no document."""
    flagged = {operation.get("x-mcrit-client") for item in load("openapi")["paths"].values()
               for operation in item.values() if isinstance(operation, dict) and operation.get("x-mcrit-job")}

    assert flagged - {None} <= api_docs.JOB_METHODS


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"openapi": "3.2.0"}'])
def test_an_unusable_document_is_refused_and_logged(client, as_role, fake_mcrit, logged, body):
    response = RawResponse(200)
    response.content = body
    fake_mcrit.getOpenApiSpec = lambda **kwargs: response
    as_role("visitor")

    assert client.get(SPEC_URL).status_code == 502
    assert client.get("/api/docs").status_code == 502
    assert "no usable OpenAPI document" in logged.text


def test_an_oversized_document_is_refused_before_it_is_parsed(client, as_role, fake_mcrit, logged):
    response = RawResponse(200, load("openapi"))
    response.content = b'{"paths": {}, "x": "' + b"a" * api_docs.SPEC_MAX_BYTES + b'"}'
    fake_mcrit.getOpenApiSpec = lambda **kwargs: response
    as_role("visitor")

    assert client.get(SPEC_URL).status_code == 502
    assert "bytes" in logged.text


class Streamed:
    """A streamed requests answer: what RawMcritClient.getOpenApiSpec hands back."""

    def __init__(self, chunks, length=None):
        self.status_code = 200
        self.headers = {"Content-Type": "application/json"}
        if length is not None:
            self.headers["Content-Length"] = str(length)
        self.chunks = chunks
        self.read = 0
        self.closed = False

    def iter_content(self, size):
        for chunk in self.chunks:
            self.read += len(chunk)
            yield chunk

    def close(self):
        self.closed = True


def test_a_declared_length_over_the_cap_is_not_read_at_all(client, as_role, fake_mcrit):
    streamed = Streamed([b"{" * 1024], length=api_docs.SPEC_MAX_BYTES + 1)
    fake_mcrit.getOpenApiSpec = lambda **kwargs: streamed
    as_role("visitor")

    assert client.get(SPEC_URL).status_code == 502
    assert streamed.read == 0
    assert streamed.closed


def test_a_stream_is_cut_off_at_the_cap(client, as_role, fake_mcrit):
    chunk = b" " * (64 * 1024)
    streamed = Streamed(iter([chunk] * 1000))
    fake_mcrit.getOpenApiSpec = lambda **kwargs: streamed
    as_role("visitor")

    assert client.get(SPEC_URL).status_code == 502
    assert api_docs.SPEC_MAX_BYTES < streamed.read <= api_docs.SPEC_MAX_BYTES + len(chunk)
    assert streamed.closed


def test_a_streamed_document_is_read_whole(client, as_role, fake_mcrit):
    body = json.dumps(load("openapi")).encode()
    fake_mcrit.getOpenApiSpec = lambda **kwargs: Streamed([body[i:i + 4096] for i in range(0, len(body), 4096)], len(body))
    as_role("visitor")

    assert "/status" in served_spec(client)["paths"]


def test_an_unreachable_backend_without_a_copy_is_a_gateway_error(client, as_role, fake_mcrit):
    def unreachable(**kwargs):
        raise requests.ConnectionError("refused")
    fake_mcrit.getOpenApiSpec = unreachable
    as_role("visitor")

    assert client.get(SPEC_URL).status_code in (502, 503, 504)
    assert client.get("/api/docs").status_code == 502


def test_the_spec_is_fetched_with_the_short_timeout(client, as_role, fake_mcrit):
    seen = {}
    def recording(**kwargs):
        seen.update(kwargs)
        return answering()(**kwargs)
    fake_mcrit.getOpenApiSpec = recording
    as_role("visitor")

    served_spec(client)
    assert seen["timeout"] == api_docs.SPEC_TIMEOUT


# --- 3. the backend's token ------------------------------------------------------------

BACKEND_TOKEN = "backend-secret-token-0123456789"


def with_backend_token(app):
    with app.app_context():
        server_info = db.get_server_info()
        server_info.server_token = BACKEND_TOKEN
        server_info.saveToDb()


def test_the_backend_s_token_is_nowhere_in_what_is_served(app, client, as_role):
    with_backend_token(app)
    as_role("admin")

    for path in (SPEC_URL, "/api/docs"):
        response = client.get(path, headers={"Accept-Encoding": "identity"})
        assert response.status_code == 200
        assert BACKEND_TOKEN.encode() not in response.data


def test_a_document_that_carries_the_backend_s_token_is_refused(app, client, as_role, fake_mcrit, logged):
    with_backend_token(app)
    document = load("openapi")
    document["paths"]["/status"]["get"]["description"] = f"Send {BACKEND_TOKEN} along."
    fake_mcrit.getOpenApiSpec = answering(document)
    as_role("admin")

    response = client.get(SPEC_URL)
    assert response.status_code == 502
    assert BACKEND_TOKEN.encode() not in response.data
    assert BACKEND_TOKEN.encode() not in client.get("/api/docs").data
    assert "token MCRITweb uses for the backend" in logged.text


def test_the_real_client_asks_with_its_own_headers_and_follows_no_redirect(monkeypatch):
    from mcritweb.views.client import RawMcritClient

    sent = {}
    class Session:
        def get(self, url, **kwargs):
            sent.update(kwargs, url=url)
            return "answer"
    client = RawMcritClient.__new__(RawMcritClient)
    client.mcrit_server = "http://backend:8000"
    client.headers = {"apitoken": BACKEND_TOKEN, "username": "mcritweb"}
    client.timeout = 300
    client._session = Session()

    assert client.getOpenApiSpec(etag='"v1"', timeout=(1, 2)) == "answer"
    assert sent["url"] == "http://backend:8000/openapi.json"
    assert sent["headers"] == {"apitoken": BACKEND_TOKEN, "username": "mcritweb", "If-None-Match": '"v1"'}
    assert sent["allow_redirects"] is False and sent["stream"] is True and sent["timeout"] == (1, 2)
    assert client.headers == {"apitoken": BACKEND_TOKEN, "username": "mcritweb"}


# --- 4. caching ------------------------------------------------------------------------

def test_the_document_is_fetched_once_per_ttl(client, as_role, fake_mcrit, monkeypatch):
    clock = Clock(monkeypatch)
    calls = []
    fake_mcrit.getOpenApiSpec = answering(calls=calls)
    as_role("visitor")

    first = client.get(SPEC_URL).data
    client.get("/api/docs")
    clock.now += api_docs.SPEC_TTL - 1
    assert client.get(SPEC_URL).data == first
    assert len(calls) == 1
    clock.now += 2
    client.get(SPEC_URL)
    assert len(calls) == 2


def test_after_the_ttl_the_backend_s_etag_revalidates(client, as_role, fake_mcrit, monkeypatch):
    clock = Clock(monkeypatch)
    calls = []
    fake_mcrit.getOpenApiSpec = answering(backend_etag='"spec-1"', calls=calls)
    as_role("visitor")

    first = client.get(SPEC_URL)
    clock.now += api_docs.SPEC_TTL + 1
    second = client.get(SPEC_URL)

    assert calls == [None, '"spec-1"']
    assert second.data == first.data and second.headers["ETag"] == first.headers["ETag"]


def test_another_backend_is_read_at_once(app, client, as_role, fake_mcrit):
    calls = []
    fake_mcrit.getOpenApiSpec = answering(calls=calls)
    as_role("visitor")
    client.get(SPEC_URL)
    with app.app_context():
        server_info = db.get_server_info()
        server_info.url = "http://other:8000"
        server_info.saveToDb()

    client.get(SPEC_URL)
    assert len(calls) == 2


def test_a_failing_backend_leaves_the_last_good_copy_in_use_for_a_while(client, as_role, fake_mcrit, monkeypatch, logged):
    clock = Clock(monkeypatch)
    calls = []
    good = answering()
    def flaky(**kwargs):
        calls.append(kwargs.get("etag"))
        if len(calls) > 1:
            raise requests.ConnectionError("down")
        return good(**kwargs)
    fake_mcrit.getOpenApiSpec = flaky
    as_role("visitor")
    first = client.get(SPEC_URL).data

    clock.now += api_docs.SPEC_TTL + 1
    assert client.get(SPEC_URL).data == first
    assert client.get("/api/docs").status_code == 200
    assert "using the copy" in logged.text
    # and the backend is not asked again on every request while it is down
    assert len(calls) == 2
    clock.now += api_docs.SPEC_RETRY + 1
    client.get(SPEC_URL)
    assert len(calls) == 3

    clock.now += api_docs.SPEC_STALE
    assert client.get(SPEC_URL).status_code in (502, 503, 504)


def test_a_broken_answer_also_leaves_the_last_good_copy_in_use(client, as_role, fake_mcrit, monkeypatch):
    clock = Clock(monkeypatch)
    fake_mcrit.getOpenApiSpec = answering()
    as_role("visitor")
    first = client.get(SPEC_URL).data

    fake_mcrit.getOpenApiSpec = answering(document=["not", "a", "document"])
    clock.now += api_docs.SPEC_TTL + 1
    assert client.get(SPEC_URL).data == first


# --- 5. conditional requests and compression ---------------------------------------------

def test_the_document_has_an_etag_and_a_matching_request_is_answered_304(client, as_role):
    as_role("visitor")
    response = client.get(SPEC_URL, headers={"Accept-Encoding": "identity"})
    etag = response.headers["ETag"]

    assert re.fullmatch(r'"[0-9a-f]{32}"', etag)
    assert response.headers["Cache-Control"] == "private, no-cache"
    again = client.get(SPEC_URL, headers={"If-None-Match": etag, "Accept-Encoding": "identity"})
    assert again.status_code == 304
    assert again.data == b""
    assert client.get(SPEC_URL, headers={"If-None-Match": '"other"'}).status_code == 200


def test_the_gzipped_document_has_its_own_etag(client, as_role):
    as_role("visitor")
    plain = client.get(SPEC_URL, headers={"Accept-Encoding": "identity"})
    zipped = client.get(SPEC_URL, headers={"Accept-Encoding": "gzip"})

    assert zipped.headers["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in zipped.headers["Vary"]
    assert gzip.decompress(zipped.data) == plain.data
    assert zipped.headers["ETag"] == plain.headers["ETag"][:-1] + '-gzip"'
    again = client.get(SPEC_URL, headers={"Accept-Encoding": "gzip", "If-None-Match": zipped.headers["ETag"]})
    assert again.status_code == 304


def test_the_document_changes_its_etag_when_it_changes(client, as_role, fake_mcrit, app):
    as_role("visitor")
    first = client.get(SPEC_URL).headers["ETag"]
    document = load("openapi")
    document["paths"]["/status"]["get"]["description"] = "Changed."
    fake_mcrit.getOpenApiSpec = answering(document)
    app.extensions["mcritweb.memos"]["openapi_spec"].clear()

    assert client.get(SPEC_URL).headers["ETag"] != first


def test_the_page_is_compressed_and_not_kept_out_of_caches(client, as_role):
    as_role("visitor")
    response = client.get("/api/docs", headers={"Accept-Encoding": "gzip"})

    assert response.status_code == 200
    assert response.headers.get("Content-Encoding") == "gzip"
    assert "no-store" not in response.headers.get("Cache-Control", "")


def test_the_reference_is_rendered_once_per_role(client, as_role, make_user, monkeypatch):
    built = []
    page_model = api_docs.page_model
    monkeypatch.setattr(api_docs, "page_model", lambda spec: built.append(1) or page_model(spec))
    as_role("visitor")

    first = client.get("/api/docs")
    second = client.get("/api/docs")
    assert first.status_code == second.status_code == 200
    assert len(built) == 1
    # the frame is not kept: every answer has its own nonce
    nonce = re.compile(rb'nonce="([^"]+)"')
    assert nonce.search(first.data).group(1) != nonce.search(second.data).group(1)
    as_role("admin")
    client.get("/api/docs")
    assert len(built) == 2


# --- 6. who may read it ----------------------------------------------------------------

@pytest.mark.parametrize("path", [SPEC_URL, "/api/docs"])
def test_a_visitor_without_a_session_is_sent_to_the_login(client, make_user, path):
    make_user("admin")

    response = client.get(path)
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


@pytest.mark.parametrize("role", ["pending", "visitor", "contributor", "admin"])
def test_any_signed_in_account_may_read_both(client, as_role, role):
    as_role(role)

    assert client.get(SPEC_URL).status_code == 200
    assert client.get("/api/docs").status_code == 200


@pytest.mark.parametrize("role", ["pending", "visitor", "admin"])
def test_a_token_of_any_role_may_read_the_document(client, make_user, role):
    make_user(role)

    response = client.get(SPEC_URL, headers={"apitoken": f"apitoken-{role}"})
    assert response.status_code == 200
    assert response.get_json()["servers"] == [{"url": "/api"}]


def test_a_management_token_opens_nothing_here(client, make_user):
    make_user("admin", username="adminuser")

    assert client.get(SPEC_URL, headers={"apitoken": "mgmt_adminuser"}).status_code == 403


def test_an_unknown_token_is_refused(client, make_user):
    make_user("admin")

    assert client.get(SPEC_URL, headers={"apitoken": "not-a-token"}).status_code == 403


def test_the_page_is_not_a_token_route(client, make_user):
    make_user("visitor")

    assert client.get("/api/docs", headers={"apitoken": "apitoken-visitor"}).status_code == 302


# --- 7. the page -----------------------------------------------------------------------

def test_every_operation_has_its_anchor_and_its_index_entry(client, as_role):
    as_role("visitor")
    spec = served_spec(client)
    page = client.get("/api/docs").get_data(as_text=True)

    for (method, path), operation in operations(spec).items():
        assert f'<article id="{operation["operationId"]}"' in page, operation["operationId"]
        assert f'href="#{operation["operationId"]}"' in page
    assert 'id="requestMatchesForSample"' in page
    assert f'href="{SPEC_URL}"' in page


def test_a_job_links_to_its_result(client, as_role):
    as_role("visitor")
    page = html.unescape(client.get("/api/docs").get_data(as_text=True))
    article = page[page.index('<article id="requestMatchesForSample"'):]
    article = article[:article.index("</article>")]

    assert '<a href="#getResultForJob">GET /jobs/{job_id}/result</a>' in article
    assert "client.awaitResult(job_id)" in article
    assert 'McritClient(mcrit_server="http://localhost/api", apitoken=TOKEN)' in article
    assert '-H "apitoken: $MCRITWEB_TOKEN"' in article


def test_what_the_document_says_is_text_on_the_page(client, as_role, fake_mcrit):
    document = load("openapi")
    operation = document["paths"]["/status"]["get"]
    operation["summary"] = "<script>alert('summary')</script>"
    operation["description"] = ("<script>alert('description')</script> <img src=x onerror=alert(1)> "
                                "`<b>code</b>` [a link](javascript:alert(1)) [a jump](#getVersion) [nowhere](#nothing)")
    operation["parameters"][0]["description"] = "<script>alert('parameter')</script>"
    document["tags"][0]["description"] = "<script>alert('tag')</script>"
    fake_mcrit.getOpenApiSpec = answering(document)
    as_role("visitor")

    page = client.get("/api/docs").get_data(as_text=True)
    assert "<script>alert" not in page
    assert "<img src=x" not in page
    assert "&lt;script&gt;alert(&#39;description&#39;)&lt;/script&gt;" in page
    assert "&lt;script&gt;alert(&#39;tag&#39;)&lt;/script&gt;" in page
    assert "<code>&lt;b&gt;code&lt;/b&gt;</code>" in page
    assert 'href="javascript:' not in page
    assert '<a href="#getVersion">a jump</a>' in page
    assert 'href="#nothing"' not in page


def test_the_page_names_no_session_secret_and_carries_no_inline_handler(client, as_role):
    as_role("visitor")

    assert "apitoken-visitor" not in client.get("/api/docs").get_data(as_text=True)
    for name in ("api_docs.html", "api_docs_reference.html"):
        template = (TEMPLATES / name).read_text()
        assert not re.search(r"\son[a-z]+=", template), name
        assert "style=" not in template and "<style" not in template, name


def forms(page):
    """{operationId: (enabled, reason)} of the page's "Try it" forms."""
    found = {}
    for match in re.finditer(r'<article id="([^"]+)"(.*?)</article>', page, re.DOTALL):
        body = match.group(2)
        fieldset = re.search(r"<fieldset( disabled)?>", body)
        reason = re.search(r'<p class="api-try-reason">(.*?)</p>', body)
        found[match.group(1)] = (fieldset.group(1) is None, reason.group(1) if reason else "")
    return found


def test_a_form_beyond_the_role_is_disabled_with_the_reason(client, as_role):
    as_role("visitor")
    found = forms(client.get("/api/docs").get_data(as_text=True))

    assert found["getStatus"] == (True, "")
    assert found["requestMatchesForSample"] == (True, "")
    assert found["deleteSample"][0] is False and "contributor" in found["deleteSample"][1]
    assert found["rebuildIndex"][0] is False and "admin" in found["rebuildIndex"][1]
    assert found["respawn"][0] is False and "management token" in found["respawn"][1]


def test_an_admin_may_try_everything_but_the_management_operations(client, as_role):
    as_role("admin")
    found = forms(client.get("/api/docs").get_data(as_text=True))

    assert found["rebuildIndex"] == (True, "")
    assert found["deleteSample"] == (True, "")
    assert found["respawn"][0] is False and found["listUsers"][0] is False


def test_a_pending_account_reads_the_reference_and_tries_nothing_with_a_token(client, as_role):
    as_role("pending")
    page = client.get("/api/docs").get_data(as_text=True)
    found = forms(page)

    assert "data-show-apitoken" not in page
    assert found["getStatus"][0] is False and "pending" in found["getStatus"][1]
    assert found["login"] == (True, "")


def test_only_writes_deletions_and_jobs_ask_first(client, as_role):
    as_role("contributor")
    page = client.get("/api/docs").get_data(as_text=True)

    def form_of(operation_id):
        article = page[page.index(f'<article id="{operation_id}"'):]
        return re.search(r'<form class="api-try-form"[^>]*>', article).group(0)

    assert "data-confirm" not in form_of("getStatus")
    assert 'data-confirm="queues a job"' in form_of("requestMatchesForSample")
    assert 'data-confirm="deletes"' in form_of("deleteSample")
    assert 'data-confirm="changes"' in form_of("modifySample")
    # a deletion that is also a job, or a POST, is named a deletion
    assert 'data-confirm="deletes"' in form_of("deleteFamily")
    assert 'data-confirm="deletes"' in form_of("deleteSelection")
    assert "data-ends-token" in form_of("rotateToken") and "data-ends-token" not in form_of("login")


# --- 8. the drift guard: every documented operation reaches its route -----------------------

def test_every_operation_in_the_document_reaches_its_route(client, make_user, monkeypatch):
    """Each operation of the served document, sent to /api as the document says, gets to the
    route it describes rather than a 404, a 405 or the router's 501 for an unknown path.
    The backend and the local handlers are stubbed: this is about the routing."""
    make_user("admin", username="adminuser")
    make_user("visitor")
    make_user("contributor")
    spec = served_spec_by_token(client)

    def reached(name):
        return Response(json.dumps({"reached": name}), mimetype="application/json")
    monkeypatch.setattr(api, "dispatch", lambda route, match: reached(route.client_method))
    monkeypatch.setattr(api, "ROUTES", tuple(
        dataclasses.replace(route, local_handler=(lambda handler: lambda match: reached(handler.__name__))(route.local_handler))
        if route.local_handler else route for route in api.ROUTES))
    monkeypatch.setattr(api_accounts, "login", lambda: reached("login"))
    monkeypatch.setattr(api_accounts, "register", lambda: reached("register"))

    failures = []
    for (method, path), operation in operations(spec).items():
        if path == "/openapi.json":
            continue
        concrete = path
        for parameter in operation.get("parameters", []):
            if parameter.get("in") == "path":
                concrete = concrete.replace("{" + parameter["name"] + "}", str(parameter["example"]))
        token = "mgmt_adminuser" if operation["x-mcritweb-role"] == "management" else "apitoken-admin"
        url = spec["servers"][0]["url"] + concrete
        # the role the document names is the one the router applies
        role = operation["x-mcritweb-role"]
        if role in ("contributor", "admin", "management"):
            below = {"contributor": "apitoken-visitor", "admin": "apitoken-contributor", "management": "apitoken-admin"}
            if client.open(url, method=method, headers={"apitoken": below[role]}).status_code != 403:
                failures.append(f"{method} {concrete}: open below {role}")
        response = client.open(url, method=method, headers={"apitoken": token})
        expected = operation.get("x-mcrit-client") or operation["operationId"]
        if response.status_code in (404, 405, 501) or response.status_code != 200:
            failures.append(f"{method} {concrete}: {response.status_code}")
        elif operation.get("x-mcrit-client") and response.get_json()["reached"] != expected:
            failures.append(f"{method} {concrete} reached {response.get_json()['reached']}, not {expected}")

    assert failures == []


def served_spec_by_token(client):
    response = client.get(SPEC_URL, headers={"apitoken": "apitoken-admin"})
    assert response.status_code == 200
    return response.get_json()


def test_the_drift_guard_fails_on_a_path_the_router_does_not_answer(client, make_user, monkeypatch):
    make_user("admin", username="adminuser")
    monkeypatch.setattr(api, "dispatch", lambda route, match: Response("{}", mimetype="application/json"))

    assert client.get("/api/no/such/operation", headers={"apitoken": "apitoken-admin"}).status_code == 501
    assert client.delete("/api/status", headers={"apitoken": "apitoken-admin"}).status_code == 405


# --- 9. the paths ------------------------------------------------------------------------

def test_a_pattern_the_spec_cannot_fill_in_is_refused(monkeypatch):
    route = api.ApiRoute(r"odd/(?P<thing>[a-z]{3})", "GET", "getStatus", role="visitor")

    with pytest.raises(ValueError):
        api_docs.path_variants(route)


def test_an_optional_group_is_a_path_of_its_own():
    route = next(route for route in api.ROUTES if route.path.startswith("query/pichash"))

    assert [variant["path"] for variant in api_docs.path_variants(route)] == ["/query/pichash/{hash}", "/query/pichash/{hash}/summary"]


def test_adapting_leaves_the_backend_s_document_as_it_was():
    document = load("openapi")
    before = copy.deepcopy(document)

    api_docs.adapt(document, "1.0.0")
    assert document == before


# --- 10. the method badges -----------------------------------------------------------------

@pytest.mark.parametrize("palette", ["light", "dark"])
@pytest.mark.parametrize("method", ["get", "post", "put", "delete"])
def test_a_method_badge_is_readable_in_both_themes(palette, method):
    properties = themeCss.light_palette() if palette == "light" else themeCss.dark_cascade()
    lookup = themeCss.resolver(properties)
    text = themeCss.parse_colour("var(--method-text)", lookup)[:3]
    badge = themeCss.parse_colour(f"var(--method-{method})", lookup)[:3]

    assert themeCss.contrast(text, badge) >= 4.5


# --- 11. what the page shows of schemas and examples -----------------------------------------

def test_a_success_answer_names_its_envelope_and_data(client, as_role):
    as_role("visitor")
    page = client.get("/api/docs").get_data(as_text=True)

    assert "application/json: Envelope with data: object" in page


def test_a_list_example_is_typed_as_comma_separated_ids(client, as_role):
    as_role("visitor")
    page = client.get("/api/docs").get_data(as_text=True)

    assert 'placeholder="1,2"' in page
    assert 'placeholder="[1, 2]"' not in page


@pytest.mark.parametrize("path", ["/settings", "/profile"])
def test_the_token_pages_link_to_the_reference(client, as_role, path):
    as_role("visitor")

    assert 'href="/api/docs"' in client.get(path).get_data(as_text=True)
