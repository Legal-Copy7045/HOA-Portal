"""Text for screen readers only uses ``.sr-only``, the one class site.css hides
(owner 2026-12-12: ``visually-hidden`` is not defined, so a "Note" label
meant to be hidden showed on Possible double payments)."""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_templates_use_the_defined_screen_reader_class():
    css = (ROOT / "static/css/site.css").read_text()
    assert ".sr-only {" in css and ".visually-hidden" not in css
    found = [
        str(p.relative_to(ROOT))
        for p in (ROOT / "templates").rglob("*.html")
        if re.search(r'class="[^"]*\bvisually-hidden\b', p.read_text())
    ]
    assert found == []
