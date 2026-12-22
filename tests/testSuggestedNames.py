#!/usr/bin/python
"""The "Suggested names" view of a sample (#449).

The installed mcrit may predate getLabelSuggestions (familiary/mcrit#337), so the tests
put the two methods on McritClient themselves; the fake backend answers in the shape of
mcrit's `MinHashIndex.getLabelSuggestions`.
"""

import copy
import re

import pytest
import requests
from conftest import FakeMcritClient, log_in_as
from fixtureData import load
from mcrit.client.McritClient import McritClient
from mcrit.storage.SampleEntry import SampleEntry

from mcritweb.db import UserInfo
from mcritweb.views import name_suggestions

PAGE = "/explore/samples/5/suggested_names"


def json_answer():
    response = requests.Response()
    response.status_code = 200
    response.headers["Content-Type"] = "application/json"
    response._content = b'{"status": "successful", "data": null}'
    return response


def suggestion(function_id, name="decrypt", score=100.0, changed=False, pichash=True, alternatives=()):
    return {
        "function_id": function_id, "offset": 0x1000 + function_id, "function_name": "",
        "function_label": name, "score": score, "is_pichash": pichash, "source_label_changed": changed,
        "source": {"function_id": 900 + function_id, "sample_id": 9, "family_id": 3, "family": "evil",
                   "username": "alice", "timestamp": "2026-01-02T03:04:05"},
        "label_source": {"type": "match", "function_id": 900 + function_id, "score": score, "is_pichash": pichash},
        "alternatives": list(alternatives),
    }


class SuggestingClient(FakeMcritClient):
    def __init__(self):
        super().__init__()
        self.version = "1.19.0"
        self.status = "finished"
        self.suggestions = [suggestion(1), suggestion(2, "encrypt", 80.0, pichash=False)]
        self.refused = set()
        self.unreachable = set()

    def getVersion(self):
        self._record("getVersion")
        return {"version": self.version}

    def getLabelSuggestions(self, sample_id):
        self._record("getLabelSuggestions", sample_id)
        finished = self.status == "finished"
        return {"sample_id": sample_id, "match_status": self.status, "job_id": "a" * 24 if finished else None,
                "pending_job_id": "b" * 24 if self.status == "pending" else None,
                "matched_at": "2026-02-01T00:00:00", "num_functions": 10, "num_unnamed_functions": 4,
                "suggestions": copy.deepcopy(self.suggestions) if finished else []}

    def modifyFunction(self, function_id, function_name, label_source=None):
        self._record("modifyFunction", function_id, function_name, label_source)
        if function_id in self.unreachable:
            raise requests.ConnectionError("down")
        return None if function_id in self.refused else {"message": "Function modified."}

    def writes(self):
        return [args for name, args, _ in self.calls if name == "modifyFunction"]


@pytest.fixture
def fake_mcrit():
    return SuggestingClient()


@pytest.fixture(autouse=True)
def new_client(monkeypatch):
    def modifyFunction(self, function_id, function_name, label_source=None):
        pass
    monkeypatch.setattr(McritClient, "getLabelSuggestions", lambda self, sample_id, min_score=None, job_id=None: None, raising=False)
    monkeypatch.setattr(McritClient, "modifyFunction", modifyFunction)


@pytest.fixture
def contributor(as_role):
    return as_role("contributor")


def tokens(body):
    """{function_id: fingerprint} of the single-row forms of a page."""
    return {int(function_id): token for function_id, token in
            re.findall(r'name="function_id" value="(\d+)">\s*<input type="hidden" name="seen" value="(\w+)"', body)}


def bulk_tokens(body):
    return re.findall(r'name="seen" value="(\d+:\w+)"', body)


def accept(client, function_id, seen, name):
    return client.post(PAGE, data={"action": "accept", "function_id": function_id, "seen": seen, "function_name": name})


def test_the_page_lists_the_suggestions(client, contributor):
    body = client.get(PAGE).get_data(as_text=True)
    assert 'value="decrypt"' in body and 'value="encrypt"' in body
    assert "exact PicHash" in body and "MinHash" in body and "evil" in body and "alice" in body
    assert "label changed since the match" not in body


def test_names_are_escaped(client, contributor, fake_mcrit):
    evil = '"><script>alert(1)</script>'
    fake_mcrit.suggestions = [suggestion(1, evil, alternatives=[{"function_label": evil, "score": 50.0}])]
    fake_mcrit.suggestions[0]["source"]["family"] = evil
    body = client.get(PAGE).get_data(as_text=True)
    assert "<script>alert(1)" not in body and "&lt;script&gt;alert(1)" in body


def test_accept_writes_the_servers_name_and_source(client, contributor, fake_mcrit):
    seen = tokens(client.get(PAGE).get_data(as_text=True))[1]
    response = client.post(PAGE, data={"action": "accept", "function_id": 1, "seen": seen, "function_name": "decrypt",
                                       "label_source": '{"type": "match", "function_id": 1, "score": 1}'})
    assert fake_mcrit.writes() == [(1, "decrypt", fake_mcrit.suggestions[0]["label_source"])]
    body = response.get_data(as_text=True)
    assert "1 name written, 0 skipped" in body and 1 not in tokens(body)


def test_an_edited_name_is_a_manual_label(client, contributor, fake_mcrit):
    seen = tokens(client.get(PAGE).get_data(as_text=True))[1]
    accept(client, 1, seen, "  my_decrypt ")
    assert fake_mcrit.writes() == [(1, "my_decrypt", None)]


@pytest.mark.parametrize("name", ["", "   ", "a\x01b", "x" * 257, "ünï"])
def test_a_bad_name_is_not_written(client, contributor, fake_mcrit, name):
    seen = tokens(client.get(PAGE).get_data(as_text=True))[1]
    assert "was skipped" in accept(client, 1, seen, name).get_data(as_text=True)
    assert not fake_mcrit.writes()


@pytest.mark.parametrize("change", [
    lambda row: row.update(function_label="other"),
    lambda row: row["source"].update(function_id=7),
    lambda row: row["source"].update(username="bob"),
    lambda row: row["source"].update(timestamp="2026-03-01T00:00:00"),
], ids=["name", "source", "user", "time"])
def test_a_changed_suggestion_is_skipped(client, contributor, fake_mcrit, change):
    seen = tokens(client.get(PAGE).get_data(as_text=True))[1]
    change(fake_mcrit.suggestions[0])
    body = accept(client, 1, seen, "decrypt").get_data(as_text=True)
    assert "changed since you saw it" in body and not fake_mcrit.writes()


def test_a_function_named_meanwhile_is_skipped(client, contributor, fake_mcrit):
    seen = tokens(client.get(PAGE).get_data(as_text=True))[1]
    del fake_mcrit.suggestions[0]
    body = accept(client, 1, seen, "decrypt").get_data(as_text=True)
    assert "it has a name by now" in body and not fake_mcrit.writes()


def test_reject_hides_the_row_and_keeps_it_out_of_accept_all(client, contributor, fake_mcrit):
    body = client.get(PAGE + "?rejected=1&min_score=0").get_data(as_text=True)
    assert [value.split(":")[0] for value in bulk_tokens(body)] == ["2"]
    assert 'value="decrypt"' not in body and "1 rejected for this review" in body
    assert not fake_mcrit.writes()


def test_accept_all_counts_first_and_writes_exactly_that_set(client, contributor, fake_mcrit):
    fake_mcrit.suggestions += [suggestion(3, changed=True), suggestion(4, score=89.9)]
    body = client.get(PAGE + "?min_score=90").get_data(as_text=True)
    assert "<strong>1</strong> suggestion scores at least 90%" in body and "relabelled after the match" in body
    assert not fake_mcrit.writes()
    client.post(PAGE + "?min_score=90", data={"action": "accept_all", "seen": bulk_tokens(body)})
    assert [args[0] for args in fake_mcrit.writes()] == [1]


def test_accept_all_reports_what_it_did_not_write(client, contributor, fake_mcrit):
    fake_mcrit.suggestions = [suggestion(number) for number in range(1, 6)]
    seen = bulk_tokens(client.get(PAGE + "?min_score=90").get_data(as_text=True))
    fake_mcrit.suggestions[0]["function_label"] = "other"
    del fake_mcrit.suggestions[1]
    fake_mcrit.suggestions.append(suggestion(6))
    fake_mcrit.refused = {4}
    body = client.post(PAGE + "?min_score=90", data={"action": "accept_all", "seen": seen}).get_data(as_text=True)
    assert [args[0] for args in fake_mcrit.writes()] == [3, 4, 5]
    assert "2 names written, 3 skipped" in body
    assert "changed since you saw it" in body and "has a name by now" in body and "did not accept" in body
    assert "1 suggestions in this set were not on the page" in body


def test_a_batch_is_bounded(client, contributor, fake_mcrit):
    fake_mcrit.suggestions = [suggestion(number) for number in range(1, 251)]
    body = client.get(PAGE + "?min_score=100").get_data(as_text=True)
    assert "<strong>250</strong>" in body and "Accept the first 100" in body
    seen = bulk_tokens(body)
    assert len(seen) == name_suggestions.ACCEPT_BATCH
    client.post(PAGE + "?min_score=100", data={"action": "accept_all", "seen": seen + ["200:x"]})
    assert len(fake_mcrit.writes()) == 100


def test_an_unreachable_backend_stops_the_batch(client, contributor, fake_mcrit):
    fake_mcrit.suggestions = [suggestion(number) for number in range(1, 5)]
    seen = bulk_tokens(client.get(PAGE + "?min_score=90").get_data(as_text=True))
    fake_mcrit.unreachable = {2}
    body = client.post(PAGE + "?min_score=90", data={"action": "accept_all", "seen": seen}).get_data(as_text=True)
    assert [args[0] for args in fake_mcrit.writes()] == [1, 2]
    assert "1 name written, 3 skipped" in body and "may or may not have been written" in body


def test_a_slow_batch_stops_in_time(client, contributor, fake_mcrit, monkeypatch):
    seen = bulk_tokens(client.get(PAGE + "?min_score=0").get_data(as_text=True))
    monkeypatch.setattr(name_suggestions, "ACCEPT_SECONDS", -1)
    body = client.post(PAGE + "?min_score=0", data={"action": "accept_all", "seen": seen}).get_data(as_text=True)
    assert not fake_mcrit.writes() and "took too long" in body


@pytest.mark.parametrize("query", ["", "?min_score=nan", "?min_score=101", "?min_score=x"])
def test_accept_all_needs_a_valid_threshold(client, contributor, fake_mcrit, query):
    client.post(PAGE + query, data={"action": "accept_all", "seen": "1:x"})
    assert not fake_mcrit.writes()


@pytest.mark.parametrize("status,offer", [("missing", "/analyze/compare/5"), ("pending", "/data/jobs/" + "b" * 24)])
def test_no_finished_match_says_how_to_get_one(client, contributor, fake_mcrit, status, offer):
    fake_mcrit.status = status
    assert offer in client.get(PAGE).get_data(as_text=True)
    client.post(PAGE, data={"action": "accept", "function_id": 1, "seen": "x", "function_name": "y"})
    assert not fake_mcrit.writes()


@pytest.mark.parametrize("role", [None, "pending", "visitor"])
def test_only_contributors_may_review(client, as_role, fake_mcrit, role):
    if role:
        as_role(role)
    for response in (client.get(PAGE), accept(client, 1, "x", "y")):
        assert response.status_code in (302, 403)
    assert not [name for name, _, _ in fake_mcrit.calls if name in ("getLabelSuggestions", "modifyFunction")]


def test_a_post_needs_the_csrf_token(app, client, contributor, fake_mcrit):
    app.config["WTF_CSRF_ENABLED"] = True
    assert accept(client, 1, "x", "y").status_code == 400
    assert not fake_mcrit.writes()


def test_the_label_is_written_as_the_signed_in_user(app, client, make_user, fake_mcrit):
    log_in_as(client, make_user("contributor", username="rey"))
    seen = tokens(client.get(PAGE).get_data(as_text=True))[1]
    from mcritweb.views.utility import get_username
    names = []
    write = fake_mcrit.modifyFunction
    fake_mcrit.modifyFunction = lambda *args, **kwargs: names.append(get_username()) or write(*args, **kwargs)
    accept(client, 1, seen, "decrypt")
    assert names == ["rey"]


@pytest.fixture
def sample_page(fake_mcrit, monkeypatch):
    sample = SampleEntry.fromDict(dict(load("samples")["1"], sample_id=5))
    fake_mcrit.getSampleById = lambda sample_id: sample
    return "/explore/samples/5"


@pytest.mark.parametrize("role,version,offered", [("contributor", "1.19.0", True), ("admin", "1.20.1", True),
                                                  ("visitor", "1.19.0", False), ("contributor", "1.18.0", False)])
def test_the_sample_page_links_to_it_where_it_works(client, as_role, fake_mcrit, sample_page, role, version, offered):
    as_role(role)
    fake_mcrit.version = version
    assert ("/explore/samples/5/suggested_names" in client.get(sample_page).get_data(as_text=True)) is offered


def test_an_older_client_leaves_the_sample_page_alone(client, contributor, fake_mcrit, sample_page, monkeypatch):
    monkeypatch.delattr(McritClient, "getLabelSuggestions")
    assert "suggested_names" not in client.get(sample_page).get_data(as_text=True)
    assert "getVersion" not in [name for name, _, _ in fake_mcrit.calls]
    assert client.get(PAGE).headers["Location"].endswith("/explore/samples/5")


def test_the_api_reads_suggestions_and_sends_the_source(app, client, make_user, fake_mcrit):
    user_id = make_user("contributor", username="apiuser")
    with app.app_context():
        headers = {"apitoken": UserInfo.fromDb(user_id=user_id).apitoken}
    def suggest(sample_id, **options):
        fake_mcrit._record("suggest", sample_id, **options)
        return json_answer()

    modify = fake_mcrit.modifyFunction
    fake_mcrit.getLabelSuggestions = suggest
    fake_mcrit.modifyFunction = lambda *args, **kwargs: modify(*args, **kwargs) and json_answer()
    client.get("/api/samples/5/label_suggestions?min_score=90", headers=headers)
    assert ("suggest", (5,), {"min_score": 90.0}) in fake_mcrit.calls
    assert client.get("/api/samples/5/label_suggestions?min_score=nan", headers=headers).status_code == 400
    source = {"type": "match", "function_id": 2, "score": 100}
    assert client.put("/api/functions/1", headers=headers, json={"function_name": "a", "label_source": "x"}).status_code == 400
    response = client.put("/api/functions/1", headers=headers, json={"function_name": "a", "label_source": source})
    assert response.status_code == 200, response.get_data(as_text=True)
    assert fake_mcrit.writes()[-1] == (1, "a", source)
