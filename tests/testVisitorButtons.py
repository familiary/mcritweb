#!/usr/bin/python
"""Edit, export and delete buttons are shown to the roles whose routes accept them. Issue #455.

`modifySample`, `modifyFamily`, `export_view`, `specific_export` and `delete_job_by_id` are
`@contributor_required`, so a visitor who pressed one of their buttons ended on a bare 403 -
the edit dialog only after typing the changes into it. The templates now decide from the same
role check the routes make.
"""

import re

import pytest


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    """Rows are needed to have buttons to hide, so serve the captured corpus.

    The family page searches for `family_id:N ...`, which the fake matches as one literal
    substring and so never finds; the prefix is dropped so that the page gets its samples.
    """
    search_samples = corpus_mcrit.search_samples
    corpus_mcrit.search_samples = lambda term="", *a, **kw: search_samples(re.sub(r"^family_id:\d+\s*", "", term), *a, **kw)
    return corpus_mcrit


EDIT_SAMPLE = re.compile(r'id="sample_-?\d+_edit"')
EDIT_FAMILY = re.compile(r'id="family_\d+_edit"')
EXPORT = re.compile(r'href="/data/specific_export/')
DELETE_JOB = re.compile(r'aria-label="Delete job"')
DELETE_JOBS = re.compile(r'aria-label="Delete these jobs"')

#: page -> what it must show a contributor and hide from a visitor
PAGES = {
    "/explore/samples": [EDIT_SAMPLE, EXPORT],
    "/explore/families": [EDIT_FAMILY, EXPORT],
    "/explore/samples/1": [EDIT_SAMPLE, EXPORT],
    "/explore/families/1": [EDIT_SAMPLE],
    "/data/jobs?active=combineMatchesToCross": [DELETE_JOB, DELETE_JOBS],
    "/data/jobs?state=finished": [DELETE_JOB, DELETE_JOBS],
}


def _html(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    return response.get_data(as_text=True)


@pytest.mark.parametrize("path", PAGES)
def test_a_visitor_is_not_offered_what_would_end_in_a_403(client, as_role, path):
    as_role("visitor")
    html = _html(client, path)
    for button in PAGES[path]:
        assert not button.search(html), f"{path} shows a visitor {button.pattern}"


@pytest.mark.parametrize("role", ["contributor", "admin"])
@pytest.mark.parametrize("path", PAGES)
def test_a_contributor_or_admin_is_offered_them(client, as_role, path, role):
    as_role(role)
    html = _html(client, path)
    for button in PAGES[path]:
        assert button.search(html), f"{path} does not show {role} {button.pattern}"
