#!/usr/bin/python
"""`/data/ingest`: the query, submit and import forms behind one tab row.

A reading route. Each tab is a page of its own and each form posts where the page it came
from posts - analyze.query, data.submit, data.import_view - with the role checks on those
routes. The first version rendered the query tab with the form-type radios, which post to
data.submit_or_query, a contributor route, so the visitors the tab is for were refused;
rendered the import zone without the config that carries the CSRF token, so every import
was refused with a 400; and loaded the upload macro's head script on tabs that showed a
visitor a notice instead of the zone, so those tabs threw on every load. It is the one
place for the forms: the query, submit and import URLs send a GET to their tab, and keep
the POSTs the tabs' forms send.
"""

import io
import logging
import re

import pytest

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)

FORM_ACTION = re.compile(r'<form action="([^"]+)" method="post" class="dropzone"')


def form_action(html):
    match = FORM_ACTION.search(html)
    return match.group(1) if match else None


def own_block(html):
    """The page's own markup: what follows it is base.html's drop overlay."""
    return html[html.index("<h1>Ingest</h1>"):html.index('id="submitFileModal"') if 'id="submitFileModal"' in html else len(html)]


# --- the tabs and where their forms post ----------------------------------------------------------

def test_the_query_tab_is_the_default_and_posts_to_the_query_route(client, as_role):
    """`select_form_type=True` rendered the radios that post to data.submit_or_query, a
    contributor route: a visitor's query ended in a 403. As the old query page did, the form posts
    to analyze.query and carries no form-type radio."""
    as_role("visitor")
    response = client.get("/data/ingest")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '<a class="nav-link active" href="/data/ingest/query" aria-current="page">Query</a>' in html
    assert form_action(html) == "/analyze/query"
    assert 'name="form_type"' not in html and 'id="submit-dropzone" disabled>Query' in html


@pytest.mark.parametrize("role", ["contributor", "admin"])
def test_the_submit_tab_posts_to_the_submit_route_with_its_fields(client, as_role, role):
    as_role(role)
    html = client.get("/data/ingest/submit").get_data(as_text=True)
    assert form_action(html) == "/data/submit"
    assert 'id="family"' in html and 'id="version"' in html


@pytest.mark.parametrize("role", ["contributor", "admin"])
def test_the_import_tab_is_the_import_pages_zone(client, as_role, role):
    """The zone was rendered without dropzone.config, so the upload went out without
    the CSRF header and the status script, and nothing happened after a drop. The zone,
    its config and its script come from one macro, shared with the page a refused import
    comes back to."""
    as_role(role)
    tab = client.get("/data/ingest/import").get_data(as_text=True)
    page = client.get("/data/import_complete").get_data(as_text=True)
    assert form_action(tab) == form_action(page) == "/data/import"
    for piece in ('id="import-status-text"', "function showImportStatus", "Upload accepted - loading the import report", "Dropzone.options.myDropzone"):
        assert piece in tab and piece in page, piece


@pytest.mark.parametrize("tab", ["submit", "import"])
def test_a_visitor_is_told_what_the_role_lacks_and_loads_no_zone_script(client, as_role, tab):
    """The form would post to a contributor route and be refused. And the upload macro's
    head script reaches for Dropzone, which only the zone's own script defines: loaded
    on a tab without the zone it threw a ReferenceError on every visit."""
    as_role("visitor")
    html = client.get(f"/data/ingest/{tab}").get_data(as_text=True)
    assert "needs a contributor account" in html
    assert form_action(html) is None
    assert "Dropzone.forElement" not in html and "dropzone.js" not in html


@pytest.mark.parametrize("tab", ["submit", "import"])
def test_a_visitor_notice_tab_still_refuses_a_file_dropped_beside_the_zone(client, as_role, tab):
    """The drop guard lives in upload_form.js. A notice tab loaded no script of the upload
    form and suppresses the drop overlay, so a file dropped on it opened in place of the page."""
    as_role("visitor")
    html = client.get(f"/data/ingest/{tab}").get_data(as_text=True)
    assert re.search(r'<script nonce="[^"]+" defer src="/static/upload_form\.js', html)


@pytest.mark.parametrize("old, tab", [("/analyze/query", "query"), ("/data/submit", "submit"), ("/data/import", "import")])
def test_an_old_page_sends_a_get_to_its_tab_with_the_query_string(client, as_role, old, tab):
    """Two entry points to the same forms would drift apart, so the old URLs only keep
    bookmarks and links working. A `tab` of the query string would fight the path's."""
    as_role("contributor")
    response = client.get(f"{old}?family=apt&tab=import&x=1&x=2")
    assert response.status_code == 302
    assert response.headers["Location"] == f"/data/ingest/{tab}?family=apt&x=1&x=2"


@pytest.mark.parametrize("key", ["endpoint", "_external", "_anchor", "_scheme", "_method"])
def test_a_query_key_named_like_a_url_for_parameter_is_carried_not_obeyed(client, as_role, key):
    """Splatted into url_for, `?endpoint=` was a TypeError and a 500, and the others
    steered how the redirect was built."""
    as_role("contributor")
    response = client.get(f"/analyze/query?{key}=x")
    assert response.status_code == 302
    assert response.headers["Location"] == f"/data/ingest/query?{key}=x"


def test_a_visitor_is_sent_to_the_query_tab(client, as_role):
    as_role("visitor")
    response = client.get("/analyze/query")
    assert response.status_code == 302 and response.headers["Location"] == "/data/ingest/query"


def test_the_menus_link_the_tabs_not_the_old_pages(client, as_role):
    as_role("contributor")
    html = client.get("/data/ingest").get_data(as_text=True)
    for old in ("/analyze/query", "/data/submit", "/data/import"):
        assert f'href="{old}' not in html, old
    assert 'href="/data/ingest/query"' in html


def test_an_unknown_tab_is_a_404(client, as_role):
    """It used to render the query tab for any name, which made a typo a page."""
    as_role("visitor")
    assert client.get("/data/ingest/nothing").status_code == 404


def test_the_page_has_no_style_block_and_no_script_of_its_own(client, as_role):
    as_role("visitor")
    block = own_block(client.get("/data/ingest/submit").get_data(as_text=True))
    assert "<style" not in block and "onclick=" not in block
    assert re.findall(r"<script(?![^>]*\bsrc=)", block) == []


# --- who may reach what --------------------------------------------------------------------

def test_a_signed_out_reader_is_sent_to_login(client, make_user):
    make_user(role="visitor")
    response = client.get("/data/ingest")
    assert response.status_code == 302 and response.headers["Location"].endswith("/login?next=/data/ingest")


def test_a_pending_account_is_refused(client, as_role):
    as_role("pending")
    assert client.get("/data/ingest").status_code == 403


@pytest.mark.parametrize("tab", ["", "/query", "/submit", "/import"])
def test_the_page_accepts_no_post(client, as_role, tab):
    as_role("admin")
    assert client.post(f"/data/ingest{tab}", data={"form_type": "query_form"}).status_code == 405


def test_a_visitor_queries_through_the_route_the_tab_posts_to(client, as_role, fake_mcrit):
    as_role("visitor")
    response = client.post("/analyze/query", data={"options": "unmapped", "file": (io.BytesIO(b"MZquery"), "query.exe")},
                           content_type="multipart/form-data")
    assert response.status_code == 202
    assert [call[0] for call in fake_mcrit.calls] == ["requestMatchesForUnmappedBinary"]


# --- the menu entries --------------------------------------------------------------------------

@pytest.mark.parametrize("role, offered", [("pending", False), ("visitor", True), ("contributor", True), ("admin", True)])
def test_the_menu_offers_the_hub_and_the_directory_to_the_roles_that_can_open_them(client, as_role, role, offered):
    """Both entries were shown to a pending account, whose click ended in a 403."""
    as_role(role)
    html = client.get("/profile").get_data(as_text=True)
    assert ('href="/data/ingest"' in html) == offered
    assert ('href="/explore/users"' in html) == offered
