#!/usr/bin/python
"""The delete button in a job table works on every page that shows one. Issue #456.

`job_row` renders a `.confirm-delete` button wherever `job_table` is used, but the dialog
and the script behind it lived in jobs.html, so on the sample page and on a cross
compare's overview the button did nothing. They are the `job_delete_dialog` macro now,
which each of those pages has to call. Deleting also always led to the jobs page; the
script says which page it was on, and the route goes back there.

What a click does is tested in testJobDeleteBrowser.py.
"""

import pathlib
import re

import pytest
from fixtureData import job_id_of

TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "mcritweb" / "templates"


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


@pytest.fixture
def deleted(fake_mcrit, monkeypatch):
    ids = []
    monkeypatch.setattr(fake_mcrit, "deleteJob", ids.append, raising=False)
    return ids


def test_every_template_with_a_job_table_brings_the_dialog():
    users = [path for path in TEMPLATES.rglob("*.html")
             if path.name != "table.html" and re.search(r"\{\{\s*job_table\(", path.read_text(encoding="utf8"))]
    assert {path.name for path in users} >= {"jobs.html", "single_sample.html", "job_overview.html"}
    missing = [path.name for path in users if "{{ job_delete_dialog() }}" not in path.read_text(encoding="utf8")]
    assert missing == [], f"the delete buttons on these pages do nothing: {missing}"


@pytest.mark.parametrize("path", ["/data/jobs", "/data/jobs?active=rebuildIndex", "/explore/samples/0",
                                  f"/data/jobs/{job_id_of('cross_compare')}"])
def test_the_page_has_one_dialog(client, as_role, path):
    as_role("contributor")
    assert client.get(path).get_data(as_text=True).count('id="jobDeleteModal"') == 1


@pytest.mark.parametrize("target", ["/explore/samples/0", "/data/jobs?active=addBinarySample&p=2"])
def test_deleting_a_job_goes_back_to_the_page_it_was_on(client, as_role, deleted, target):
    as_role("contributor")
    job_id = job_id_of("cross_compare")

    response = client.post(f"/data/jobs/{job_id}/delete", query_string={"next": target})

    assert deleted == [job_id]
    assert response.status_code == 302
    assert response.headers["Location"] == target


@pytest.mark.parametrize("target", [
    None, "", "https://evil.example/", "//evil.example/", "/\\evil.example/", "/\t/evil.example/",
    "\\\\evil.example", "javascript:alert(1)", "explore/samples/0",
])
def test_anything_but_a_local_page_leads_to_the_jobs(client, as_role, deleted, target):
    """Otherwise the delete would be an open redirect."""
    as_role("contributor")
    query = {} if target is None else {"next": target}

    response = client.post(f"/data/jobs/{job_id_of('cross_compare')}/delete", query_string=query)

    assert response.headers["Location"] == "/data/jobs"
