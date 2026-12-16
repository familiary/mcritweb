#!/usr/bin/python
"""The main navigation's markup: no menu role promised, no stray separator, the current page marked,
and a breadcrumb on a function's page (#372)."""

import logging
import re
from pathlib import Path

import pytest

LOG = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)-15s %(message)s")
logging.disable(logging.CRITICAL)

TEMPLATES = Path(__file__).resolve().parent.parent / "mcritweb" / "templates"


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


def _page(client, as_role, path):
    as_role("visitor")
    response = client.get(path)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_no_template_announces_a_menu_it_does_not_have():
    assert "role=\"menu\"" not in "".join(p.read_text(encoding="utf-8") for p in TEMPLATES.rglob("*.html"))
    for path in TEMPLATES.rglob("*.html"):
        assert "aria-haspopup" not in path.read_text(encoding="utf-8"), path


def test_the_nav_list_has_no_separator_as_a_direct_item(client, as_role):
    html = _page(client, as_role, "/explore/families")
    nav = html.split('<ul class="navbar-nav', 1)[1].split("</ul>", 1)[0]
    assert "<li><hr" not in nav


@pytest.mark.parametrize("path,label,section", [
    ("/explore/families", "Families", "navbarDropdownExplore"),
    ("/analyze/compare", "Compare 1vsN", "navbarDropdownAnalyze"),
    ("/data/jobs?active=getMatchesForSample", "Jobs/Results", "navbarDropdownData"),
])
def test_the_current_entry_is_marked(client, as_role, path, label, section):
    html = _page(client, as_role, path)
    assert re.findall(r'<a class="dropdown-item"[^>]*aria-current="page"[^>]*>[^<]*(?:<[^>]*>[^<]*)*?%s</a>' % re.escape(label), html)
    assert html.count('aria-current="page"') >= 1
    trigger = re.search(r'<a class="([^"]*)"[^>]*id="%s"' % section, html)
    assert "active" in trigger.group(1).split()


def test_only_the_current_entry_is_marked(client, as_role):
    html = _page(client, as_role, "/explore/families")
    nav = html.split("</nav>", 1)[0]
    assert nav.count('aria-current="page"') == 1


def test_a_function_page_has_a_breadcrumb(client, as_role):
    html = _page(client, as_role, "/explore/functions/0")
    crumb = re.search(r'<nav aria-label="Function navigation breadcrumb".*?</nav>', html, re.S).group(0)
    assert 'aria-current="page">Function: 0<' in crumb
    assert "Sample:" in crumb and "/explore/samples/" in crumb
