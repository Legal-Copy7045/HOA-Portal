"""Colour schemes (D182): every palette in both modes passes WCAG AA, the
generated stylesheet is current, and status colours keep their meaning."""

from __future__ import annotations

import colorsys
import re

import pytest

from core import palettes


@pytest.mark.parametrize("palette", palettes.PALETTES, ids=lambda p: p.key)
def test_every_palette_passes_contrast_in_light_and_dark(palette):
    """Body text 4.5:1, interface parts (focus ring, buttons) 3:1, in both
    modes. A new palette or a changed colour that regresses fails here."""
    assert palettes.failures(palette) == []


def test_the_set_is_the_community_default_plus_five():
    keys = [p.key for p in palettes.PALETTES]
    assert keys[0] == palettes.DEFAULT_SCHEME == "community"
    assert len(keys) == 6 and "contrast" in keys


def test_environment_bar_colours_are_readable():
    for key, (_name, background, foreground) in palettes.BAR_COLORS.items():
        assert palettes.contrast(foreground, background) >= 4.5, key


def test_the_generated_stylesheet_is_current():
    """static/css/schemes.css is generated from core/palettes.py."""
    assert palettes.SCHEMES_CSS.read_text() == palettes.render_css(), (
        "schemes.css is stale: regenerate it with core.palettes.render_css()"
    )


def test_every_accent_text_rule_in_site_css_has_a_dark_form():
    css = palettes.SCHEMES_CSS.read_text()
    selectors = palettes.accent_text_selectors()
    assert len(selectors) > 30
    for selector in selectors:
        assert f':where(html[data-theme="dark"]) {selector}' in css, selector


def _hue(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return colorsys.rgb_to_hsv(r, g, b)[0] * 360


@pytest.mark.parametrize("palette", palettes.PALETTES, ids=lambda p: p.key)
def test_status_colours_keep_their_meaning_in_every_palette(palette):
    """Danger stays red, warning amber, success green, info blue (and are the
    very same colours in all but High contrast, which darkens the same hues)."""
    for mode in ("light", "dark"):
        t = palette.tokens(mode)
        base = palettes.STATUS[mode]
        for token, (lo, hi) in {
            "--danger": (340, 360 + 15),
            "--warning": (30, 55),
            "--success": (120, 165),
            "--info": (205, 230),
        }.items():
            hue = _hue(t[token])
            hue = hue + 360 if hue < 20 and lo > 300 else hue
            assert lo <= hue <= hi, (palette.key, mode, token, hue)
            if not palette.contrast_status:
                assert t[token] == base[token]


def test_the_palettes_are_not_all_the_same():
    accents = {p.light["--green-700"] for p in palettes.PALETTES}
    assert len(accents) == len(palettes.PALETTES)


def test_valid_scheme_falls_back_to_the_default():
    assert palettes.valid_scheme("blue") == "blue"
    assert palettes.valid_scheme("nonsense") == "community"
    assert palettes.valid_scheme("") == "community"
    assert not re.search(r"[^a-z]", "".join(palettes.SCHEME_KEYS))
