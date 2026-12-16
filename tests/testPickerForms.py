#!/usr/bin/python
"""The job-start pickers and rematch only by POST - #369.

A GET with `rematch=true` is what history, a prefetch or a link scanner replays, so it
never forces a recalculation; a ticked "Force rematch" box submits a POST with the CSRF
token instead. The pickers also build their URLs from `url_for`, so a URL prefix works.
"""

import logging
import os
import re

import pytest
from testJobSubmission import JOB_ID, SUBMITTERS, call_to, fake_mcrit  # noqa: F401

from mcritweb.csrf import ENABLED_KEY, FIELD_NAME

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)

TEMPLATE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcritweb", "templates")


TEMPLATES = ["compare.html", "compare_versus.html", "cross_compare.html", "unique_blocks.html", "result_cross.html"]


def template_source(name):
    # the source, not a rendering: with the fake backend a picker with nothing to pick
    # leaves out its slider and its script
    with open(os.path.join(TEMPLATE_ROOT, name), encoding="utf-8") as handle:
        return handle.read()


@pytest.mark.parametrize("name", TEMPLATES)
def test_the_picker_templates_hard_code_no_analyze_path(name):
    source = template_source(name)
    # a url_for(...)|tojson base is a quoted path too, so look for the hand-built shapes
    assert not re.search(r"""location\.href\s*=\s*["']/""", source)
    assert not re.search(r"""["']/analyze/""", re.sub(r"\{\{.*?\}\}", "", source))
    assert "?rematch=" not in source and "&rematch=" not in source


@pytest.mark.parametrize("name", ["compare.html", "compare_versus.html", "cross_compare.html"])
def test_the_minhash_slider_is_named(name):
    slider = re.search(r'<input[^>]*id="minhashBandRange"[^>]*>', template_source(name)).group(0)
    assert 'name="minhashBandRange"' in slider


@pytest.mark.parametrize("path", ["/analyze/compare", "/analyze/compare_versus"])
def test_the_rendered_pickers_post_a_rematch_and_carry_no_hand_built_url(client, as_role, path):
    as_role("visitor")
    html = client.get(path).data.decode()
    assert "postTo(" in html and "post_action.js" in html
    assert not re.search(r"""location\.href\s*=\s*["']/""", html)


@pytest.mark.parametrize("path, method", SUBMITTERS)
def test_a_post_without_the_csrf_token_is_refused(app, client, as_role, fake_mcrit, path, method):  # noqa: F811
    app.config[ENABLED_KEY] = True
    as_role("visitor")
    response = client.post(path, data={"rematch": "true"})

    assert response.status_code == 400
    assert not [call for call in fake_mcrit.calls if call[0] == method]


@pytest.mark.parametrize("path, method", SUBMITTERS)
def test_a_post_with_the_csrf_token_rematches(app, client, as_role, fake_mcrit, path, method):  # noqa: F811
    app.config[ENABLED_KEY] = True
    as_role("visitor")
    client.get("/")
    with client.session_transaction() as test_session:
        token = test_session[FIELD_NAME]
    response = client.post(path, data={"rematch": "true", FIELD_NAME: token})

    assert response.status_code == 302
    assert call_to(fake_mcrit, method)[2]["force_recalculation"] is True
