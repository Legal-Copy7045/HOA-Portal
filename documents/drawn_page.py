"""Pages drawn by hand for the signing papers: the public certificate
(``verify_certificate``) and the Signing Details sheet (``signing_sheet``).

Drawn with the PDF's own Times and Helvetica; every word goes through
``core.pdf``'s escaping, so nothing a person typed reaches the operators.
"""

from __future__ import annotations

from django.utils import timezone

from core import pdf

SANS, SANS_BOLD, MONO, MONO_BOLD, SERIF, SERIF_BOLD, SERIF_ITALIC = (
    "/F1", "/F2", "/F3", "/F4", "/F5", "/F6", "/F7",
)  # fmt: skip
INK, MUTED, HAIR, TINT = "#1d2a24", "#4b5a52", "#b9d3c4", "#f1f7f3"

# Advance widths (thousandths) of Times for printable ASCII, standard Adobe metrics.
_ROMAN = (
    "250 333 408 500 500 833 778 180 333 333 500 564 250 333 250 278 500 500 500 500 500 500 "
    "500 500 500 500 278 278 564 564 564 444 921 722 667 667 722 611 556 722 722 333 389 722 "
    "611 889 722 722 556 722 667 556 611 722 722 944 722 722 611 333 278 333 469 500 333 444 "
    "500 444 500 444 333 500 500 278 278 500 278 778 500 500 500 500 333 389 278 500 500 722 "
    "500 500 444 480 200 480 541"
)
_BOLD = (
    "250 333 555 500 500 1000 833 278 333 333 500 570 250 333 250 278 500 500 500 500 500 500 "
    "500 500 500 500 333 333 570 570 570 500 930 722 667 722 722 667 611 778 778 389 500 778 "
    "667 944 722 778 611 778 722 556 667 722 722 1000 722 722 667 333 278 333 581 500 333 500 "
    "556 444 556 444 333 500 556 278 333 556 278 833 556 500 556 556 444 389 333 556 500 722 "
    "500 500 444 394 220 394 520"
)
_ITALIC = (
    "250 333 420 500 500 833 778 214 333 333 500 675 250 333 250 278 500 500 500 500 500 500 "
    "500 500 500 500 333 333 675 675 675 500 920 611 611 667 722 611 611 722 722 333 444 667 "
    "556 833 667 722 611 722 611 500 556 722 611 833 611 556 556 389 278 389 422 500 333 500 "
    "500 444 500 444 278 500 500 278 278 444 278 722 500 500 500 500 389 389 278 500 444 667 "
    "444 444 389 400 275 400 541"
)
_WIDTHS = {
    font: dict(zip(map(chr, range(32, 127)), map(int, widths.split()), strict=True))
    for font, widths in ((SERIF, _ROMAN), (SERIF_BOLD, _BOLD), (SERIF_ITALIC, _ITALIC))
}


def width(text: str, font: str, size: float) -> float:
    text = pdf.safe_text(text)
    if font in (MONO, MONO_BOLD):
        return len(text) * 0.6 * size
    if font in _WIDTHS:
        return sum(_WIDTHS[font].get(c, 556) for c in text) * size / 1000
    return pdf.text_width(text, size, font == SANS_BOLD)


def fit(text: str, font: str, size: float, room: float) -> str:
    text = pdf.safe_text(text)
    if width(text, font, size) <= room:
        return text
    while text and width(text + "...", font, size) > room:
        text = text[:-1]
    return text.rstrip() + "..."


def wrap(text: str, font: str, size: float, room: float) -> list[str]:
    lines, current = [], ""
    for word in pdf.safe_text(text).split(" "):
        both = f"{current} {word}".strip()
        if current and width(both, font, size) > room:
            lines.append(current)
            both = word
        current = fit(both, font, size, room)
    return [*lines, current]


def whole(text: str, font: str, size: float, room: float) -> list[str]:
    """``wrap`` for records: a word wider than ``room`` goes on over the next line,
    so nothing is cut."""
    words = []
    for word in pdf.safe_text(text).split(" "):
        while len(word) > 1 and width(word, font, size) > room:
            n = len(word) - 1
            while n > 1 and width(word[:n], font, size) > room:
                n -= 1
            words.append(word[:n])
            word = word[n:]
        words.append(word)
    return wrap(" ".join(words), font, size, room)


def rgb(color: str) -> str:
    return " ".join(f"{int(color[i : i + 2], 16) / 255:.3f}" for i in (1, 3, 5))


class Page:
    def __init__(self, page_w: float, page_h: float):
        self.w, self.h = page_w, page_h
        self.ops: list[str] = []

    def text(self, x, y, text, font=SERIF, size=12, color=INK, align="left"):
        words = pdf.safe_text(text)
        if align != "left":
            wide = width(words, font, size)
            x -= wide / 2 if align == "center" else wide
        self.ops += ["q", f"{rgb(color)} rg", "BT", f"{font} {size:g} Tf"]
        self.ops += [f"{x:.2f} {y:.2f} Td", f"({pdf.escape(words)}) Tj", "ET", "Q"]

    def cell(self, x, y, text, font, room, size=12.0, color=INK):
        """One line in a column: smaller type before anything of a name is cut."""
        while size > 7 and width(text, font, size) > room:
            size -= 0.5
        self.text(x, y, fit(text, font, size, room), font, size, color)

    def frame(self, inset, stroke, color):
        self.ops += ["q", f"{rgb(color)} RG", f"{stroke:g} w"]
        self.ops += [
            f"{inset:g} {inset:g} {self.w - 2 * inset:g} {self.h - 2 * inset:g} re",
            "S",
            "Q",
        ]

    def line(self, x1, x2, y, color=HAIR, stroke=0.75):
        self.ops += ["q", f"{rgb(color)} RG", f"{stroke:g} w", f"{x1:g} {y:.2f} m"]
        self.ops += [f"{x2:g} {y:.2f} l", "S", "Q"]

    def circle(self, cx, cy, r, paint, color):
        k = 0.5523 * r
        kind = "rg" if paint == "f" else "RG"
        self.ops += ["q", f"{rgb(color)} {kind}", "1.5 w", f"{cx + r:.2f} {cy:.2f} m"]
        for a, b, c, d, e, f in (
            (cx + r, cy + k, cx + k, cy + r, cx, cy + r),
            (cx - k, cy + r, cx - r, cy + k, cx - r, cy),
            (cx - r, cy - k, cx - k, cy - r, cx, cy - r),
            (cx + k, cy - r, cx + r, cy - k, cx + r, cy),
        ):
            self.ops.append(f"{a:.2f} {b:.2f} {c:.2f} {d:.2f} {e:.2f} {f:.2f} c")
        self.ops += [paint, "Q"]

    def seal(self, cx, cy, color):
        self.circle(cx, cy, 38, "S", color)
        self.circle(cx, cy, 33.5, "f", color)
        self.ops += ["q", "1 1 1 RG", "4.5 w", "1 J", "1 j", f"{cx - 14:.2f} {cy + 1:.2f} m"]
        self.ops += [f"{cx - 4:.2f} {cy - 9:.2f} l", f"{cx + 16:.2f} {cy + 13:.2f} l", "S", "Q"]
        self.text(cx, cy - 24, "VERIFIED", SANS, 6.5, "#ffffff", "center")

    def tint(self, x, y, w, h, color=TINT):
        self.ops += ["q", f"{rgb(color)} rg", f"{x:g} {y:.2f} {w:g} {h:.2f} re", "f", "Q"]

    def picture(self, x, y, w, h, name):
        self.ops += ["q", f"{w:.2f} 0 0 {h:.2f} {x:.2f} {y:.2f} cm", f"{name} Do", "Q"]

    def yes(self, x, y, words, color, size=9.5):
        """A check mark and what it stands for."""
        self.ops += ["q", f"{rgb(color)} RG", "1.6 w", "1 J", "1 j", f"{x:.2f} {y + 3:.2f} m"]
        self.ops += [f"{x + 3:.2f} {y:.2f} l", f"{x + 9:.2f} {y + 7:.2f} l", "S", "Q"]
        self.text(x + 14, y, words, SANS, size)

    def fact(self, x, y, label, value, room, font=SANS_BOLD, size=11.0):
        """A small label with its value under it."""
        self.text(x, y, label, SANS, 8, MUTED)
        self.cell(x, y - 14, value, font, room, size)

    def paragraph(self, x, y, heading, words, room, color, size=9.0):
        """A small heading and its words; the baseline under the last line."""
        self.text(x, y, heading, SANS_BOLD, size + 0.75, color)
        for line in wrap(words, SANS, size, room):
            y -= size * 1.45
            self.text(x, y, line, SANS, size)
        return y - size * 1.45


def accent() -> str:
    """The site's color scheme's accent (dark enough for white paper)."""
    from core import env_appearance, palettes

    return palettes.BY_KEY[palettes.valid_scheme(env_appearance.site_default())].swatch


def clock(at) -> str:
    local = timezone.localtime(at)
    return f"{local:%I:%M %p %Z}".lstrip("0")


def day(at) -> str:
    return pdf.long_date(timezone.localtime(at))
