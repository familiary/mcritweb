#!/usr/bin/python
"""No static styling in a template's `style` attribute - issue #377.

A declaration in a `style` attribute is sent with every copy of the page, cannot follow
the theme, outranks every rule in every stylesheet, and is invisible to anyone reading
style.css. The static ones are classes in style.css now (478 `style="` occurrences on the
templates before, 40 after). What may stay inline:

- a declaration whose value the template renders (`text-align: {{ align }}`, and the data
  tints, which set a custom property, `--tint: ...`, that the `.tinted` class paints), and
- the declarations in ALLOWED_STATIC below, each with the reason it is not a class.

A new static declaration fails here; move it into a class. One that is no longer in the
templates fails too, so that the list only ever shrinks.
"""

import collections
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1] / "mcritweb"
TEMPLATES = ROOT / "templates"

#: Every element here starts hidden and its script shows it by writing its inline
#: `display` (`el.style.display = ...`, or jQuery's .show()/.slideDown()). A class cannot
#: hide it instead: Bootstrap's `.d-none` and `[hidden]` are `display: none !important`,
#: which beats the inline value the script writes, and any other class would leave the
#: initial state out of the markup the script is written against.
SHOWN_BY_ITS_SCRIPT = "hidden until its script shows it by writing the inline display"

#: (template, declaration with whitespace removed) -> (how many, why it stays inline)
ALLOWED_STATIC = {
    ("import.html", "display:none"): (1, SHOWN_BY_ITS_SCRIPT + ": the import status box"),
    ("compare.html", "display:none"): (1, SHOWN_BY_ITS_SCRIPT + ": the Compare button, once a sample is picked"),
    ("compare_versus.html", "display:none"): (1, SHOWN_BY_ITS_SCRIPT + ": the Compare button, once both samples are picked"),
    ("result_compare_function_vs.html", "display:none"): (1, SHOWN_BY_ITS_SCRIPT + ": the combined graph's pane (function_compare.js)"),
    ("table/submit_or_query_dropzone.html", "display:none"): (6, SHOWN_BY_ITS_SCRIPT + ": the submit- and query-only fields, the extended fields and the spinner (upload_form.js)"),
}

#: Jinja comments, and the bodies of <script> and <style> blocks, which are not attributes.
NOT_MARKUP = re.compile(r"\{#.*?#\}|<script\b.*?</script>|<style\b.*?</style>", re.DOTALL | re.IGNORECASE)
STYLE_ATTRIBUTE = re.compile(r"""(?<![\w.-])style\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)


def declarations(text):
    """Every declaration of every style attribute in a template's markup."""
    found = []
    for match in STYLE_ATTRIBUTE.finditer(NOT_MARKUP.sub("", text)):
        value = match.group(1) if match.group(1) is not None else match.group(2)
        found.extend(part.strip() for part in value.split(";") if part.strip())
    return found


def is_static(declaration):
    """A declaration the template does not fill in. A custom property counts as data only
    when its value is rendered; `--tint: red` is as static as `color: red`."""
    return "{{" not in declaration and "{%" not in declaration


def static_declarations():
    counts = collections.Counter()
    for path in sorted(TEMPLATES.rglob("*.html")):
        name = path.relative_to(TEMPLATES).as_posix()
        for declaration in declarations(path.read_text(encoding="utf-8")):
            if is_static(declaration):
                counts[(name, re.sub(r"\s", "", declaration).lower())] += 1
    return counts


def test_no_template_carries_a_static_inline_style_beyond_the_allowed_ones():
    found = static_declarations()
    extra = {key: count for key, count in found.items() if count > ALLOWED_STATIC.get(key, (0, ""))[0]}
    assert extra == {}, f"static inline style(s); give them a class in style.css: {extra}"


def test_every_allowed_static_style_is_still_there():
    found = static_declarations()
    stale = {key: allowed for key, (allowed, _why) in ALLOWED_STATIC.items() if found.get(key, 0) < allowed}
    assert stale == {}, f"lower or remove these in ALLOWED_STATIC: {stale}"
    assert all(why for _count, why in ALLOWED_STATIC.values())


def test_a_data_tint_is_a_custom_property_the_tinted_class_paints():
    """A row or cell tinted by its score sets `--tint` and carries `.tinted`; the link
    colour on a tint (style.css) follows the class, not the text of the attribute."""
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    assert re.search(r"\.tinted\s*\{[^}]*background-color:\s*var\(--tint\)", css)
    assert re.search(r"tr\.tinted a\b", css)
    assert "[style" not in re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL), "a rule selects on the text of a style attribute"
    for path in sorted(TEMPLATES.rglob("*.html")):
        markup = NOT_MARKUP.sub("", path.read_text(encoding="utf-8"))
        for match in re.finditer(r"<[a-z]+\b[^<>]*?--tint:[^<>]*>", markup):
            assert re.search(r"""class=["'][^"']*\btinted\b""", match.group(0)), f"{path.name}: a tint without .tinted: {match.group(0)[:160]}"


def test_the_checker_reads_what_it_claims_to():
    sample = (
        '<div style="width: 100%">{# <p style="color: red"> #}'
        "<td style='--tint: {{ tint }}; text-align: right'>"
        "<script>el.innerHTML = '<b style=\"color: red\">';</script>"
        '<span {% if x %}style="display:none"{% endif %}>'
    )
    assert declarations(sample) == ["width: 100%", "--tint: {{ tint }}", "text-align: right", "display:none"]
    assert [is_static(declaration) for declaration in declarations(sample)] == [True, False, True, True]
