"""The certificate the public Verify page gives for a genuine signed document
(D-ONE-SHEET, owner 2026-12-23: "generate a full certificate document that is
produced when someone verifies the document online (and make it look like a
certificate)").

Made when asked for and never kept. It says what the page says (title, signers'
names and offices, the date) and the time of each signature, which the document
itself prints. It never shows a signature picture (nobody lifts one from here),
the recipient, how a signer signed in, or a fingerprint. One landscape page for
up to ``PER_PAGE`` signers.

Drawn with the PDF's own Times and Helvetica; every word goes through
``core.pdf``'s escaping, so nothing a person typed reaches the operators.
"""

from __future__ import annotations

import re

from django.utils import timezone

from core import pdf

W, H = 792.0, 612.0
PER_PAGE = 8
SANS, SANS_BOLD, MONO_BOLD, SERIF, SERIF_BOLD, SERIF_ITALIC = (
    "/F1", "/F2", "/F4", "/F5", "/F6", "/F7",
)  # fmt: skip
INK, MUTED, HAIR = "#1d2a24", "#4b5a52", "#b9d3c4"
LETTER_TITLE = re.compile(r"^Letter (L-[0-9-]{4,20}): (.+)$", re.S)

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


def _width(text: str, font: str, size: float) -> float:
    text = pdf.safe_text(text)
    if font == MONO_BOLD:
        return len(text) * 0.6 * size
    if font in _WIDTHS:
        return sum(_WIDTHS[font].get(c, 556) for c in text) * size / 1000
    return pdf.text_width(text, size, font == SANS_BOLD)


def _fit(text: str, font: str, size: float, width: float) -> str:
    text = pdf.safe_text(text)
    if _width(text, font, size) <= width:
        return text
    while text and _width(text + "...", font, size) > width:
        text = text[:-1]
    return text.rstrip() + "..."


def _wrap(text: str, font: str, size: float, width: float) -> list[str]:
    lines, current = [], ""
    for word in pdf.safe_text(text).split(" "):
        both = f"{current} {word}".strip()
        if current and _width(both, font, size) > width:
            lines.append(current)
            both = word
        current = _fit(both, font, size, width)
    return [*lines, current]


def _rgb(color: str) -> str:
    return " ".join(f"{int(color[i : i + 2], 16) / 255:.3f}" for i in (1, 3, 5))


class _Page:
    def __init__(self):
        self.ops: list[str] = []

    def text(self, x, y, text, font=SERIF, size=12, color=INK, align="left"):
        words = pdf.safe_text(text)
        if align != "left":
            w = _width(words, font, size)
            x -= w / 2 if align == "center" else w
        self.ops += ["q", f"{_rgb(color)} rg", "BT", f"{font} {size:g} Tf"]
        self.ops += [f"{x:.2f} {y:.2f} Td", f"({pdf.escape(words)}) Tj", "ET", "Q"]

    def cell(self, x, y, text, font, width):
        """One line in a column: smaller type before anything of a name is cut."""
        size = 12.0
        while size > 7 and _width(text, font, size) > width:
            size -= 0.5
        self.text(x, y, _fit(text, font, size, width), font, size)

    def frame(self, inset, width, color):
        self.ops += ["q", f"{_rgb(color)} RG", f"{width:g} w"]
        self.ops += [f"{inset:g} {inset:g} {W - 2 * inset:g} {H - 2 * inset:g} re", "S", "Q"]

    def line(self, x1, x2, y, color=HAIR):
        self.ops += ["q", f"{_rgb(color)} RG", "0.75 w", f"{x1:g} {y:.2f} m"]
        self.ops += [f"{x2:g} {y:.2f} l", "S", "Q"]

    def circle(self, cx, cy, r, paint, color):
        k = 0.5523 * r
        kind = "rg" if paint == "f" else "RG"
        self.ops += ["q", f"{_rgb(color)} {kind}", "1.5 w", f"{cx + r:.2f} {cy:.2f} m"]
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


def _accent() -> str:
    """The site's color scheme's accent (dark enough for white paper)."""
    from core import env_appearance, palettes

    return palettes.BY_KEY[palettes.valid_scheme(env_appearance.site_default())].swatch


def make(*, title: str, ref: str, signers: list, made_on=None) -> bytes:
    """``signers``: (name, office or "", when signed) in signing order."""
    accent = _accent()
    ((_style, head),) = pdf.letterhead(footer=False)
    name = head.name or pdf.house_lines()[0]
    found = LETTER_TITLE.match(title)
    number, title = (f"Letter {found[1]}", found[2]) if found else ("", title)
    made_on = made_on or timezone.localdate()
    logo = pdf.Letterhead("", head.logo, 38) if head.logo is not None else None
    images, alphas = pdf._resources([logo] if logo else [])
    names = pdf._image_names(images, [logo] if logo else [])
    chunks = [signers[i : i + PER_PAGE] for i in range(0, len(signers), PER_PAGE)] or [[]]
    pages = []
    for n, chunk in enumerate(chunks, start=1):
        page = _Page()
        page.frame(29, 3, accent)
        page.frame(36, 0.75, accent)
        mid = W / 2
        if logo is not None:
            w = logo.logo_size()[0]
            image = names.get(id(logo.logo), "/Im1")
            page.ops += pdf._letterhead_ops(logo, mid - w / 2, H - 92, w, image)
        page.text(mid, H - 112, _fit(name, SERIF, 14, 600), SERIF, 14, align="center")
        page.text(mid, H - 157, "Certificate of Authenticity", SERIF, 36, accent, "center")
        said = "This certifies that the document named below was digitally signed through "
        page.text(
            mid, H - 180, said + "the association's portal", SERIF_ITALIC, 12.5, align="center"
        )
        size = 22 if _width(title, SERIF_BOLD, 22) <= 620 else 15
        lines = _wrap(title, SERIF_BOLD, size, 620)
        if len(lines) > 2:
            lines = [lines[0], _fit(" ".join(lines[1:]), SERIF_BOLD, size, 620)]
        y = H - 220
        for line in lines:
            page.text(mid, y, line, SERIF_BOLD, size, align="center")
            y -= size + 3
        if number:
            page.text(mid, y + 7, number, SANS, 9, MUTED, "center")
            y -= 6
        left, right = 128, W - 128
        cols = (left + 10, left + 185, left + 345)
        rows_h = 20 if len(chunk) > 4 else 26
        y -= 14 if len(chunk) > 4 else 26
        for x, label in zip(cols, ("SIGNED BY", "OFFICE", "SIGNED"), strict=True):
            page.text(x, y, label, SANS, 7.5, MUTED)
        y -= 8
        page.line(left, right, y)
        for who, office, at in chunk:
            base = y - rows_h * 0.66
            page.cell(cols[0], base, who, SERIF_BOLD, 168)
            page.cell(cols[1], base, office, SERIF, 153)
            page.text(cols[2], base, _when(at), SERIF, 12)
            y -= rows_h
            page.line(left, right, y)
        page.text(79, 112, "VERIFICATION CODE", SANS, 7.5, MUTED)
        page.text(79, 95, ref, MONO_BOLD, 14)
        page.text(79, 79, f"{pdf.portal_address()}/verify", SANS, 9, MUTED)
        page.seal(mid, 97, accent)
        page.text(W - 79, 125, "CERTIFICATE MADE", SANS, 7.5, MUTED, "right")
        page.text(W - 79, 109, pdf.long_date(made_on), SERIF, 12, align="right")
        page.text(W - 79, 93, "To confirm your copy was not changed,", SANS, 9, MUTED, "right")
        page.text(W - 79, 80, "upload it on the Verify page.", SANS, 9, MUTED, "right")
        if len(chunks) > 1:
            page.text(mid, 44, f"Page {n} of {len(chunks)}", SANS, 8, MUTED, "center")
        pages.append(page.ops)
    return pdf._document(
        pages, W, H, f"Certificate of authenticity {ref}", images=images, alphas=alphas, serif=True
    )


def _when(at) -> str:
    local = timezone.localtime(at)
    clock = f"{local:%I:%M %p %Z}".lstrip("0")
    return f"{pdf.long_date(local)}, {clock}"
