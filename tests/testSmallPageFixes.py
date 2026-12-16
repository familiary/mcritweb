"""Small page fixes of issue #387: order links, accordion layout, UTC timestamps, manual
contents, leftover logging and Escape on tooltips."""

import copy
import datetime
import pathlib
import re

import pytest
from fixtureData import job_id_of

from mcritweb import manual

PACKAGE = pathlib.Path(__file__).resolve().parent.parent / "mcritweb"


@pytest.fixture
def fake_mcrit(corpus_mcrit):
    return corpus_mcrit


def _template(name):
    return (PACKAGE / "templates" / name).read_text(encoding="utf-8")


def _order_controls(page):
    start = page.index('<div class="col-sm-auto align-self-center mb-3">')
    return page[start:page.index("</div>", page.index('aria-label="Order the samples by"'))]


@pytest.mark.parametrize("order", ["clustered", "sample_id", "family"])
def test_the_order_buttons_are_links_and_mark_the_current_one(client, as_role, fake_mcrit, order):
    as_role("visitor")
    page = client.get(f"/data/result/{job_id_of('cross_compare')}?order={order}").get_data(as_text=True)

    controls = _order_controls(page)
    group = controls[controls.index('aria-label="Order the samples by"'):]
    assert "aria-pressed" not in group
    assert "window.location" not in group
    links = re.findall(r"<a href=\"([^\"]*)\"([^>]*)>", group)
    assert [href.split("order=")[1] for href, _ in links] == ["clustered", "sample_id", "family"]
    current = [href for href, rest in links if 'aria-current="true"' in rest]
    assert len(current) == 1 and current[0].endswith(f"order={order}")
    assert re.search(r'<a href="[^"]*" class="btn btn-primary">Reset order</a>', controls)
    assert "window.location.href='" not in controls


def test_the_chevron_is_laid_out_beside_the_label():
    css = (PACKAGE / "static" / "style.css").read_text(encoding="utf-8")
    tail = css[css.index("#387", css.rindex(".status-message .btn-close")):]
    assert re.search(r"\.accordion-button\s*\{[^}]*flex-direction:\s*row-reverse[^}]*justify-content:\s*flex-end", tail)
    assert re.search(r"\.accordion-button::after\s*\{\s*margin-left:\s*0;", tail)


def test_the_query_sample_panels_can_be_open_together(client, as_role, fake_mcrit):
    as_role("visitor")
    sample = copy.deepcopy(fake_mcrit._samples[0])
    sample.sample_id = -1
    fake_mcrit._samples[-1] = sample
    page = client.get("/explore/samples/-1").get_data(as_text=True)

    assert "flush-collapseOne" in page and "flush-collapseTwo" in page
    assert "data-bs-parent" not in page


@pytest.fixture
def filters(app):
    return app.jinja_env.filters


def test_date_time_names_the_zone(filters):
    shown = filters["date_time"]("2026-08-06T10:46:10.490Z")
    assert shown == '<time datetime="2026-08-06T10:46:10Z">2026-08-06 10:46:10 UTC</time>'
    assert hasattr(shown, "__html__")
    assert filters["date_time"]("2026-08-06 10:46:10.490000") == shown
    assert filters["date_time"](datetime.datetime(2026, 8, 6, 12, 46, 10, tzinfo=datetime.timezone(datetime.timedelta(hours=2)))) == shown


def test_date_and_time_filters_name_the_zone(filters):
    assert filters["date"]("2026-08-06T10:46:10Z") == '<time datetime="2026-08-06T10:46:10Z">2026-08-06 UTC</time>'
    assert filters["time"]("2026-08-06T10:46:10Z") == '<time datetime="2026-08-06T10:46:10Z">10:46:10 UTC</time>'


@pytest.mark.parametrize("name", ["date", "time", "date_time"])
@pytest.mark.parametrize("value", [None, "", "no login", "<b>x</b>", 5])
def test_odd_values_do_not_crash_and_are_escaped(app, name, value):
    shown = app.jinja_env.from_string("{{ v|" + name + " }}").render(v=value)
    assert "<time" not in shown
    assert "<b>" not in shown


def test_a_page_shows_a_job_time_with_its_zone(client, as_role, fake_mcrit):
    as_role("visitor")
    page = client.get(f"/data/result/{job_id_of('matches_for_sample')}").get_data(as_text=True)
    assert re.search(r'<time datetime="\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ">[\d -:]+ UTC</time>', page)


def test_no_timestamp_filter_sits_in_an_attribute_or_script():
    for path in (PACKAGE / "templates").rglob("*.html"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if re.search(r"\|\s*(date|time|date_time)\b", line):
                assert not re.search(r"(title|data-[\w-]+|value|href)=\"[^\"]*\{\{[^}]*\|\s*(date|time|date_time)\b", line), (path, line)


def test_the_manual_has_a_table_of_contents(client, as_role):
    as_role("visitor")
    page = client.get("/help").get_data(as_text=True)

    nav = re.search(r'<nav aria-label="Contents">(.*?)</nav>', page, re.S)
    assert nav is not None
    assert 'class="toc"' in nav.group(1)
    assert re.search(r'<a href="#[\w-]+">', nav.group(1))
    assert page.index('class="container manual"') < page.index('<nav aria-label="Contents">') < page.index("<h1")


def test_the_contents_are_cached_with_the_manual():
    assert manual.contents("/help/images/") is manual.contents("/help/images/")


def test_a_missing_manual_has_no_contents(monkeypatch):
    monkeypatch.setattr("mcritweb.manual.MANUAL_PATH", pathlib.Path("/nonexistent/README.md"))
    assert manual.contents("/help/images/") == ""


def test_the_cross_compare_picker_does_not_log():
    assert "console.log" not in _template("cross_compare.html")


def test_escape_closes_a_bootstrap_tooltip():
    script = (PACKAGE / "static" / "status_message.js").read_text(encoding="utf-8")
    assert re.search(r'event\.key === "Escape" && window\.bootstrap\)\s*\{\s*bootstrap\.Tooltip\.getInstance\(document\.activeElement\)\?\.hide\(\);', script)
