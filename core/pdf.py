"""A minimal text-only PDF writer for letters (decision letters, notices).

Deliberately tiny (no dependency): US Letter pages, Helvetica, wrapped
paragraphs, automatic page breaks. Text is restricted to printable Latin-1;
anything else is replaced, so user input cannot inject PDF syntax.

Besides text, a few drawn shapes for statements (D43): thin rules, a dashed
cut line, a box around a run of lines, and a QR code. Shapes take no text
from the caller except the QR code's caption, which is escaped like any
other text; the QR code itself is a validated matrix of booleans
(``QrBlock``), drawn as filled squares, so nothing a person typed can reach
the drawing operators.
"""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import re
import textwrap
import unicodedata
import zlib
from dataclasses import dataclass

PAGE_W, PAGE_H, MARGIN, LEADING, SIZE = 612, 792, 72, 13.5, 10.5
# Compact house style (D180, owner 2026-12-08: "keep things compressed so we
# send as little paper as possible"). ``MARGIN`` (1 inch) stays the width the
# character counts below were measured against; documents are laid out with
# ``HOUSE_MARGIN`` at the sides, start ``TOP_EDGE`` below the top of the sheet
# and end ``BOTTOM_FLOOR`` above its foot, with the footer at
# ``FOOTER_Y``. Every edge stays at least 0.4 inch from the paper's edge,
# inside what home printers and the print-and-mail services print (their
# unprintable border is about 0.25 inch). Body text is 10.5 pt (never below
# 9.5) and small print 8.5 pt (never below 7.5).
HOUSE_MARGIN = 54  # 3/4 inch at the sides
TOP_EDGE = 0.45 * 72  # the top of the first line (the letterhead's top)
FOOTER_Y = 0.4 * 72  # the footer's baseline
BOTTOM_FLOOR = FOOTER_Y + 22  # the lowest baseline of the content
BODY_MIN, SMALL_MIN = 9.5, 7.5  # the smallest sizes the house style allows
FORM_SIZE, FORM_LEADING = SIZE, LEADING  # the "form" style: the house body size
CHARS_PER_LINE = 88
MONO_CHARS = 78  # Courier at 9pt across the text width
_FOOT = 18  # kept for callers that still add it to a margin (placed layouts)

# Text styles: font resource, size and line height (baseline to baseline).
_TEXT = {
    "heading": ("/F2", SIZE + 3, LEADING + 2),
    "normal": ("/F1", SIZE, LEADING),
    "small": ("/F1", SIZE - 2, 11),
    "mono": ("/F3", SIZE - 2, 11),
    # Compact styles for statements (D43).
    "title": ("/F2", 15, 19),
    "subheading": ("/F2", 11, 16),
    "big": ("/F2", 13, 17),
    "note": ("/F1", 8.5, 11),
    "row": ("/F3", 8.5, 10.5),
    "rowhead": ("/F4", 8.5, 12),
    # House style (0.58.0): a body paragraph (wrapped to the measured width,
    # with space after) and a letter's bold subject line.
    "para": ("/F1", SIZE, LEADING),
    "subject": ("/F2", SIZE, LEADING),
    # A form of numbered items (0.89.0, the resale certificate; owner
    # 2026-12-09: the house body size with comfortable spacing): wrapped by
    # real widths, no space after (the form adds "gap" between items).
    "form": ("/F1", FORM_SIZE, FORM_LEADING),
    "form_note": ("/F1", 9, 11.5),  # a form's small print (a notice, the seal line)
    "formhead": ("/F2", 12, 15),
}
_FORM = {"form", "form_note"}
_BOLD_MARKERS = {"normal", "small", "note", "para"} | _FORM  # **bold** spans allowed
# Wrapped by the font's real widths (the value: every line bold).
_MEASURED = {"para": False, "subject": True} | dict.fromkeys(_FORM, False)
_NO_SPACE_AFTER = _FORM  # measured styles with no space after themselves
PARA_SPACE = 5  # the space after a "para" or "subject"
_FIXED = {"mono", "row", "rowhead"}  # never re-wrapped, cut at the page edge
# Shapes: line height only (they carry no text).
_SHAPES = {
    "gap": 4, "rule": 8, "cut": 14, "box_start": 8, "box_end": 6, "bottom": 0, "keep": 0,
    "space": PARA_SPACE, "itemgap": 6, "keep_end": 0,
}  # fmt: skip
_CAPTION_SIZE, _CAPTION_LEADING = 9.5, 11.5
_CAPTION_SMALL = 8.5  # under a QR code's large steps

# One page (owner 2026-12-12: "make it fit one page"). A letter that must
# fit on one sheet is laid out again in a tighter house style when the usual
# one runs over: body text 10 pt then 9.5 pt (never below ``BODY_MIN``),
# small print one step smaller (never below ``SMALL_MIN``), lines and the
# space after paragraphs closer. Only the styles a letter uses change;
# statements, forms and tables keep their own sizes.
_TIGHT_STEPS = (
    {"size": 10.0, "lead": 12.5, "small": 8.0, "small_lead": 10.0, "space": 4},
    {"size": BODY_MIN, "lead": 11.75, "small": SMALL_MIN, "small_lead": 9.5, "space": 3},
)
# A statement (D-ONE-SHEET): every letter keeps its size, only the lines come closer.
STATEMENT_STEPS = tuple(
    {"size": SIZE, "lead": LEADING * k, "small": SIZE - 2, "small_lead": 11 * k}
    | {"space": PARA_SPACE * k, "table": k}
    for k in (0.96, 0.92)
)
_TIGHT: contextvars.ContextVar[dict | None] = contextvars.ContextVar("pdf_tight", default=None)


def _style(style: str) -> tuple[str, float, float]:
    """(font, size, leading) of a text style, tighter inside ``fit_one_page``."""
    font, size, lead = _TEXT[style]
    step = _TIGHT.get()
    if step is None:
        return font, size, lead
    if style in ("normal", "para", "subject"):
        return font, step["size"], step["lead"]
    if style == "heading":
        return font, step["size"] + 3, step["lead"] + 2
    if style == "small":
        return font, step["small"], step["small_lead"]
    return font, size, lead * step.get("table", 1)


def _shape(style: str) -> float:
    step = _TIGHT.get()
    if step is not None and style == "space":
        return step["space"]
    return _SHAPES[style]


# --- Tables on one grid (D180, owner 2026-12-08: "make the [...] tables space out so
# they align properly") -----------------------------------------------------------------
#
# Every fixed-width table ("row", "rowhead", "mono": Courier 8.5 pt) spans the
# text width: ROW_CHARS characters at the house margin. Columns are separated
# by COL_GAP spaces; money columns are MONEY_W wide and right-aligned, so the
# amounts of two tables on one document end at the same x; one FLEX column
# (the description) takes what is left. Text longer than its column wraps
# (``grid_rows``) or ends with an ellipsis (``grid``), never into the next
# column. A money cell is never shortened (0.86.0 release review, B4): its
# column fits "$1,234,567.89", and a right-aligned cell longer than its
# column ("-$1,234,567.89") is printed whole, taking space from the gap before
# it (one space always stays), never cut.
FLEX = None
MONEY_W, COL_GAP = 13, 2
ELLIPSIS = "\u2026"
_ROW_SIZE = 8.5  # Courier: every fixed-width style is this size


def row_chars(margin: float = 54) -> int:
    """Characters of a fixed-width row across the text width."""
    return int((PAGE_W - 2 * margin) / (_ROW_SIZE * 0.6) + 1e-6)


ROW_CHARS = row_chars(54)


def _composed(text) -> str:
    """One character for each letter that prints: an accent typed apart joins
    its letter, so a table row counts what stands on the page."""
    text = unicodedata.normalize("NFC", str(text or ""))
    text = text.replace("\u0152", "OE").replace("\u0153", "oe")
    return "".join(c for c in text if not unicodedata.combining(c))


def fit_cell(text, width: int) -> str:
    """``text`` in ``width`` characters: whitespace collapsed (a leading
    indent kept), cut at a word where it can with an ellipsis."""
    raw = _composed(text)
    body = " ".join(raw.split())
    indent = " " * (len(raw) - len(raw.lstrip(" "))) if body else ""
    text = indent + body
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    cut = text[: width - 1]
    space = cut.rfind(" ")
    if space >= (width - 1) * 0.6:
        cut = cut[:space]
    return cut.rstrip() + ELLIPSIS


def _grid_widths(cols, chars: int) -> list[int]:
    if sum(1 for w, _a in cols if w is FLEX) > 1:
        raise ValueError("A table has at most one flexible column.")
    fixed = sum(w for w, _a in cols if w is not FLEX) + COL_GAP * (len(cols) - 1)
    return [w if w is not FLEX else max(chars - fixed, 4) for w, _a in cols]


def _grid_line(cells, cols, widths) -> str:
    line = ""
    for i, ((_w, align), width, cell) in enumerate(zip(cols, widths, cells, strict=True)):
        gap = " " * COL_GAP if i else ""
        if align == ">":
            # Amounts and other right-aligned figures: never cut (B4); a
            # longer one takes from the gap before it, keeping one space.
            text = " ".join(str(cell or "").split())
            over = len(text) - width
            if over > 0 and i:
                gap = " " * max(1, COL_GAP - over)
            line += gap + text.rjust(width)
            continue
        line += gap + fit_cell(cell, width).ljust(width)
    return line.rstrip()


def grid(cells, cols, *, chars: int = ROW_CHARS) -> str:
    """One table row: ``cols`` is [(width or FLEX, "<" or ">"), ...]."""
    return _grid_line(cells, cols, _grid_widths(cols, chars))


def grid_rows(cells, cols, *, chars: int = ROW_CHARS, max_lines: int = 4) -> list[str]:
    """A table row whose flexible column wraps onto continuation rows
    (the other columns blank there); past ``max_lines`` the last line ends
    with an ellipsis."""
    widths = _grid_widths(cols, chars)
    flex = next((i for i, (w, _a) in enumerate(cols) if w is FLEX), None)
    if flex is None:
        return [_grid_line(cells, cols, widths)]
    words = " ".join(_composed(cells[flex]).split())
    lines = textwrap.wrap(words, widths[flex]) or [""]
    if len(lines) > max_lines:
        rest = fit_cell(" ".join(lines[max_lines - 1 :]), widths[flex])
        lines = [*lines[: max_lines - 1], rest]
    out = []
    for n, part in enumerate(lines):
        row = list(cells) if n == 0 else [""] * len(cells)
        row[flex] = part
        out.append(_grid_line(row, cols, widths))
    return out


def label_values(label, *values, chars: int = ROW_CHARS, value_w: int = MONEY_W) -> str:
    """A label and right-aligned amounts on the grid."""
    cols = [(FLEX, "<"), *[(value_w, ">")] * len(values)]
    return grid([label, *values], cols, chars=chars)


# Typographic characters outside Latin-1 that WinAnsiEncoding can still show.
_WINANSI = {"\u2013": "\x96", "\u2014": "\x97", "\u2018": "\x91", "\u2019": "\x92"}
_WINANSI |= {"\u201c": "\x93", "\u201d": "\x94", "\u2022": "\x95", "\u2026": "\x85"}


# Letters without an accent to take off, in their plain form.
_PLAIN = str.maketrans("\u0141\u0142\u0110\u0111\u0126\u0127\u0131", "LlDdHhi")


def _printable(c: str) -> str:
    """One character as the PDF fonts have it: a letter with an accent they
    lack loses the accent (a name stays readable), anything else is "?"."""
    c = _WINANSI.get(c, c)
    if 32 <= ord(c) < 127 or 160 <= ord(c) < 256 or c in _WINANSI.values():
        return c
    base, *marks = unicodedata.normalize("NFD", c.translate(_PLAIN))
    if base.isascii() and base.isalpha() and all(unicodedata.combining(m) for m in marks):
        return base
    return "?"


def readable_name(name: str, instead: str = "The Owner") -> str:
    """A person's name as a letter prints it: ``instead`` for one in an
    alphabet the PDF fonts don't have, which would print as "???" (#690)."""
    lost = any(_printable(c) == "?" for c in _composed(name or "") if c != "?")
    return instead if lost else name


def _fold_text(text: str) -> str:
    return "".join(_printable(c) for c in _composed(text))


def _escape(text: str) -> str:
    safe = _fold_text(text)
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def plain(text: str) -> str:
    """User-typed text for a paragraph: ``**`` never switches on bold (only
    the portal marks data that way). Escaping happens in render() anyway."""
    text = text or ""
    while "**" in text:
        text = text.replace("**", "* *")
    return text


@dataclass(frozen=True)
class QrBlock:
    """A QR code drawn as filled squares, with caption lines to its right.

    ``modules`` is the symbol without its quiet zone: a square tuple of
    tuples of real booleans (True = dark), from a QR encoder (core/qr.py).
    Nothing else is accepted, so the drawing is numbers only. The caption is
    ordinary text (escaped; ``**bold**`` allowed, so pass user text through
    ``plain``).

    ``steps``: up to two (what to do, the thing itself) pairs, such as
    ("Scan, or go to", "example.org/pay"), side by side with the second part
    large (owner 2026-12-23: the link and the pay code stand out). The first
    caption line is then the heading above them and the others small below."""

    modules: tuple
    caption: tuple = ()
    module_pt: float = 2.0
    steps: tuple = ()

    def __post_init__(self):
        n = len(self.modules) if isinstance(self.modules, tuple) else 0
        if not 21 <= n <= 177 or (n - 17) % 4:
            raise ValueError("A QR code is a square of 21 to 177 modules.")
        for row in self.modules:
            if not isinstance(row, tuple) or len(row) != n:
                raise ValueError("A QR code is a square of modules.")
            if any(type(v) is not bool for v in row):
                raise ValueError("QR modules must be booleans.")
        if not isinstance(self.caption, tuple) or any(not isinstance(c, str) for c in self.caption):
            raise ValueError("A QR caption is a tuple of strings.")
        if (
            not isinstance(self.steps, tuple)
            or len(self.steps) > 2
            or any(
                not isinstance(s, tuple) or len(s) != 2 or any(not isinstance(x, str) for x in s)
                for s in self.steps
            )
        ):
            raise ValueError("A QR code's steps are up to two pairs of strings.")
        if type(self.module_pt) not in (int, float) or not 1 <= self.module_pt <= 4:
            raise ValueError("Module size must be 1 to 4 points.")

    @property
    def words(self) -> tuple[str, ...]:
        """Everything printed beside the code, in reading order."""
        return (*self.caption[:1], *(" ".join(s) for s in self.steps), *self.caption[1:])

    @property
    def side(self) -> float:
        """Width and height in points, with the 4-module quiet zone."""
        return (len(self.modules) + 8) * self.module_pt


@dataclass(frozen=True)
class LogoBlock:
    """The association's logo as a picture at the top of a document (D126):
    raw RGB pixels (``width_px`` x ``height_px`` x 3 bytes) and, optionally,
    one alpha byte per pixel. It comes from ``community.branding.logo_pixels``
    (decoded and re-saved by Pillow), never from file bytes, so nothing but
    numbers reaches the PDF. Printed ``height_pt`` points high."""

    width_px: int
    height_px: int
    rgb: bytes
    alpha: bytes | None = None
    height_pt: float = 40.0

    def __post_init__(self):
        if type(self.width_px) is not int or type(self.height_px) is not int:
            raise ValueError("A logo's size is whole pixels.")
        if not (1 <= self.width_px <= 1024 and 1 <= self.height_px <= 1024):
            raise ValueError("A logo is 1 to 1024 pixels each way.")
        if not isinstance(self.rgb, bytes) or len(self.rgb) != self.width_px * self.height_px * 3:
            raise ValueError("A logo's pixels are RGB bytes.")
        if self.alpha is not None and (
            not isinstance(self.alpha, bytes) or len(self.alpha) != self.width_px * self.height_px
        ):
            raise ValueError("A logo's alpha is one byte per pixel.")
        if type(self.height_pt) not in (int, float) or not 8 <= self.height_pt <= 120:
            raise ValueError("A logo is 8 to 120 points high.")

    @property
    def width_pt(self) -> float:
        return min(self.height_pt * self.width_px / self.height_px, 260.0)


@dataclass(frozen=True)
class SignatureBox:
    """A place for a signature in flowing text (D-ESIGN-ART): ``height`` points
    high and ``width`` wide at the left margin, a hairline at its foot. With
    ``logo`` (a ``LogoBlock`` from ``documents.signature_art``) the picture is
    drawn in it, fitted and resting on the line (the certificate page);
    without, the box is left empty and ``render_with_spots`` says where it
    landed, so the signature is stamped there later (a letter sent for
    signature). ``key`` names the spot; ``line`` False leaves out the rule."""

    key: int = 0
    logo: LogoBlock | None = None
    width: float = 200.0
    height: float = 40.0
    line: bool = True

    def __post_init__(self):
        if type(self.key) is not int or not 0 <= self.key <= 999:
            raise ValueError("A signature spot's key is a small whole number.")
        if self.logo is not None and not isinstance(self.logo, LogoBlock):
            raise TypeError("A signature picture is a LogoBlock.")
        for name, low, high in (("width", 40, 400), ("height", 16, 120)):
            v = getattr(self, name)
            if type(v) not in (int, float) or not low <= v <= high:
                raise ValueError(f"A signature box's {name} is {low} to {high} points.")


def signature_picture(width_px: int, height_px: int, rgb: bytes, alpha: bytes, height_pt: float):
    """A signature picture (D-ESIGN-ART) in the same pixel block as the logo,
    so the one picture path draws both; made only by
    ``documents.signature_art.logo_block`` from a PNG Pillow decoded."""
    return LogoBlock(width_px, height_px, rgb, alpha, height_pt)


@dataclass(frozen=True)
class SignatureCell:
    """One signer's block for a ``signatures`` paragraph: the empty box for
    the signature, then the name (bold) and a smaller line under it (the
    office). Owner 2026-12-21: signatures run across the page. ``stamp``
    leaves a small line free under the signature, inside the cell's spot,
    for "Digitally signed ..." (D-ONE-SHEET). ``written``: typed words that
    stand on the line instead of a pen's (the emergency sheet), one line of
    ``WRITTEN_LARGE`` or at most two of ``WRITTEN_SIZE``."""

    box: SignatureBox
    name: str
    line: str = ""
    stamp: bool = False
    written: str = ""

    def __post_init__(self):
        if not isinstance(self.box, SignatureBox):
            raise TypeError("A signature cell takes a SignatureBox.")
        if self.box.logo is not None:
            raise ValueError("A signature cell's box is empty: its picture is stamped later.")


@dataclass(frozen=True)
class SignatureRow:
    """One row of signature blocks, laid out by ``_lines``: each cell
    ``width`` points wide with ``gutter`` between, the names and lines
    already wrapped to the cell."""

    cells: tuple
    width: float
    gutter: float
    names: tuple
    lines: tuple

    @property
    def box_height(self) -> float:
        return max(c.box.height for c in self.cells)

    @property
    def stamp_height(self) -> float:
        return SIG_STAMP_H if any(c.stamp for c in self.cells) else 0.0

    @property
    def height(self) -> float:
        text = max(
            len(n) * LEADING + len(t) * _SIG_SMALL_LEAD
            for n, t in zip(self.names, self.lines, strict=True)
        )
        return self.box_height + self.stamp_height + 4 + text + _SIG_ROW_SPACE


WRITTEN_SIZE, WRITTEN_LEAD, WRITTEN_LARGE = 8.5, 9.0, 10.0
_SIG_SMALL_LEAD, _SIG_ROW_SPACE, _SIG_GUTTER = 11.0, 12.0, 24.0
SIG_STAMP_H = 10.0  # the line under a signature that says when it was signed


def _signature_rows(cells: list, width: float) -> list:
    """Signature blocks as many to a row as fit (at least one), wrapping to
    the next row in order; a lone signer stays at the left margin."""
    if not cells:
        return []
    cell_w = max(c.box.width for c in cells)
    per_row = max(1, int((width + _SIG_GUTTER) // (cell_w + _SIG_GUTTER)))
    rows = []
    for i in range(0, len(cells), per_row):
        chunk = tuple(cells[i : i + per_row])
        rows.append(
            SignatureRow(
                cells=chunk,
                width=cell_w,
                gutter=_SIG_GUTTER,
                names=tuple(tuple(wrap_text(c.name, SIZE, cell_w, bold=True)) for c in chunk),
                lines=tuple(
                    tuple(wrap_text(c.line, SIZE - 2, cell_w)) if c.line else () for c in chunk
                ),
            )
        )
    return rows


def _signature_row_ops(row: SignatureRow, margin: float, top: float) -> list:
    ops: list[str] = []
    for i, cell in enumerate(row.cells):
        x = margin + i * (row.width + row.gutter)
        bottom = top - row.box_height - 2
        ops += _signature_box_ops(cell.box, x, bottom, None)
        size = WRITTEN_SIZE
        if text_width(cell.written, WRITTEN_LARGE) <= cell.box.width:
            size = WRITTEN_LARGE  # on one line: as large as it can stand there
        written = wrap_text(cell.written, size, cell.box.width) if cell.written else []
        for n, text in enumerate(reversed(written[:2])):
            ops += [
                "BT",
                f"{_num(x)} {_num(bottom + 2.5 + n * WRITTEN_LEAD)} Td",
                f"/F1 {_num(size)} Tf",
                f"({_escape(text)}) Tj",
                "ET",
            ]
        y = bottom - 2 - row.stamp_height
        for text in row.names[i]:
            y -= LEADING
            ops += [
                "BT",
                f"{_num(x)} {_num(y)} Td",
                f"/F2 {_num(SIZE)} Tf",
                f"({_escape(text)}) Tj",
                "ET",
            ]
        for text in row.lines[i]:
            y -= _SIG_SMALL_LEAD
            ops += [
                "BT",
                f"{_num(x)} {_num(y)} Td",
                f"/F1 {_num(SIZE - 2)} Tf",
                f"({_escape(text)}) Tj",
                "ET",
            ]
    return ops


def fit_box(logo: LogoBlock, width: float, height: float) -> tuple[float, float]:
    """The picture's printed size inside width x height, keeping its shape."""
    scale = min(width / logo.width_px, height / logo.height_px)
    return logo.width_px * scale, logo.height_px * scale


_VECTOR_OPS = {
    "q": 0, "Q": 0, "cm": 6, "rg": 3, "RG": 3, "w": 1, "J": 1, "j": 1, "M": 1,
    "m": 2, "l": 2, "c": 6, "h": 0, "f": 0, "f*": 0, "S": 0, "B": 0, "B*": 0, "gs": 2,
}  # fmt: skip


def _finite(value) -> bool:
    return type(value) in (int, float) and value == value and abs(value) < 1e9


@dataclass(frozen=True)
class VectorLogo:
    """The association's SVG logo as drawing steps (``core.pdf_svg``): each a
    tuple of an operator from a fixed list and real numbers, or ("text",
    bold, size, x, y, anchor, words) whose words are escaped like any other
    text. ``view`` is the SVG's viewBox (x, y, width, height). Nothing but
    numbers and escaped text reaches the PDF."""

    view: tuple
    steps: tuple

    def __post_init__(self):
        if len(self.view) != 4 or not all(_finite(v) for v in self.view):
            raise ValueError("A vector logo's view is four numbers.")
        if self.view[2] <= 0 or self.view[3] <= 0:
            raise ValueError("A vector logo has a size.")
        depth = 0
        for step in self.steps:
            if not isinstance(step, tuple) or not step:
                raise ValueError("A vector logo's steps are tuples.")
            op, args = step[0], step[1:]
            if op == "text":
                ok = (
                    len(args) == 6
                    and type(args[0]) is bool
                    and all(_finite(v) for v in args[1:5])
                    and isinstance(args[5], str)
                )
                if not ok:
                    raise ValueError("A vector logo's text step is malformed.")
                continue
            if op not in _VECTOR_OPS or len(args) != _VECTOR_OPS[op]:
                raise ValueError(f"Unknown vector logo step {op!r}.")
            if not all(_finite(v) for v in args):
                raise ValueError("A vector logo's steps take real numbers.")
            if op == "gs" and not all(0 <= v <= 1 for v in args):
                raise ValueError("Opacity is 0 to 1.")
            depth += {"q": 1, "Q": -1}.get(op, 0)
            if depth < 0:
                raise ValueError("A vector logo's steps are unbalanced.")
        if depth:
            raise ValueError("A vector logo's steps are unbalanced.")


# The letterhead (0.52.0): the logo about 14 mm high, left of the association's
# name on one line and vertically centred on it; no logo, just the name.
LETTERHEAD_PT = 11 / 25.4 * 72  # 11 mm (14 mm before D180)
LETTERHEAD_NAME_PT = 14
_LOGO_GAP = 10
_LOGO_MAX_W = 160.0
_CAP_HEIGHT = 0.718  # Helvetica-Bold's capital height, as a share of the size


# The "Go paperless" box (owner 2026-12-23: "leverage the white space but not
# fill it"). Its code is 0.6 inch wide, the least that scans from a letter's
# print with a phone; one with many squares is drawn larger, never finer.
PAPERLESS_TITLE = "Go paperless"
PAPERLESS_TOP = 134.0  # points from the page's top: level with the recipient
PAPERLESS_MAX_W = 215.0  # stays about an inch right of the address zone
_PAPERLESS_CODE = 0.6 * 72
_PAPERLESS_MODULE = 1.3
_PAPERLESS_TITLE_PT, _PAPERLESS_PT = 13, 8.5


@dataclass(frozen=True)
class PaperlessBox:
    """A QR code (``modules``: validated booleans) beside "Go paperless" and
    what to do without a phone: ``lead`` ("Scan, or write to") and ``where``."""

    modules: tuple
    lead: str
    where: str

    def __post_init__(self):
        QrBlock(self.modules, module_pt=self.module_pt)  # validates the matrix
        if not isinstance(self.lead, str) or not isinstance(self.where, str):
            raise TypeError("A paperless box's words are strings.")

    @property
    def module_pt(self) -> float:
        return max(_PAPERLESS_CODE / max(len(self.modules), 1), _PAPERLESS_MODULE)

    @property
    def side(self) -> float:
        """The code with its quiet zone."""
        return (len(self.modules) + 8) * self.module_pt

    def words(self) -> tuple[tuple[str, float, str, float], ...]:
        """(font, size, text, baseline below the first one's top)."""
        return (
            ("/F2", _PAPERLESS_TITLE_PT, PAPERLESS_TITLE, 10),
            ("/F1", _PAPERLESS_PT, self.lead, 23),
            ("/F1", _PAPERLESS_PT, self.where, 33.5),
        )

    @property
    def width(self) -> float:
        text = max(drawn_width(t, size, font == "/F2") for font, size, t, _y in self.words())
        return 2 + self.side + 4 + text + 10

    @property
    def height(self) -> float:
        return self.side + 2


def _paperless_ops(box: PaperlessBox, right: float, top: float) -> list[str]:
    """The box with its top-right corner at (right, top): a thin rule, no fill."""
    left = right - box.width
    rect = f"{_num(left)} {_num(top - box.height)} {_num(box.width)} {_num(box.height)} re"
    ops = ["q", "0 G", "1 w", rect, "S", "Q"]
    ops += _qr_symbol_ops(box.modules, box.module_pt, left + 2, top - 1, "0 g")
    x = left + 2 + box.side + 4
    first = top - (box.height - 36) / 2
    for font, size, text, down in box.words():
        ops += ["BT", f"{font} {_num(size)} Tf", f"{_num(x)} {_num(first - down)} Td"]
        ops += [f"({_escape(text)}) Tj", "ET"]
    return ops


@dataclass(frozen=True)
class Letterhead:
    """What ``letterhead()`` returns as the payload of a "letterhead"
    paragraph (or ``PlacedLetterhead`` item): the name (escaped when drawn),
    the logo if there is one (vector or pixels) and its height."""

    name: str
    logo: LogoBlock | VectorLogo | None = None
    height_pt: float = LETTERHEAD_PT
    name_pt: float = LETTERHEAD_NAME_PT
    # The house style (0.58.0): the association's contact lines print in the
    # footer of every page the letterhead heads (escaped when drawn).
    footer: tuple = ()
    # A letter for a double-window envelope (``letter_opening``): the
    # letterhead sits in the upper window, its top-left corner ``place``
    # (x, top) points from the page's bottom-left, with ``under`` (the return
    # address) in small type below it; it then takes no room in the flow.
    place: tuple | None = None
    under: tuple = ()
    # The first page a print-and-mail service puts the addresses on
    # (D-ONE-SHEET): the logo at the right margin with the name beside it,
    # ``lines`` (contact lines, then the date and the like) right-aligned under
    # it, and ``under`` (the return address) at the top left. ``place`` is then
    # the block's top-right corner.
    right: bool = False
    contacts: tuple = ()
    lines: tuple = ()
    # A mailed statement's "Go paperless" box below them (owner 2026-12-23).
    paperless: PaperlessBox | None = None
    # Printed small at the top of the letter's later pages ("" = nothing).
    later: str = ""
    # A later page of the same letter (the printed invitation's page 2): its
    # pages are numbered with the letter's, not as a new document.
    continues: bool = False

    def __post_init__(self):
        if not isinstance(self.name, str):
            raise TypeError("A letterhead's name is a string.")
        if self.paperless is not None and not isinstance(self.paperless, PaperlessBox):
            raise TypeError("A letterhead's paperless box is a PaperlessBox.")
        if self.logo is not None and not isinstance(self.logo, (LogoBlock, VectorLogo)):
            raise TypeError("A letterhead's logo is a LogoBlock or a VectorLogo.")
        _number(self.height_pt, 8, 120, "Letterhead height")
        _number(self.name_pt, 6, 36, "Letterhead name size")
        for lines in (self.footer, self.under, self.contacts, self.lines):
            if not isinstance(lines, tuple) or any(not isinstance(x, str) for x in lines):
                raise TypeError("A letterhead's footer and return lines are tuples of strings.")
        if self.place is not None:
            if not isinstance(self.place, tuple) or len(self.place) != 2:
                raise TypeError("A letterhead's place is (x, top).")
            _number(self.place[0], 0, PAGE_W, "x")
            _number(self.place[1], 0, PAGE_H, "top")

    def logo_size(self) -> tuple[float, float]:
        """(width, height) the logo is drawn at: ``height_pt`` high unless that
        would make it wider than ``_LOGO_MAX_W``; (0, 0) without a logo."""
        if self.logo is None:
            return 0.0, 0.0
        if isinstance(self.logo, VectorLogo):
            w, h = self.logo.view[2], self.logo.view[3]
        else:
            w, h = self.logo.width_px, self.logo.height_px
        scale = min(self.height_pt / h, _LOGO_MAX_W / w)
        return w * scale, h * scale

    @property
    def height(self) -> float:
        """The block's height: the logo's, or the name's line without one."""
        if self.logo is None:
            return round(self.name_pt * 1.35, 2)
        return self.height_pt


def house_lines() -> tuple[str, list[str]]:
    """(name, contact lines) from Letters and certificates: the first
    letterhead line (else the legal name, else the site name) and the lines
    after it (address, telephone, email)."""
    from django.conf import settings

    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    lines = [x.strip() for x in (profile.letterhead or "").splitlines() if x.strip()]
    name = lines[0] if lines else (profile.legal_name or settings.SITE_NAME)
    return _HOUSE_NAME.get() or name, lines[1:]


def legal_name_note(profile=None) -> str:
    """The note on Letters and certificates and the setup wizard (0.89.0)
    when the letterhead's first line is not the legal name: legal documents
    head every page with the legal name (``house_name``)."""
    from community.models import CommunityProfile

    profile = profile or CommunityProfile.get()
    legal = " ".join((profile.legal_name or "").split())
    lines = [x.strip() for x in (profile.letterhead or "").splitlines() if x.strip()]
    if not legal or not lines or " ".join(lines[0].split()) == legal:
        return ""
    return f"Legal documents such as resale certificates use the legal name: {legal}."


_HOUSE_NAME: contextvars.ContextVar = contextvars.ContextVar("pdf_house_name", default=None)


@contextlib.contextmanager
def house_name(name: str):
    """Head every letterhead made inside this block with ``name`` instead of
    the letterhead's first line (0.89.0: a legal document, such as the
    resale certificate and the statements attached to it, names the
    association by its legal name on every page; the footer's contact lines
    are unchanged)."""
    token = _HOUSE_NAME.set((name or "").strip() or None)
    try:
        yield
    finally:
        _HOUSE_NAME.reset(token)


def letterhead(
    name: str | None = None,
    *,
    height_pt: float = LETTERHEAD_PT,
    name_pt: float = LETTERHEAD_NAME_PT,
    footer=None,
    continues: bool = False,
):
    """The one letterhead every PDF starts with: [("letterhead", Letterhead)].

    House style (0.58.0): the logo and the name on one line at the top, the
    association's contact lines (Letters and certificates) in the footer of
    every page it heads, with "Page x of n" when that document runs to more
    than one page. ``name`` defaults to the letterhead's first line;
    ``footer`` to its other lines. ``continues``: a later page of the same
    letter, numbered with it.

    The logo comes from ``community.branding.pdf_logo()`` (D126's sanitising
    rules): an SVG logo as vector drawing steps, any other as its stored
    full-resolution pixels (scaled down only, never up). A logo that already
    contains the name prints without the name beside it; no logo, the name only."""
    from community import branding

    found = branding.pdf_logo()
    logo = None
    show_name = True
    if found is not None:
        kind, payload, includes_name = found
        if kind == "svg":
            from core import pdf_svg

            try:
                view, steps = pdf_svg.svg_steps(payload)
                logo = VectorLogo(view, steps) if steps else None
            except ValueError:
                logo = None
            if logo is None:
                raster = branding.logo_pixels(max_px=1024)
                payload = raster
                kind = "png" if raster else ""
        if kind == "png" and payload is not None:
            width, height, rgb, alpha = payload
            if set(alpha) == {255}:
                alpha = None  # fully opaque: no alpha channel needed
            logo = LogoBlock(width, height, rgb, alpha, min(max(height_pt, 8), 120))
        show_name = logo is None or not includes_name
    if name is None or footer is None:
        head_name, house_footer = house_lines()
        name = head_name if name is None else name
        footer = house_footer if footer is None else footer
    # footer=False: a document with a footer of its own (signed copies).
    footer = () if footer is False else tuple(x for x in map(str, footer) if x.strip()) or (name,)
    block = Letterhead(
        name if show_name else "", logo, height_pt, name_pt, footer, continues=continues
    )
    return [("letterhead", block)]


def _fit_name(block: Letterhead, width: float) -> tuple[str, float]:
    """The name and the size it prints at: shrunk to fit beside the logo, down
    to 9 points, then cut."""
    name = safe_text(block.name)
    size = block.name_pt
    while size > 9 and text_width(name, size, True) > width:
        size -= 0.5
    return fit_text(name, size, width, True), size


def _vector_ops(logo: VectorLogo, x: float, bottom: float, w: float, h: float) -> list[str]:
    vx, vy, vw, _vh = logo.view
    s = w / vw
    ops = ["q", f"{_vnum(s)} 0 0 {_vnum(-s)} {_num(x - vx * s)} {_num(bottom + h + vy * s)} cm"]
    for step in logo.steps:
        op, args = step[0], step[1:]
        if op == "text":
            bold, size, tx, ty, anchor, words = args
            words = safe_text(words)
            tx -= text_width(words, size, bold) * anchor
            ops += ["BT", f"{'/F2' if bold else '/F1'} {_num(size)} Tf"]
            ops += [f"1 0 0 -1 {_num(tx)} {_num(ty)} Tm", f"({_escape(words)}) Tj", "ET"]
        elif op == "gs":
            ops.append(f"/{_alpha_name(*args)} gs")
        else:
            ops.append(" ".join([*(_vnum(v) for v in args), op]))
    return [*ops, "Q"]


def _vnum(x: float) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".") or "0"


def _alpha_name(fill: float, stroke: float) -> str:
    return f"Ga{round(fill * 100)}s{round(stroke * 100)}"


def _letterhead_ops(
    block: Letterhead, x: float, bottom: float, width: float, image: str = "/Im1"
) -> list[str]:
    """The logo at (x, bottom), the name to its right, centred on the logo."""
    lw, lh = block.logo_size()
    ops: list[str] = []
    if isinstance(block.logo, VectorLogo):
        ops += _vector_ops(block.logo, x, bottom + (block.height - lh) / 2, lw, lh)
    elif isinstance(block.logo, LogoBlock):
        y = bottom + (block.height - lh) / 2
        ops += ["q", f"{_num(lw)} 0 0 {_num(lh)} {_num(x)} {_num(y)} cm", f"{image} Do", "Q"]
    if block.name:
        tx = x + (lw + _LOGO_GAP if block.logo is not None else 0)
        name, size = _fit_name(block, max(width - (tx - x), 40))
        base = bottom + block.height / 2 - _CAP_HEIGHT * size / 2
        ops += ["BT", f"/F2 {_num(size)} Tf", f"{_num(tx)} {_num(base)} Td"]
        ops += [f"({_escape(name)}) Tj", "ET"]
    return ops


@dataclass(frozen=True)
class PlacedLetterhead:
    """A ``Letterhead`` at a fixed place (``render_placed``): its bottom-left
    corner at (x, y) points from the page's bottom-left, ``width`` wide."""

    x: float
    y: float
    block: Letterhead
    width: float = PAGE_W - 2 * MARGIN

    def __post_init__(self):
        _real(self.x, "x")
        _real(self.y, "y")
        _real(self.width, "width")
        if not isinstance(self.block, Letterhead):
            raise TypeError("A placed letterhead takes a Letterhead.")


# --- House style for letters (0.58.0) -------------------------------------------------
#
# A mailed letter: the letterhead at the top, the recipient where a #10 window
# envelope shows it (Paper mail's window settings), the date, a bold subject
# line, paragraphs with space between them, the closing and signature, and the
# association's contact lines with page numbers in the footer.

ADDRESS_SIZE, ADDRESS_LEAD = 11, 13
# A letterhead line that is not part of the postal address (email, web, telephone).
_CONTACT_LINE = re.compile(r"@|https?:|www\.|\d{3}[)\s.-]*\d{3}[\s.-]\d{4}", re.I)
WINDOW_H = 1.125 * 72  # a #10 window's height: the letter goes on below it
WINDOW_W = 4.4 * 72  # from the address's left edge to past the window's right edge
_RETURN_SIZE, _RETURN_LEAD = 8.5, 10
# Where the recipient block may sit (points). Wider than Paper mail's own
# limits (left 0.25-4.50 in, top 0.50-5.00 in) so that every position the
# settings allow renders; the block narrows to stay a quarter inch inside the
# right edge (BUG-002, 0.58.0 review).
ADDRESS_LEFT_MIN, ADDRESS_LEFT_MAX = 18.0, PAGE_W - 18 - 72
ADDRESS_TOP_MIN, ADDRESS_TOP_MAX = 36.0, PAGE_H / 2
ADDRESS_W = 3.9 * 72
# The column beside the window (D180): the date, references and the like sit
# to the right of the envelope window instead of below it, so the letter
# itself starts right under the window. Narrower than SIDE_MIN_W (a window
# set far to the right), those lines go below the window as before.
SIDE_MIN_W = 1.6 * 72
SIDE_LEAD = LEADING
_SIDE_GAP = 12
# A plain copy (emailed, downloaded, on the portal): the recipient under the
# letterhead at the left, the side lines at the right of the same lines.
PLAIN_SIDE_LEFT = 4.6 * 72
PLAIN_ADDRESS_W = 3.6 * 72

# The two layouts (D180), chosen by what the copy is for: WINDOW for a letter
# folded into a window envelope (printed here and mailed), PLAIN for every
# copy that is never folded into a window envelope (emailed, downloaded,
# shown on the portal, enclosures, and a print-and-mail service's copy, which
# goes behind the service's own address sheet).
#
# A third (D-ONE-SHEET, owner 2026-12-23: no second sheet for an address):
# STAMPED, a letter whose first page a print-and-mail service puts the
# addresses on. PostGrid prints the return address and the recipient in a zone
# 3.25 x 2.6 inches, half an inch from the left and 0.2 inch from the top, and
# covers what is under it (postgrid.readme.io, "Design Guidelines", US letter
# 8.5 x 11, read 2026-12-23). So the letterhead and the date sit right of the
# zone and the letter starts below it. The portal's own copy prints both
# addresses in the zone, the recipient as near Paper mail's window as the zone
# allows (``window_in_zone``), so the same page can be printed and mailed by hand;
# ``comms.postgrid`` takes them out of the copy it sends.
WINDOW, PLAIN, STAMPED = "window", "plain", "stamped"
ZONE_RIGHT = 3.75 * 72 + 4  # nothing of ours but the addresses left of this...
ZONE_BOTTOM = 2.85 * 72  # ...and above this (points from the top)
STAMPED_BODY_TOP = 2.95 * 72
HEAD_LEFT = 3.95 * 72  # the letterhead's column
_HEAD_LEAD = 16
# PostGrid prints the return address at 50.4; the portal's own copy lines it up with the
# letter's text (owner 2026-12-28), and it is taken out of the copy PostGrid gets.
_ZONE_LEFT, _RETURN_LEFT, _RETURN_TOP = 50.4, float(HOUSE_MARGIN), 22.0
_STAMP_SIZE, _STAMP_LEAD = 9, 12.75
_STAMP_LEFT_MAX, _STAMP_TOP_MIN, _STAMP_TOP_MAX = 1.25 * 72, 1.7 * 72, 2.3 * 72  # the recipient
STAMPED_NAME_PT, STAMPED_LOGO_PT, STAMPED_LOGO_W = 13, 40, 110
LATER_HEAD_H = 22  # the room a later page's small heading takes


_LAYOUT: contextvars.ContextVar = contextvars.ContextVar("pdf_layout", default=None)


@contextlib.contextmanager
def layout(kind: str):
    """Lay out every letter made inside this block for ``kind`` (D180):
    WINDOW (a window envelope) or PLAIN (emailed, downloaded, portal and
    print-and-mail service copies: no window gap). Outside any block a
    letter is laid out for the window, so a copy that will be mailed is
    never left without its window address."""
    if kind not in (WINDOW, PLAIN, STAMPED):
        raise ValueError("A layout is window, plain or stamped.")
    token = _LAYOUT.set(kind)
    try:
        yield
    finally:
        _LAYOUT.reset(token)


def current_layout() -> str:
    """WINDOW, PLAIN or STAMPED."""
    return _LAYOUT.get() or WINDOW


def plain_layout():
    """``layout(PLAIN)``: for an emailed, downloaded or portal copy."""
    return layout(PLAIN)


def default_layout(kind: str):
    """``layout(kind)`` unless a caller already chose one (Paper mail, a
    print-and-mail service): a generator's own default for its copy."""
    if _LAYOUT.get() is not None:
        return contextlib.nullcontext()
    return layout(kind)


@dataclass(frozen=True)
class AddressBlock:
    """The recipient's name and address: at the envelope window (``mode``
    WINDOW: ``left`` points from the page's left edge, ``top`` points from
    its top edge, where the first line's cap height starts; what follows
    starts below the window) or under the letterhead at the margin
    (PLAIN). ``side`` lines (wrapped, ``**bold**`` allowed) print in a
    column at ``side_left`` from the block's top. Lines are escaped when
    drawn and cut to the width."""

    lines: tuple
    left: float = 72.0
    top: float = 2.13 * 72
    width: float = 3.9 * 72
    side: tuple = ()
    side_left: float = 0.0
    mode: str = WINDOW
    zone_h: float = WINDOW_H
    size: float = ADDRESS_SIZE

    def __post_init__(self):
        for lines in (self.lines, self.side):
            if not isinstance(lines, tuple) or any(not isinstance(x, str) for x in lines):
                raise TypeError("An address is a tuple of lines.")
        if len(self.lines) > 6:
            raise ValueError("An address is at most six lines.")
        if len(self.side) > 14:
            raise ValueError("At most fourteen lines beside the address.")
        if self.mode not in (WINDOW, PLAIN):
            raise ValueError("An address block is window or plain.")
        _number(self.left, ADDRESS_LEFT_MIN, ADDRESS_LEFT_MAX, "Address left")
        _number(self.top, ADDRESS_TOP_MIN, ADDRESS_TOP_MAX, "Address top")
        _number(self.width, 72, PAGE_W - 18 - self.left, "Address width")
        if self.side_left:
            _number(self.side_left, 72, PAGE_W - 72, "Side column")
        _number(self.zone_h, 0, PAGE_H / 2, "Window height")
        _number(self.size, SMALL_MIN, ADDRESS_SIZE, "Address size")

    @property
    def box_height(self) -> float:
        lines_h = len(self.lines) * ADDRESS_LEAD
        side_h = len(self.side) * SIDE_LEAD
        if self.mode == PLAIN:
            return max(lines_h, side_h) + 6
        return max(lines_h, self.zone_h, side_h) + 4


def _address_ops(block: AddressBlock, top: float, margin: float = HOUSE_MARGIN) -> list[str]:
    ops: list[str] = []
    x = margin if block.mode == PLAIN else block.left
    y = top - ADDRESS_SIZE
    for line in block.lines:
        text = fit_text(line, block.size, block.width)
        if text:
            ops += ["BT", f"/F1 {_num(block.size)} Tf", f"{_num(x)} {_num(y)} Td"]
            ops += [f"({_escape(text)}) Tj", "ET"]
        y -= ADDRESS_LEAD
    y = top - SIZE
    for line in block.side:
        if line:
            ops += _text_ops("normal", line, block.side_left, y)
        y -= SIDE_LEAD
    return ops


def _right_text(text: str, right: float, y: float, size: float) -> list[str]:
    """One line ending at ``right``, ``**bold**`` spans allowed."""
    # A space between two parts counts (``text_width`` drops one at an end).
    width = sum(
        text_width(f"{part}|", size, bold) - text_width("|", size, bold)
        for bold, part in _segments(text)
    )
    ops = ["BT", f"{_num(right - width)} {_num(y)} Td"]
    for bold, part in _segments(text):
        ops += [f"{'/F2' if bold else '/F1'} {_num(size)} Tf", f"({_escape(part)}) Tj"]
    return [*ops, "ET"]


def _right_name(block: Letterhead) -> tuple[list[str], float]:
    """The association's name beside the logo at the right, and its size: one
    line, or two of about the same length; smaller (down to 8 points) before
    any of it is cut."""
    logo_w = block.logo_size()[0]
    room = PAGE_W - HOUSE_MARGIN - HEAD_LEFT - (logo_w + _LOGO_GAP if logo_w else 0)
    name, size = safe_text(block.name).replace("**", ""), block.name_pt
    if not name:
        return [], size
    words = name.split(" ")
    if len(words) < 3 and text_width(name, size, True) <= room:
        return [name], size
    pairs = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))]
    best = min(pairs or [(name,)], key=lambda two: max(text_width(x, size, True) for x in two))
    while size > 8 and max(text_width(x, size, True) for x in best) > room:
        size -= 0.5
    return [fit_text(x, size, room, True) for x in best], size


def _right_head_height(block: Letterhead) -> float:
    """From the top of a right-hand letterhead to the foot of its last line."""
    h = max(block.height_pt, len(_right_name(block)[0]) * _HEAD_LEAD)
    if block.contacts:
        h += 4 + len(block.contacts) * _RETURN_LEAD
    if block.lines:
        h += 10 + len(block.lines) * SIDE_LEAD
    if block.paperless is not None:
        h = _paperless_top(h) + block.paperless.height
    return h


def _paperless_top(above: float) -> float:
    """Where the "Go paperless" box starts, from the top of a letterhead whose
    lines end ``above``: level with the recipient, white space between."""
    return max(PAPERLESS_TOP - TOP_EDGE, above + 10)


def _right_letterhead_ops(block: Letterhead, image: str) -> list[str]:
    right, top = block.place
    lw, _lh = block.logo_size()
    ops: list[str] = []
    if block.logo is not None:
        bare = dataclasses.replace(block, name="", place=None, right=False)
        ops += _letterhead_ops(bare, right - lw, top - block.height_pt, lw, image)
    names, name_pt = _right_name(block)
    head_h = max(block.height_pt, len(names) * _HEAD_LEAD)
    tx = right - (lw + _LOGO_GAP if lw else 0)
    y = top - head_h / 2 + len(names) * _HEAD_LEAD / 2 - _HEAD_LEAD * 0.75
    for name in names:
        ops += _right_text(f"**{name}**", tx, y, name_pt)
        y -= _HEAD_LEAD
    y = top - head_h
    if block.contacts:
        y -= 4
        for line in block.contacts:
            y -= _RETURN_LEAD
            text = fit_text(line, _RETURN_SIZE, right - HEAD_LEFT)
            ops += _right_text(text.replace("**", ""), right, y, _RETURN_SIZE)
    if block.lines:
        y -= 10
        for line in block.lines:
            y -= SIDE_LEAD
            ops += _right_text(line, right, y + 3, SIZE)
    if block.paperless is not None:
        ops += _paperless_ops(block.paperless, right, top - _paperless_top(top - y))
    x, y = _RETURN_LEFT, PAGE_H - _RETURN_TOP - _STAMP_SIZE
    for line in block.under:
        text = fit_text(line, _STAMP_SIZE, ZONE_RIGHT - x)
        ops += ["BT", f"/F1 {_STAMP_SIZE} Tf", f"{_num(x)} {_num(y)} Td"]
        ops += [f"({_escape(text)}) Tj", "ET"]
        y -= _STAMP_LEAD
    return ops


def _placed_letterhead_ops(block: Letterhead, image: str) -> list[str]:
    """A letterhead in the upper window of a double-window envelope, with
    the return address below it; or at the right (D-ONE-SHEET)."""
    if block.right:
        return _right_letterhead_ops(block, image)
    x, top = block.place
    width = 3.4 * 72
    ops = _letterhead_ops(block, x, top - block.height, width, image)
    y = top - block.height - _RETURN_SIZE - 2
    for line in block.under:
        ops += ["BT", f"/F1 {_RETURN_SIZE} Tf", f"{_num(x)} {_num(y)} Td"]
        ops += [f"({_escape(fit_text(line, _RETURN_SIZE, width))}) Tj", "ET"]
        y -= _RETURN_LEAD
    return ops


def _envelope_window() -> dict:
    """Where Paper mail's settings put the window (comms.services)."""
    from comms.services import address_window

    return address_window()


_WINDOW_RECIPIENT: contextvars.ContextVar = contextvars.ContextVar("window_recipient", default=None)


@contextlib.contextmanager
def window_recipient(lines):
    """Print ``lines`` (names and postal address) at the envelope window of
    every letter made inside this block, instead of the address its generator
    chose (0.71.0: a document sent by mail goes to each postal address of its
    people, one letter each, and the window must show that letter's address)."""
    token = _WINDOW_RECIPIENT.set(tuple(lines))
    try:
        yield
    finally:
        _WINDOW_RECIPIENT.reset(token)


def _wrap_side(side, width: float) -> tuple:
    out: list[str] = []
    for line in side:
        text = str(line or "").strip()
        if text:
            out += _wrap_measured(text, SIZE, width)
    return tuple(out)


def address_block(lines, *, side=()) -> list:
    """[("address", AddressBlock)]: the recipient, laid out for the copy
    being made (``layout``, D180). For the window (the default): at the
    position the board set on Paper mail (single window by default: 1 inch
    from the left, 2.13 inches from the top). A plain copy: under the
    letterhead. ``side``: short
    lines (date, account, reference; ``**bold**`` allowed) printed beside
    the window, or below it when the window leaves no room. Blank lines are
    dropped; at most six. Inside ``window_recipient`` the lines given there
    are printed instead."""
    override = _WINDOW_RECIPIENT.get()
    if override is not None:
        lines = override
    clean = tuple(" ".join(str(x).split()) for x in lines if str(x or "").strip())[:6]
    kind = current_layout()
    right = PAGE_W - HOUSE_MARGIN
    if kind == STAMPED:
        return [("address", _stamped_address(clean, STAMPED_BODY_TOP))]
    if kind == PLAIN:
        wrapped = _wrap_side(side, right - PLAIN_SIDE_LEFT)
        block = AddressBlock(
            clean, HOUSE_MARGIN, ADDRESS_TOP_MIN, PLAIN_ADDRESS_W,
            wrapped, PLAIN_SIDE_LEFT if wrapped else 0.0, PLAIN, 0.0,
        )  # fmt: skip
        return [("address", block)]
    window = _envelope_window()
    left = _clamped(window["left"], ADDRESS_LEFT_MIN, ADDRESS_LEFT_MAX, "left")
    top = _clamped(window["top"], ADDRESS_TOP_MIN, ADDRESS_TOP_MAX, "top")
    width = min(ADDRESS_W, PAGE_W - 18 - left)
    sx = left + WINDOW_W
    if side and right - sx >= SIDE_MIN_W:
        wrapped = _wrap_side(side, right - sx)
        return [("address", AddressBlock(clean, left, top, width, wrapped, sx))]
    out: list = [("address", AddressBlock(clean, left, top, width))]
    return out + [("normal", str(x)) for x in side if str(x or "").strip()]


def _stamped_address(lines: tuple, body_top: float) -> AddressBlock:
    """The recipient inside the zone a print-and-mail service covers: at Paper
    mail's window when that is inside the zone, in smaller type or on more
    lines rather than cut (six lines at most: past that the last line that
    didn't fit is cut). The letter goes on at ``body_top``."""
    return _stamped_fit(lines, body_top)[0]


def _stamped_fit(lines: tuple, body_top: float) -> tuple[AddressBlock, bool]:
    """``_stamped_address``, and whether a line of it is cut."""
    window = _envelope_window()
    left = min(max(float(window["left"]), _ZONE_LEFT), _STAMP_LEFT_MAX)
    width = ZONE_RIGHT - 4 - left
    size = float(ADDRESS_SIZE)
    while size > SMALL_MIN + 1 and any(text_width(x, size) > width for x in lines):
        size -= 0.5
    wrapped, spare = [], 6 - len(lines)
    for x in lines:
        parts = wrap_text(x, size, width)
        room = min(len(parts) - 1, spare)
        spare -= room
        wrapped += [*parts[:room], " ".join(parts[room:])]
    words = [word for x in lines for word in x.split()]  # one too long is cut when wrapped
    cut = any(text_width(x, size) > width for x in (*wrapped, *words))
    top = min(max(float(window["top"]), _STAMP_TOP_MIN), _STAMP_TOP_MAX)
    top = min(top, ZONE_BOTTOM - len(wrapped) * ADDRESS_LEAD)
    zone_h = max(body_top - top - 4, 0)
    return AddressBlock(tuple(wrapped), left, top, width, zone_h=zone_h, size=size), cut


def _stamped_returns(block: Letterhead) -> tuple[str, ...]:
    """The return address at the top left of a STAMPED letter."""
    from comms import print_mail

    sender = print_mail.sender_address()
    if sender is not None:
        street = [x for x in (sender.line1, sender.line2) if x]
        lines = (sender.name, *street, f"{sender.city}, {sender.state} {sender.zip}")
    else:  # one the portal can't read as a US address: as it is written
        rest = [x for x in block.footer if x != block.name and not _CONTACT_LINE.search(x)]
        lines = (block.name, *rest)
    return lines[:4]


def stamped_return_lines() -> tuple[str, ...]:
    """The same lines, for the check of a finished letter (``core.pdf_check``)."""
    return _stamped_returns(letterhead()[0][1])


def _stamped_top(block: Letterhead, *, above, recipient, side, paperless=None) -> list:
    """The first page a service prints the addresses on (STAMPED)."""
    contacts = tuple(x for x in block.footer if x != block.name and _CONTACT_LINE.search(x))
    logo_h = STAMPED_LOGO_PT
    if block.logo is not None:  # a wide logo leaves room for the name
        wide = dataclasses.replace(block, height_pt=logo_h).logo_size()[0]
        logo_h = max(logo_h * min(1, STAMPED_LOGO_W / wide), 8)
    head = Letterhead(
        block.name,
        block.logo,
        logo_h,
        STAMPED_NAME_PT,
        ("",),  # page numbers only: the return address is at the top already
        (PAGE_W - HOUSE_MARGIN, PAGE_H - TOP_EDGE + 2),
        _stamped_returns(block),
        right=True,
        contacts=contacts[:3],
        lines=_wrap_side(side, PAGE_W - HOUSE_MARGIN - HEAD_LEFT),
        paperless=paperless,
        later=block.later,
    )
    top = max(STAMPED_BODY_TOP, TOP_EDGE + _right_head_height(head) + 10)
    override = _WINDOW_RECIPIENT.get()
    lines = override if override is not None else recipient
    clean = tuple(" ".join(str(x).split()) for x in lines if str(x or "").strip())[:6]
    return [("letterhead", head), ("address", _stamped_address(clean, top)), *above]


def address_cut(recipient) -> bool:
    """Whether the recipient is too long to show whole on a STAMPED letter."""
    lines = tuple(" ".join(str(x).split()) for x in recipient if str(x or "").strip())[:6]
    return _stamped_fit(lines, STAMPED_BODY_TOP)[1]


def window_in_zone(recipient=()) -> bool:
    """Whether Paper mail's envelope window shows the recipient where the
    STAMPED layout prints it (a letter printed and mailed by hand). One of many
    lines is printed higher than the window to stay in the zone (#537)."""
    window = _envelope_window()
    left, top = float(window["left"]), float(window["top"])
    lines = tuple(" ".join(str(x).split()) for x in recipient if str(x or "").strip())[:6]
    block = _stamped_address(lines, STAMPED_BODY_TOP)
    return (
        _ZONE_LEFT <= left <= _STAMP_LEFT_MAX
        and _STAMP_TOP_MIN <= top <= _STAMP_TOP_MAX
        and block.top >= top - ADDRESS_LEAD / 2
    )


def _clamped(value, low: float, high: float, what: str) -> float:
    """A window position kept on the page: a value outside what the layout
    supports is moved to the nearest edge with a warning, never an error
    page (BUG-002)."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = low
    if value != value:  # NaN
        value = low
    if not low <= value <= high:
        import logging

        logging.getLogger(__name__).warning("pdf.address_window_clamped", extra={"edge": what})
        value = min(max(value, low), high)
    return value


def long_date(day) -> str:
    """'December 1, 2026'."""
    return f"{day:%B} {day.day}, {day.year}"


def letter_top(
    *,
    recipient,
    above=(),
    side=(),
    name: str | None = None,
    footer=None,
    later: str = "",
    paperless: PaperlessBox | None = None,
) -> list:
    """The top of a mailed or plain document (D180): the letterhead,
    ``above`` (items between the letterhead and the window, such as a
    statement's title), the recipient (``recipient``: name and address
    lines) and the ``side`` lines beside it, laid out for the copy being
    made (``layout``):

    * window, single: letterhead at the top, ``above``, the recipient at
      Paper mail's window, the side lines to the right of the window;
    * window, double: the letterhead and return address in the upper window;
    * stamped: the letterhead and the side lines at the right, both
      addresses in the zone a print-and-mail service prints them in, and
      ``above`` with the rest below it (D-ONE-SHEET), and the small
      ``paperless`` box level with the recipient (drawn in this layout only);
    * plain: letterhead, ``above``, the recipient at the left with the side
      lines at the right, and the document straight after."""
    head = letterhead(name, footer=footer)
    kind = current_layout()
    (_s, block), *_ = head
    if kind == STAMPED:
        block = dataclasses.replace(block, later=later)
        return _stamped_top(block, above=above, recipient=recipient, side=side, paperless=paperless)
    out: list = []
    window = _envelope_window() if kind == WINDOW else {}
    if window.get("double"):
        returns = tuple(
            x
            for x in block.footer
            if x != block.name and not re.search(r"@|https?:|www\.", x, re.I)
        )[:3]
        placed = Letterhead(
            block.name,
            block.logo,
            min(block.height_pt, 28),
            min(block.name_pt, 12),
            block.footer,
            (window["return_left"], PAGE_H - window["return_top"]),
            returns,
        )
        out.append(("letterhead", placed))
    else:
        out += head
    out += list(above)
    return out + address_block(recipient, side=side)


def letter_opening(
    *,
    recipient,
    date,
    subject: str = "",
    salutation: str = "",
    before_subject=(),
    name: str | None = None,
    footer=None,
    later: str = "",
) -> list:
    """The top of a house-style letter: the letterhead, the recipient at the
    envelope window (``recipient``: name and address lines; None for a
    letter that is handed over, not mailed), the date and lines such as
    "CERTIFIED AND REGULAR MAIL" (``before_subject``, bold) beside the
    window (D180), the subject in bold and "Dear ...,". ``later`` is the small
    heading of the letter's later pages. ``date`` is a date or text. Pass user-typed
    text through ``plain`` first."""
    day = date if isinstance(date, str) else long_date(date)
    if recipient is not None:
        side = [day, *(f"**{line}**" for line in before_subject)]
        names = next((str(x) for x in recipient if str(x or "").strip()), "")
        later = later or " | ".join(x for x in (names, day) if x)
        out = letter_top(recipient=recipient, side=side, name=name, footer=footer, later=later)
    else:
        out = [*letterhead(name, footer=footer), ("gap", ""), ("normal", day), ("space", "")]
        for line in before_subject:
            out.append(("normal", f"**{line}**"))
        if before_subject:
            out.append(("space", ""))
    if subject:
        out.append(("subject", subject))
    if salutation:
        out.append(("para", salutation))
    return out


def paragraphs(text_or_list) -> list:
    """Body paragraphs with space between them: a list of paragraphs, or text
    whose paragraphs are separated by a blank line. Line breaks inside a
    paragraph are kept."""
    if isinstance(text_or_list, str):
        import re

        parts = [x.strip() for x in re.split(r"\n\s*\n", text_or_list)]
    else:
        parts = [str(x).strip() for x in text_or_list]
    return [("para", x) for x in parts if x]


def signature_lines() -> list[str]:
    """The signature under a letter (Letters and certificates), else the
    association's name and "Board of Directors"."""
    from django.conf import settings

    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    lines = [x for x in (profile.letter_signature or "").splitlines() if x.strip()]
    return lines or [profile.legal_name or settings.SITE_NAME, "Board of Directors"]


def letter_closing(signature=None, *, closing: str = "Sincerely,") -> list:
    """The closing, room to sign, and the signature lines (default
    ``signature_lines()``)."""
    if signature is None:
        signature = signature_lines()
    out: list = [("normal", closing), ("gap", ""), ("gap", ""), ("gap", "")]
    out += [("normal", line) for line in signature if str(line).strip()]
    if current_layout() == STAMPED:  # never a page with only this on it
        return [("keep", ""), *out, ("keep_end", "")]
    return out


# --- "Prefer to get these by email?" (owner 2026-12-02) ---------------------------------
#
# A mailed letter whose kind could have come by email ends with a small ruled
# box: "Prefer to get these by email? Choose how we contact you at
# <short address>" and a QR code of the full address. One rule decides which
# letters get it: the letter's kind is in PREFER_EMAIL_KINDS (choosing email on
# My profile really replaces that paper, D44) or in POST_ONLY_KINDS (it goes by
# post whatever the owner chose, with the reason). Every mailed generator calls
# ``prefer_email_box(kind)`` (flowed letters) or ``prefer_email_placed`` (Paper
# mail's placed letters); an unknown kind is an error, so a new letter must be
# classified here (core/tests/test_prefer_email_box.py).

PREFER_EMAIL_KINDS = {
    "email_request": "letters asking an owner without an email address for one",
    "statement": "paper statements and the statement the board prints for a home",
    "arc_decision": "ARC decision letters (also emailed as an official notice)",
    "meeting": "Paper mail meeting notices (official notices, email with consent, D44)",
    "budget": "Paper mail budget notices (official notices, email with consent, D44)",
    "letter": "Paper mail letters from the board (Annual Board Letter, the previous owners' "
    "notice after a sale, resolution notices), unless sent certified",
    "voting": "Paper mail voting notices",
    "resolution": "Paper mail resolution notices",
}
POST_ONLY_KINDS = {
    "invitation": "a printed invitation carries the code that activates the account; the "
    "owner has no sign-in yet, so its one QR code is the activation code's (#664)",
    "delinquency_notice": "collection notices stay mailed first-class as the official notice "
    "(D153; the second and final go certified): choosing email adds an emailed copy, it "
    "never replaces the letter",
    "certified_letter": "a letter sent certified and regular mail must go by mail",
    "violation_notice": "the covenant violation notice before any fine or hearing is printed "
    "and mailed whatever the owner chose; there is no emailed version",
    "payment_plan": "an agreement to sign and return; choosing email does not replace it",
    "tax_form": "1099 recipient copies go to vendors, not owners",
    "welcome_after_sale": "the welcome letter after a sale is emailed as an attachment, "
    "never mailed",
    "work_order": "work orders go to vendors",
    "check": "checks on pre-printed stock",
    "combined": "a combined envelope (D-COMBINE) carries its parts' own letters, each "
    "with its own box where that letter has one; the envelope adds none of its own",
}
PREFER_EMAIL_PAD = 6
PREFER_EMAIL_GAP = 12  # space above the box
_PE_SMALL, _PE_BODY = _TEXT["small"][1], SIZE  # the house sizes (9 pt helper, 11 pt address)
PE_TITLE = "Save the association money: get these notices by email"
PE_FEE_TITLE = "Avoid the fee: get statements by email"  # D-PAPERFEE
# Who the box speaks to (``PreferEmailBox.audience``): "" anyone (both
# routes), or a home where nobody has activated an account.
PE_NO_ACCOUNT = "no_account"
PE_AUDIENCES = ("", PE_NO_ACCOUNT)
_PE_TITLE_SIZE = 12.5


@dataclass(frozen=True)
class PreferEmailBox:
    """The email invitation box (owner 2026-12-07: "a very obvious
    encouragement to have people opt-in to email communications to save the
    HOA money"): below the signature of every paper letter that could have
    come by email, a heavy rule round it. It invites and never decides:
    consent stays the owner's own choice, made by signing in (PA UPCA
    electronic notice needs the owner's consent), and nothing says email is
    required. ``address`` is the printed short address and ``modules`` the
    QR code of the full address (validated booleans, or ``()`` for none);
    ``cost`` what one paper letter costs the association ("$1.06"), or ""
    when not known; ``invite`` the printed address where an owner without a
    sign-in enters the code from their invitation letter ("" when printed
    invitations are off: then they ask the board). Drawn in the house fonts
    only.

    ``audience`` fits the box to the home it is mailed to (owner 2026-12-20:
    a nudge must never lead somewhere that can't help): "no_account" when
    nobody at the home has an active account (none is needed: send the board
    your email address, ``contact``; D-NOLOGIN), else "" (sign in and choose
    email, or activate an account first). A "no_account" box has no QR code: the short
    link only signs in."""

    address: str
    modules: tuple = ()
    module_pt: float = 1.5
    cost: str = ""
    invite: str = ""
    # D-PAPERFEE (owner 2026-12-17): on a letter that carries the board's
    # paper fee, the short lines saying so (comms.paper_fee.box_lines), in
    # bold under the title; () on every other letter.
    fee: tuple = ()
    audience: str = ""
    contact: str = ""
    # On a statement's own first page (D-ONE-SHEET): the same words in fewer lines.
    compact: bool = False

    def __post_init__(self):
        if self.audience not in PE_AUDIENCES:
            raise ValueError("Unknown audience for the prefer-email box.")
        for name in ("address", "cost", "invite", "contact"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"The {name} is text.")
        if not isinstance(self.fee, tuple) or not all(isinstance(f, str) for f in self.fee):
            raise TypeError("The fee is a tuple of lines.")
        if self.modules != ():
            QrBlock(self.modules, module_pt=self.module_pt)  # validates the matrix

    def lines(self) -> tuple[tuple[str, float, str, float], ...]:
        """(font, size, text, baseline step) from the top, title first: a long
        contact or portal address goes on to another line, never cut short."""
        room = PAGE_W - 2 * HOUSE_MARGIN - (self.qr_side + 12 if self.modules else 0)
        return tuple(
            (font, size, line, step)
            for font, size, text, step in self._words()
            for line in _wrap_whole(text, size, room, font == "/F2")
        )

    def _words(self) -> tuple[tuple[str, float, str, float], ...]:
        cost = (
            f"Each paper letter costs the association about {self.cost} to print and mail."
            if self.cost
            else "Each paper letter costs the association postage and printing."
        )
        scan = "or scan the code with your phone's camera." if self.modules else ""
        if self.fee:
            out = [("/F2", _PE_TITLE_SIZE, PE_FEE_TITLE, 15)]
            out += [("/F2", _PE_SMALL + 0.5, line, 12.5) for line in self.fee]
            out.append(("/F1", _PE_SMALL, "", 4))
        else:
            out = [("/F2", _PE_TITLE_SIZE, PE_TITLE, 15), ("/F1", _PE_SMALL, cost, 13)]
        if self.compact:
            return (*out, *self._compact_lines())
        if self.audience == PE_NO_ACCOUNT:
            # Nobody at the home has an active account: the board switches them on
            # request, no account needed (D-NOLOGIN), so that comes first.
            out += [
                ("/F1", _PE_SMALL, "No account needed: send your email address to", 12),
                ("/F2", _PE_BODY, self.contact or "a board member", 15),
                ("/F1", _PE_SMALL, "and ask for these by email.", 12),
            ]
            if self.invite:
                out.append(
                    (
                        "/F1",
                        _PE_SMALL,
                        "Or activate your account with your invitation letter's code at "
                        f"{self.invite}.",
                        12,
                    )
                )
            return tuple(out)
        out += [
            ("/F1", _PE_SMALL, "To switch, sign in and choose email notices at", 12),
            ("/F2", _PE_BODY, self.address, 15),
        ]
        if scan:
            out.append(("/F1", _PE_SMALL, scan, 12))
        signup = (
            f"No sign-in yet? Use your invitation letter's code at {self.invite},"
            if self.invite
            else "No sign-in yet? Ask the board for your invitation,"
        )
        out += [
            ("/F1", _PE_SMALL, signup, 12),
            ("/F1", _PE_SMALL, "then choose email notices.", 12),
        ]
        return tuple(out)

    def _compact_lines(self) -> list:
        if self.audience == PE_NO_ACCOUNT:
            who = self.contact or "a board member"
            words = [
                f"No account needed: send your email address to {who} and ask for these by email."
            ]
            if drawn_width(words[0], _PE_SMALL) > PAGE_W - 2 * HOUSE_MARGIN:
                words = [
                    "No account needed: ask for these by email. Send your email address to",
                    f"{who}.",
                ]
            if self.invite:
                words.append(
                    f"Or activate your account with your invitation letter's code at {self.invite}."
                )
        else:
            words = [f"To switch, sign in and choose email notices at {self.address}."]
            words.append(
                f"No sign-in yet? Use your invitation letter's code at {self.invite} first."
                if self.invite
                else "No sign-in yet? Ask the board for your invitation first."
            )
        return [("/F1", _PE_SMALL, line, 11.5) for line in words]

    @property
    def qr_side(self) -> float:
        return (len(self.modules) + 8) * self.module_pt if self.modules else 0.0

    @property
    def height(self) -> float:
        return max(sum(step for *_x, step in self.lines()), self.qr_side) + 2 * PREFER_EMAIL_PAD


@dataclass(frozen=True)
class PlacedPreferEmail:
    """The box on a placed page (Paper mail): its text column's left edge
    ``x``, its top ``top`` (points from the bottom-left) and ``width``."""

    x: float
    top: float
    width: float
    box: PreferEmailBox

    def __post_init__(self):
        for name in ("x", "top", "width"):
            _real(getattr(self, name), name)
        if not isinstance(self.box, PreferEmailBox):
            raise TypeError("A PlacedPreferEmail takes a PreferEmailBox.")


def prefer_email_url() -> str:
    """The full address of the short link (the QR code): the portal's own
    address, never a hard-coded host."""
    from django.conf import settings
    from django.urls import reverse

    return settings.PORTAL_BASE_URL.rstrip("/") + reverse("prefer_email")


def _printed(url: str) -> str:
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return host + parts.path.rstrip("/")


def short_address(url: str) -> str:
    """A full portal address as printed on letters ("example.org/pay"):
    no scheme, no leading "www.", no trailing slash."""
    return _printed(url)


def portal_address() -> str:
    """The owner portal's address as printed on letters, easy to type: the
    host of ``PORTAL_BASE_URL`` without the scheme or a leading "www."
    ("example.org"); any other host is kept as it is. A mailed letter that
    mentions the owner portal states it (owner 2026-12-02)."""
    from django.conf import settings

    return _printed(settings.PORTAL_BASE_URL)


def prefer_email_address() -> str:
    """The short link as printed ("example.org/email"), on the same host
    as ``portal_address``."""
    return _printed(prefer_email_url())


def prefers_email(kind: str) -> bool:
    """Does a mailed letter of this kind get the box? Unknown kinds are an
    error: classify a new letter in PREFER_EMAIL_KINDS or POST_ONLY_KINDS."""
    if kind in PREFER_EMAIL_KINDS:
        return True
    if kind in POST_ONLY_KINDS:
        return False
    raise ValueError(
        f"Classify the letter kind {kind!r} for the prefer-email box."  # us-english: keep (code)
    )


def letter_cost_words() -> str:
    """What one paper letter costs the association, when known: the board's
    print-and-mail price for a letter, once a print-and-mail service is
    chosen (Community settings); "" otherwise (printing it yourself has no
    recorded price)."""
    try:
        from comms import mail_prices, print_mail

        if not print_mail.feature_on() or print_mail.provider() == print_mail.SELF:
            return ""
        cents = mail_prices.to_cents(mail_prices.current()[mail_prices.LETTER])
    except Exception:  # no rules yet (start-up checks): no figure
        return ""
    if cents <= 0:
        return ""
    return f"${cents // 100:,}.{cents % 100:02d}"


def invite_address() -> str:
    """The printed address where an owner without a sign-in enters the code
    from their printed invitation letter, when printed invitations are on;
    else ""."""
    from django.conf import settings
    from django.urls import reverse

    try:
        from core import features

        if not features.enabled("paper_invitations"):
            return ""
    except Exception:
        return ""
    return _printed(settings.PORTAL_BASE_URL.rstrip("/") + reverse("invite_code"))


def home_audience(lot) -> str:
    """``PreferEmailBox.audience`` for a letter to one home: "no_account"
    when no owner of it has an active account (payments.pay_codes.home_has_login, the
    same test the statement's pay code uses); else "" (both routes: the
    paper copy may go to a co-owner who has no sign-in, review SIR-502), as
    when there is no home or the check can't run."""
    if lot is None:
        return ""
    try:
        from payments.pay_codes import home_has_login

        return "" if home_has_login(getattr(lot, "pk", lot)) else PE_NO_ACCOUNT
    except Exception:  # never break a letter on the check: both routes
        return ""


def board_contact() -> str:
    """How an owner reaches the board, as printed: the sign-in help contact,
    else the letters' contact (Community settings); "" when neither is set."""
    try:
        from community.models import CommunityProfile

        profile = CommunityProfile.get()
    except Exception:
        return ""
    return (profile.signin_help_contact or profile.letter_contact or "").strip()


def letter_contact(profile=None) -> str:
    """Whom a letter says to ask: the contact on Letters and certificates, else
    the sign-in help contact, else the board (a self-managed community has no
    management office, #690)."""
    from community.models import CommunityProfile

    profile = profile or CommunityProfile.get()
    return (profile.letter_contact or profile.signin_help_contact or "the board").strip()


def prefer_email_block(
    kind: str, fee: tuple = (), *, lot=None, qr: bool = True, audience: str | None = None
) -> PreferEmailBox | None:
    """``fee``: the paper fee lines of a letter that carries the board's fee
    (D-PAPERFEE, ``comms.paper_fee``); such a letter always gets the box.
    ``lot``: the home the letter goes to, which fits the wording to it
    (``home_audience``). ``qr``: False on a letter that already carries a QR
    code (a statement's Pay online code: one code per letter, owner
    2026-12-20). ``audience``: who it speaks to, when the letter knows."""
    if not prefers_email(kind):
        return None
    from core.qr import matrix

    audience = home_audience(lot) if audience is None else audience
    return PreferEmailBox(
        address=prefer_email_address(),
        modules=matrix(prefer_email_url()) if qr and audience != PE_NO_ACCOUNT else (),
        cost=letter_cost_words(),
        invite=invite_address(),
        fee=tuple(fee),
        audience=audience,
        contact=board_contact() if audience == PE_NO_ACCOUNT else "",
    )


def _contact_email() -> str:
    """The email address in the board's contact, whole or "": never the end of
    one that has an unusual character before its "@"."""
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    for word in board_contact().split():
        word = word.strip('()<>[],;:."')
        if "@" in word:
            try:
                validate_email(word)
            except ValidationError:
                return ""
            return word
    return ""


def paperless_box(
    kind: str, *, lot=None, account: str = "", ask_board: bool = False
) -> PaperlessBox | None:
    """The "Go paperless" box for a mailed statement's own first page (owner
    2026-12-23), in place of the prefer-email box, or None when it can't do
    that box's work: then the letter keeps the full one. A home where nobody
    has activated an account writes to the board (no account needed, D-NOLOGIN): the code
    starts that email, with the account number as its subject. Any other home
    is led to the short link, as by the full box. ``ask_board``: write to the
    board whoever has an account (a former owner has nothing to choose there)."""
    if not prefers_email(kind):
        return None
    from urllib.parse import quote

    from core.qr import matrix

    if ask_board or home_audience(lot) == PE_NO_ACCOUNT:
        where, lead = _contact_email(), "Scan, or write to"
        if not where:
            return None
        url = f"mailto:{quote(where, safe='@')}?subject={quote(f'Email {account}'.strip())}"
    else:
        where, lead, url = prefer_email_address(), "Scan, or go to", prefer_email_url()
    # The least correction: fewer, larger squares read better at this size.
    box = PaperlessBox(matrix(url, error="l"), lead, where)
    return box if box.width <= PAPERLESS_MAX_W else None


def prefer_email_box(
    kind: str,
    fee: tuple = (),
    *,
    lot=None,
    qr: bool = True,
    compact: bool = False,
    audience: str | None = None,
) -> list:
    """The box as a paragraph for ``render``, or [] for a letter that goes by
    post whatever the owner chose. The generator puts it after the letter's
    signature (owner request, 0.90.0: below the letter, not above it; a
    statement, which is not signed, after its summary); ``render`` draws it
    where it is put, whole on one page. ``compact``: in fewer lines, as every
    letter that starts on its own first page (STAMPED) has it."""
    box = prefer_email_block(kind, fee, lot=lot, qr=qr, audience=audience)
    if box is not None and (compact or current_layout() == STAMPED):
        box = dataclasses.replace(box, compact=True)
    return [] if box is None else [("prefer_email", box)]


def prefer_email_placed(kind: str, x: float, top: float, width: float) -> list:
    """The box as placed items for ``render_placed`` (Paper mail), or []."""
    box = prefer_email_block(kind)
    return [] if box is None else [PlacedPreferEmail(x, top, width, box)]


def _prefer_email_ops(
    box: PreferEmailBox | ActionBox, x: float, top: float, width: float
) -> list[str]:
    """The box from ``top`` down: a heavy rule round it (no fill), the QR
    code at the left, the text to its right in Helvetica / Helvetica-Bold,
    the title larger than the letter's own text."""
    bottom = top - box.height
    rect = f"{_num(x - 8)} {_num(bottom)} {_num(width + 16)} {_num(box.height)} re"
    ops = ["q", "0 G", "1.6 w", rect, "S", "Q"]
    tx = x
    lines = box.lines()
    inner = box.height - 2 * PREFER_EMAIL_PAD
    if box.modules:
        ops += _qr_symbol_ops(box.modules, box.module_pt, x, top - PREFER_EMAIL_PAD, "0 g")
        tx = x + box.qr_side + 12
    room = max(x + width - tx, 40)
    total = sum(step for *_x, step in lines)
    y = top - PREFER_EMAIL_PAD - (inner - total) / 2
    for font, size, text, step in lines:
        y -= step
        text = fit_text(text, size, room, font == "/F2")
        ops += ["BT", f"{_num(tx)} {_num(y + 3)} Td", f"{font} {_num(size)} Tf"]
        ops += [f"({_escape(text)}) Tj", "ET"]
    return ops


@dataclass(frozen=True)
class ActionBox:
    """The one thing the reader must do, in a heavy box in the letter's text
    (owner 2026-12-24: "make the Please Acknowledge part more obvious"): drawn
    as the prefer-email box is (black rule, no fill, so it reads the same in
    black and white), the QR code at the left. ``how`` leads to ``address``
    (large) and ``then`` says what to do there; ``note`` is small print below.
    ``modules``: the QR code of the full address, or () for none. ``title``,
    ``how`` and ``then`` are the portal's own words, never a person's."""

    title: str
    how: str
    address: str
    then: str
    note: str = ""
    modules: tuple = ()
    module_pt: float = 1.5

    def __post_init__(self):
        for name in ("title", "how", "address", "then", "note"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"The {name} is text.")
        if self.modules != ():
            QrBlock(self.modules, module_pt=self.module_pt)  # validates the matrix

    def brief(self) -> ActionBox:
        """The same words without the code, for a letter that would run over
        its one sheet (``fit_one_page``)."""
        how = self.how.replace(ACTION_SCAN, "").strip()
        return dataclasses.replace(self, how=how[:1].upper() + how[1:], modules=())

    def lines(self) -> tuple[tuple[str, float, str, float], ...]:
        """(font, size, text, baseline step) from the top: whole, never cut."""
        room = PAGE_W - 2 * HOUSE_MARGIN - (self.qr_side + 12 if self.modules else 0)
        if self.modules:
            words = [("/F1", 10, self.how, 14), ("/F2", _PE_TITLE_SIZE, self.address, 15.5)]
            words.append(("/F1", 10, self.then, 13))
        else:
            words = [("/F1", 10, f"{self.how} {self.address} {self.then}", 12.5)]
        words.insert(0, ("/F2", _PE_TITLE_SIZE, self.title, 15))
        if self.note:
            words.append(("/F1", _PE_SMALL, self.note, 11))
        return tuple(
            (font, size, line, step)
            for font, size, text, step in words
            for line in _wrap_whole(text, size, room, font == "/F2")
        )

    @property
    def qr_side(self) -> float:
        return (len(self.modules) + 8) * self.module_pt if self.modules else 0.0

    @property
    def height(self) -> float:
        return max(sum(step for *_x, step in self.lines()), self.qr_side) + 2 * PREFER_EMAIL_PAD


ACTION_SCAN = "Scan the code with your phone's camera, or"
_ACTION_ABOVE, _ACTION_BELOW = 4, 8  # space round the box


def _wrap_whole(text: str, size: float, width: float, bold: bool) -> list[str]:
    """``text`` on as many lines as it needs, every character kept: a word
    wider than the line (a very long address) goes on below."""
    out: list[str] = []
    for line in _wrap_measured(text, size, width, all_bold=bold, balance=False):
        while drawn_width(line, size, bold) > width and len(line) > 1:
            n = len(line) - 1
            while n > 1 and drawn_width(line[:n], size, bold) > width:
                n -= 1
            out.append(line[:n])
            line = line[n:]
        out.append(line)
    return out


def _wrap_measured(
    raw: str, size: float, width: float, all_bold: bool = False, *, balance: bool = True
) -> list[str]:
    """Wrap one paragraph to ``width`` points by Helvetica's real widths
    (spaces inside the line kept), keeping ``**bold**`` spans balanced
    across lines when ``balance``."""

    def measure(text: str, bold: bool) -> tuple[float, bool]:
        w = 0.0
        for i, part in enumerate(text.split("**") if balance else [text]):
            if i:
                bold = not bold
            table = _WIDTHS[bold or all_bold]
            w += sum(table.get(c, 556) for c in part) * size / 1000
        return w, bold

    lines: list[str] = []
    current: str | None = None
    start_bold = False
    for token in raw.split(" "):
        candidate = token if current is None else f"{current} {token}"
        full = current is not None and current.strip() and token
        if full and measure(candidate, start_bold)[0] > width:
            lines.append(current)
            start_bold = measure(current, start_bold)[1]
            current = token
            continue
        current = candidate
    lines.append(current or "")
    if not balance:
        return lines
    # Keep **bold** spans balanced across lines.
    out, open_ = [], False
    for line in lines:
        line = ("**" if open_ else "") + line
        if line.count("**") % 2:
            line += "**"
            open_ = True
        else:
            open_ = False
        out.append(line)
    return out


def _resources(blocks: list) -> tuple[list[LogoBlock], set[tuple[float, float]]]:
    """The pictures and opacities the letterheads need, each once."""
    images: list[LogoBlock] = []
    alphas: set[tuple[float, float]] = set()
    for block in blocks:
        if isinstance(block.logo, LogoBlock) and block.logo not in images:
            images.append(block.logo)
        elif isinstance(block.logo, VectorLogo):
            alphas |= {(s[1], s[2]) for s in block.logo.steps if s[0] == "gs"}
    return images, alphas


def _wrap_chars(style: str, width: float) -> int:
    if style in _FIXED:  # Courier: every character the same width (D180 grid)
        return int(width / (_style(style)[1] * 0.6) + 1e-6)
    if style == "mono":
        return int(MONO_CHARS * width / (PAGE_W - 2 * MARGIN))
    if style in ("normal", "small", "heading"):
        return int(CHARS_PER_LINE * width / (PAGE_W - 2 * MARGIN))
    _font, size, _lead = _style(style)
    if style in _FIXED:
        return int(width / (size * 0.6))  # Courier
    return int(width / (size * (0.56 if style in ("title", "subheading", "big") else 0.47)))


def _wrap_bold(raw: str, chars: int) -> list[str]:
    out = []
    bold_open = False
    for w in textwrap.wrap(raw, chars) or [""]:
        # Keep **bold** spans balanced across wrapped lines.
        line = ("**" if bold_open else "") + w
        if line.count("**") % 2:
            line += "**"
            bold_open = True
        else:
            bold_open = False
        out.append(line)
    return out


def _lines(paragraphs: list, width: float = PAGE_W - 2 * MARGIN) -> list[tuple[str, object]]:
    out: list[tuple[str, object]] = []
    for style, text in paragraphs:
        if style == "qr":
            if not isinstance(text, QrBlock):
                raise TypeError("A qr paragraph takes a QrBlock.")
            out.append((style, text))
            continue
        if style == "prefer_email":
            if not isinstance(text, PreferEmailBox):
                raise TypeError("A prefer_email paragraph takes a PreferEmailBox.")
            out.append((style, text))
            continue
        if style == "action":
            if not isinstance(text, ActionBox):
                raise TypeError("An action paragraph takes an ActionBox.")
            out.append((style, text))
            continue
        if style == "letterhead":
            if not isinstance(text, Letterhead):
                raise TypeError("A letterhead paragraph takes a Letterhead (pdf.letterhead).")
            out.append((style, text))
            continue
        if style == "signature":
            if not isinstance(text, SignatureBox):
                raise TypeError("A signature paragraph takes a SignatureBox.")
            out.append((style, text))
            continue
        if style == "signatures":
            cells = list(text)
            if not all(isinstance(c, SignatureCell) for c in cells):
                raise TypeError("A signatures paragraph takes SignatureCells.")
            out += [("signature_row", row) for row in _signature_rows(cells, width)]
            continue
        if style == "address":
            if not isinstance(text, AddressBlock):
                raise TypeError("An address paragraph takes an AddressBlock (pdf.address_block).")
            out.append((style, text))
            continue
        if style in _MEASURED:
            if not isinstance(text, str):
                raise TypeError("Paragraph text must be a string.")
            size = _style(style)[1]
            for raw in text.splitlines() or [""]:
                lines = _wrap_measured(
                    raw, size, width, _MEASURED[style], balance=style in _BOLD_MARKERS
                )
                out += [(style, line) for line in lines]
            if style not in _NO_SPACE_AFTER:
                out.append(("space", ""))
            continue
        if text is None:
            text = ""
        if not isinstance(text, str):
            raise TypeError("Paragraph text must be a string.")
        if style == "pagebreak" or style in _SHAPES:
            out.append((style, ""))
            continue
        if style not in _TEXT:
            raise ValueError(f"Unknown paragraph style {style!r}.")
        if not text:
            out.append(("normal" if style in ("normal", "heading", "small", "mono") else style, ""))
            continue
        chars = _wrap_chars(style, width)
        font, size, _lead = _style(style)
        for raw in text.splitlines() or [""]:
            if style in _FIXED:  # tables: never re-wrapped, cut at the page edge
                out.append((style, raw[:chars]))
            elif style == "mono":
                out += [(style, w) for w in textwrap.wrap(raw, chars) or [""]]
            else:
                # House style (0.58.0): wrapped by Helvetica's real widths, so
                # every line ends inside the right margin and none is short.
                lines = _wrap_measured(
                    raw, size, width, font == "/F2", balance=style in _BOLD_MARKERS
                )
                out += [(style, line) for line in lines]
    return out


def _segments(text: str):
    """Split on ** markers: [(bold?, text), ...]."""
    parts = text.split("**")
    return [(i % 2 == 1, part) for i, part in enumerate(parts) if part]


def _caption(block: QrBlock, width: float) -> list[str]:
    chars = int((width - block.side - 12) / (_CAPTION_SIZE * 0.47))
    out = []
    for line in block.caption:
        out += _wrap_bold(line, chars) if line else [""]
    return out


def _height(style: str, payload, width: float) -> float:
    if style == "letterhead":
        return 0 if payload.place is not None else payload.height + 4
    if style == "address":
        return payload.box_height
    if style == "signature":
        return payload.height + 4
    if style == "signature_row":
        return payload.height
    if style == "prefer_email":
        return payload.height + PREFER_EMAIL_GAP
    if style == "action":
        return payload.height + _ACTION_ABOVE + _ACTION_BELOW
    if style == "qr":
        if payload.steps:
            return max(payload.side, _steps_height(payload, width)) + 8
        lines = len(_caption(payload, width))
        return max(payload.side, lines * _CAPTION_LEADING + 4) + 8
    if style in _SHAPES:
        return _shape(style)
    return _style(style)[2]


def _num(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _text_ops(style: str, text: str, x: float, y: float) -> list[str]:
    font, size, _lead = _style(style)
    ops = ["BT", f"{_num(x)} {_num(y)} Td"]
    if style in _BOLD_MARKERS:
        # Each segment in its own font; Tj advances along the line.
        for is_bold, part in _segments(text) or [(False, "")]:
            ops += [f"{'/F2' if is_bold else '/F1'} {_num(size)} Tf", f"({_escape(part)}) Tj"]
    else:
        ops += [f"{font} {_num(size)} Tf", f"({_escape(text)}) Tj"]
    ops.append("ET")
    return ops


_STEP_GAP = 26  # between two steps side by side
_STEP_PT, _STEP_MIN_PT = 15, 9
_STEP_HEAD, _STEP_ROW = 17, 34  # the heading; a step's two lines


def _steps_layout(block: QrBlock, width: float) -> tuple[float, bool, list[str]]:
    """(size of the large words, whether the steps stand side by side, the
    small lines below) for a QR code with steps: side by side while the large
    words stay clearly larger than the text, else one under the other."""
    room = width - block.side - 12
    gaps = _STEP_GAP * (len(block.steps) - 1)

    def across(size: float) -> float:
        return gaps + sum(
            max(drawn_width(a, _CAPTION_SIZE), drawn_width(b, size, True)) for a, b in block.steps
        )

    size, beside = float(_STEP_PT), True
    while size > 12 and across(size) > room:
        size -= 0.5
    if across(size) > room:
        size, beside = float(_STEP_PT), False
        while size > _STEP_MIN_PT and any(
            drawn_width(b, size, True) > room for _a, b in block.steps
        ):
            size -= 0.5
    small = [w for line in block.caption[1:] for w in _wrap_measured(line, _CAPTION_SMALL, room)]
    return size, beside, small


def _steps_rows(block: QrBlock, width: float, size: float, beside: bool) -> list[list[str]]:
    """Each step's large words, on more than one line when a very long address
    needs it (#547): it is typed by hand, so never cut."""
    if beside:
        return [[large] for _lead, large in block.steps]
    room = width - block.side - 12
    return [_wrap_whole(large, size, room, True) for _lead, large in block.steps]


def _rows_height(rows: list[list[str]], size: float, beside: bool) -> float:
    if beside:
        return _STEP_ROW
    return sum(_STEP_ROW + (len(lines) - 1) * (size + 2) for lines in rows)


def _steps_height(block: QrBlock, width: float) -> float:
    size, beside, small = _steps_layout(block, width)
    rows = _rows_height(_steps_rows(block, width, size, beside), size, beside)
    return _STEP_HEAD + rows + 6 + len(small) * (_CAPTION_SMALL + 2) + 2


def _steps_ops(block: QrBlock, x: float, top: float, width: float) -> list[str]:
    size, beside, small = _steps_layout(block, width)
    room = width - block.side - 12
    ops: list[str] = []

    def say(text: str, left: float, y: float, points: float, bold: bool = False) -> None:
        ops.extend(["BT", f"{_num(left)} {_num(y)} Td"])
        for is_bold, part in [(True, text)] if bold else _segments(text):
            ops.extend(
                [f"{'/F2' if is_bold else '/F1'} {_num(points)} Tf", f"({_escape(part)}) Tj"]
            )
        ops.append("ET")

    if block.caption:
        say(fit_text(block.caption[0], _CAPTION_SIZE, room), x, top - 11, _CAPTION_SIZE)
    y, left = top - _STEP_HEAD, x
    rows = _steps_rows(block, width, size, beside)
    for (lead, large), lines in zip(block.steps, rows, strict=True):
        say(lead, left, y - 12, _CAPTION_SIZE)
        for n, line in enumerate(lines):
            say(line, left, y - 28 - n * (size + 2), size, True)
        if beside:
            left += _STEP_GAP + max(
                drawn_width(lead, _CAPTION_SIZE), drawn_width(large, size, True)
            )
        else:
            y -= _rows_height([lines], size, beside)
    y = top - _STEP_HEAD - _rows_height(rows, size, beside) - 6
    for line in small:
        y -= _CAPTION_SMALL + 2
        say(line, x, y + 2, _CAPTION_SMALL)
    return ops


def _qr_ops(block: QrBlock, x: float, top: float, width: float) -> list[str]:
    ops = _qr_symbol_ops(block.modules, block.module_pt, x, top)
    cx = x + block.side + 12
    if block.steps:
        return ops + _steps_ops(block, cx, top, width)
    for i, line in enumerate(_caption(block, width)):
        y = top - 11 - i * _CAPTION_LEADING
        ops += ["BT", f"{_num(cx)} {_num(y)} Td"]
        for is_bold, part in _segments(line) or [(False, "")]:
            ops += [f"{'/F2' if is_bold else '/F1'} {_CAPTION_SIZE} Tf", f"({_escape(part)}) Tj"]
        ops.append("ET")
    return ops


def _qr_symbol_ops(
    modules: tuple, m: float, x: float, top: float, fill: str = "0 0 0 rg"
) -> list[str]:
    """A QR symbol (validated booleans) with its 4-module quiet zone, its
    top-left corner at (x, top): filled squares only. ``fill``: the black,
    as an RGB or a gray operator (the prefer-email box uses gray, so the
    barcode checks that look for the RGB black keep their meaning)."""
    q = 4
    # White behind the symbol and its quiet zone, so it scans inside a shaded box.
    side = _num((len(modules) + 2 * q) * m)
    ops = ["q", "1 g", f"{_num(x)} {_num(top - (len(modules) + 2 * q) * m)} {side} {side} re"]
    ops += ["f", "Q", "q", fill]
    for r, row in enumerate(modules):
        y = top - (q + r + 1) * m
        c = 0
        while c < len(row):  # one rectangle per run of dark modules
            if not row[c]:
                c += 1
                continue
            start = c
            while c < len(row) and row[c]:
                c += 1
            ops.append(
                f"{_num(x + (q + start) * m)} {_num(y)} {_num((c - start) * m)} {_num(m)} re"
            )
    return [*ops, "f", "Q"]


def _layout(items: list, margin: float) -> list[list[tuple[str, object, float]]]:
    """Place each line: [[(style, payload, baseline y), ...] per page]."""
    width = PAGE_W - 2 * margin
    # Compact (D180): the same top and foot whatever the side margin.
    start, floor = PAGE_H - TOP_EDGE + 2, BOTTOM_FLOOR
    heights = [_height(s, p, width) if s != "pagebreak" else 0 for s, p in items]
    pages: list[list] = [[]]
    y = start
    top = start  # where a later page of the current letter starts
    tables, head = False, None  # a letter with later pages of its own: its tables too
    for i, (style, payload) in enumerate(items):
        if style == "letterhead" and not payload.continues:
            top = start - (LATER_HEAD_H if payload.later else 0)
            tables, head = bool(payload.later), None
        if style == "pagebreak":
            if pages[-1]:
                pages.append([])
                heads = i + 1 < len(items) and items[i + 1][0] == "letterhead"
                y = start if heads else top
            continue
        if style == "bottom":
            # What follows, up to the next page break, ends at the foot of
            # the page (a tear-off slip).
            breaks = [j for j in range(i + 1, len(items)) if items[j][0] == "pagebreak"]
            rest = sum(heights[i + 1 : breaks[0] if breaks else len(items)])
            if y - rest < floor and pages[-1]:
                pages.append([])
                y = top
            y = min(y, floor + rest)
            continue
        if style == "keep":
            # What follows, up to and with the first signature, is not split
            # over two pages (a letter's closing and its signature lines).
            ends = [
                j
                for j in range(i + 1, len(items))
                if items[j][0].startswith("signature") or items[j][0] == "keep_end"
            ]
            if tables and ends:
                # All of a letter's signatures together, when a page can hold them.
                last = ends[0]
                while last + 1 < len(items) and items[last + 1][0] == "signature_row":
                    last += 1
                if sum(heights[i + 1 : last + 1]) < (top - floor) * 0.8:
                    ends = [last]
            if ends and y - sum(heights[i + 1 : ends[0] + 1]) < floor and pages[-1]:
                # A few lines of the letter go with them (D-ONE-SHEET): never
                # a page with only a signature on it.
                carried = _carry_with_signature(pages[-1])
                if tables and head and items[i + 1][0] in _TABLE:  # the end of a table
                    carried = [("rowhead", head, 0.0)]
                pages.append([])
                y = _put_back(pages[-1], carried, width, top)
            continue
        if style == "address" and payload.mode != PLAIN:
            # The recipient at the envelope window: its top at the window's
            # top (unless what came before already reaches below it). A
            # plain copy's recipient just flows.
            y = min(y, PAGE_H - payload.top)
        h = heights[i]
        if tables and style in ("space", "gap") and y - h < floor:
            continue  # never a page begun by the space after a paragraph
        if tables and style in ("subheading", "pagebreak", "box_start"):
            head = None
            if style == "subheading" and y - _table_start(items, heights, i) < floor and pages[-1]:
                pages.append([])
                y = top
        elif tables and style == "rowhead" and head is None:
            head = payload
        if tables and head and style in _TABLE and y - h < floor and pages[-1]:
            carried = _carry_table(pages[-1], items, i, head)
            pages.append([])
            y = _put_back(pages[-1], carried, width, top)
        elif y - h < floor and pages[-1]:
            carried = _carry_paragraph(pages[-1], items, i) if style == "para" else []
            pages.append([])
            y = _put_back(pages[-1], carried, width, start if style == "letterhead" else top)
        y -= h
        pages[-1].append((style, payload, y))
    return pages


def _take(page: list, count: int) -> list:
    """The last ``count`` lines of a page, taken off it; nothing when that
    would leave it empty."""
    if count <= 0 or count >= len(page):
        return []
    taken = page[-count:]
    del page[-count:]
    return taken


def _carry_paragraph(page: list, items: list, i: int) -> list:
    """Lines that move to the next page with line ``i`` of a paragraph, so
    no line of it stands alone at the foot or the top of a page."""
    before = 0
    while (
        before < len(page)
        and page[-1 - before][0] == "para"
        and items[i - before - 1][0] == ("para")
    ):
        before += 1
    after = 1
    while i + after < len(items) and items[i + after][0] == "para":
        after += 1
    if before == 1:
        return _take(page, 1)
    if before >= 2 and after == 1:
        return _take(page, 1 if before >= 3 else before)
    return []


_TABLE = {"row", "rowhead", "note"}
_TABLE_ROWS = 3  # a table never leaves fewer lines than this on either page


def _table_start(items: list, heights: list, i: int) -> float:
    """The height of a table's heading, its column heads and its first lines
    (all of a shorter one), which stay on one page."""
    total, rows = heights[i], 0
    for j in range(i + 1, len(items)):
        if items[j][0] not in _TABLE or rows >= _TABLE_ROWS:
            break
        total += heights[j]
        rows += items[j][0] == "row"
    return total


def _carry_table(page: list, items: list, i: int, head: str) -> list:
    """What goes on top of the next page when a table breaks before line
    ``i``: its column heads again, then as many lines as it takes for no
    entry to be cut in two and no page to hold only an end of the table; all
    of the table when too little of it would stay behind."""
    after = 0
    while i + after < len(items) and items[i + after][0] in _TABLE:
        after += 1
    count = max(_TABLE_ROWS - after, 0)
    line = items[i][1] if not count else page[-count][1] if count < len(page) else ""
    while count < len(page) and line.startswith(" ") and page[-1 - count][0] in _TABLE:
        count += 1  # a further line of one entry, or a total, stays with what is above it
        line = page[-count][1]
    n = 0
    while n < len(page) and page[-1 - n][0] in _TABLE:
        n += 1
    rows = sum(1 for s, _p, _y in page[len(page) - n : len(page) - count] if s == "row")
    if rows < _TABLE_ROWS and n < len(page) and page[-1 - n][0] == "subheading":
        return _take(page, n + 1)
    return [("rowhead", head, 0.0), *_take(page, count)]


def _carry_with_signature(page: list) -> list:
    """The end of the last paragraph on ``page`` (two lines, or all of a
    paragraph of three or fewer; with a paragraph of one line, the end of the
    one before it too), to go with a closing and its signatures."""
    count, lines = 0, 0
    while lines < 2:
        space = count
        while space < len(page) and page[-1 - space][0] in ("space", "gap", "keep"):
            space += 1
        run = 0
        while space + run < len(page) and page[-1 - space - run][0] == "para":
            run += 1
        if not run:
            break
        taken = run if run <= 3 else 2
        count, lines = space + taken, lines + taken
    return _take(page, count)


def _put_back(page: list, carried: list, width: float, y: float) -> float:
    for style, payload, _y in carried:
        y -= _height(style, payload, width)
        page.append((style, payload, y))
    return y


def _page_ops(lines: list, margin: float, open_box: float | None, images: dict | None = None):
    """Content stream operators for one page; returns (ops, box still open
    at the page end: its top y on the next page, else None)."""
    width = PAGE_W - 2 * margin
    images = images or {}
    background: list[str] = []
    ops: list[str] = []

    def box(top: float, bottom: float) -> None:
        x, w = _num(margin - 8), _num(width + 16)
        rect = f"{x} {_num(bottom)} {w} {_num(top - bottom)} re"
        background.extend(["q", "0.95 g", "0.6 G", "0.75 w", rect, "B", "Q"])

    box_top = open_box
    for style, payload, y in lines:
        if style == "box_start":
            box_top = y
        elif style == "box_end":
            if box_top is not None:
                box(box_top, y)
            box_top = None
        elif style == "rule":
            ops += ["q", "0.5 G", "0.5 w", f"{_num(margin)} {_num(y + 4)} m"]
            ops += [f"{_num(margin + width)} {_num(y + 4)} l", "S", "Q"]
        elif style == "cut":
            ops += ["q", "0.4 G", "0.75 w", "[4 3] 0 d", f"{_num(margin - 8)} {_num(y + 5)} m"]
            ops += [f"{_num(margin + width + 8)} {_num(y + 5)} l", "S", "Q"]
        elif style == "qr":
            ops += _qr_ops(payload, margin, y + _height(style, payload, width) - 3, width)
        elif style == "letterhead":
            image = images.get(id(payload.logo), "/Im1")
            if payload.place is not None:
                ops += _placed_letterhead_ops(payload, image)
            else:
                ops += _letterhead_ops(payload, margin, y + 2, width, image)
        elif style == "address":
            ops += _address_ops(payload, y + payload.box_height, margin)
        elif style == "signature":
            ops += _signature_box_ops(payload, margin, y + 2, images.get(id(payload.logo)))
        elif style == "signature_row":
            ops += _signature_row_ops(payload, margin, y + payload.height)
        elif style == "prefer_email":
            ops += _prefer_email_ops(payload, margin, y + payload.height, width)
        elif style == "action":
            ops += _prefer_email_ops(payload, margin, y + _ACTION_BELOW + payload.height, width)
        elif style in ("gap", "space"):
            continue
        elif payload or style in _TEXT:
            ops += _text_ops(style, payload, margin, y)
    if box_top is not None and lines:
        box(box_top, BOTTOM_FLOOR - 6)
        return background + ops, PAGE_H - TOP_EDGE + 2
    return background + ops, None


def tidy_step(
    paragraphs: list, *, margin: float = HOUSE_MARGIN, steps: tuple = _TIGHT_STEPS
) -> dict | None:
    """The loosest spacing in which a letter takes fewer pages (D-ONE-SHEET):
    None (the usual one) unless a little less space saves a whole page, so a
    few lines never spill onto a page of their own."""
    pages = page_count(paragraphs, margin=margin)
    if pages > 1:
        for step in steps:
            with tightened(step):
                if page_count(paragraphs, margin=margin) < pages:
                    return step
    return None


@contextlib.contextmanager
def tightened(step: dict | None):
    """Lay out what is made inside this block in ``step``'s spacing."""
    token = _TIGHT.set(step)
    try:
        yield
    finally:
        _TIGHT.reset(token)


def tidied(paragraphs: list, *, margin: float = HOUSE_MARGIN):
    """The spacing a letter on its own first page (STAMPED) is printed in: the
    loosest that saves a page, for one with tables the lines only. Any other
    copy, and one whose spacing is already chosen, stays as it is."""
    paragraphs = list(paragraphs)
    here = next((p for s, p in paragraphs if s == "letterhead"), None)
    if _TIGHT.get() is not None or here is None or not getattr(here, "right", False):
        return contextlib.nullcontext()
    tables = any(style == "rowhead" for style, _p in paragraphs)
    steps = STATEMENT_STEPS if tables else _TIGHT_STEPS
    return tightened(tidy_step(paragraphs, margin=margin, steps=steps))


def page_count(paragraphs: list, *, margin: float = HOUSE_MARGIN) -> int:
    """How many pages ``paragraphs`` take (to choose a layout before rendering)."""
    return len(_layout(_lines(paragraphs, PAGE_W - 2 * margin), margin))


def _image_names(images: list[LogoBlock], blocks: list) -> dict:
    """Each picture's resource name, keyed by the picture (a letterhead's logo,
    a signature box's or a placed image's picture)."""
    names = {}
    for block in blocks:
        if isinstance(block.logo, LogoBlock):
            names[id(block.logo)] = f"/Im{images.index(block.logo) + 1}"
    return names


def render(
    paragraphs: list,
    *,
    title: str = "Letter",
    margin: float = HOUSE_MARGIN,
) -> bytes:
    """paragraphs: [(style, text), ...] -> PDF bytes.

    Styles: "heading", "normal", "small", "mono" (fixed-width, for tables and
    stubs) and "pagebreak". In normal and small text, **double asterisks**
    mark bold spans (used to show data filled in from the portal).

    Statement styles (D43): "title", "subheading", "big" (bold), "note"
    (small text, **bold** allowed), "row" / "rowhead" (compact fixed-width
    table rows); shapes "gap", "rule", "cut" (dashed tear-off line),
    "box_start" / "box_end" (a shaded box around the lines between),
    "bottom" (what follows ends at the foot of the page), "keep" (what follows,
    with the first signature after it or the "keep_end" that closes it, stays
    on one page) and "qr" with a
    ``QrBlock`` instead of text. "letterhead" takes what ``letterhead()``
    returns: the association's logo and name on one line (D126, 0.52.0).
    "action" takes an ``ActionBox``: what the reader must do.

    A letter that starts on its own first page (STAMPED) is set a little closer
    when that saves a page (``tidied``)."""
    with tidied(paragraphs, margin=margin):
        return _render(paragraphs, title, margin)


def _render(paragraphs: list, title: str, margin: float) -> bytes:
    items = _lines(list(paragraphs), PAGE_W - 2 * margin)
    blocks = [p for s, p in items if s in ("letterhead", "signature")]
    images, alphas = _resources(blocks)
    names = _image_names(images, blocks)
    pages = _layout(items, margin)
    streams = []
    open_box = None
    for page_lines, footer in zip(pages, _footers(pages), strict=True):
        ops, open_box = _page_ops(page_lines, margin, open_box, names)
        later = _later_ops(page_lines, margin, pages) if footer else []
        streams.append(ops + later + _footer_ops(footer, margin))
    return _document(streams, PAGE_W, PAGE_H, title, images=images, alphas=alphas)


@dataclass(frozen=True)
class Spot:
    """Where a ``SignatureBox`` landed: page (1-based) and its box in points
    from the page's bottom-left corner."""

    key: int
    page: int
    x: float
    y: float
    w: float
    h: float


def render_with_spots(
    paragraphs: list, *, title: str = "Letter", margin: float = HOUSE_MARGIN
) -> tuple[bytes, list[Spot]]:
    """``render``, and where each empty ``SignatureBox`` landed (the same
    layout: the spots are read from the pages that were drawn)."""
    items = _lines(list(paragraphs), PAGE_W - 2 * margin)
    pages = _layout(items, margin)
    spots = [
        Spot(p.key, n, float(margin), float(y + 2), float(p.width), float(p.height))
        for n, page in enumerate(pages, start=1)
        for style, p, y in page
        if style == "signature" and p.logo is None
    ]
    spots += [
        Spot(
            cell.box.key,
            n,
            float(margin + i * (p.width + p.gutter)),
            float(y + p.height - p.box_height - 2 - p.stamp_height),
            float(cell.box.width),
            float(cell.box.height + p.stamp_height),
        )
        for n, page in enumerate(pages, start=1)
        for style, p, y in page
        if style == "signature_row"
        for i, cell in enumerate(p.cells)
    ]
    spots.sort(key=lambda s: s.key)
    return render(paragraphs, title=title, margin=margin), spots


def _signature_box_ops(box: SignatureBox, x: float, bottom: float, image: str | None) -> list:
    ops: list[str] = []
    if box.logo is not None and image:
        w, h = fit_box(box.logo, box.width, box.height - 2)
        ops += ["q", f"{_num(w)} 0 0 {_num(h)} {_num(x)} {_num(bottom + 1)} cm", f"{image} Do", "Q"]
    if box.line:
        ops += ["q", "0.5 G", "0.5 w", f"{_num(x)} {_num(bottom)} m"]
        ops += [f"{_num(x + box.width)} {_num(bottom)} l", "S", "Q"]
    return ops


def fit_one_page(
    paragraphs: list,
    *,
    title: str = "Letter",
    margin: float = HOUSE_MARGIN,
    drop_last: int = 0,
) -> bytes:
    """``render`` for a letter that must fit on one sheet (owner 2026-12-12):
    as it is when it fits; otherwise laid out again in the tighter house
    style (``_TIGHT_STEPS``: 10 pt, then 9.5 pt body text). If even the
    tightest step runs over and ``drop_last`` is given, the last
    ``drop_last`` paragraphs (an optional box such as the prefer-email box)
    are left out before trying again, and then an ``ActionBox`` is printed
    without its code (``brief``). What still does not fit is rendered
    in the tightest style on as many pages as it takes: words are never cut."""
    paragraphs = list(paragraphs)
    attempts = [paragraphs]
    if drop_last and len(paragraphs) > drop_last:
        attempts.append(paragraphs[:-drop_last])
    if any(style == "action" for style, _p in paragraphs):
        attempts.append([(s, p.brief() if s == "action" else p) for s, p in attempts[-1]])
    for attempt in attempts:
        for step in (None, *_TIGHT_STEPS):
            token = _TIGHT.set(step)
            try:
                if page_count(attempt, margin=margin) <= 1:
                    return render(attempt, title=title, margin=margin)
            finally:
                _TIGHT.reset(token)
    token = _TIGHT.set(_TIGHT_STEPS[-1])
    try:
        return render(attempts[-1], title=title, margin=margin)
    finally:
        _TIGHT.reset(token)


def _later_ops(page_lines: list, margin: float, pages: list) -> list[str]:
    """The small heading of a letter's second and later pages."""
    head = None
    for page in pages:
        here = next((p for s, p, _y in page if s == "letterhead"), None)
        if here is not None and not here.continues:
            head = here
        if page is page_lines:
            break
    else:
        return []
    if head is None or not head.later or here is not None:
        return []
    y = PAGE_H - TOP_EDGE - 6
    return _placed_ops(
        [
            Text(margin, y, fit_text(head.later, FOOTER_SIZE, PAGE_W - 2 * margin), FOOTER_SIZE),
            Line(margin, y - 5, PAGE_W - margin, y - 5),
        ],
        PAGE_W,
        PAGE_H,
    )


def _footers(pages: list) -> list:
    """Each page's footer: (contact lines, page number, pages) of the
    document whose letterhead heads it, or None before any letterhead. A
    letterhead starts a new document, so a batch of letters numbers each
    letter's pages on its own."""
    owner: list = []
    current = None
    for page_lines in pages:
        head = next((p for s, p, _y in page_lines if s == "letterhead"), None)
        if head is not None and head.continues and current is not None:
            owner.append((current, owner[-1][1]))
        elif head is not None:
            current = object()
            owner.append((current, head))
        else:
            owner.append((current, owner[-1][1] if owner and current is not None else None))
    out = []
    for i, (doc, head) in enumerate(owner):
        if doc is None or head is None or not head.footer:
            out.append(None)
            continue
        same = [j for j, (d, _h) in enumerate(owner) if d is doc]
        out.append((head.footer, same.index(i) + 1, len(same)))
    return out


FOOTER_SIZE = 8


def footer_baseline(margin: float) -> float:
    """The footer's baseline: the same on every document (D180), whatever
    its side margin."""
    return FOOTER_Y


def footer_items(lines, number: int, total: int, margin: float = MARGIN) -> list:
    """The house footer as placed items (``render_placed``): a hairline, the
    association's contact lines (centred, joined by " | ") and, on a
    document of more than one page, "Page x of n" at the right."""
    y = footer_baseline(margin)
    items: list = []
    page = f"Page {number} of {total}" if total > 1 else ""
    room = PAGE_W - 2 * margin - (2 * text_width(page, FOOTER_SIZE) + 24 if page else 0)
    text = fit_text(" | ".join(str(x) for x in lines), FOOTER_SIZE, max(room, 40))
    if text:
        items.append(Text(PAGE_W / 2, y, text, size=FOOTER_SIZE, align="center"))
    if page:
        items.append(Text(PAGE_W - margin, y, page, size=FOOTER_SIZE, align="right"))
    if items:  # never a line with nothing under it
        items.insert(0, Line(margin, y + 10, PAGE_W - margin, y + 10))
    return items


def _footer_ops(footer, margin: float) -> list[str]:
    if footer is None:
        return []
    lines, number, total = footer
    return _placed_ops(footer_items(lines, number, total, margin), PAGE_W, PAGE_H)


def _document(
    streams: list[list[str]],
    width: float,
    height: float,
    title: str,
    images: list[LogoBlock] | None = None,
    alphas: set | None = None,
    serif: bool = False,
) -> bytes:
    """Assemble pages (each a list of content-stream operators) into a PDF.
    ``images`` are drawn by the operators as ``/Im1``, ``/Im2``...; ``alphas``
    are the (fill, stroke) opacities a vector logo sets with ``gs``. ``serif``
    adds Times (/F5), its bold (/F6) and its italic (/F7)."""
    objects: list[bytes] = []

    def add(obj: bytes) -> int:
        objects.append(obj)
        return len(objects)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    bold = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
    )
    mono = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>")
    mono_bold = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier-Bold /Encoding /WinAnsiEncoding >>"
    )
    more = ""
    if serif:
        for key, face in (("F5", "Times-Roman"), ("F6", "Times-Bold"), ("F7", "Times-Italic")):
            extra = add(
                f"<< /Type /Font /Subtype /Type1 /BaseFont /{face} "
                "/Encoding /WinAnsiEncoding >>".encode()
            )
            more += f" /{key} {extra} 0 R"
    xobjects = ""
    names = []
    for n, logo in enumerate(images or [], start=1):
        smask = ""
        if logo.alpha is not None:
            alpha = zlib.compress(logo.alpha)
            mask = add(
                (
                    f"<< /Type /XObject /Subtype /Image /Width {logo.width_px} "
                    f"/Height {logo.height_px} /ColorSpace /DeviceGray /BitsPerComponent 8 "
                    f"/Interpolate true /Filter /FlateDecode /Length {len(alpha)} >>\nstream\n"
                ).encode()
                + alpha
                + b"\nendstream"
            )
            smask = f" /SMask {mask} 0 R"
        pixels = zlib.compress(logo.rgb)
        image = add(
            (
                f"<< /Type /XObject /Subtype /Image /Width {logo.width_px} "
                f"/Height {logo.height_px} /ColorSpace /DeviceRGB /BitsPerComponent 8 "
                f"/Interpolate true /Filter /FlateDecode{smask} /Length {len(pixels)} >>\nstream\n"
            ).encode()
            + pixels
            + b"\nendstream"
        )
        names.append(f"/Im{n} {image} 0 R")
    if names:
        xobjects = f" /XObject << {' '.join(names)} >>"
    for fill, stroke in sorted(alphas or ()):
        if not (_finite(fill) and _finite(stroke) and 0 <= fill <= 1 and 0 <= stroke <= 1):
            raise ValueError("Opacity is 0 to 1.")
    states = " ".join(
        f"/{_alpha_name(f, s)} << /Type /ExtGState /ca {_num(f)} /CA {_num(s)} >>"
        for f, s in sorted(alphas or ())
    )
    if states:
        xobjects += f" /ExtGState << {states} >>"
    pages_id = len(objects) + 1 + 2 * len(streams)  # placeholder index after content+page objs
    page_ids = []
    box = f"[0 0 {_num(width)} {_num(height)}]"
    for ops in streams:
        stream = "\n".join(ops).encode("latin-1")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page_ids.append(
            add(
                (
                    f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox {box} "
                    f"/Resources << /Font << /F1 {font} 0 R /F2 {bold} 0 R /F3 {mono} 0 R "
                    f"/F4 {mono_bold} 0 R{more} >>{xobjects} >> /Contents {content} 0 R >>"
                ).encode()
            )
        )
    kids = " ".join(f"{p} 0 R" for p in page_ids)
    if add(f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode()) != pages_id:
        raise RuntimeError("PDF object numbering error")
    catalog = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode())
    info = add(f"<< /Title ({_escape(title)}) /Producer (HOA portal) >>".encode())

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


# --- Text and lines at fixed positions ------------------------------------------------
#
# One renderer for every document that needs things at exact places on the
# sheet: checks on pre-printed stock (D52, Placed and Stroke, points
# from the top-left corner, through render_positioned) and paper mail
# (D55, Text, Line, Rect and Bars, points from the bottom-left
# corner, through render_placed). Positions and sizes are validated real
# numbers; text is escaped like every other text here and kept to one line,
# so nothing a person typed can reach the PDF operators.

_FONTS = {(False, False): "/F1", (True, False): "/F2", (False, True): "/F3", (True, True): "/F4"}


def _number(value, low: float, high: float, what: str) -> float:
    if type(value) not in (int, float) or value != value or not low <= value <= high:
        raise ValueError(f"{what} must be a number from {low} to {high}.")
    return float(value)


@dataclass(frozen=True)
class Placed:
    """One line of text with its baseline at (``x``, ``y``) points from the
    page's top-left corner."""

    x: float
    y: float
    text: str
    size: float = 10
    bold: bool = False
    mono: bool = False

    def __post_init__(self):
        _number(self.x, 0, PAGE_W, "x")
        _number(self.y, 0, PAGE_H, "y")
        _number(self.size, 4, 36, "Text size")
        if not isinstance(self.text, str):
            raise TypeError("Placed text must be a string.")
        if type(self.bold) is not bool or type(self.mono) is not bool:
            raise TypeError("bold and mono are booleans.")


@dataclass(frozen=True)
class Stroke:
    """A thin straight line from (x1, y1) to (x2, y2), points from the top-left."""

    x1: float
    y1: float
    x2: float
    y2: float
    width: float = 0.25
    gray: float = 0.6

    def __post_init__(self):
        for name in ("x1", "x2"):
            _number(getattr(self, name), 0, PAGE_W, name)
        for name in ("y1", "y2"):
            _number(getattr(self, name), 0, PAGE_H, name)
        _number(self.width, 0.1, 3, "Line width")
        _number(self.gray, 0, 1, "Gray")


# --- Absolute positions (paper mail, D55) -----------------------------------------------
#
# Letters for window envelopes, #10 envelopes and address labels need text at
# exact places on the sheet. ``render_placed`` takes pages of ``Text`` and
# ``Line``/``Rect`` items with coordinates in points from the bottom-left
# corner. Text goes through the same Latin-1 escaping as everything else;
# coordinates and sizes must be real, finite numbers inside the page, so
# nothing a person typed can reach the drawing operators.

INCH = 72

# Advance widths (thousandths of the font size) of Helvetica and
# Helvetica-Bold for printable ASCII, from the standard Adobe metrics, so
# lines can be wrapped, centred and cut to fit a window, envelope or label.
_HELVETICA = (
    "278 278 355 556 556 889 667 191 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 278 278 584 584 584 556 "
    "1015 667 667 722 722 667 611 778 722 278 500 667 556 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 278 278 278 469 556 "
    "333 556 556 500 556 556 278 556 556 222 222 500 222 833 556 556 "
    "556 556 333 500 278 556 500 722 500 500 500 334 260 334 584"
)
_HELVETICA_BOLD = (
    "278 333 474 556 556 889 722 238 333 333 389 584 278 333 278 278 "
    "556 556 556 556 556 556 556 556 556 556 333 333 584 584 584 611 "
    "975 722 722 722 722 667 611 778 722 278 556 722 611 833 722 778 "
    "667 778 722 667 611 722 667 944 667 667 611 333 278 333 584 556 "
    "333 556 611 556 611 556 333 611 611 278 278 556 278 889 611 611 "
    "611 611 389 556 333 611 556 778 556 556 500 389 280 389 584"
)
_WIDTHS = {
    False: dict(zip(map(chr, range(32, 127)), map(int, _HELVETICA.split()), strict=True)),
    True: dict(zip(map(chr, range(32, 127)), map(int, _HELVETICA_BOLD.split()), strict=True)),
}


def safe_text(text: str) -> str:
    """``text`` as it will print: one line, typographic characters kept where
    the PDF fonts have them, an accent they lack taken off its letter,
    anything else outside Latin-1 replaced by "?"."""
    return _fold_text(" ".join(str(text or "").split()))


def text_width(text: str, size: float, bold: bool = False) -> float:
    """Printed width of one line of ``text`` in points."""
    widths = _WIDTHS[bool(bold)]
    return sum(widths.get(c, 556) for c in safe_text(text)) * size / 1000


def drawn_width(text: str, size: float, bold: bool = False) -> float:
    """The width of a text as it stands in a PDF, every space counted."""
    widths = _WIDTHS[bool(bold)]
    return sum(widths.get(c, 556) for c in text) * size / 1000


def fit_text(text: str, size: float, width: float, bold: bool = False) -> str:
    """One line cut to ``width`` points, ending in "..." when cut."""
    text = safe_text(text)
    if text_width(text, size, bold) <= width:
        return text
    while text and text_width(text + "...", size, bold) > width:
        text = text[:-1]
    return text.rstrip() + "..."


def wrap_text(text: str, size: float, width: float, bold: bool = False) -> list[str]:
    """Wrap one paragraph to lines of at most ``width`` points (a word longer
    than the line is cut)."""
    lines: list[str] = []
    current = ""
    for word in safe_text(text).split(" "):
        candidate = f"{current} {word}" if current else word
        if text_width(candidate, size, bold) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = (
            word if text_width(word, size, bold) <= width else fit_text(word, size, width, bold)
        )
    if current or not lines:
        lines.append(current)
    return lines


def _real(value, name: str) -> float:
    import math

    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name} must be a number.")
    return float(value)


@dataclass(frozen=True)
class Text:
    """One line of text at (x, y): the baseline's left end, or its centre
    with ``align="center"``, or its right end with ``align="right"``."""

    x: float
    y: float
    text: str
    size: float = 11
    bold: bool = False
    align: str = "left"

    def __post_init__(self):
        _real(self.x, "x")
        _real(self.y, "y")
        if not 4 <= _real(self.size, "size") <= 36:
            raise ValueError("Text size must be 4 to 36 points.")
        if not isinstance(self.text, str):
            raise TypeError("Text must be a string.")
        if self.align not in ("left", "center", "right"):
            raise ValueError("Unknown alignment.")


@dataclass(frozen=True)
class Line:
    """A thin line from (x1, y1) to (x2, y2); dashed for guides and fold marks."""

    x1: float
    y1: float
    x2: float
    y2: float
    dashed: bool = False

    def __post_init__(self):
        for name in ("x1", "y1", "x2", "y2"):
            _real(getattr(self, name), name)


@dataclass(frozen=True)
class Rect:
    """An outline (for the alignment test page: where a window will be)."""

    x: float
    y: float
    w: float
    h: float
    dashed: bool = True

    def __post_init__(self):
        for name in ("x", "y", "w", "h"):
            _real(getattr(self, name), name)


@dataclass(frozen=True)
class PlacedImage:
    """A picture (``LogoBlock`` pixels) fitted into a w x h box whose
    bottom-left corner is at (x, y), keeping its shape, resting on the box's
    foot at its left (D-ESIGN-ART: a signature stamped on a page)."""

    x: float
    y: float
    w: float
    h: float
    logo: LogoBlock

    def __post_init__(self):
        for name in ("x", "y", "w", "h"):
            _real(getattr(self, name), name)
        if not (4 <= self.w <= 1224 and 4 <= self.h <= 1224):
            raise ValueError("A picture's box is 4 to 1224 points each way.")
        if not isinstance(self.logo, LogoBlock):
            raise TypeError("A placed picture is a LogoBlock.")


@dataclass(frozen=True)
class PlacedQr:
    """A QR code (``QrBlock``: validated booleans only) with its quiet zone's
    top-left corner at (``x``, ``top``), points from the page's bottom (0.71.0:
    the reference on a paper ARC form). The block's caption is not drawn."""

    x: float
    top: float
    block: QrBlock

    def __post_init__(self):
        _real(self.x, "x")
        _real(self.top, "top")
        if not isinstance(self.block, QrBlock):
            raise TypeError("A placed QR code takes a QrBlock.")


# Intelligent Mail barcode dimensions (USPS-B-3200): bar width 0.020 in,
# 22 bars per inch, full bar 0.145 in, tracker 0.048 in.
IMB_BAR_W = 0.020 * INCH
IMB_PITCH = INCH / 22
IMB_FULL = 0.145 * INCH
IMB_TRACKER = 0.048 * INCH
IMB_LENGTH = 64 * IMB_PITCH + IMB_BAR_W  # about 2.93 in


@dataclass(frozen=True)
class Bars:
    """An Intelligent Mail barcode: 65 bars ("F", "A", "D", "T") drawn as
    filled rectangles from (x, y), the bottom-left of the full-bar height."""

    x: float
    y: float
    bars: str

    def __post_init__(self):
        _real(self.x, "x")
        _real(self.y, "y")
        if not isinstance(self.bars, str) or len(self.bars) != 65 or set(self.bars) - set("FADT"):
            raise ValueError("An Intelligent Mail barcode is 65 bars of F, A, D or T.")


def _bars_ops(item: Bars) -> list[str]:
    mid = item.y + IMB_FULL / 2
    t_low, t_high = mid - IMB_TRACKER / 2, mid + IMB_TRACKER / 2
    top, bottom = item.y + IMB_FULL, item.y
    ops = ["q", "0 0 0 rg"]
    for i, bar in enumerate(item.bars):
        low = bottom if bar in "FD" else t_low
        high = top if bar in "FA" else t_high
        x = item.x + i * IMB_PITCH
        ops.append(f"{_num(x)} {_num(low)} {_num(IMB_BAR_W)} {_num(high - low)} re")
    return [*ops, "f", "Q"]


def _placed_ops(items, width: float, height: float, images: dict | None = None) -> list[str]:
    ops: list[str] = []
    for item in items:
        if isinstance(item, PlacedLetterhead):
            image = (images or {}).get(id(item.block.logo), "/Im1")
            ops += _letterhead_ops(item.block, item.x, item.y, item.width, image)
        elif isinstance(item, Text):
            text = safe_text(item.text)
            if not text:
                continue
            x = item.x
            if item.align != "left":
                w = text_width(text, item.size, item.bold)
                x -= w / 2 if item.align == "center" else w
            if not (-1 <= x <= width + 1 and -1 <= item.y <= height + 1):
                raise ValueError("Text is outside the page.")
            font = "/F2" if item.bold else "/F1"
            ops += ["BT", f"{_num(x)} {_num(item.y)} Td", f"{font} {_num(item.size)} Tf"]
            ops += [f"({_escape(text)}) Tj", "ET"]
        elif isinstance(item, Line):
            dash = ["[3 3] 0 d"] if item.dashed else []
            ops += ["q", "0.5 G", "0.5 w", *dash, f"{_num(item.x1)} {_num(item.y1)} m"]
            ops += [f"{_num(item.x2)} {_num(item.y2)} l", "S", "Q"]
        elif isinstance(item, Rect):
            dash = ["[3 3] 0 d"] if item.dashed else []
            ops += ["q", "0.5 G", "0.5 w", *dash]
            ops += [f"{_num(item.x)} {_num(item.y)} {_num(item.w)} {_num(item.h)} re", "S", "Q"]
        elif isinstance(item, Bars):
            ops += _bars_ops(item)
        elif isinstance(item, PlacedPreferEmail):
            ops += _prefer_email_ops(item.box, item.x, item.top, item.width)
        elif isinstance(item, PlacedQr):
            ops += _qr_symbol_ops(item.block.modules, item.block.module_pt, item.x, item.top)
        elif isinstance(item, PlacedImage):
            w, h = fit_box(item.logo, item.w, item.h)
            if not (item.x >= -1 and item.x + w <= width + 1 and -1 <= item.y <= height + 1):
                raise ValueError("A picture is outside the page.")
            name = (images or {}).get(id(item.logo), "/Im1")
            ops += ["q", f"{_num(w)} 0 0 {_num(h)} {_num(item.x)} {_num(item.y)} cm"]
            ops += [f"{name} Do", "Q"]
        elif isinstance(item, Stroke):
            ops += ["q", f"{_num(item.gray)} G", f"{_num(item.width)} w"]
            ops += [f"{_num(item.x1)} {_num(height - item.y1)} m"]
            ops += [f"{_num(item.x2)} {_num(height - item.y2)} l", "S", "Q"]
        elif isinstance(item, Placed):
            text = " ".join(item.text.replace("\t", " ").splitlines())
            font = _FONTS[(item.bold, item.mono)]
            ops += ["BT", f"{font} {_num(item.size)} Tf"]
            ops += [f"{_num(item.x)} {_num(height - item.y)} Td", f"({_escape(text)}) Tj", "ET"]
        else:
            raise TypeError(
                "A placed page holds Text, Line, Rect, Bars, Placed, Stroke, PlacedQr, "
                "PlacedLetterhead, PlacedPreferEmail and PlacedImage items only."
            )
    return ops


def render_placed(
    pages: list, *, width: float = PAGE_W, height: float = PAGE_H, title: str = "Letter"
) -> bytes:
    """Pages of placed items -> PDF bytes. ``width`` x ``height`` in points
    (US Letter by default; a #10 envelope is 684 x 297). An empty page list
    gives one blank page; an empty page is a blank page (duplex padding)."""
    _real(width, "width")
    _real(height, "height")
    if not (72 <= width <= 1224 and 72 <= height <= 1224):
        raise ValueError("Unsupported page size.")
    blocks = [i.block for page in pages or [] for i in page if isinstance(i, PlacedLetterhead)]
    blocks += [i for page in pages or [] for i in page if isinstance(i, PlacedImage)]
    images, alphas = _resources(blocks)
    names = _image_names(images, blocks)
    streams = [_placed_ops(items, width, height, names) for items in (pages or [[]])]
    return _document(streams, width, height, title, images=images, alphas=alphas)


def _part_blocks(part) -> list:
    kind, payload = part[0], part[1]
    if kind == "ops":
        return []
    if kind == "placed":
        items = [i for page in payload for i in page]
        heads = [i.block for i in items if isinstance(i, PlacedLetterhead)]
        return heads + [i for i in items if isinstance(i, PlacedImage)]
    margin = part[2]
    return [p for s, p in _lines(payload, PAGE_W - 2 * margin) if s in ("letterhead", "signature")]


def part_pages(part) -> int:
    """Pages one part of ``render_parts`` takes."""
    if part[0] in ("placed", "ops"):
        return len(part[1])
    with tidied(part[1], margin=part[2]):
        return page_count(part[1], margin=part[2])


def render_parts(parts: list, *, title: str = "Letter") -> bytes:
    """One US Letter PDF made of parts in order (owner 2026-12-02: a mailed
    letter with its enclosure in one envelope): ("placed", pages) as
    ``render_placed`` takes them, ("flow", paragraphs, margin) as ``render``
    takes them, ("ops", pages) pages already drawn as content-stream
    operators (``flow_pages``, ``governance.amendment_booklet``). Each part
    keeps its own letterhead, footer and page numbers; an empty placed page
    is a blank page (duplex padding)."""
    if not parts:
        raise ValueError("A document needs at least one part.")
    blocks = [b for part in parts for b in _part_blocks(part)]
    images, alphas = _resources(blocks)
    names = _image_names(images, blocks)
    streams: list[list[str]] = []
    for part in parts:
        if part[0] == "placed":
            streams += [_placed_ops(items, PAGE_W, PAGE_H, names) for items in part[1]]
            continue
        if part[0] == "ops":
            streams += [list(page) for page in part[1]]
            continue
        if part[0] != "flow":
            raise ValueError("Unknown part.")
        margin = part[2]
        with tidied(part[1], margin=margin):
            pages = _layout(_lines(part[1], PAGE_W - 2 * margin), margin)
            open_box = None
            for page_lines, footer in zip(pages, _footers(pages), strict=True):
                ops, open_box = _page_ops(page_lines, margin, open_box, names)
                later = _later_ops(page_lines, margin, pages) if footer else []
                streams.append(ops + later + _footer_ops(footer, margin))
    return _document(streams, PAGE_W, PAGE_H, title, images=images, alphas=alphas)


def render_positioned(pages: list, *, title: str = "Document") -> bytes:
    """PDF bytes (US Letter) from pages of Placed text and Stroke
    lines (D52). Text is one line each: line breaks and tabs become spaces."""
    if not pages:
        raise ValueError("A document needs at least one page.")
    for page in pages:
        if any(not isinstance(item, (Placed, Stroke)) for item in page):
            raise TypeError("A page holds Placed text and Stroke lines only.")
    streams = [_placed_ops(page, PAGE_W, PAGE_H) for page in pages]
    return _document(streams, PAGE_W, PAGE_H, title)


# --- Pages drawn by their caller (the amendment booklet, owner 2026-12-21) -----------------


def flow_pages(paragraphs: list, *, margin: float = HOUSE_MARGIN) -> list[list[str]]:
    """``render``'s pages as content-stream operators, with their footers, to
    join pages a caller draws itself in one ("ops", pages) part. Letterheads
    are not allowed here (they need the document's pictures)."""
    if any(style == "letterhead" for style, _ in paragraphs):
        raise ValueError("flow_pages takes no letterhead.")
    if any(style == "signature" and box.logo is not None for style, box in paragraphs):
        raise ValueError("flow_pages takes no signature picture.")
    pages = _layout(_lines(list(paragraphs), PAGE_W - 2 * margin), margin)
    out, open_box = [], None
    for page_lines, footer in zip(pages, _footers(pages), strict=True):
        ops, open_box = _page_ops(page_lines, margin, open_box, {})
        out.append(ops + _footer_ops(footer, margin))
    return out


def render_pages(pages: list[list[str]], *, title: str = "Document") -> bytes:
    """US Letter PDF bytes from pages already drawn as operators (fonts /F1
    Helvetica, /F2 Helvetica-Bold, /F3 Courier, /F4 Courier-Bold)."""
    if not pages:
        raise ValueError("A document needs at least one page.")
    return _document([list(p) for p in pages], PAGE_W, PAGE_H, title)


def escape(text: str) -> str:
    """``text`` made safe for a PDF string literal (as it will print)."""
    return _escape(safe_text(text))


def qr_ops(block: QrBlock, x: float, top: float) -> list[str]:
    """A QR code's operators, its quiet zone's top-left at (x, top) from the bottom."""
    return _qr_symbol_ops(block.modules, block.module_pt, x, top)
