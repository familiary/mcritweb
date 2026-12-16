#!/usr/bin/python
"""Information that only a mouse could reach is also in the page for everyone else (#373).

Score breakdowns, the reasons a job or a button is unavailable and what a diagram shows
used to live in a CSS tooltip or a `title` on an element nobody can focus. Each is
rendered offline against the captured corpus and checked for text in the DOM.
"""

import logging
import re

import pytest
from fixtureData import job_id_of
from testFunctionPages import MULTI_BLOCK_FUNCTION

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)

HINT_CELL = re.compile(
    r'<span class="hint--\w+" data-hint="(?P<hint>[^"]*)">[^<]*</span>'
    r'<span class="visually-hidden"> \((?P<copy>.*?)\)</span>'
)
RESULT_PAGES = [
    ("matches_for_sample", ""),
    ("matches_for_sample", "?famid=1"),
    ("matches_for_sample_vs", "?samid=3"),
    ("matches_for_sample_vs", ""),
]


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


@pytest.mark.parametrize("report, query", RESULT_PAGES)
def test_every_score_hint_has_its_text_in_the_cell(client, as_role, report, query):
    as_role("visitor")
    page = client.get(f"/data/result/{job_id_of(report)}{query}").get_data(as_text=True)
    hints = re.findall(r'data-hint="([^"]*Score[^"]*)"', page)
    assert hints, "no score breakdown on this page"
    copies = [m.group("copy") for m in HINT_CELL.finditer(page)]
    assert len(copies) == len(hints)
    assert all("Percent" in copy for copy in copies)


def test_the_task_row_has_the_rpc_call_in_a_disclosure(client, as_role):
    as_role("visitor")
    page = client.get(f"/data/jobs/{job_id_of('matches_for_sample')}").get_data(as_text=True)
    assert "<summary>RPC call</summary>" in page
    assert "<code>getMatchesForSample(0, 2)</code>" in page
    assert 'class="job-description" title=' not in page


def _render(app, job):
    from flask import render_template_string

    with app.test_request_context("/"):
        return render_template_string(
            "{% from 'table/job_row.html' import job_description %}{{ job_description(job, {}, {}) }}", job=job
        )


def test_the_unique_blocks_samples_are_text_not_only_a_title(app, corpus_mcrit):
    job = corpus_mcrit.getJobData(job_id_of("unique_blocks"))
    html = _render(app, job)
    assert '<span class="visually-hidden"> (samples 0, 1, 2)</span>' in html


def test_a_job_that_cannot_be_described_says_why_in_the_row(app, monkeypatch):
    import types

    job = types.SimpleNamespace(method="getMatchesForSample", parameters="x")
    # job_is_describable is a template global; make it refuse this job
    monkeypatch.setitem(app.jinja_env.globals, "job_is_describable", lambda job: False)
    html = _render(app, job)
    assert "details unavailable" in html
    assert "<small>This job's stored request cannot be read back" in html
    assert "title=" not in html


def test_the_disabled_rename_button_is_described_by_visible_text(client, as_role, fake_mcrit):
    fake_mcrit.getVersion = lambda *args, **kwargs: {"version": "1.9.0"}
    as_role("contributor")
    page = client.get(f"/explore/functions/{MULTI_BLOCK_FUNCTION}").data.decode()
    assert 'aria-describedby="rename-disabled-reason"' in page
    assert re.search(r'id="rename-disabled-reason">Renaming functions needs an MCRIT backend', page)


@pytest.mark.parametrize("report, query", [("matches_for_sample", ""), ("matches_for_sample", "?famid=1")])
def test_the_diagram_is_a_figure_with_a_caption_and_a_real_alt(client, as_role, report, query):
    as_role("visitor")
    page = client.get(f"/data/result/{job_id_of(report)}{query}").get_data(as_text=True)
    figure = re.search(r"<figure.*?</figure>", page, re.S)
    assert figure, "the diagram is not in a <figure>"
    assert 'alt="Diagram of the matches by family and library, with their frequency and best scores"' in figure.group(0)
    assert 'alt="MCRIT diagram"' not in page
    assert "<figcaption" in figure.group(0)


def test_the_overview_caption_links_the_tables(client, as_role):
    as_role("visitor")
    page = client.get(f"/data/result/{job_id_of('matches_for_sample')}").get_data(as_text=True)
    caption = re.search(r"<figcaption.*?</figcaption>", page, re.S).group(0)
    assert 'href="#family-matches"' in caption
    assert 'href="#library-matches"' in caption
    assert 'id="family-matches"' in page


def test_the_api_example_can_be_scrolled_from_the_keyboard(client, as_role):
    as_role("visitor")
    page = client.get(f"/explore/functions/{MULTI_BLOCK_FUNCTION}").data.decode()
    assert '<pre class="mb-0" tabindex="0" role="region" aria-label="Python example">' in page
