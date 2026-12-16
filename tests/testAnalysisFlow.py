#!/usr/bin/python
"""From "compare this" to the result in as few clicks as the job allows. Issue #435.

* Every route that starts an analysis lands on the job page with `forward=1`, so a job
  that is finished - or answered from the backend's cache, which at scale is most of
  them - goes straight on to its report instead of waiting for a click on "Results
  available". query, submit and compare_function already did.
* "New: 1 vs N" in a sample's menus opens the picker with that sample selected, so its
  Compare button is there on the first render, as "New: 1 vs 1" does with `selected_a`.
* The 1 vs 1 picker offers Compare only once both sides are picked: with one, the
  button built `/analyze/compare/<a>/` and that is a bare 404.
  testPickerRowsBrowser.py clicks through the same in a browser.
"""

import logging
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import FAKE_JOB_ID
from fixtureData import altered_job, inject_job

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


# --- forward=1 on every job start ------------------------------------------------

class TestJobStartsForwardToTheResult:

    @pytest.fixture
    def fake_mcrit(self, recording_mcrit):
        # blocks_family only queues for a family that has samples
        recording_mcrit.getSamplesByFamilyId = lambda *args, **kwargs: [object()]
        return recording_mcrit

    @pytest.mark.parametrize("path", [
        "/analyze/compare/1",
        "/analyze/compare/1/2",
        "/analyze/start_cross_compare?samples=1,2",
        "/analyze/blocks/family/1",
        "/analyze/blocks/sample/1",
        "/analyze/start_unique_blocks?samples=1,2",
    ])
    def test_the_redirect_asks_the_job_page_to_forward(self, client, as_role, path):
        as_role("visitor")
        response = client.get(path)

        assert response.status_code == 302
        location = urlsplit(response.headers["Location"])
        assert location.path == f"/data/jobs/{FAKE_JOB_ID}"
        assert parse_qs(location.query) == {"refresh": ["3"], "forward": ["1"]}


def test_a_failed_job_neither_forwards_nor_polls(client, as_role, fake_mcrit):
    """A failed job never gets a finished_at, so the job page stays on it and says so
    rather than forwarding to a report that does not exist or reloading forever."""
    as_role("visitor")
    failed = altered_job("matches_for_sample", "aaaaaaaaaaaaaaaaaaaaaaa2")
    failed["finished_at"] = None
    failed["attempts_left"] = 0
    failed["last_error"] = "something went wrong"
    job_id = inject_job(fake_mcrit, failed)

    response = client.get(f"/data/jobs/{job_id}?refresh=3&forward=1")

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "The job failed!" in page
    assert "statusUrl" not in page and 'http-equiv="refresh"' not in page


# --- "New: 1 vs N" preselects its sample -----------------------------------------

class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._href = None
        self._text = ""

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = ""

    def handle_data(self, data):
        if self._href is not None:
            self._text += data

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._text.strip(), self._href))
            self._href = None


def one_vs_n_links(page):
    parser = _Links()
    parser.feed(page)
    return [href for text, href in parser.links if text == "New: 1 vs N"]


def compare_button(page):
    return re.search(r'<button[^>]*id="button_match"[^>]*>', page).group(0)


class TestOneVsNFromASample:

    @pytest.fixture
    def sample(self, fake_mcrit):
        return fake_mcrit._samples[min(sample_id for sample_id in fake_mcrit._samples if sample_id >= 0)]

    @pytest.mark.parametrize("page_of", [
        lambda sample: "/explore/samples",
        lambda sample: f"/explore/samples/{sample.sample_id}",
    ], ids=["sample row menu", "sample page analyze menu"])
    def test_the_menu_item_selects_the_sample(self, client, as_role, sample, page_of):
        as_role("visitor")
        page = client.get(page_of(sample)).get_data(as_text=True)
        links = [link for link in one_vs_n_links(page) if f"sha256%3A{sample.sha256}" in link or f"sha256:{sample.sha256}" in link]
        assert links, "no 1 vs N link for the sample"

        for link in links:
            assert parse_qs(urlsplit(link).query)["selected"] == [str(sample.sample_id)]
            picker = client.get(link).get_data(as_text=True)
            assert f'var selected = "{sample.sample_id}"' in picker
            assert "display:none" not in compare_button(picker), "Compare is hidden on the first render"


def test_the_function_pages_sample_item_selects_the_parent_sample(client, as_role, fake_mcrit):
    """The function page's "New: 1 vs N for the sample" had the same missing `selected`."""
    as_role("visitor")
    page = client.get("/explore/functions/2").get_data(as_text=True)
    parser = _Links()
    parser.feed(page)
    links = [href for text, href in parser.links if text == "New: 1 vs N for the sample"]

    assert links
    for link in links:
        assert parse_qs(urlsplit(link).query)["selected"] == ["0"]

# --- 1 vs 1: Compare only with both sides ----------------------------------------

def pick_hint(page):
    match = re.search(r'<[^>]*id="compare_pick_hint"[^>]*>([^<]*)<', page)
    return match.group(0), match.group(1).strip()


@pytest.mark.parametrize(("query", "hint"), [
    ("", "Pick sample A and sample B"),
    ("?selected_a=0", "Pick sample B"),
    ("?selected_b=1", "Pick sample A"),
])
def test_one_side_picked_hides_compare_and_names_the_other(client, as_role, query, hint):
    as_role("visitor")
    page = client.get(f"/analyze/compare_versus{query}").get_data(as_text=True)

    assert " hidden" in compare_button(page)
    assert "style=" not in compare_button(page)
    tag, text = pick_hint(page)
    assert text == hint
    assert " hidden" not in tag


def test_both_sides_picked_shows_compare_and_drops_the_hint(client, as_role):
    as_role("visitor")
    page = client.get("/analyze/compare_versus?selected_a=0&selected_b=1").get_data(as_text=True)

    assert " hidden" not in compare_button(page)
    assert " hidden" in pick_hint(page)[0]
