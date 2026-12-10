"""The dark-mode color guard (0.90.0, after a tapped table row turned white on
a phone in dark mode). Hard-coded colors in static/css belong in tokens
(site.css :root for light, schemes.css for dark); every exception is listed in
core/css_color_allowlist.yaml with its reason. A :hover background is only
inside @media (hover: hover), so a tap on a phone does not leave it lit."""

from __future__ import annotations

from pathlib import Path

from core import guard_inventory as inv

CSS = sorted(Path(inv.ROOT, "static", "css").glob("*.css"))


def test_every_hard_coded_color_is_a_token_or_has_a_reason():
    issues = inv.problems(inv.scan_css_colors(), inv.load(inv.CSS_COLOR_FILE))
    assert not issues, (
        "Hard-coded colors in static/css without an entry in core/css_color_allowlist.yaml. "
        "Use a token (site.css :root, and its dark value in schemes.css); for a real "
        "exception run `python3 -m core.guard_inventory --write` and write the reason:\n  "
        + "\n  ".join(issues)
    )


def test_hover_backgrounds_are_only_for_devices_that_hover():
    for path in CSS:
        loose = inv.hover_backgrounds_outside_media(path.read_text())
        assert not loose, f"{path.name}: wrap in @media (hover: hover): {loose}"


def test_every_token_site_css_adds_has_a_dark_value():
    site = Path(inv.ROOT, "static/css/site.css").read_text()
    schemes = Path(inv.ROOT, "static/css/schemes.css").read_text()
    for token in (
        "--control-line",
        "--accent-line",
        "--note-line",
        "--success-line",
        "--info-line",
        "--row-hover",
        "--notice-line",
        "--notice-bg",
        "--notice-ink",
        "--notice-inline",
    ):
        assert f"{token}:" in site, token
        # Both dark forms: the person's choice and the device's setting.
        assert schemes.count(f"{token}:") >= 2, token


def test_the_scan_skips_tokens_dark_rules_and_print_and_finds_the_rest():
    text = """
    :root { --x: #fff; }
    html[data-theme="dark"] .a { color: #000; }
    @media (prefers-color-scheme: dark) { .b { background: #111; } }
    @media print { .c { color: #000; } }
    .d { color: var(--ink, #222); }
    .e { background: #fbfbf8; border: 1px solid rgba(0, 0, 0, .1); }
    @media (max-width: 820px) { .f { color: #fff; } }
    """
    assert set(inv.css_colors(text)) == {
        ".e { background }",
        ".e { border }",
        "@media (max-width: 820px) .f { color }",
    }


def test_the_hover_scan_finds_a_tapped_row_that_stays_lit():
    assert inv.hover_backgrounds_outside_media("tbody tr:hover { background: var(--x); }") == [
        "tbody tr:hover"
    ]
    assert not inv.hover_backgrounds_outside_media(
        "@media (hover: hover) { tbody tr:hover { background: var(--x); } }"
    )
