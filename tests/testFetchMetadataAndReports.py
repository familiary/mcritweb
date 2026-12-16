#!/usr/bin/python
"""CSP reports, the Fetch Metadata check and Cross-Origin-Resource-Policy (#366)."""

import json
import logging

import pytest

REPORTS = "application/reports+json"
LEGACY = "application/csp-report"


def report(blocked="https://evil.example/x.js?token=1#f", document="https://mcrit.example/samples/1?q=secret",
           directive="script-src-elem", sample="alert(1)"):
    return json.dumps([{"type": "csp-violation", "body": {
        "documentURL": document, "blockedURL": blocked, "effectiveDirective": directive, "sample": sample}}])


def test_headers_are_present(client):
    headers = client.get("/login").headers
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert headers["Reporting-Endpoints"] == 'csp="/csp-report"'
    assert "report-to csp" in headers["Content-Security-Policy"]
    assert "Sec-Fetch-Site" in headers["Vary"]


def test_vary_is_appended_not_replaced(app, client):
    @app.route("/varied")
    def varied():
        return "x", 200, {"Vary": "Cookie"}

    vary = client.get("/varied").headers["Vary"]
    assert "Cookie" in vary and "Sec-Fetch-Dest" in vary


def test_report_is_accepted_without_login_or_token_and_logged_without_query(client, caplog):
    with caplog.at_level(logging.WARNING):
        response = client.post("/csp-report", data=report(), content_type=REPORTS)
    assert response.status_code == 204
    text = caplog.text
    assert "https://evil.example/x.js" in text and "https://mcrit.example/samples/1" in text
    assert "token" not in text and "secret" not in text


def test_legacy_report_is_accepted(client, caplog):
    body = json.dumps({"csp-report": {
        "document-uri": "https://mcrit.example/a?x=1", "blocked-uri": "inline", "violated-directive": "script-src"}})
    with caplog.at_level(logging.WARNING):
        assert client.post("/csp-report", data=body, content_type=LEGACY).status_code == 204
    assert "script-src" in caplog.text and "x=1" not in caplog.text


def test_same_report_is_logged_once(client, caplog):
    with caplog.at_level(logging.WARNING):
        for query in ("a", "b"):
            client.post("/csp-report", data=report(document=f"https://m.example/p?{query}"), content_type=REPORTS)
    assert caplog.text.count("CSP violation") == 1


def test_oversize_report_is_refused(client):
    response = client.post("/csp-report", data=report(sample="x" * 20000), content_type=REPORTS)
    assert response.status_code == 413


def test_malformed_report_is_204(client):
    assert client.post("/csp-report", data="{nope", content_type=REPORTS).status_code == 204


def test_deeply_nested_report_is_204(client):
    assert client.post("/csp-report", data="[" * 10000, content_type=REPORTS).status_code == 204


def test_report_with_an_unparseable_url_is_204(client):
    assert client.post("/csp-report", data=report(document="http://[abc"), content_type=REPORTS).status_code == 204


def test_report_is_not_refused_as_cross_site(client):
    response = client.post("/csp-report", data=report(), content_type=REPORTS, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 204


def test_cross_site_post_is_refused(client):
    assert client.post("/login", data={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_cross_site_navigation_is_allowed(client):
    headers = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    assert client.get("/login", headers=headers).status_code == 200


@pytest.mark.parametrize("dest", ["object", "embed"])
def test_cross_site_navigation_into_a_plugin_is_refused(client, dest):
    headers = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": dest}
    assert client.get("/login", headers=headers).status_code == 403


def test_cross_site_fetch_is_refused(client):
    headers = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"}
    assert client.get("/login", headers=headers).status_code == 403


@pytest.mark.parametrize("site", [None, "same-origin", "none"])
def test_missing_same_origin_and_user_initiated_pass(client, site):
    headers = {"Sec-Fetch-Site": site, "Sec-Fetch-Mode": "cors"} if site else {}
    assert client.get("/login", headers=headers).status_code == 200


def test_static_files_still_work(client):
    assert client.get("/static/autocomplete.js", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
