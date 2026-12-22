"""The picture of a signature (D-ESIGN-ART, owner 2026-12-21: "can we do
drawn digital signatures like docusign does? ... or give the ability to
adopt a stylized digital signature too?").

Two ways to make one, both drawn here on the server with Pillow, so what is
stored and printed is always a picture the portal made itself:

* **a style**: the signer's own name as the portal has it, written in one of
  four bundled, open-licensed handwriting fonts (``documents/fonts``,
  SIL OFL 1.1; nothing is fetched from anywhere);
* **drawn**: the strokes made on the signing pad (``static/js/
  signature-pad.js``), sent as numbers only (JSON: the pad's size and each
  stroke's points) and drawn again here. No picture from the browser is
  ever decoded or kept.

The result is a PNG (black ink on a transparent background, at most
``MAX_W`` x ``MAX_H`` pixels) and, for a PDF, the same pixels as a
``core.pdf.LogoBlock`` (RGB plus alpha), so nothing but numbers reaches the
PDF operators.
"""

from __future__ import annotations

import io
import json
import math
from dataclasses import dataclass
from pathlib import Path

FONT_DIR = Path(__file__).resolve().parent / "fonts"

# key -> (label, file, size in px at which the name is drawn)
STYLES: dict[str, tuple[str, str, int]] = {
    "dancing": ("Flowing script", "DancingScript.ttf", 120),
    "vibes": ("Formal script", "GreatVibes.ttf", 130),
    "allura": ("Elegant script", "Allura.ttf", 130),
    "caveat": ("Everyday handwriting", "Caveat.ttf", 120),
}
DRAWN = "drawn"

MAX_W, MAX_H = 900, 240  # the stored picture, at most
PAD = 12  # transparent margin kept around the ink
INK = (17, 24, 39)  # near black, the house text color

# What a drawn signature may send (hostile input: all capped).
MAX_JSON = 64_000
MAX_STROKES = 60
MAX_POINTS = 4_000
PAD_MAX_SIDE = 4_000


class ArtError(ValueError):
    """The signature could not be made; the message is safe to show."""


@dataclass(frozen=True)
class Art:
    png: bytes
    width: int
    height: int


def style_choices() -> list[tuple[str, str]]:
    return [(key, label) for key, (label, _f, _s) in STYLES.items()]


def _font(key: str, size: int):
    from PIL import ImageFont

    _label, filename, _size = STYLES[key]
    return ImageFont.truetype(str(FONT_DIR / filename), size)


def _finish(image) -> Art:
    """Crop to the ink with a margin, shrink to fit, and save as PNG."""
    from PIL import Image

    box = image.getchannel("A").getbbox()
    if box is None:
        raise ArtError("The signature is empty.")
    left, top, right, bottom = box
    image = image.crop(
        (
            max(left - PAD, 0),
            max(top - PAD, 0),
            min(right + PAD, image.width),
            min(bottom + PAD, image.height),
        )
    )
    scale = min(1.0, MAX_W / image.width, MAX_H / image.height)
    if scale < 1.0:
        size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
        image = image.resize(size, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return Art(out.getvalue(), image.width, image.height)


def name_text(name: str) -> str:
    """The name as drawn: one line, spaces tidied, at most 80 characters."""
    return " ".join((name or "").split())[:80]


def from_style(key: str, name: str) -> Art:
    """``name`` written in the style ``key``."""
    from PIL import Image, ImageDraw

    if key not in STYLES:
        raise ArtError("Choose one of the signature styles.")
    text = name_text(name)
    if not text:
        raise ArtError("There is no name to write.")
    size = STYLES[key][2]
    font = _font(key, size)
    left, top, right, bottom = font.getbbox(text)
    width = int(right - left) + 4 * PAD
    height = int(bottom - top) + 4 * PAD
    image = Image.new("RGBA", (max(width, 1), max(height, 1)), (*INK, 0))
    ImageDraw.Draw(image).text((2 * PAD - left, 2 * PAD - top), text, font=font, fill=(*INK, 255))
    return _finish(image)


def parse_strokes(raw: str) -> tuple[float, float, list[list[tuple[float, float]]]]:
    """The pad's JSON ``{"w": .., "h": .., "strokes": [[x, y, x, y, ...], ...]}``
    as checked numbers. Refuses anything else."""
    if not raw or len(raw) > MAX_JSON:
        raise ArtError("Draw your signature in the box first.")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ArtError("The drawing could not be read: draw it again.") from exc
    if not isinstance(data, dict):
        raise ArtError("The drawing could not be read: draw it again.")
    w, h, strokes = data.get("w"), data.get("h"), data.get("strokes")

    def number(v) -> float:
        if type(v) not in (int, float) or not math.isfinite(v):
            raise ArtError("The drawing could not be read: draw it again.")
        return float(v)

    w, h = number(w), number(h)
    if not (20 <= w <= PAD_MAX_SIDE and 20 <= h <= PAD_MAX_SIDE):
        raise ArtError("The drawing could not be read: draw it again.")
    if not isinstance(strokes, list) or not strokes:
        raise ArtError("Draw your signature in the box first.")
    if len(strokes) > MAX_STROKES:
        raise ArtError("The drawing has too many strokes: clear it and draw it again.")
    out: list[list[tuple[float, float]]] = []
    total = 0
    for stroke in strokes:
        if not isinstance(stroke, list) or len(stroke) % 2 or not stroke:
            raise ArtError("The drawing could not be read: draw it again.")
        points = []
        for i in range(0, len(stroke), 2):
            x, y = number(stroke[i]), number(stroke[i + 1])
            points.append((min(max(x, 0.0), w), min(max(y, 0.0), h)))
        total += len(points)
        if total > MAX_POINTS:
            raise ArtError("The drawing is too detailed: clear it and draw it again.")
        out.append(points)
    xs = [x for s in out for x, _y in s]
    ys = [y for s in out for _x, y in s]
    if max(xs) - min(xs) < 0.08 * w and max(ys) - min(ys) < 0.08 * h:
        raise ArtError("That is too small to be a signature: draw it across the box.")
    return w, h, out


def from_strokes(raw: str) -> Art:
    """The drawn strokes, drawn again on a canvas of the stored size."""
    from PIL import Image, ImageDraw

    w, h, strokes = parse_strokes(raw)
    scale = min(MAX_W / w, MAX_H / h) * 2  # draw large, then shrink: smooth edges
    width, height = max(1, round(w * scale)), max(1, round(h * scale))
    image = Image.new("RGBA", (width, height), (*INK, 0))
    draw = ImageDraw.Draw(image)
    line = max(4, round(6 * scale / 2))
    r = line / 2
    for stroke in strokes:
        points = [(x * scale, y * scale) for x, y in stroke]
        if len(points) == 1:
            x, y = points[0]
            draw.ellipse((x - r, y - r, x + r, y + r), fill=(*INK, 255))
            continue
        draw.line(points, fill=(*INK, 255), width=line, joint="curve")
        for x, y in (points[0], points[-1]):
            draw.ellipse((x - r, y - r, x + r, y + r), fill=(*INK, 255))
    return _finish(image)


def make(kind: str, *, name: str = "", strokes: str = "") -> Art:
    """A style key with the signer's name, or ``DRAWN`` with the pad's strokes."""
    if kind == DRAWN:
        return from_strokes(strokes)
    return from_style(kind, name)


# Printed scale (owner 2026-12-22: "a bit big"): a picture prints at most
# PT_PER_PX points per stored pixel and at most PEN_HEIGHT points high, so
# every signer on a page looks the same size (a typical name covers about
# 60 to 65% of a 150-point line); only a very long name, or a box too
# small, shrinks it further.
PT_PER_PX = 0.115
PEN_HEIGHT = 20.0


def printed_size(logo, max_w: float, max_h: float) -> tuple[float, float]:
    """The picture's printed (width, height) in points inside max_w x max_h."""
    max_h = min(max_h, PEN_HEIGHT)
    scale = min(PT_PER_PX, max_w / logo.width_px, max_h / logo.height_px)
    return logo.width_px * scale, logo.height_px * scale


def logo_block(png: bytes, *, height_pt: float = 36.0):
    """A stored signature PNG as ``core.pdf.LogoBlock`` pixels. The PNG is
    one the portal made (``make``); it is decoded again with Pillow and its
    size checked, so only numbers reach the PDF."""
    from PIL import Image

    from core.pdf import signature_picture

    with Image.open(io.BytesIO(png)) as opened:
        if opened.format != "PNG":
            raise ArtError("Not a signature picture.")
        image = opened.convert("RGBA")
    if image.width > 1024 or image.height > 1024:
        image.thumbnail((1024, 1024))
    rgb = image.convert("RGB").tobytes()
    alpha = image.getchannel("A").tobytes()
    return signature_picture(image.width, image.height, rgb, alpha, min(max(height_pt, 8), 120))
