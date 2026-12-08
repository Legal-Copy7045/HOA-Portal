"""Color schemes (D182): a few named, accessible palettes, each in a light
and a dark form, and the stylesheet that applies them.

A person's choice (My profile -> Appearance) and the community default
(Settings -> Look and features) pick one palette by key; the server writes
it on ``<html data-scheme="...">`` and the person's mode on
``data-theme="light|dark"`` (System writes no theme, and the stylesheet
follows the device). ``static/css/schemes.css`` is generated from this file
(``render_css()``; ``core/tests/test_palettes.py`` fails when it is stale and
computes the contrast of every pair below, so a new palette cannot regress).

A palette sets the accent family and the page surfaces. The status colors
(info, success, warning, danger) and the Board purple keep their meaning in
every palette: one set for light, one for dark (``STATUS``). The environment
bar (core/env_appearance.py) is drawn on top and is not a palette.

Contrast (WCAG 2.1 AA): text 4.5:1, interface parts 3:1. Nothing here is a
credential or personal data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SCHEME = "community"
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
    swatch: str  # the accent shown on the chooser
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


PALETTES: tuple[Palette, ...] = (
    Palette(
        "community",
        "Community green",
        "The association's own colors.",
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
    Palette(
        "blue",
        "Blue",
        "Cool and calm.",
        light=_light(
            "#0f2f5c",
            "#153f77",
            "#1b4f94",
            "#2563b0",
            "#e2ecf9",
            "#f0f5fc",
            bg="#f4f6fa",
            surface2="#f8f9fc",
            line="#dde2ea",
            line2="#e8ecf2",
        ),
        dark=_dark(
            "#0a1c38",
            "#122c52",
            "#2c66bd",
            "#2a5fb0",
            "#18294a",
            "#121f3a",
            "#9cc2ff",
            "#b3d1ff",
            bg="#0e131b",
            surface="#161d29",
            surface2="#1b2331",
            line="#2b3648",
            line2="#222c3b",
        ),
        swatch="#1b4f94",
    ),
    Palette(
        "slate",
        "Slate",
        "Quiet grey, little color.",
        light=_light(
            "#1f2933",
            "#2b3744",
            "#364454",
            "#4a5b6e",
            "#e6eaee",
            "#f2f4f6",
            bg="#f4f5f7",
            surface2="#f8f9fa",
            ink="#1a1f24",
            line="#dfe2e6",
            line2="#e9ebee",
        ),
        dark=_dark(
            "#12171d",
            "#1d2630",
            "#607890",
            "#566e86",
            "#232d38",
            "#1b232c",
            "#b4c3d4",
            "#c9d6e4",
            bg="#101317",
            surface="#181c22",
            surface2="#1d2229",
            line="#2c333c",
            line2="#242a32",
        ),
        swatch="#364454",
    ),
    Palette(
        "plum",
        "Plum",
        "Warm purple.",
        light=_light(
            "#3a1736",
            "#4d1f48",
            "#66285f",
            "#7f3577",
            "#f3e6f1",
            "#faf3f9",
            bg="#f8f5f7",
            surface2="#fbf8fa",
            line="#e6dfe4",
            line2="#eee8ec",
        ),
        dark=_dark(
            "#26102a",
            "#3a1a40",
            "#8d48a3",
            "#80409a",
            "#331c3a",
            "#2a1630",
            "#e0b0ee",
            "#ecc6f6",
            bg="#150f17",
            surface="#1e1621",
            surface2="#241a28",
            line="#3a2c3f",
            line2="#2e2333",
        ),
        swatch="#66285f",
    ),
    Palette(
        "teal",
        "Teal",
        "Fresh blue-green.",
        light=_light(
            "#0b3a3d",
            "#0f4d51",
            "#146066",
            "#1a7880",
            "#dff1f2",
            "#eff8f8",
            bg="#f2f6f6",
            surface2="#f7fafa",
            line="#dae2e2",
            line2="#e6ecec",
        ),
        dark=_dark(
            "#082527",
            "#0f3a3d",
            "#20808a",
            "#1c747d",
            "#143a3d",
            "#102c2f",
            "#7fdbe3",
            "#9ae6ed",
            bg="#0d1516",
            surface="#151f20",
            surface2="#1a2627",
            line="#2a3b3c",
            line2="#223031",
        ),
        swatch="#146066",
    ),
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


# --- The environment bar colors (core/env_appearance.py) -------------------------------
# key: (name, background, text). Text on each passes 4.5:1 (checked by the same test).
BAR_COLORS = {
    "red": ("Red", "#b3261e", "#ffffff"),
    "amber": ("Amber", "#f2b400", "#2b1d00"),
    "orange": ("Orange", "#b84a00", "#ffffff"),
    "blue": ("Blue", "#1f4fa3", "#ffffff"),
    "purple": ("Purple", "#5b3fa0", "#ffffff"),
    "teal": ("Teal", "#0f6b70", "#ffffff"),
    "pink": ("Pink", "#a81d6d", "#ffffff"),
}
BAR_CHOICES = tuple((k, v[0]) for k, v in BAR_COLORS.items())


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


def render_css(site_css: str | None = None) -> str:
    selectors = accent_text_selectors(site_css)
    out = [
        "/* GENERATED by core/palettes.py (D182): do not edit by hand. */",
        "/* Every palette in light mode, then every dark form, after site.css (whose :root is",
        "   the community green). System mode follows the device (prefers-color-scheme);",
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
    out.append(
        "/* The environment bar: the same in every scheme and mode (D182). */\n"
        ".site-bar { position: sticky; top: 0; z-index: 1000; padding: .45rem 1rem; "
        "text-align: center; font-size: .95rem; background: #b3261e; color: #fff; }\n"
        ".site-bar strong { letter-spacing: .02em; margin-right: .4rem; }\n"
        ".site-bar .bar-label { display: inline-block; padding: 0 .5rem; border-radius: 99px; "
        "border: 1px solid currentColor; font-size: .85rem; margin-right: .4rem; }"
    )
    for key, (_name, background, foreground) in BAR_COLORS.items():
        out.append(f".site-bar.bar-{key} {{ background: {background}; color: {foreground}; }}")
        out.append(f".site-bar-chip.bar-{key} {{ background: {background}; }}")
    out.append(
        ".site-bar-chip { display: inline-block; width: 2.4rem; height: 1rem; border-radius: 4px; "
        "border: 1px solid var(--line); vertical-align: middle; }"
    )
    out.append("/* The scheme chooser's swatches (My profile, Settings). */")
    for p in PALETTES:
        out.append(
            f".swatch-{p.key} {{ --sw-bg: {p.light['--bg']}; "
            f"--sw-accent: {p.light['--green-700']}; "
            f"--sw-dbg: {p.dark['--bg']}; --sw-daccent: {p.dark['--accent-text']}; }}"
        )
    return "\n".join(out) + "\n"
