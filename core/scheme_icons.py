"""The leaf mark in each color scheme (D182): the rounded tile in the scheme's
accent with the white leaf.

Files live in ``static/img/schemes/<scheme>/`` and are drawn by
``scripts/make_scheme_icons.py`` from the same shapes as
``static/img/logo-default.svg``; ``core/tests/test_scheme_icons.py`` checks that
every scheme has every file. The header logo and the tab icon follow the
person's scheme; the installed app's icon follows the site's default scheme
(an installed app cannot change per person). PDFs and printed letters
keep the Oak Green letterhead (house style); emails follow their reader
(core/email_colors.py). No Django imports here, so the
script can use it.
"""

from __future__ import annotations

# name -> (pixel size or None for a vector file, kind)
FILES: dict[str, tuple[int | None, str]] = {
    "logo.svg": (None, "tile"),
    "favicon.svg": (None, "favicon"),
    "logo.png": (512, "rounded"),
    "apple-touch-icon.png": (180, "square"),
    "icon-192.png": (192, "rounded"),
    "icon-512.png": (512, "rounded"),
    "icon-maskable-512.png": (512, "maskable"),
}
STATIC_DIR = "img/schemes"

LEAF_PATHS = '<path d="M5 19c0-9 6-14 14-14 0 8-5 14-14 14z"/><path d="M5 19l7-7" fill="none"/>'


def logo_svg(accent: str) -> str:
    """The header logo: the 64-unit tile of static/img/logo-default.svg."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">'
        f'<title>Leaf mark</title><rect width="64" height="64" rx="14" fill="{accent}"/>'
        '<g transform="translate(3.2 3.2) scale(2.4)" fill="#ffffff" fill-opacity="0.2" '
        'stroke="#ffffff" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
        f"{LEAF_PATHS}</g></svg>"
    )


def favicon_svg_for(accent: str, tint: str = "") -> str:
    """The 32-unit tab icon; a test or development site adds a tint dot."""
    dot = (
        f'<circle cx="25" cy="25" r="6.5" fill="{tint}" stroke="#ffffff" stroke-width="2"/>'
        if tint
        else ""
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        f'<rect width="32" height="32" rx="8" fill="{accent}"/>'
        '<g fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" '
        'stroke-linejoin="round" transform="translate(4 4)">'
        f"{LEAF_PATHS}</g>{dot}</svg>"
    )


def favicon_svg(scheme: str, tint: str = "") -> str:
    from core import palettes

    return favicon_svg_for(palettes.BY_KEY[palettes.valid_scheme(scheme)].swatch, tint)


def static_path(scheme: str, name: str) -> str:
    """A path for ``{% static %}``: ``img/schemes/<scheme>/<name>``."""
    return f"{STATIC_DIR}/{scheme}/{name}"
