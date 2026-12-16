#!/usr/bin/python
"""Issue #381: a bare `monospace` renders at 13px, a fifth smaller than the text around it.

The stylesheets and templates name `var(--bs-font-monospace)` instead, whose stack ends in
`monospace` after other families and so keeps the surrounding size.
"""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1] / "mcritweb"
BARE = re.compile(r"""font-family["']?\s*[:,]\s*["']?monospace""")


def test_no_bare_monospace_font_family():
    offenders = []
    for pattern in ("static/*.css", "static/trace_CFG/*", "templates/**/*.html"):
        for path in ROOT.glob(pattern):
            if path.is_file() and BARE.search(path.read_text(errors="replace")):
                offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, offenders
