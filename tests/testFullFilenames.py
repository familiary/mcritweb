"""Filenames are written whole and cut short by CSS, not in the markup (issue #376)."""

import os

import mcritweb

LONG_NAME = "a_really_long_sample_filename_that_used_to_lose_its_middle_part_v1.2.3_final.exe"
STATIC = os.path.join(os.path.dirname(mcritweb.__file__), "static")
TEMPLATES = os.path.join(os.path.dirname(mcritweb.__file__), "templates")


def render(app, source, **context):
    with app.test_request_context("/"):
        return app.jinja_env.from_string(source).render(**context)


def test_macro_writes_the_whole_name(app):
    html = render(
        app,
        "{% from 'table/links.html' import filename_text %}{{ filename_text(name) }}",
        name=LONG_NAME,
    )
    assert f">{LONG_NAME}</span>" in html
    assert "..." not in html
    assert "filename-trunc" in html


def test_macro_escapes_the_name_and_marks_an_empty_one(app):
    source = "{% from 'table/links.html' import filename_text %}{{ filename_text(name) }}"
    assert "<script>" not in render(app, source, name="<script>x</script>")
    assert ">-</span>" in render(app, source, name=None)


def test_templates_no_longer_call_get_short_filename():
    for root, _dirs, files in os.walk(TEMPLATES):
        for name in files:
            with open(os.path.join(root, name), encoding="utf-8") as handle:
                text = handle.read()
            if name == "links.html":
                text = text.replace("getShortFilename()", "")
            assert "getShortFilename" not in text, os.path.join(root, name)


def test_truncation_is_css_and_the_code_panel_scrolls_only_when_needed():
    with open(os.path.join(STATIC, "style.css"), encoding="utf-8") as handle:
        assert "text-overflow: ellipsis" in handle.read()
    with open(os.path.join(STATIC, "trace_CFG", "cfg_style.css"), encoding="utf-8") as handle:
        css = handle.read()
    panel = css[css.index("#xcfg_text_right") :].split("}")[0]
    assert "overflow: auto" in panel
    assert "overflow: scroll" not in panel
