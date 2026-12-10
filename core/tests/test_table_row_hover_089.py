"""A tapped table row stays readable in dark mode (owner report, 0.89.0).

On touch screens a tap leaves ``:hover`` on, so a hard-coded light background
in a hover rule turned a row on My account white with light text in dark mode.
Hover colors come from the scheme's tokens, and the row highlight applies only
where a pointer can really hover."""

import re
from pathlib import Path

CSS = Path("static/css/site.css").read_text(encoding="utf-8")


def _rules(css: str):
    """(media condition or "", selector, declarations) for every plain rule."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out, i, media = [], 0, [""]
    for token in re.finditer(r"([^{}]+)\{|\}", css):
        if token.group(0) == "}":
            if len(media) > 1 and i == 0:
                media.pop()
            i = max(i - 1, 0)
            continue
        head = token.group(1).strip()
        if head.startswith("@media"):
            media.append(head)
            continue
        end = css.index("}", token.end())
        out.append((media[-1], head, css[token.end() : end]))
        i += 1
    return out


def test_no_hover_rule_sets_a_hard_coded_background_color():
    bad = [
        sel
        for _m, sel, body in _rules(CSS)
        if ":hover" in sel and re.search(r"background(-color)?\s*:\s*#[0-9a-fA-F]{3,8}\b", body)
    ]
    assert bad == [], bad


def test_the_table_row_highlight_is_only_for_a_real_hover():
    rows = [(m, body) for m, sel, body in _rules(CSS) if sel == "tbody tr:hover"]
    assert rows, "the table row highlight is still defined"
    for media, body in rows:
        assert "(hover: hover)" in media, media
        # 0.90.0 (guards): the highlight reads the --row-hover token, which
        # every dark mode sets to the scheme's --surface-2 (palettes.py).
        assert "var(--row-hover)" in body


def test_dark_mode_row_hover_is_the_schemes_surface():
    schemes = Path("static/css/schemes.css").read_text(encoding="utf-8")
    dark = re.findall(r"\{([^{}]*--row-hover[^{}]*)\}", schemes)
    assert dark
    assert all("--row-hover: var(--surface-2)" in body for body in dark)


def test_the_bring_list_keeps_its_own_rows_plain():
    assert any(
        sel == "table.bring tbody tr:hover" and "transparent" in body
        for _m, sel, body in _rules(CSS)
    )


def test_every_dark_scheme_defines_the_hover_color():
    schemes = Path("static/css/schemes.css").read_text(encoding="utf-8")
    dark = re.findall(r"html\[[^{]*dark[^{]*\]\s*\{([^}]*)\}", schemes)
    assert dark
    assert all("--surface-2" in body for body in dark if "--surface:" in body)
