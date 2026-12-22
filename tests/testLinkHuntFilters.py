#!/usr/bin/python
"""The link hunt's filter form, submitted with fields left empty.

The form sends every field, and an empty one parses to None. Both presets set the
unpenalized family count, but a filter the user fills in passed None on to mcrit's
getLinkHuntResults, which compares the count to an int: a 500.
"""

import logging
import re
import unittest

import pytest
from fixtureData import job_id_of

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    """Wire the app in this module to the captured corpus (see conftest)."""
    return corpus_mcrit


@pytest.mark.parametrize("given_filter", [{"filter_link_score": "5"}, {"filter_min_score": "70"}])
def test_a_filter_with_the_family_count_left_empty_uses_the_default(client, as_role, given_filter):
    as_role("visitor")
    response = client.get(
        f"/data/linkhunt/{job_id_of('matches_for_sample')}",
        query_string={"filter_button_action": "filter", "filter_unpenalized_family_count": "", **given_filter},
    )
    assert response.status_code == 200
    # the form shows the count that was applied
    assert re.search(r"name=.filter_unpenalized_family_count.[^>]*value=.?2\b", response.get_data(as_text=True))


def test_a_family_count_that_is_given_is_kept(client, as_role):
    as_role("visitor")
    response = client.get(
        f"/data/linkhunt/{job_id_of('matches_for_sample')}",
        query_string={"filter_button_action": "filter", "filter_link_score": "5", "filter_unpenalized_family_count": "3"},
    )
    assert response.status_code == 200
    assert re.search(r"name=.filter_unpenalized_family_count.[^>]*value=.?3\b", response.get_data(as_text=True))


#: The filter form after Clear: every field it sends, empty but for the family count.
CLEARED = {
    "filter_min_score": "", "filter_lib_min_score": "", "filter_link_score": "", "filter_min_size": "",
    "filter_min_offset": "", "filter_max_offset": "", "filter_unpenalized_family_count": "2",
    "filter_exclude_families": "", "filter_exclude_samples": "", "filter_button_action": "filter",
}


def form_values(client, **changes):
    """The values the filter form shows once `CLEARED` was submitted with `changes`."""
    response = client.get(f"/data/linkhunt/{job_id_of('matches_for_sample')}", query_string={**CLEARED, **changes})
    assert response.status_code == 200
    tags = re.findall(r"<input[^>]* name='filter_[^>]*>", response.get_data(as_text=True))
    values = {}
    for tag in tags:
        value = re.search(r""" value=(["'])(.*?)\1""", tag)
        values[re.search(r"name='(\w+)'", tag).group(1)] = value.group(2) if value else "on" if " checked" in tag else ""
    return values


@pytest.mark.parametrize(
    "changes",
    [
        {"filter_unpenalized_family_count": "5"},
        # all that is left of unticking "strongest per family": the box is not sent at all
        {},
        {"filter_strongest_per_family": "on"},
        {"filter_link_score": "30"},
        {"filter_lib_min_score": "80"},
    ],
)
def test_the_form_keeps_what_was_submitted(client, as_role, changes):
    """Neither the defaults coming back nor a field showing something else than it filters by."""
    as_role("visitor")
    shown = form_values(client, **changes)
    submitted = {**CLEARED, "filter_strongest_per_family": "", **changes}
    del submitted["filter_button_action"]
    assert shown == submitted


def test_the_defaults_apply_until_something_is_submitted(client, as_role):
    as_role("visitor")
    html = client.get(f"/data/linkhunt/{job_id_of('matches_for_sample')}?funp=2&clup=2").get_data(as_text=True)
    assert re.search(r"name='filter_min_score'[^>]*value=\"65\"", html)
    assert re.search(r"name='filter_strongest_per_family'[^>]*checked", html)


if __name__ == "__main__":
    unittest.main()
