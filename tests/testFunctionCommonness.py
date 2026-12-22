#!/usr/bin/python
"""The sample page says how common each function is in the corpus (issue #450).

The counting itself is mcrit's (`McritClient.getPicHashCounts`, mcrit 1.19), stood in for
here by `CountingMcritClient`, which counts over the corpus functions.
"""

import logging
import re
import unittest

import pytest
import requests
from fixtureData import FUNCTION_FIELDS, CorpusMcritClient, _page

from mcritweb.views import function_commonness

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)

PAGE = "/explore/samples/0"


class CountingMcritClient(CorpusMcritClient):
    """A backend new enough to count. `held` overrides the (families, samples) of a pichash."""

    version = "1.19.0"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.held = {}
        self.failure = None

    def search_functions(self, search_term="", cursor=None, is_ascending=True, sort_by=None, limit=100):
        """The corpus search matches names only; the sample page qualifies it with `sample_id:`."""
        self._record("search_functions", search_term, cursor=cursor, limit=limit)
        qualifier, _, typed = search_term.partition(" ")
        sample_id = int(qualifier.removeprefix("sample_id:"))
        entries = {fid: entry for fid, entry in self._functions.items() if entry.sample_id == sample_id}
        return _page(entries, typed, FUNCTION_FIELDS, "function_id", sort_by, is_ascending, cursor, limit)

    def getVersion(self):
        self._record("getVersion")
        return {"version": self.version}

    def getPicHashCounts(self, pichashes):
        self._record("getPicHashCounts", list(pichashes))
        if self.failure:
            return self.failure()
        answer = {}
        for pichash in pichashes:
            holders = [entry for entry in self._functions.values() if entry.pichash == pichash]
            families, samples = self.held.get(pichash, (len({e.family_id for e in holders}), len({e.sample_id for e in holders})))
            answer[pichash] = {"families": families, "samples": samples}
        return answer


@pytest.fixture
def fake_mcrit():
    return CountingMcritClient()


def functions_of_sample(fake, sample_id=0):
    return sorted((f for f in fake._functions.values() if f.sample_id == sample_id), key=lambda f: f.function_id)


def shared_by_all_but(fake, only_here=(), widely=(), no_pichash=()):
    """Give every function of sample 0 a count of 3 samples in 2 families, then the exceptions."""
    functions = functions_of_sample(fake)
    for index, function in enumerate(functions):
        function.pichash = 1000 + index
        fake.held[function.pichash] = (2, 3)
    for index in only_here:
        fake.held[functions[index].pichash] = (1, 1)
    for index, (families, samples) in widely:
        fake.held[functions[index].pichash] = (families, samples)
    for index in no_pichash:
        functions[index].pichash = 0
    return functions


def rows(response):
    """[(function_id, other samples, other families)] of the function table, in page order."""
    html = response.get_data(as_text=True)
    found = []
    for row in re.findall(r'<tr class="function-row.*?</tr>', html, re.S):
        function_id = int(re.search(r'class="function-id">(\d+)<', row).group(1))
        cells = re.findall(r'other-(?:samples|families)">(.*?)</td>', row, re.S)
        found.append((function_id, *[re.sub(r"<.*?>", "", cell).strip() for cell in cells]))
    return found


def calls(fake, name):
    return [args for called, args, _ in fake.calls if called == name]


def test_a_page_shows_the_other_holders_from_one_batch_call(client, as_role, fake_mcrit):
    functions = shared_by_all_but(fake_mcrit, only_here=[0], widely=[(1, (4, 12))], no_pichash=[2])
    as_role("visitor")
    response = client.get(PAGE)
    assert response.status_code == 200
    assert rows(response)[:4] == [
        (functions[0].function_id, "0", "0"),
        (functions[1].function_id, "11", "3"),
        (functions[2].function_id, "n/a", "n/a"),
        (functions[3].function_id, "2", "1"),
    ]
    [(asked,)] = calls(fake_mcrit, "getPicHashCounts")
    assert 0 not in asked and len(asked) == len(rows(response)) - 1
    assert b"exact PicHash" in response.data
    assert b"Only in this sample" in response.data
    # the page of the list is the only search: nothing read the whole sample
    assert len(calls(fake_mcrit, "search_functions")) == 1


def test_only_in_this_sample_is_applied_to_the_whole_sample(client, as_role, fake_mcrit, monkeypatch):
    monkeypatch.setattr(function_commonness, "SEARCH_PAGE_SIZE", 40)
    total = len(functions_of_sample(fake_mcrit))
    assert total > 80
    functions = shared_by_all_but(fake_mcrit, only_here=[3, total - 1], no_pichash=[5])
    as_role("visitor")
    response = client.get(PAGE + "?only_here=1")
    assert [row[0] for row in rows(response)] == [functions[3].function_id, functions[total - 1].function_id]
    assert b"2 functions only in this sample" in response.data
    assert b"1 without a PicHash not listed" in response.data
    assert len(calls(fake_mcrit, "search_functions")) == -(-total // 40)
    assert not calls(fake_mcrit, "getFunctionsBySampleId")
    # Enter in the search box keeps the filter
    assert b'name="only_here" value="1"' in response.data


@pytest.mark.parametrize("column,ascending,first", [
    ("other_samples", "false", [("8", "1"), ("6", "4")]),
    ("other_families", "false", [("6", "4"), ("2", "1")]),
    ("other_samples", "true", [("0", "0"), ("2", "1")]),
])
def test_sorting_by_a_count_orders_the_whole_sample(client, as_role, fake_mcrit, column, ascending, first):
    total = len(functions_of_sample(fake_mcrit))
    # the outliers sit past the first page of the unsorted list
    shared_by_all_but(fake_mcrit, only_here=[total - 3], widely=[(total - 1, (2, 9)), (total - 2, (5, 7))], no_pichash=[0])
    as_role("visitor")
    address = f"{PAGE}?whole_pagesort={column}&whole_pageasc={ascending}&whole_limit=25"
    response = client.get(address)
    assert [row[1:] for row in rows(response)[:2]] == first
    assert len(rows(response)) == 25
    last = client.get(address + "&whole_page=999")
    # no count is not a count of zero: it goes last either way
    assert rows(last)[-1][1:] == ("n/a", "n/a")


def test_another_column_sorts_the_whole_sample_and_counts_only_its_page(client, as_role, fake_mcrit):
    functions = shared_by_all_but(fake_mcrit)
    as_role("visitor")
    response = client.get(f"{PAGE}?whole_pagesort=num_instructions&whole_pageasc=false&whole_limit=25")
    largest = max(functions, key=lambda f: f.num_instructions)
    assert rows(response)[0][0] == largest.function_id
    [(asked,)] = calls(fake_mcrit, "getPicHashCounts")
    assert len(asked) == 25


def test_the_filter_keeps_the_typed_search(client, as_role, fake_mcrit):
    functions = shared_by_all_but(fake_mcrit, only_here=[0, 1])
    functions[1].function_name = "evil_needle"
    as_role("visitor")
    response = client.get(PAGE + "?only_here=1&query=needle")
    assert [row[0] for row in rows(response)] == [functions[1].function_id]
    nothing = client.get(PAGE + "?only_here=1&query=nosuchname")
    assert b"are only in this sample" in nothing.data


@pytest.mark.parametrize("query_string", ["?only_here=nonsense", "?whole_pagesort=bogus&whole_page=-4", "?whole_page=x&whole_pagesort=other_samples&whole_limit=7"])
def test_bad_parameters_still_answer_a_page(client, as_role, fake_mcrit, query_string):
    shared_by_all_but(fake_mcrit)
    as_role("visitor")
    response = client.get(PAGE + query_string)
    assert response.status_code == 200
    assert len(rows(response)) == 100


def test_a_sample_beyond_the_bound_is_not_read(client, as_role, fake_mcrit, monkeypatch):
    monkeypatch.setattr(function_commonness, "WHOLE_SAMPLE_LIMIT", 50)
    monkeypatch.setattr("mcritweb.views.explore.WHOLE_SAMPLE_LIMIT", 50)
    monkeypatch.setattr(function_commonness, "SEARCH_PAGE_SIZE", 40)
    shared_by_all_but(fake_mcrit)
    as_role("visitor")
    plain = client.get(PAGE)
    assert b"Only in this sample" not in plain.data
    assert b"work on up to 50 functions" in plain.data
    assert len(rows(plain)) == 100 and rows(plain)[0][1] == "2"
    fake_mcrit.calls.clear()
    asked = client.get(PAGE + "?only_here=1")
    assert b"work on up to 50 functions" in asked.data
    assert len(rows(asked)) == 100
    # two requests to find that out, and the plain page's one
    assert len(calls(fake_mcrit, "search_functions")) == 3


def raise_timeout():
    raise requests.exceptions.ReadTimeout()


@pytest.mark.parametrize("failure", [lambda: None, raise_timeout])
def test_a_failed_count_leaves_the_plain_list(client, as_role, fake_mcrit, failure):
    fake_mcrit.failure = failure
    as_role("visitor")
    for query_string in ("", "?only_here=1", "?whole_pagesort=other_samples"):
        response = client.get(PAGE + query_string)
        assert response.status_code == 200
        assert b"did not count how common these functions are" in response.data
        assert b"Other samples" not in response.data
        assert len(rows(response)) == 100


def test_an_older_backend_shows_the_page_as_before(client, as_role, fake_mcrit):
    fake_mcrit.version = "1.18.0"
    as_role("visitor")
    for query_string in ("", "?only_here=1"):
        response = client.get(PAGE + query_string)
        assert response.status_code == 200
        assert b"Other samples" not in response.data and b"PicHash:" not in response.data
        assert b"Only in this sample" not in response.data
    assert not calls(fake_mcrit, "getPicHashCounts")


class OlderClient(CountingMcritClient):
    """An installed mcrit without the method, whatever the backend says."""

    getPicHashCounts = None


def test_an_older_client_costs_no_call_at_all(app, client, as_role):
    older = OlderClient()
    app.config["MCRIT_CLIENT_FACTORY"] = lambda **kwargs: older
    as_role("visitor")
    response = client.get(PAGE + "?only_here=1&whole_pagesort=other_samples")
    assert response.status_code == 200
    assert b"Other samples" not in response.data
    assert len(rows(response)) == 100
    assert not calls(older, "getVersion")
    assert len(calls(older, "search_functions")) == 1


@pytest.mark.parametrize("role,status", [("pending", 403), ("visitor", 200)])
def test_the_page_and_its_filter_keep_the_sample_page_s_role(client, as_role, fake_mcrit, role, status):
    as_role(role)
    assert client.get(PAGE + "?only_here=1").status_code == status
    assert bool(calls(fake_mcrit, "getPicHashCounts")) == (status == 200)


def test_an_anonymous_reader_is_sent_to_sign_in(client, make_user, fake_mcrit):
    make_user("visitor")
    assert client.get(PAGE + "?only_here=1").status_code == 302
    assert not fake_mcrit.calls


if __name__ == "__main__":
    unittest.main()
