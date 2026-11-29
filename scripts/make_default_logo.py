"""Draw static/img/logo-default.png (the default logo's PNG for letters, PDFs
and emails) with Pillow from the same shapes as static/img/logo-default.svg:
the sidebar's leaf, in the brand green. Run: python3 scripts/make_default_logo.py"""

from pathlib import Path

from PIL import Image, ImageDraw

SIZE, SCALE = 512, 4
GREEN, WHITE = (31, 90, 67, 255), (255, 255, 255, 255)


def bezier(p0, p1, p2, p3, n=40):
    out = []
    for i in range(n + 1):
        t = i / n
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t**2, t**3
        out.append(tuple(a * p0[k] + b * p1[k] + c * p2[k] + d * p3[k] for k in (0, 1)))
    return out


def leaf_outline():
    # M5 19 c0-9 6-14 14-14  c0 8-5 14-14 14 z   (24 x 24 icon units)
    first = bezier((5, 19), (5, 10), (11, 5), (19, 5))
    second = bezier((19, 5), (19, 13), (14, 19), (5, 19))
    return first + second[1:]


def main() -> None:
    big = SIZE * SCALE
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, big - 1, big - 1), radius=big * 14 // 64, fill=GREEN)
    unit = big / 64 * 2.4  # icon unit -> pixels (translate 3.2, scale 2.4 on a 64 grid)
    offset = big / 64 * 3.2

    def px(point):
        return (offset + point[0] * unit, offset + point[1] * unit)

    width = int(1.5 * unit)
    outline = [px(p) for p in leaf_outline()]
    tint = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    ImageDraw.Draw(tint).polygon(outline, fill=(255, 255, 255, 51))
    img.alpha_composite(tint)
    draw = ImageDraw.Draw(img)
    for a, b in zip(outline, outline[1:] + outline[:1], strict=True):
        draw.line([a, b], fill=WHITE, width=width)
    vein = [px((5, 19)), px((12, 12))]
    draw.line(vein, fill=WHITE, width=width)
    for point in outline[:: max(1, len(outline) // 80)] + vein:
        r = width / 2
        draw.ellipse((point[0] - r, point[1] - r, point[0] + r, point[1] + r), fill=WHITE)
    out = img.resize((SIZE, SIZE), Image.LANCZOS)
    path = Path(__file__).resolve().parent.parent / "static" / "img" / "logo-default.png"
    out.save(path, optimize=True)
    print("wrote", path)


if __name__ == "__main__":
    main()
