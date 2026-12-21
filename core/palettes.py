"""Color schemes (D182): a few named, accessible palettes, each in a light
and a dark form, and the stylesheet that applies them.

A person's choice (My profile -> Appearance) and the site's default scheme
(core/env_appearance.py: production Oak Green, the test box and the
development site Creek Blue) pick one palette by key; the server writes
it on ``<html data-scheme="...">`` and the person's mode on
``data-theme="light|dark"`` (System writes no theme, and the stylesheet
follows the device). ``static/css/schemes.css`` is generated from this file
(``render_css()``; ``core/tests/test_palettes.py`` fails when it is stale and
computes the contrast of every pair below, so a new palette cannot regress).

A palette sets the accent family and the page surfaces. The status colors
(info, success, warning, danger) and the Board purple keep their meaning in
every palette: one set for light, one for dark (``STATUS``). Accents are never
red, orange, amber or purple.

Contrast (WCAG 2.1 AA): text 4.5:1, interface parts 3:1. Nothing here is a
credential or personal data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SCHEME = "oak"
MODES = (("system", "System"), ("light", "Light"), ("dark", "Dark"))
MODE_KEYS = tuple(k for k, _ in MODES)


def _channel(v: int) -> float:
    c = v / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two #rrggbb colors."""
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


# --- Status colors and Board purple: the same meaning in every palette -----------------

STATUS = {
    "light": {
        "--info": "#2457a6",
        "--info-bg": "#e8effa",
        "--success": "#1e7a4a",
        "--success-bg": "#e4f3ea",
        "--warning": "#8a5a00",
        "--warning-bg": "#fdf2d8",
        "--warning-line": "#f0d48c",
        "--danger": "#b42318",
        "--danger-bg": "#fdecea",
        "--danger-line": "#f3b9b3",
        "--board": "#5b3fa0",
        "--board-ink": "#3f2a78",
        "--board-bg": "#efe9fb",
        "--board-line": "#b9a6ea",
        "--board-nav": "#d9ccff",
    },
    "dark": {
        "--info": "#8db8ff",
        "--info-bg": "#18284a",
        "--success": "#6fd49a",
        "--success-bg": "#153423",
        "--warning": "#f2c14e",
        "--warning-bg": "#382c0c",
        "--warning-line": "#6b5415",
        "--danger": "#ff9a90",
        "--danger-bg": "#40191a",
        "--danger-line": "#7a3532",
        "--board": "#6d4fc2",
        "--board-ink": "#e7defd",
        "--board-bg": "#2e2350",
        "--board-line": "#8a73d6",
        "--board-nav": "#d9ccff",
    },
}
# The high contrast palette darkens the same hues (still red, amber, green, blue).
STATUS_CONTRAST = {
    "light": {
        "--info": "#0b3d91",
        "--info-bg": "#e3ecfb",
        "--success": "#0b5d2e",
        "--success-bg": "#dff2e6",
        "--warning": "#6b4300",
        "--warning-bg": "#fff1c7",
        "--warning-line": "#a37300",
        "--danger": "#8f1a10",
        "--danger-bg": "#fde4e1",
        "--danger-line": "#b42318",
        "--board": "#4a2d96",
        "--board-ink": "#2f1b6b",
        "--board-bg": "#ece5fb",
        "--board-line": "#5b3fa0",
        "--board-nav": "#e6dcff",
    },
    "dark": {
        "--info": "#b3d1ff",
        "--info-bg": "#0d1c3a",
        "--success": "#8ff0b8",
        "--success-bg": "#0a2415",
        "--warning": "#ffd96e",
        "--warning-bg": "#2b2000",
        "--warning-line": "#ffd96e",
        "--danger": "#ffb3ab",
        "--danger-bg": "#330d0d",
        "--danger-line": "#ff9a90",
        "--board": "#7a52d0",
        "--board-ink": "#f1ebff",
        "--board-bg": "#22183f",
        "--board-line": "#b9a6ea",
        "--board-nav": "#e6dcff",
    },
}


@dataclass(frozen=True)
class Palette:
    key: str
    name: str
    blurb: str
    light: dict
    dark: dict
    swatch: str  # the accent shown on the chooser and used for the icons
    contrast_status: bool = False

    def tokens(self, mode: str) -> dict:
        base = dict(getattr(self, mode))
        base.update((STATUS_CONTRAST if self.contrast_status else STATUS)[mode])
        return base


def _light(
    g900,
    g800,
    g700,
    g600,
    g100,
    g50,
    *,
    bg="#f6f5f1",
    surface="#ffffff",
    surface2="#faf9f6",
    ink="#1b2420",
    ink2="#3c4842",
    muted="#66726c",
    faint="#8b958f",
    line="#e2e1da",
    line2="#ecebe5",
    focus=None,
) -> dict:
    return {
        "--green-900": g900,
        "--green-800": g800,
        "--green-700": g700,
        "--green-600": g600,
        "--green-100": g100,
        "--green-50": g50,
        "--accent-text": g700,
        "--accent-text-hover": g900,
        "--focus": focus or g700,
        "--ink": ink,
        "--ink-2": ink2,
        "--muted": muted,
        "--faint": faint,
        "--line": line,
        "--line-2": line2,
        "--bg": bg,
        "--surface": surface,
        "--surface-2": surface2,
    }


def _dark(
    g900,
    g800,
    g700,
    g600,
    g100,
    g50,
    accent_text,
    focus,
    *,
    bg,
    surface,
    surface2,
    ink="#e8eeea",
    ink2="#c6d0ca",
    muted="#a0aca5",
    faint="#6f7b74",
    line="#2f3c35",
    line2="#26322b",
) -> dict:
    return {
        "--green-900": g900,
        "--green-800": g800,
        "--green-700": g700,
        "--green-600": g600,
        "--green-100": g100,
        "--green-50": g50,
        "--accent-text": accent_text,
        "--accent-text-hover": "#ffffff",
        "--focus": focus,
        "--ink": ink,
        "--ink-2": ink2,
        "--muted": muted,
        "--faint": faint,
        "--line": line,
        "--line-2": line2,
        "--bg": bg,
        "--surface": surface,
        "--surface-2": surface2,
    }


# --- Deriving a palette from one accent -----------------------------------------------


def _rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def mix(a: str, b: str, t: float) -> str:
    """``a`` moved ``t`` of the way to ``b`` (both #rrggbb)."""
    ra, rb = _rgb(a), _rgb(b)
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ra, rb, strict=True))


def _lighten_until(color: str, background: str, need: float) -> str:
    for step in range(0, 101):
        c = mix(color, "#ffffff", step / 100)
        if contrast(c, background) >= need:
            return c
    return "#ffffff"


def derive(key: str, name: str, blurb: str, accent: str) -> Palette:
    """A full light and dark palette from one accent (AA is checked by the
    test, not assumed): tints by mixing with white, shades with black; dark
    surfaces tinted by the accent; the dark fill lightened just enough to
    stand off the page (3:1) while white text on it stays AA."""
    light = _light(
        mix(accent, "#000000", 0.45),
        mix(accent, "#000000", 0.25),
        accent,
        mix(accent, "#ffffff", 0.1),
        mix(accent, "#ffffff", 0.88),
        mix(accent, "#ffffff", 0.94),
        bg=mix("#f6f5f1", accent, 0.03),
        surface2=mix("#faf9f6", accent, 0.02),
        muted="#5d6964",
    )
    base = "#0c0f0e"
    bg, surface, surface2 = (mix(base, accent, t) for t in (0.1, 0.16, 0.2))
    fill = _lighten_until(accent, surface, 3.1)
    text = _lighten_until(accent, surface2, 7.0)
    dark = _dark(
        mix(accent, "#000000", 0.62),
        mix(fill, "#000000", 0.4),
        fill,
        mix(fill, "#000000", 0.08),
        mix(surface, fill, 0.3),
        mix(surface, fill, 0.2),
        text,
        mix(text, "#ffffff", 0.25),
        bg=bg,
        surface=surface,
        surface2=surface2,
        line=mix("#2a2f2d", accent, 0.12),
        line2=mix("#222725", accent, 0.1),
    )
    return Palette(key, name, blurb, light, dark, accent)


PALETTES: tuple[Palette, ...] = (
    Palette(
        "oak",
        "Oak Green",
        "The association's own green.",
        light=_light("#12392b", "#184a38", "#1f5a43", "#2a6f53", "#e3efe8", "#f1f7f3"),
        dark=_dark(
            "#0b2118",
            "#133425",
            "#2b7d5a",
            "#2a7456",
            "#1b3a2c",
            "#162a20",
            "#86d6ae",
            "#9be3bd",
            bg="#0f1512",
            surface="#171f1a",
            surface2="#1c2620",
        ),
        swatch="#1f5a43",
    ),
    derive("creek", "Creek Blue", "Cool and calm.", "#1d4f91"),
    derive("slate", "Slate", "Quiet gray, little color.", "#334155"),
    derive("teal", "Teal", "Fresh blue-green.", "#0f5e63"),
    derive("walnut", "Walnut", "Warm wood brown.", "#6b4423"),
    derive("rose", "Rose", "A deep dusty rose.", "#8c3b5a"),
    Palette(
        "contrast",
        "High contrast",
        "Black, white and strong lines.",
        light=_light(
            "#000000",
            "#0a0a0a",
            "#00267a",
            "#003399",
            "#e6ecff",
            "#f2f5ff",
            bg="#ffffff",
            surface="#ffffff",
            surface2="#f5f5f5",
            ink="#000000",
            ink2="#141414",
            muted="#3a3a3a",
            faint="#6b6b6b",
            line="#6b6b6b",
            line2="#8a8a8a",
            focus="#00267a",
        ),
        dark=_dark(
            "#000000",
            "#0a0a0a",
            "#2e5fe0",
            "#2757d6",
            "#0f1f4d",
            "#0a1535",
            "#9ec1ff",
            "#ffe27a",
            bg="#000000",
            surface="#0b0b0b",
            surface2="#141414",
            ink="#ffffff",
            ink2="#f0f0f0",
            muted="#d0d0d0",
            faint="#8a8a8a",
            line="#8a8a8a",
            line2="#6b6b6b",
        ),
        swatch="#00267a",
        contrast_status=True,
    ),
)
BY_KEY = {p.key: p for p in PALETTES}
SCHEME_KEYS = tuple(BY_KEY)
CHOICES = tuple((p.key, p.name) for p in PALETTES)
# The scheme a site shows until a person picks their own (the site's sysadmin
# can change it: core/env_appearance.py). The test box and the development
# site look different from the live portal.
SITE_DEFAULTS = {"production": "oak", "development": "creek", "test": "creek"}
# The tab tint of a site that is not the live portal (core/env_appearance.py).
TAB_TINTS = {"development": "#f2b400", "test": "#b3261e"}


def valid_scheme(key: str | None) -> str:
    """A saved key, or the built-in default when it is empty or unknown."""
    return key if key in BY_KEY else DEFAULT_SCHEME


# --- Contrast pairs every palette and mode must pass -----------------------------------
# (foreground token, background token, minimum ratio, what it is)
# A literal "#rrggbb" stands for a color the stylesheet fixes.
SIDEBAR_TEXT = ("#d4e5db", "#9cc3ad", "#a9cbb7", "#cfe2d7", "#dbe9e1")
TEXT_PAIRS = (
    ("--ink", "--bg", 4.5),
    ("--ink", "--surface", 4.5),
    ("--ink", "--surface-2", 4.5),
    ("--ink", "--green-100", 4.5),
    ("--ink", "--green-50", 4.5),
    ("--ink-2", "--surface", 4.5),
    ("--ink-2", "--bg", 4.5),
    ("--muted", "--surface", 4.5),
    ("--muted", "--bg", 4.5),
    ("--muted", "--surface-2", 4.5),
    ("--accent-text", "--surface", 4.5),
    ("--accent-text", "--bg", 4.5),
    ("--accent-text", "--surface-2", 4.5),
    ("--accent-text", "--green-100", 4.5),
    ("--accent-text", "--green-50", 4.5),
    ("--accent-text-hover", "--surface", 4.5),
    ("#ffffff", "--green-900", 4.5),
    ("#ffffff", "--green-800", 4.5),
    ("#ffffff", "--green-700", 4.5),
    ("#ffffff", "--green-600", 4.5),
    ("--info", "--surface", 4.5),
    ("--info", "--info-bg", 4.5),
    ("--success", "--surface", 4.5),
    ("--success", "--success-bg", 4.5),
    ("--warning", "--surface", 4.5),
    ("--warning", "--warning-bg", 4.5),
    ("--danger", "--surface", 4.5),
    ("--danger", "--danger-bg", 4.5),
    ("--board-ink", "--board-bg", 4.5),
    ("#ffffff", "--board", 4.5),
)
UI_PAIRS = (
    ("--focus", "--surface", 3.0),
    ("--focus", "--bg", 3.0),
    ("--focus", "--surface-2", 3.0),
    ("--green-700", "--surface", 3.0),
    ("--green-700", "--bg", 3.0),
    ("--danger", "--surface", 3.0),
    ("--faint", "--surface", 0.0),  # --faint is decorative only
)
# The sidebar's own text colors sit on --green-900 in every mode.
SIDEBAR_PAIRS = tuple((c, "--green-900", 4.5) for c in SIDEBAR_TEXT)


def resolve(tokens: dict, ref: str) -> str:
    return ref if ref.startswith("#") else tokens[ref]


def failures(palette: Palette) -> list[str]:
    """Every contrast pair a palette fails, as readable lines (none when it passes)."""
    out = []
    for mode in ("light", "dark"):
        t = palette.tokens(mode)
        for fg, bg, need in (*TEXT_PAIRS, *UI_PAIRS, *SIDEBAR_PAIRS):
            if need <= 0:
                continue
            ratio = contrast(resolve(t, fg), resolve(t, bg))
            if ratio + 1e-9 < need:
                out.append(f"{palette.key}/{mode}: {fg} on {bg} is {ratio:.2f}:1 (needs {need})")
    return out


# --- The stylesheet ---------------------------------------------------------------------

SITE_CSS = Path(__file__).resolve().parent.parent / "static" / "css" / "site.css"
SCHEMES_CSS = SITE_CSS.with_name("schemes.css")
# Rules that put the accent on a white chip: their text stays the dark accent.
ACCENT_TEXT_KEEP = frozenset({'.filters a[aria-current="true"] > .badge'})
ACCENT_FIELD = re.compile(r"^(color|fill|stroke):\s*var\(--green-\d+\)$")


def accent_text_selectors(css: str | None = None) -> list[str]:
    """Selectors of site.css that draw the accent as *text* or an icon on the
    page (links, folded headings): the dark form overrides them with
    ``--accent-text``, because the accent's fill shade is too dark to read on a
    dark page."""
    css = SITE_CSS.read_text() if css is None else css
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    found: list[str] = []
    for m in re.finditer(r"([^{}@]+)\{([^{}]*)\}", css):
        selector, body = m.group(1).strip(), m.group(2)
        if any(ACCENT_FIELD.match(d.strip()) for d in body.split(";")):
            for part in selector.split(","):
                part = part.strip()
                if part and part not in found and part not in ACCENT_TEXT_KEEP:
                    found.append(part)
    return found


def _decls(tokens: dict) -> str:
    return " ".join(f"{k}: {v};" for k, v in tokens.items())


def _dark_rules(prefix: str, selectors: list[str]) -> list[str]:
    """Dark-only rules, each selector under ``prefix`` (an html selector).
    ``:where()`` keeps each selector's own specificity, so a link in the menu
    or a button keeps its own color and only the rules that drew the accent
    as text change."""
    prefix = f":where({prefix})"
    rules = []
    text = [f"{prefix} {s}" for s in selectors]
    rules.append(",\n".join(text) + " { color: var(--accent-text); }")
    rules.append(
        f"{prefix} a:hover, {prefix} button.link:hover {{ color: var(--accent-text-hover); }}"
    )
    rules.append(f"{prefix} :focus-visible {{ outline-color: var(--focus); }}")
    rules.append(
        f"{prefix} :is(input, select, textarea):not([type=checkbox]):not([type=radio])"
        f":not([type=file]):not([type=submit]):not([type=button]) "
        "{ background: var(--surface); color: var(--ink); }\n"
        f"{prefix} .cross-notice {{ background: var(--danger-bg); color: var(--danger); "
        "border-left-color: var(--danger); }"
    )
    rules.append(f"{prefix} ::selection {{ background: var(--green-600); color: #fff; }}")
    # The two dark touches the old stylesheet carried as device-only media queries.
    rules.append(
        f"{prefix} .board-strip .cross-notice-inline {{ color: var(--danger); }}\n"
        f"{prefix} .explain-term:hover, {prefix} .explain-term:focus-visible, "
        f"{prefix} .explain.is-open .explain-term "
        "{ color: inherit; background: rgba(255, 255, 255, .12); }"
    )
    return rules


# 0.90.0 (dark-mode color guard): the state and border tokens site.css's :root
# sets for light, with their dark values, the same in every scheme.
DARK_STATE_TOKENS = {
    "--control-line": "#6f7b74",
    "--accent-line": "var(--green-700)",
    "--note-line": "var(--line)",
    "--success-line": "#2c6e48",
    "--info-line": "#2f4a7a",
    "--row-hover": "var(--surface-2)",
    "--notice-line": "var(--danger)",
    "--notice-bg": "var(--danger-bg)",
    "--notice-ink": "var(--danger)",
    "--notice-inline": "var(--danger)",
    "--chart-in": "#2dd4bf",
    "--chart-out": "#fbbf24",
}


def render_css(site_css: str | None = None) -> str:
    selectors = accent_text_selectors(site_css)
    out = [
        "/* GENERATED by core/palettes.py (D182): do not edit by hand. */",
        "/* Every palette in light mode, then every dark form, after site.css (whose :root is",
        "   Oak Green). System mode follows the device (prefers-color-scheme);",
        "   data-theme=light|dark is the person's choice. */",
        ":root { color-scheme: light dark; }",
        'html[data-theme="light"] { color-scheme: light; }',
        'html[data-theme="dark"] { color-scheme: dark; }',
    ]
    for p in PALETTES:
        light, dark = p.tokens("light"), p.tokens("dark")
        out.append(f'html[data-scheme="{p.key}"] {{ {_decls(light)} }}')
        # Dark: the person chose dark ...
        out.append(f'html[data-theme="dark"][data-scheme="{p.key}"] {{ {_decls(dark)} }}')
        # ... or chose System and the device is dark.
        sel = f'html:not([data-theme="light"]):not([data-theme="dark"])[data-scheme="{p.key}"]'
        out.append(f"@media (prefers-color-scheme: dark) {{ {sel} {{ {_decls(dark)} }} }}")
    out.append(
        "/* 0.90.0: the state and border tokens site.css's :root sets for light, "
        "in dark (every scheme). */"
    )
    state = _decls(DARK_STATE_TOKENS)
    out.append(f'html[data-theme="dark"] {{ {state} }}')
    sel = 'html:not([data-theme="light"]):not([data-theme="dark"])'
    out.append(f"@media (prefers-color-scheme: dark) {{ {sel} {{ {state} }} }}")
    out.append("/* Dark: the accent drawn as text, focus rings and the two old dark touches. */")
    out.extend(_dark_rules('html[data-theme="dark"]', selectors))
    inner = "\n".join(
        _dark_rules('html:not([data-theme="light"]):not([data-theme="dark"])', selectors)
    )
    out.append("@media (prefers-color-scheme: dark) {\n" + inner + "\n}")
    out.append(
        "/* Light: the focus ring follows the palette. */\n"
        ":focus-visible { outline-color: var(--focus, var(--green-700)); }"
    )
    out.append("/* The scheme chooser's swatches (My profile, Settings). */")
    for p in PALETTES:
        out.append(
            f".swatch-{p.key} {{ --sw-bg: {p.light['--bg']}; "
            f"--sw-accent: {p.light['--green-700']}; "
            f"--sw-dbg: {p.dark['--bg']}; --sw-daccent: {p.dark['--accent-text']}; }}"
        )
    out.append(
        "/* D-FORWARD: the live meeting's branded band (the site's scheme, white text; "
        "the content below keeps its own high-contrast colors). */"
    )
    for p in PALETTES:
        band = f'.meeting-band[data-band-scheme="{p.key}"]'
        out.append(f"{band} {{ {_decls(band_tokens(p, 'light'))} }}")
        out.append(f'html[data-theme="dark"] {band} {{ {_decls(band_tokens(p, "dark"))} }}')
        sel = f'html:not([data-theme="light"]):not([data-theme="dark"]) {band}'
        dark = _decls(band_tokens(p, "dark"))
        out.append(f"@media (prefers-color-scheme: dark) {{ {sel} {{ {dark} }} }}")
    return "\n".join(out) + "\n"


def band_tokens(p: Palette, mode: str) -> dict[str, str]:
    """The live meeting's band (D-FORWARD, owner 2026-12-12): the scheme's
    darkest accent behind white text (the sidebar's pair) and a lighter
    accent line under it."""
    tokens = p.light if mode == "light" else p.dark
    return {"--band-bg": tokens["--green-900"], "--band-line": tokens["--green-600"]}
