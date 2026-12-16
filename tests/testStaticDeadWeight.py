#!/usr/bin/python
"""Nothing ships in mcritweb/static that nothing loads (issue #441).

The wheel carried 5 MB of files no page, script or test referred to: two encoding-key
screenshots, three unused ESM builds of Sortable, the full Font Awesome faces the subset
replaced, stock Dropzone, a source map, .DS_Store files. Every file under static/ must
be named somewhere - a template, script, stylesheet, Python module, build script or test -
or sit on the short allowlist below with its reason. A file that only a *build input*
mentions (all.css names every webfont) does not count as referenced.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATIC = ROOT / "mcritweb" / "static"
THIS = pathlib.Path(__file__).resolve()
#: tests that name files precisely to assert nothing loads them (testPageAssets.RETIRED)
NOT_REFERENCES = {THIS, ROOT / "tests" / "testPageAssets.py"}

#: where a reference counts
SEARCH_ROOTS = [ROOT / "mcritweb", ROOT / "scripts", ROOT / "tests"]
TEXT_SUFFIXES = {".html", ".js", ".css", ".py", ".json", ".toml", ".txt", ".md", ".yml", ".yaml", ".cfg", ".sql"}

#: full vendor builds kept only as inputs of scripts/; they name files (all.css lists
#: every webfont) without loading them, so what they mention is not thereby referenced
BUILD_INPUTS = {
    "css/all.css",
    "bootstrap-5.0.2-dist/css/bootstrap.css",
    "bootstrap-5.0.2-dist/css/bootstrap.min.css",
    "dropzone.js",
    "jquery-ui.js",
}

#: files that are legitimately unreferenced: path under static/ -> why
ALLOWED = {
    "trace_CFG/LICENSE": "licence text of the vendored CFG viewer",
    "sortablejs/LICENSE": "licence text of the vendored Sortable",
    "webfonts/fa-solid-900.ttf": "input of scripts/subset_fontawesome.py, which builds its path from the face name",
    "webfonts/fa-regular-400.ttf": "input of scripts/subset_fontawesome.py, which builds its path from the face name",
}


def static_files():
    return sorted(p for p in STATIC.rglob("*") if p.is_file())


def referrers():
    for base in SEARCH_ROOTS:
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in TEXT_SUFFIXES or path in NOT_REFERENCES or "__pycache__" in path.parts:
                continue
            if STATIC in path.parents and path.relative_to(STATIC).as_posix() in BUILD_INPUTS:
                continue
            yield path


def mentions(text, rel):
    """True if `text` names the file `rel`: by its basename, or by a path that is a tail of
    `rel` (`../webfonts/x.woff2`, `filename='webfonts/x.woff2'`). `webfonts/subset/x.woff2`
    names another file, however alike the basenames."""
    name = rel.rsplit("/", 1)[-1]
    for found in re.finditer(r"(?<![\w.-])((?:[\w.-]+/)*)" + re.escape(name), text):
        prefix = re.sub(r"^(?:\.{1,2}/)*(?:static/)?", "", found.group(1))
        if prefix == "" or ("/" + rel).endswith("/" + prefix + name):
            return True
    return False


def unreferenced(files, texts):
    """The files none of `texts` (path -> contents) mention by name, other than themselves."""
    lost = []
    for f in files:
        rel = f.relative_to(STATIC).as_posix()
        if rel in ALLOWED:
            continue
        if not any(mentions(text, rel) for path, text in texts.items() if path != f):
            lost.append(rel)
    return lost


def test_every_static_file_is_referenced_or_allowed():
    texts = {p: p.read_text(errors="ignore") for p in referrers()}
    lost = unreferenced(static_files(), texts)
    assert lost == [], f"files in mcritweb/static that nothing references - delete them or allowlist with a reason: {lost}"


def test_no_editor_junk_ships_in_static():
    junk = [p.relative_to(STATIC).as_posix() for p in static_files() if p.name in {".DS_Store", "Thumbs.db"} or p.suffix == ".map"]
    assert junk == [], junk


def test_the_allowlist_has_no_stale_entries():
    on_disk = {p.relative_to(STATIC).as_posix() for p in static_files()}
    assert set(ALLOWED) <= on_disk, sorted(set(ALLOWED) - on_disk)
    assert BUILD_INPUTS <= on_disk, sorted(BUILD_INPUTS - on_disk)


def test_the_guard_notices_a_file_nothing_mentions(tmp_path):
    ghost = STATIC / "ghost_never_referenced.png"
    texts = {p: p.read_text(errors="ignore") for p in referrers()}
    assert unreferenced([ghost], texts) == ["ghost_never_referenced.png"]
