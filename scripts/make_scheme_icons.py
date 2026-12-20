"""Draw the leaf mark in every color scheme (D182) into static/img/schemes/.

Per scheme: logo.svg, favicon.svg, logo.png (512), apple-touch-icon.png (180),
icon-192.png, icon-512.png and icon-maskable-512.png, in the scheme's accent
(core/palettes.py). The PNGs are drawn with Pillow from the same shapes as the
SVGs (as scripts/make_default_logo.py does). Run: python3 scripts/make_scheme_icons.py
Then commit the files; core/tests/test_scheme_icons.py checks they are all there."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "core" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


palettes = _load("palettes")
icons = _load("scheme_icons")
SCALE = 4


def _rgba(h: str, alpha: int = 255):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def _bezier(p0, p1, p2, p3, n=40):
    out = []
    for i in range(n + 1):
        t = i / n
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t**2, t**3
        out.append(tuple(a * p0[k] + b * p1[k] + c * p2[k] + d * p3[k] for k in (0, 1)))
    return out


def _leaf():
    first = _bezier((5, 19), (5, 10), (11, 5), (19, 5))
    second = _bezier((19, 5), (19, 13), (14, 19), (5, 19))
    return first + second[1:]


def draw(size: int, accent: str, kind: str) -> Image.Image:
    big = size * SCALE
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw_ = ImageDraw.Draw(img)
    fill = _rgba(accent)
    if kind == "rounded":
        draw_.rounded_rectangle((0, 0, big - 1, big - 1), radius=big * 14 // 64, fill=fill)
    else:  # square (apple touch) and maskable fill the whole canvas
        draw_.rectangle((0, 0, big, big), fill=fill)
    zoom = 0.8 if kind == "maskable" else 1.0  # a maskable icon keeps to its safe zone
    unit = big / 64 * 2.4 * zoom
    offset = big / 2 - 12 * unit  # the leaf's 24-unit box centred, as on the 64 tile
    width = int(1.5 * unit)
    pts = [(offset + p[0] * unit, offset + p[1] * unit) for p in _leaf()]
    tint = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    ImageDraw.Draw(tint).polygon(pts, fill=(255, 255, 255, 51))
    img.alpha_composite(tint)
    draw_ = ImageDraw.Draw(img)
    white = (255, 255, 255, 255)
    for a, b in zip(pts, pts[1:] + pts[:1], strict=True):
        draw_.line([a, b], fill=white, width=width)
    vein = [(offset + 5 * unit, offset + 19 * unit), (offset + 12 * unit, offset + 12 * unit)]
    draw_.line(vein, fill=white, width=width)
    for point in pts[:: max(1, len(pts) // 80)] + vein:
        r = width / 2
        draw_.ellipse((point[0] - r, point[1] - r, point[0] + r, point[1] + r), fill=white)
    out = img.resize((size, size), Image.LANCZOS)
    return out.convert("RGB") if kind == "square" else out


def main() -> None:
    for p in palettes.PALETTES:
        folder = ROOT / "static" / icons.STATIC_DIR / p.key
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "logo.svg").write_text(icons.logo_svg(p.swatch))
        (folder / "favicon.svg").write_text(icons.favicon_svg_for(p.swatch))
        for name, (size, kind) in icons.FILES.items():
            if size:
                draw(size, p.swatch, kind).save(folder / name, optimize=True)
        print("wrote", folder.relative_to(ROOT))


if __name__ == "__main__":
    main()
