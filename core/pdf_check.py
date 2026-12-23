"""Reads a finished letter back, as the person who opens the envelope will see it.

A print-and-mail service prints both addresses on a letter's first page
(D-ONE-SHEET), and nobody looks at a statement before it goes (owner
2026-12-23). So the portal reads the PDF it made, not the layout it meant to
make:

* ``starts_on_own_page``: is the place for the addresses free of anything
  else, with the recipient in it? Otherwise the service adds an address page.
* ``statement_problem``: is anything cut off, printed over something else or
  left alone on a page, and are the amount due and how to pay on page one?

It knows the fonts and drawing operators of ``core.pdf``. Text in another font
(a merged upload) has no width it can trust, so such a page is never said to
be right for the addresses.
"""

from __future__ import annotations

import io
import itertools
from dataclasses import dataclass, field

from core import pdf

EDGE = 0.3 * 72  # a printer leaves less than this white
MIN_LAST_LINES = 4  # fewer lines of its own on the last page look like a mistake
MIN_MIDDLE_LINES = 8  # ... on a page between: only the slip stands there
_NEAR = 1.5  # points two texts may touch
RETURN_BOTTOM = 1.4 * 72  # the return address is above this, from the page's top
AMOUNT_WORDS = ("Amount due:", "You have a credit of", "Nothing to pay.")
PAY_WORDS = "How to pay"


@dataclass(frozen=True)
class Run:
    """A piece of text and where it stands (points from the bottom left)."""

    x0: float
    x1: float
    y: float
    size: float
    text: str
    known: bool = True  # its font is one of ours, so x1 is measured
    logo: bool = False  # words of a drawn (SVG) logo

    @property
    def top(self) -> float:
        return self.y + 0.66 * self.size


@dataclass
class Page:
    runs: list[Run] = field(default_factory=list)
    shapes: list[tuple] = field(default_factory=list)  # (x0, y0, x1, y1) of all that is drawn
    pictures: list[tuple] = field(default_factory=list)  # ... of logos and QR squares only


def _joined(a: tuple, b: tuple) -> tuple:
    """Matrix ``a`` applied inside ``b`` (PDF's six numbers)."""
    return (
        a[0] * b[0] + a[1] * b[2],
        a[0] * b[1] + a[1] * b[3],
        a[2] * b[0] + a[3] * b[2],
        a[2] * b[1] + a[3] * b[3],
        a[4] * b[0] + a[5] * b[2] + b[4],
        a[4] * b[1] + a[5] * b[3] + b[5],
    )


def _box(m: tuple, points) -> tuple:
    at = [(x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5]) for x, y in points]
    xs, ys = [p[0] for p in at], [p[1] for p in at]
    return (min(xs), min(ys), max(xs), max(ys))


def _shown(value) -> str:
    raw = value if isinstance(value, bytes) else getattr(value, "original_bytes", None)
    return raw.decode("latin-1") if raw is not None else str(value)


def _fonts(page) -> dict:
    """{resource name: measured width of a text at a size, or None}."""
    resources = page.get("/Resources")
    found = resources.get_object().get("/Font") if resources is not None else None
    if found is None:
        return {}
    measures = {
        "/Helvetica": lambda text, size: pdf.drawn_width(text, size),
        "/Helvetica-Bold": lambda text, size: pdf.drawn_width(text, size, True),
        "/Courier": lambda text, size: 0.6 * size * len(text),
        "/Courier-Bold": lambda text, size: 0.6 * size * len(text),
    }
    return {
        name: measures.get(str(font.get_object().get("/BaseFont")))
        for name, font in found.get_object().items()
    }


def read(data: bytes) -> list[Page]:
    """Every page's texts, lines, boxes and pictures."""
    from pypdf import PdfReader

    return [_read_page(page) for page in PdfReader(io.BytesIO(data)).pages]


def _read_page(page) -> Page:
    from pypdf.generic import ContentStream

    out, fonts = Page(), _fonts(page)
    content = page.get_contents()
    if content is None:
        return out
    ctm, stack = (1, 0, 0, 1, 0, 0), []
    logo = False  # inside core.pdf._vector_ops, the only drawing turned upside down
    squares = True  # the path is rectangles only
    line = x = 0.0, 0.0
    measure, size = None, 0.0
    path: list[tuple] = []
    for operands, operator in ContentStream(content, page.pdf).operations:
        numbers = [float(v) for v in operands if isinstance(v, (int, float))]
        match operator:
            case b"q":
                stack.append((ctm, logo))
            case b"Q":
                ctm, logo = stack.pop() if stack else (ctm, logo)
            case b"cm":
                ctm = _joined(tuple(numbers), ctm)
                logo = logo or numbers[3] < 0
            case b"BT":
                line = x = (0.0, 0.0)
            case b"Td" | b"TD":
                line = x = (line[0] + numbers[0], line[1] + numbers[1])
            case b"Tm":
                line = x = (numbers[4], numbers[5])
            case b"Tf":
                measure, size = fonts.get(str(operands[0])), numbers[-1]
            case b"Tj" | b"TJ":
                parts = operands[0] if operator == b"TJ" else operands
                text = "".join(_shown(p) for p in parts if not isinstance(p, (int, float)))
                known = measure is not None
                w = measure(text, size) if known else 0.0
                x0, y0, x1, _y1 = _box(ctm, [x, (x[0] + w, x[1])])
                if text.strip():
                    out.runs.append(Run(x0, x1, y0, size * abs(ctm[3] or 1), text, known, logo))
                x = (x[0] + w, x[1])
            case b"re":
                left, low, w, h = numbers
                path.append(_box(ctm, [(left, low), (left + w, low + h)]))
            case b"m" | b"l":
                path.append(_box(ctm, [tuple(numbers[:2])]))
                squares = False
            case b"c" | b"v" | b"y":
                path.append(_box(ctm, list(itertools.batched(numbers, 2))))
                squares = False
            case b"Do":
                out.pictures.append(_box(ctm, [(0, 0), (1, 1)]))
                out.shapes.append(out.pictures[-1])
            case b"f" | b"f*" | b"F" | b"B" | b"B*" | b"S" | b"s" | b"b" | b"n":
                if operator != b"n" and path:
                    xs0, ys0, xs1, ys1 = zip(*path, strict=True)
                    whole = (min(xs0), min(ys0), max(xs1), max(ys1))
                    out.shapes.append(whole)
                    # A QR code is many small filled squares.
                    if operator == b"f" and squares and len(path) > 50:
                        out.pictures.append(whole)
                path, squares = [], True
    return out


def _squeezed(text: str) -> str:
    return "".join(str(text).split())


def _in_zone(x0: float, y1: float) -> bool:
    return x0 < pdf.ZONE_RIGHT - 1 and y1 > pdf.PAGE_H - pdf.ZONE_BOTTOM + 1


def _own_page(page: Page, recipient: list[str]) -> bool:
    if any(not run.known for run in page.runs):
        return False
    if any(_in_zone(x0, y1) for x0, _y0, _x1, y1 in page.shapes):
        return False
    zone = [run for run in page.runs if _in_zone(run.x0, run.top)]
    if any(run.x1 > pdf.ZONE_RIGHT for run in zone):
        return False
    # The service prints its own return address, so ours may be cut there.
    returns = [_squeezed(pdf.safe_text(line)) for line in pdf.stamped_return_lines()]
    upper = [run for run in zone if run.y > pdf.PAGE_H - RETURN_BOTTOM]
    for run in upper:
        text = _squeezed(run.text).removesuffix("...")
        if not any(line.startswith(text) for line in returns):
            return False
    shown = _squeezed("".join(run.text for run in zone if run not in upper))
    wanted = _squeezed(pdf.safe_text(" ".join(str(x) for x in recipient)))
    return bool(wanted) and shown == wanted


def starts_on_own_page(data: bytes, recipient: list[str]) -> bool:
    """Whether a service can print the addresses on the first page: their zone
    holds the return address and the whole recipient, and nothing else."""
    try:
        pages = read(data)
    except Exception:  # a PDF that can't be read back keeps the service's address page
        return False
    return bool(pages) and _own_page(pages[0], recipient)


def _touching(a: Run, b: Run) -> bool:
    across = min(a.x1, b.x1) - max(a.x0, b.x0)
    down = min(a.top, b.top) - max(a.y, b.y)
    return across > _NEAR and down > _NEAR


def _printed_over(page: Page) -> bool:
    runs = sorted(page.runs, key=lambda r: r.y)
    for i, a in enumerate(runs):
        for b in runs[i + 1 :]:
            if b.y >= a.top:
                break
            if _touching(a, b) and not (a.logo and b.logo):  # a logo is as it was drawn
                return True
    return any(
        min(r.x1, x1) - max(r.x0, x0) > _NEAR and min(r.top, y1) - max(r.y, y0) > _NEAR
        for r in page.runs
        if not r.logo
        for x0, y0, x1, y1 in page.pictures
    )


def _cut_off(page: Page) -> bool:
    return any(
        run.x0 < EDGE
        or run.x1 > pdf.PAGE_W - EDGE
        or run.y < EDGE
        or run.top > pdf.PAGE_H - EDGE + 8
        for run in page.runs
    ) or any(
        x0 < 0 or y0 < 0 or x1 > pdf.PAGE_W or y1 > pdf.PAGE_H for x0, y0, x1, y1 in page.shapes
    )


def _own_lines(page: Page) -> int:
    """Lines of text between a page's small heading and its footer."""
    low, high = pdf.BOTTOM_FLOOR - 4, pdf.PAGE_H - pdf.TOP_EDGE - 12
    return len({round(run.y) for run in page.runs if low <= run.y <= high})


def statement_problem(
    data: bytes, recipient: list[str], *, own_page: bool = True, alone: bool = True
) -> str:
    """Why a finished statement must not go unseen, in words that follow
    "because", or "" when it is right. ``own_page``: the service prints the
    addresses on its first page. ``alone``: the statement is all there is (not
    one of an envelope's documents)."""
    pages = read(data)
    if not pages:
        return "it is empty"
    if any(_cut_off(page) for page in pages):
        return "something runs off the page"
    if any(_printed_over(page) for page in pages):
        return "something is printed over something else"
    if own_page and not _own_page(pages[0], recipient):
        return "the address does not fit in its place"
    typed = " ".join(str(x) for x in recipient)
    if pdf.safe_text(typed).count("?") > typed.count("?"):
        return "a letter of the name or address can't be printed"
    if alone:
        first = _squeezed("".join(run.text for run in pages[0].runs))
        amount = any(_squeezed(words) in first for words in AMOUNT_WORDS)
        if not amount or _squeezed(PAY_WORDS) not in first:
            return "the amount due or how to pay is not on its first page"
        if len(pages) > 1 and _own_lines(pages[-1]) < MIN_LAST_LINES:
            return "its last page is almost empty"
        if any(_own_lines(page) < MIN_MIDDLE_LINES for page in pages[1:-1]):
            return "one of its pages is almost empty"
    return ""
