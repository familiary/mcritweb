"""Only errors interrupt a screen reader (#371): flashes other than `error` are polite
status regions, static information carries no live role, and re-sorting the Unique Blocks
table is announced through a status paragraph rendered with the page."""

import re
from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parent.parent / "mcritweb" / "templates"

STATIC_INFO = [
    "result_empty.html", "search.html", "not_implemented.html", "job_invalid.html",
    "job_overview.html", "result_incompatible.html", "result_invalid.html", "users.html",
]


@pytest.mark.parametrize("name", STATIC_INFO)
def test_static_information_has_no_alert_role(name):
    assert 'role="alert"' not in (TEMPLATES / name).read_text(encoding="utf-8")


def test_only_the_error_flash_is_an_alert():
    source = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    roles = re.findall(r'alert-(\w+) mt-3" role="(\w+)">\{\{ message', source)
    assert roles
    for category, role in roles:
        assert role == ("alert" if category == "danger" else "status")


def test_unique_blocks_sort_is_announced():
    source = (TEMPLATES / "result_unique_blocks.html").read_text(encoding="utf-8")
    assert re.search(r'<p class="visually-hidden" role="status" id="sort-status"></p>', source)
    assert 'getElementById("sort-status")' in source
