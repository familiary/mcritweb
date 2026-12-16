#!/usr/bin/python
"""The backend's version is remembered for a minute (issue #441).

A function's page asks for it on every view, to decide whether to offer the rename,
and the statistics page shows it; it only changes when the backend is upgraded.
"""

import pytest
import requests
from testFunctionPages import MULTI_BLOCK_FUNCTION

from mcritweb.db import ServerInfo
from mcritweb.views import client as client_module
from mcritweb.views.client import BACKEND_VERSION_TTL, forget_backend_versions


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


@pytest.fixture
def answers(fake_mcrit):
    """Have getVersion give these answers in turn - an exception is raised - and record
    each time it is asked."""
    asked = []

    def answering(*answers):
        remaining = list(answers)

        def getVersion(*args, **kwargs):
            asked.append(remaining[0])
            answer = remaining.pop(0) if len(remaining) > 1 else remaining[0]
            if isinstance(answer, Exception):
                raise answer
            return answer

        fake_mcrit.getVersion = getVersion
        return asked
    return answering


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(client_module, "_clock", lambda: now[0])
    return now


def function_page(client):
    response = client.get(f"/explore/functions/{MULTI_BLOCK_FUNCTION}")
    assert response.status_code == 200
    return response.get_data(as_text=True)


def statistics_page(client):
    response = client.get("/explore/statistics")
    assert response.status_code == 200
    return response.get_data(as_text=True)


RENAME_REFUSED = "needs an MCRIT backend of version 1.10.0 or newer"


def test_a_second_view_within_the_minute_does_not_ask_again(client, as_role, answers, clock):
    asked = answers({"version": "1.10.0"})
    as_role("contributor")
    function_page(client)
    clock[0] += BACKEND_VERSION_TTL - 1
    function_page(client)
    statistics_page(client)

    assert len(asked) == 1


def test_the_version_is_asked_again_once_the_minute_is_over(client, as_role, answers, clock):
    asked = answers({"version": "1.9.0"}, {"version": "1.10.0"})
    as_role("contributor")
    assert RENAME_REFUSED in function_page(client)
    clock[0] += BACKEND_VERSION_TTL

    assert RENAME_REFUSED not in function_page(client)
    assert len(asked) == 2


def test_no_answer_is_not_remembered(client, as_role, answers, clock):
    """None is what the client answers for a backend it could not reach."""
    asked = answers(None, {"version": "1.10.0"})
    as_role("contributor")
    assert RENAME_REFUSED in function_page(client)

    assert RENAME_REFUSED not in function_page(client)
    assert len(asked) == 2


def test_a_failed_request_is_not_remembered(client, as_role, answers, clock):
    asked = answers(requests.exceptions.ConnectionError("refused"), {"version": "1.16.0"})
    as_role("visitor")
    assert "1.16.0" not in statistics_page(client)

    assert "1.16.0" in statistics_page(client)
    assert len(asked) == 2


def test_another_backend_is_asked_for_its_own(client, as_role, answers, clock, app):
    asked = answers({"version": "1.9.0"}, {"version": "1.10.0"})
    as_role("contributor")
    assert RENAME_REFUSED in function_page(client)
    with app.app_context():
        server_info = ServerInfo.fromDb()
        server_info.url = "http://127.0.0.2:8000"
        server_info.saveToDb()

    assert RENAME_REFUSED not in function_page(client)
    assert len(asked) == 2


def test_the_admin_server_page_always_asks(client, as_role, answers, clock):
    """It is where an admin checks an upgrade took, so it shows the backend's answer of
    the moment - and remembers it for the pages after it."""
    asked = answers({"version": "1.10.0"}, {"version": "1.16.0"})
    as_role("admin")
    statistics_page(client)
    assert "1.16.0" in client.get("/admin/server").get_data(as_text=True)
    assert "1.16.0" in statistics_page(client)
    assert len(asked) == 2


def test_forgetting_the_versions_asks_again(client, as_role, answers, clock, app):
    asked = answers({"version": "1.9.0"}, {"version": "1.10.0"})
    as_role("contributor")
    assert RENAME_REFUSED in function_page(client)
    forget_backend_versions(app)

    assert RENAME_REFUSED not in function_page(client)
    assert len(asked) == 2
