#!/usr/bin/python
"""`/admin/users` lists each user under its own role's tab and under "all".

The four role tabs read one grouping of the user list, made once in the view (#199).
A role outside KNOWN_ROLES - which nothing should write since #95 - shows under "all"
only. Every tab URL renders all five panes; the URL only picks the active one, so the
grouping has to be there on a tab URL too.
"""

import logging
import re

import pytest

from mcritweb import db
from mcritweb.views.authentication import KNOWN_ROLES

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)

#: pane id in users.html -> the role it lists
PANE_ROLE = {"pending": "pending", "visitors": "visitor", "contributors": "contributor", "admins": "admin"}


def rows_per_pane(html):
    panes = re.split(r'<div class="tab-pane', html)[1:]
    return {re.search(r'id="pills-(\w+)"', pane).group(1): [int(i) for i in re.findall(r'scope="row">(\d+)</th>', pane)]
            for pane in panes}


@pytest.mark.parametrize("path", ["/admin/users/", "/admin/users/pending"])
def test_every_user_is_listed_under_its_own_role_and_under_all(client, as_role, make_user, path):
    role_of = {as_role("admin"): "admin"}
    for role in (*KNOWN_ROLES, "blocked"):
        role_of[make_user(role=role, username=f"{role}_user")] = role
    response = client.get(path)
    assert response.status_code == 200
    panes = rows_per_pane(response.get_data(as_text=True))
    assert panes["all"] == sorted(role_of)
    for pane, role in PANE_ROLE.items():
        assert panes[pane] == [user_id for user_id, user_role in sorted(role_of.items()) if user_role == role]


@pytest.mark.parametrize("path, active", [("/admin/users/", "all"), *((f"/admin/users/{pane}", pane) for pane in [*PANE_ROLE, "all"])])
def test_the_tab_url_shows_its_pane_and_every_pane_fades(client, as_role, path, active):
    """The "all" pane rendered its classes as `fadeshow active`, losing both `fade` and
    `show`, and two others ran their class attribute into `id` with no space between.
    The "all" tab also said `aria-selected="true"` whichever tab the URL opened."""
    as_role("admin")
    response = client.get(path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    panes = re.findall(r'<div class="(tab-pane[^"]*)"(\s*)id="pills-(\w+)"', html)
    assert sorted(pane for _, _, pane in panes) == sorted([*PANE_ROLE, "all"])
    for classes, gap, pane in panes:
        assert gap, f'the class attribute of pane {pane} runs into its id'
        expected = {"tab-pane", "fade", "show", "active"} if pane == active else {"tab-pane", "fade"}
        assert set(classes.split()) == expected, pane
    tabs = re.findall(r'<button class="([^"]*)" id="pills-(\w+)-tab"[^>]*aria-selected="(\w+)"', html)
    assert sorted(tab for _, tab, _ in tabs) == sorted([*PANE_ROLE, "all"])
    for classes, tab, selected in tabs:
        assert ("active" in classes.split(), selected) == ((True, "true") if tab == active else (False, "false")), tab


def actions_offered(html, user_id):
    """The actions `user_id`'s menus offer, across the panes listing it, and their notes."""
    rows = [row for row in html.split("<tr")[1:] if f'scope="row">{user_id}</th>' in row]
    assert rows
    posts = {post for row in rows for post in re.findall(r'data-post="/admin/(change_user_role|delete_user)/', row)}
    notes = {note for row in rows for note in re.findall(r'class="dropdown-item-text[^"]*">([^<]*)<', row)}
    return posts, notes


def test_the_menu_leaves_out_what_the_server_refuses_and_says_why(app, client, as_role, make_user):
    """The first account and the last admin were offered "Change role" and "Delete User",
    which db.change_role and db.delete_user refuse (#328)."""
    root = as_role("admin")
    other_admin = make_user(role="admin", username="other_admin")
    contributor = make_user(role="contributor")

    html = client.get("/admin/users/").get_data(as_text=True)

    assert actions_offered(html, root) == (set(), {"The first account registered keeps its role and cannot be deleted."})
    assert actions_offered(html, other_admin)[0] == {"change_user_role", "delete_user"}
    assert actions_offered(html, contributor)[0] == {"change_user_role", "delete_user"}


def test_the_last_admin_is_offered_neither(app, client, as_role, make_user):
    """With the first account demoted by hand, the one admin left is the one kept."""
    root = make_user(role="admin", username="root")
    last_admin = as_role("admin")
    with app.app_context():
        connection = db.get_db()
        connection.execute("UPDATE user SET role = 'contributor' WHERE id = ?", (root,))
        connection.commit()

    html = client.get("/admin/users/").get_data(as_text=True)

    assert actions_offered(html, last_admin) == (set(), {"The only administrator keeps its role and cannot be deleted."})
    # still the first account, which keeps every role it is given
    assert actions_offered(html, root) == (set(), {"The first account registered keeps its role and cannot be deleted."})
