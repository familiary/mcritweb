#!/usr/bin/python
"""The filter forms of the result pages, and the saved filters that stand in for them.

A result page applies the filters a user saved in the settings until its URL names a
filter of its own. The forms are submitted here the way a browser does it: every field of
the form that was rendered, with what the page put into it, and the button pressed.
"""

import re
from html import unescape

import pytest
from fixtureData import job_id_of
from flask import template_rendered
from testResultPages import CorpusWithEveryMatchedFunction

RESULT = f"/data/result/{job_id_of('matches_for_sample')}"
VERSUS = f"/data/result/{job_id_of('matches_for_sample_vs')}"


@pytest.fixture
def fake_mcrit():
    """The captured corpus with every matched function resolvable, for `?samid=` and `?funid=`."""
    return CorpusWithEveryMatchedFunction()


@pytest.fixture
def open_page(app, client, as_role):
    """Opens a URL as a visitor and answers the page with the report it was drawn from."""
    as_role("visitor")
    results = []

    def record(sender, template, context, **extra):
        if "matching_result" in context:
            results.append(context["matching_result"])

    def _open_page(url, query=None):
        response = client.get(url, query_string=query)
        assert response.status_code == 200
        return response.get_data(as_text=True), results[-1]

    with template_rendered.connected_to(record, app):
        yield _open_page


@pytest.fixture
def save_filters(client, open_page):
    """Saves default filters for the user `open_page` signs in as."""
    def _save_filters(**filters):
        client.post("/admin/change_default_filter", data=filters)
    return _save_filters


def attribute(tag, name):
    value = re.search(rf"""\b{name}=(["'])(.*?)\1""", tag)
    return unescape(value.group(2)) if value else None


def submitted(html, form, button="Filter", **changes):
    """What a browser sends for the page's `form`-th filter form: a list, so that a field
    sent twice stays visible. `changes` are the fields filled in first, True for a tick."""
    markup = re.findall(r'<form class="form-inline".*?</form>', html, re.S)[form]
    fields = []
    for tag in re.findall(r"<input[^>]*>", markup):
        name = attribute(tag, "name")
        if attribute(tag, "type") == "checkbox":
            if changes.pop(name, " checked" in tag):
                fields.append((name, "on"))
        else:
            fields.append((name, changes.pop(name, attribute(tag, "value") or "")))
    assert not changes, f"the form has no field for {sorted(changes)}"
    pressed = re.search(rf"<button[^>]*>{button}</button>", markup).group(0)
    if attribute(pressed, "name"):
        fields.append((attribute(pressed, "name"), attribute(pressed, "value")))
    assert len(fields) == len({name for name, _ in fields}), f"a field is sent twice: {fields}"
    return dict(fields)


@pytest.mark.parametrize("name", ["filter_direct_nonlib_min_score", "filter_frequency_nonlib_min_score"])
@pytest.mark.parametrize("scope", [{}, {"famid": 1}])
def test_a_nonlib_score_filters_on_its_own(open_page, scope, name):
    html, unfiltered = open_page(RESULT, {"filter_button_action": "clear", **scope})
    _, filtered = open_page(RESULT, submitted(html, 0, **{name: "80"}))

    assert filtered.getFilterValue(name) == 80
    assert filtered.num_sample_matches < unfiltered.num_sample_matches


def test_a_form_submitted_empty_does_not_bring_the_saved_filters_back(open_page, save_filters):
    save_filters(filter_function_min_score="90")
    html, saved = open_page(RESULT)
    assert saved.num_function_matches < saved.num_original_function_matches

    _, emptied = open_page(RESULT, submitted(html, 1, filter_function_min_score="", filter_function_max_score=""))
    assert emptied.num_function_matches == emptied.num_original_function_matches


def test_paging_and_sorting_keep_the_saved_filters_and_the_submitted_ones(open_page, save_filters):
    save_filters(filter_function_min_score="90")

    def links(html):
        """A page link and a sort link of the function table."""
        return [unescape(re.search(pattern, html).group(1)) for pattern in (
            r'href="([^"]*funp=2[^"]*)"', r'class="sort-link" href="([^"]*funpsort=[^"]*)"')]

    html, saved = open_page(f"{RESULT}?funl=10")
    for link in links(html):
        assert open_page(link)[1].num_function_matches == saved.num_function_matches

    html, cleared = open_page(RESULT, {"filter_button_action": "clear", "funl": 10})
    assert cleared.num_function_matches == cleared.num_original_function_matches
    for link in links(html):
        assert open_page(link)[1].num_function_matches == cleared.num_original_function_matches

    # a link to one family starts over with the saved filters
    family = unescape(re.search(r'title="Filter by this family" href="([^"]*)"', html).group(1))
    assert open_page(family)[1].getFilterValue("filter_function_min_score") == 90


@pytest.mark.parametrize(
    "url, scope, saved",
    [
        (RESULT, {"famid": 1}, {"filter_max_num_families": "1"}),
        (RESULT, {"famid": 1}, {"filter_exclude_own_family": "on"}),
        (RESULT, {"samid": 1}, {"filter_direct_min_score": "100"}),
        (RESULT, {"samid": 1}, {"filter_max_num_families": "1"}),
        (RESULT, {"funid": 21}, {"filter_max_num_families": "1"}),
        (RESULT, {"funid": 21}, {"filter_direct_min_score": "100"}),
        (VERSUS, {}, {"filter_direct_min_score": "100"}),
        (VERSUS, {}, {"filter_max_num_families": "1"}),
    ],
)
def test_a_saved_filter_stays_out_of_a_page_without_a_field_for_it(open_page, save_filters, url, scope, saved):
    """Such a filter left the page empty with nothing on it to say why or to undo it."""
    _, before = open_page(url, scope)
    save_filters(**saved)
    _, after = open_page(url, scope)

    assert (after.num_function_matches, after.num_sample_matches) == (before.num_function_matches, before.num_sample_matches)


@pytest.mark.parametrize("url, scope", [(RESULT, {}), (RESULT, {"famid": 1}), (RESULT, {"samid": 1}), (RESULT, {"funid": 21}), (VERSUS, {})])
def test_the_saved_filters_of_a_page_are_the_ones_it_has_fields_for(open_page, save_filters, url, scope):
    names = {
        "filter_direct_min_score": "1", "filter_direct_nonlib_min_score": "1", "filter_frequency_min_score": "1",
        "filter_frequency_nonlib_min_score": "1", "filter_unique_only": "on", "filter_exclude_own_family": "on",
        "filter_function_min_score": "1", "filter_function_max_score": "99", "filter_max_num_families": "9",
        "filter_exclude_library": "on", "filter_exclude_pic": "on",
    }
    save_filters(**names)
    html, result = open_page(url, scope)

    fields = {attribute(tag, "name") for tag in re.findall(r"<input[^>]*>", html)}
    assert {name for name in names if result.getFilterValue(name)} == fields & set(names)


def test_the_saved_family_limit_applies_to_the_whole_result(open_page, save_filters):
    save_filters(filter_max_num_families="1")
    html, saved = open_page(RESULT)
    _, asked_for = open_page(RESULT, {"filter_max_num_families": 1})

    assert saved.num_function_matches == asked_for.num_function_matches < saved.num_original_function_matches
    assert submitted(html, 1)["filter_max_num_families"] == "1"


#: A value for one field of every kind in each of the two forms.
MATCH_FORM = {"filter_direct_min_score": "50", "filter_unique_only": True}
FUNCTION_FORM = {"filter_function_min_score": "70", "filter_exclude_pic": True}


def filters_of(result):
    """The filters that narrow the page. A saved filter reads 1 where a submitted one reads True."""
    return {name: value for name, value in result.filter_values.items() if name.startswith("filter_") and value}


@pytest.mark.parametrize("scope", [{}, {"famid": 1}])
@pytest.mark.parametrize("first, second", [((0, MATCH_FORM), (1, FUNCTION_FORM)), ((1, FUNCTION_FORM), (0, MATCH_FORM))])
def test_each_filter_form_keeps_what_the_other_one_filters(open_page, scope, first, second):
    html, _ = open_page(RESULT, {"filter_button_action": "clear", **scope})
    html, _ = open_page(RESULT, submitted(html, first[0], **first[1]))
    html, result = open_page(RESULT, submitted(html, second[0], **second[1]))

    both = {"filter_direct_min_score": 50, "filter_unique_only": True, "filter_function_min_score": 70, "filter_exclude_pic": True}
    assert filters_of(result) == both
    # and once more round, now that both have something to carry
    assert filters_of(open_page(RESULT, submitted(html, first[0]))[1]) == both


@pytest.mark.parametrize("scope", [{}, {"famid": 1}])
@pytest.mark.parametrize("form, kept", [
    (0, {"filter_function_min_score": 70, "filter_exclude_pic": True}),
    (1, {"filter_direct_min_score": 50, "filter_unique_only": True}),
])
def test_clear_empties_its_own_form_only(open_page, scope, form, kept):
    html, _ = open_page(RESULT, {
        "filter_direct_min_score": 50, "filter_unique_only": "on", "filter_function_min_score": 70, "filter_exclude_pic": "on", **scope,
    })
    html, result = open_page(RESULT, submitted(html, form, "Clear"))
    assert filters_of(result) == kept
    # the next filter starts from there
    assert filters_of(open_page(RESULT, submitted(html, form))[1]) == kept


def test_a_form_carries_an_offset_of_zero(open_page):
    """0 is an offset, not an empty field."""
    html, _ = open_page(RESULT, {"filter_function_offset": "0x0"})
    assert submitted(html, 0).get("filter_function_offset") == "0"


def test_a_form_carries_the_saved_filters_of_the_other_one(open_page, save_filters):
    save_filters(filter_function_min_score="70", filter_exclude_pic="on", filter_exclude_own_family="on")
    html, _ = open_page(RESULT)
    _, by_family = open_page(RESULT, submitted(html, 0))
    _, by_function = open_page(RESULT, submitted(html, 1))

    expected = {"filter_function_min_score": 70, "filter_function_max_score": 100, "filter_exclude_pic": True, "filter_exclude_own_family": True}
    assert filters_of(by_family) == filters_of(by_function) == expected
