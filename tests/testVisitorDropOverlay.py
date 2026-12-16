#!/usr/bin/python
"""The drop-anywhere overlay for a visitor (issue #433).

Its form posted to `data.submit_or_query`, which only a contributor may use, so a visitor's
dropped file was answered 403 and the page reloaded with no word of it; and it offered
"Add to database". The empty states of the Home page and the jobs page also told a
visitor to click through to the submit page.
"""

import io
import re

import pytest


def overlay_action(html):
    form = re.search(r'<form[^>]*dropzone-pending[^>]*>', html).group(0)
    return re.search(r'action="([^"]*)"', form).group(1)


def test_a_visitors_overlay_posts_to_the_query_and_offers_no_submit(client, as_role):
    as_role("visitor")

    html = client.get("/").get_data(as_text=True)

    assert overlay_action(html) == "/analyze/query"
    assert 'id="submit_form"' not in html
    assert "Add to database" not in html


@pytest.mark.parametrize("role", ["contributor", "admin"])
def test_a_contributors_overlay_still_chooses_between_query_and_submit(client, as_role, role):
    as_role(role)

    html = client.get("/").get_data(as_text=True)

    assert overlay_action(html) == "/data/submit_or_query"
    assert 'id="submit_form"' in html


def test_what_the_visitors_overlay_posts_to_is_accepted_for_a_visitor(client, as_role):
    as_role("visitor")
    action = overlay_action(client.get("/").get_data(as_text=True))

    response = client.post(
        action,
        data={"options": "unmapped", "minhashBandRange": "2", "file": (io.BytesIO(b"MZ"), "a.exe")},
        content_type="multipart/form-data",
    )

    assert 200 <= response.status_code < 400, response.status_code


def test_a_visitors_submit_is_still_refused(client, as_role):
    as_role("visitor")

    response = client.post(
        "/data/submit_or_query",
        data={"form_type": "submit_form", "options": "unmapped", "family": "f", "version": "1", "file": (io.BytesIO(b"MZ"), "a.exe")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 403


def links_to_submit(html):
    # the empty state's link; the navbar has its own for a contributor
    return re.findall(r'<a href="/data/submit" class="text-primary', html)


def test_the_empty_states_do_not_send_a_visitor_to_the_submit_page(client, as_role):
    as_role("visitor")

    home = client.get("/").get_data(as_text=True)
    jobs = client.get("/data/jobs?active=addBinarySample").get_data(as_text=True)

    assert links_to_submit(home) == [] and links_to_submit(jobs) == []
    assert "Nothing has been submitted yet." in home
    assert "Click here to add the first sample" not in home
    assert "No samples have been submitted yet." in jobs
    assert "Click here to submit one" not in jobs


def test_the_empty_states_still_send_a_contributor_to_the_submit_page(client, as_role):
    as_role("contributor")

    home = client.get("/").get_data(as_text=True)
    jobs = client.get("/data/jobs?active=addBinarySample").get_data(as_text=True)

    assert len(links_to_submit(home)) == 1 and len(links_to_submit(jobs)) == 1
