"""The helpers' pictures for the texting number's contact card (owner
2027-01-02: "can the vCard / text message logo update with whatever helper's
picture they pick, rather than the logo?").

static/img/helpers/<helper>.png: the everyday drawing on a clear background,
drawn by scripts/make_helper_pictures.py. ``picture`` puts a color behind it:
phones show a clear background as black or white.
"""

from __future__ import annotations

import functools
import hashlib
import io
import re
from pathlib import Path

from community import helpers

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "img" / "helpers"
SIZE = 384

# drawing -> (scale, x, y) in the 64-unit square, inside the circle phones crop to.
# The ones cut off at the chest stand on its lower edge.
_PLACE = {
    "acorn": (0.76, 7.7, 7.5),
    "oakley": (0.8, 6.4, 6.4),
    "porch": (0.78, 7, 7),
    "plain": (0.8, 6.4, 6.4),
    "duncan": (0.53, 0.8, 21.4),
    "lilly": (0.53, 29.2, 21.4),
}
_STANDING = (0.86, 4.5, 9)
_FRAME = ' clip-path="url(#p-circle)"'


def _drawing(key: str) -> str:
    if key == "acorn":
        path = ROOT / "templates/community/assistant/acorn_everyday.html"
        return re.sub(r"\{#.*?#\}", "", path.read_text("utf-8"))
    return helpers._art()["art"][key]


def source(helper: str) -> str:
    """What ``helper``'s picture is drawn from; Duncan and Lilly stand together."""
    dogs = helpers.HELPERS[helper].dogs
    if not dogs:
        return _put(helper, _drawing(helper))
    # Side by side with both faces whole: the shoulders first, cut by the picture's
    # edge and not by the round frame each dog has alone, then the two heads.
    bodies, heads = "", ""
    for dog in dogs:
        body, head = _drawing(dog).split("</g>", 1)
        bodies += _put(dog, body.replace(_FRAME, "") + "</g>")
        heads += _put(dog, head)
    return bodies + heads


def _put(key: str, svg: str) -> str:
    scale, x, y = _PLACE.get(key, _STANDING)
    return f'<g transform="translate({x} {y}) scale({scale})">{svg}</g>'


def defs() -> str:
    """The colors and clips the drawings refer to."""
    text = (ROOT / "templates/community/assistant/acorn_defs.html").read_text("utf-8")
    own = re.sub(r"\{%.*?%\}", "", text[text.index("<defs>") + 6 : text.rindex("</defs>")])
    return own + helpers._art()["defs"]


def source_hash(helper: str) -> str:
    return hashlib.sha256((defs() + source(helper)).encode()).hexdigest()


@functools.lru_cache(maxsize=64)
def picture(helper: str, background: str) -> bytes:
    """A square PNG of ``helper`` (a key of HELPERS) on ``background`` (#rrggbb)."""
    from PIL import Image

    with Image.open(OUT / f"{helpers.HELPERS[helper].key}.png") as img:
        art = img.convert("RGBA")
    canvas = Image.new("RGBA", art.size, background)
    canvas.alpha_composite(art)
    out = io.BytesIO()
    canvas.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()
