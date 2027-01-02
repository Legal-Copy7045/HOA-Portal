"""The colors of one HTML email (D-EMAIL-COLORS, owner 2027-01-02): the color
scheme and the Light / Dark / System mode its reader picked under My profile,
Appearance (D182), for the background, the card, the header and the links.

An email to one login's address is drawn in that login's own colors. Everything
else keeps the association's green, exactly as before: a reader without a login,
one who never picked a scheme (the site's own default is for the portal's pages,
so the test box's blue never reaches an email), an address two logins share and
an email to several people at once.

System sends the light colors with the scheme's dark ones in a style block, for
a mail program that follows the device. Light leaves the dark ones out. Dark
writes the dark ones on every part. A mail program may still recolor an email its
own way. Status meaning is unchanged: the strip and label of an official notice,
a board and an account email keep their colors in every scheme.

Every pair is contrast-checked in ``core/tests/test_email_colors.py``.
"""

from __future__ import annotations

from core import palettes
from core.palettes import mix

# The association's green as the theme was drawn (D-EMAIL-THEME).
OAK_LIGHT = {
    "page": "#eaf1ec",
    "card": "#ffffff",
    "card_line": "#d8e3dc",
    "ink": "#1b2a23",
    "value": "#14231c",
    "muted": "#5b6b63",
    "small": "#6b7a72",
    "panel": "#f3f8f5",
    "panel_line": "#dbe7e0",
    "rule": "#e3ebe6",
    "foot": "#f5f8f6",
    "code": "#f3f8f5",
    "code_line": "#9cc3ad",
    "dot": "#a3b2aa",
    "link": "#1f5a43",
    "button": "#1f5a43",
    "head": "#1f5a43",
    "head_deep": "#12392b",
    "head_light": "#2a6f53",
}
OAK_DARK = {
    "page": "#0f1a15",
    "card": "#17241e",
    "card_line": "#2a3a32",
    "ink": "#e6efe9",
    "value": "#e6efe9",
    "muted": "#a7b8ae",
    "small": "#a7b8ae",
    "panel": "#1d2e26",
    "panel_line": "#2f4339",
    "rule": "#2a3a32",
    "foot": "#13201a",
    "code": "#0f1a15",
    "code_line": "#3d5c4d",
    "dot": "#a7b8ae",
    "link": "#8fd3ae",
    "button": "#2b7d5a",
    "head": "#133425",
    "head_deep": "#0b2118",
    "head_light": "#2b7d5a",
}


def _light(t: dict) -> dict:
    accent, line = t["--green-700"], mix(t["--green-100"], t["--green-700"], 0.1)
    return {
        "page": t["--green-100"],
        "card": t["--surface"],
        "card_line": line,
        "ink": t["--ink"],
        "value": t["--ink"],
        "muted": t["--muted"],
        "small": t["--muted"],
        "panel": t["--green-50"],
        "panel_line": line,
        "rule": t["--green-100"],
        "foot": t["--green-50"],
        "code": t["--green-50"],
        "code_line": mix(accent, "#ffffff", 0.5),
        "dot": t["--muted"],
        "link": accent,
        "button": accent,
        "head": accent,
        "head_deep": t["--green-900"],
        "head_light": t["--green-600"],
    }


def _dark(t: dict) -> dict:
    return {
        "page": t["--bg"],
        "card": t["--surface"],
        "card_line": t["--line"],
        "ink": t["--ink"],
        "value": t["--ink"],
        "muted": t["--muted"],
        "small": t["--muted"],
        "panel": t["--green-50"],
        "panel_line": t["--line"],
        "rule": t["--line"],
        "foot": t["--surface-2"],
        "code": t["--bg"],
        "code_line": t["--green-700"],
        "dot": t["--muted"],
        "link": t["--accent-text"],
        "button": t["--green-700"],
        "head": t["--green-800"],
        "head_deep": t["--green-900"],
        "head_light": t["--green-700"],
    }


def scheme_colors(scheme: str) -> tuple[dict, dict]:
    """(light, dark) colors of one scheme; an unknown key is the green."""
    if palettes.valid_scheme(scheme) == palettes.DEFAULT_SCHEME:
        return OAK_LIGHT, OAK_DARK
    palette = palettes.BY_KEY[scheme]
    return _light(palette.tokens("light")), _dark(palette.tokens("dark"))


def look(mode: str = "system", scheme: str = "") -> dict:
    """What the template draws with: ``c`` the colors written on each part,
    ``d`` the dark ones for the style block (None: no style block for dark) and
    ``color_scheme`` for the page's own statement of what it supports."""
    light, dark = scheme_colors(scheme)
    if mode == "light":
        return {"c": light, "d": None, "color_scheme": "light only"}
    if mode == "dark":
        return {"c": dark, "d": None, "color_scheme": "dark"}
    return {"c": light, "d": dark, "color_scheme": "light dark"}


def strip(colors: dict, kind_strip: str, kind_label: str) -> tuple[str, str]:
    """The strip under the header and the label over the title. The kinds drawn
    in the association's green follow the scheme; the others keep their color."""
    from core.email_html import KIND_STYLE

    if colors in (OAK_LIGHT, OAK_DARK) or kind_strip != KIND_STYLE["other"][1]:
        return kind_strip, kind_label
    return mix(colors["button"], "#ffffff", 0.3), mix(colors["button"], "#ffffff", 0.78)


def for_message(message) -> dict:
    """The look for the one person this message goes to. Anyone else, and any
    trouble finding out, gets the association's green."""
    import email.utils

    try:
        from community.services import login_at

        everyone = [
            email.utils.parseaddr(str(a))[1]
            for field in ("to", "cc", "bcc")
            for a in getattr(message, field, None) or []
        ]
        user = login_at(everyone[0]) if len(everyone) == 1 else None
        if user is not None:
            return look(user.theme_mode, user.color_scheme)
    except Exception:  # noqa: S110  # nosec B110 - an email never fails for its colors
        pass
    return look()
