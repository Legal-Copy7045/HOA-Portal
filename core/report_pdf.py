"""Report PDFs (D122): a cover block, a summary, tables with repeated headers
and "Page x of n", built on ``core.pdf``'s fixed-position renderer (no new
library). Text is escaped by ``core.pdf`` like every other PDF here, so
nothing a person typed can reach the drawing operators.

``ReportDoc`` is layout only: it knows nothing about reports or money. A table
is a list of ``Row`` (kind "row", "group", "subtotal" or "total") and the
columns' alignment; widths follow the content, long text wraps, and the font
shrinks (to 6 pt) before a column is cut.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.utils import timezone

from core import pdf

MARGIN = 36
PAD = 4
SIZES = (8, 7.5, 7, 6.5, 6)
SIGNATURE_HEIGHT = 96


@dataclass(frozen=True)
class Col:
    head: str
    right: bool = False  # money and counts


def _community_zone():
    from community import site_time

    return site_time.zone()


def community_today() -> datetime.date:
    """Today in the community's time zone (D125), whatever zone is active:
    the cover's "Generated" date (0.48.0)."""
    return timezone.localdate(timezone=_community_zone())


@dataclass(frozen=True)
class Row:
    cells: list[str]
    kind: str = "row"  # row | group (one text spanning the table) | subtotal | total


def cell_text(value) -> str:
    """A table cell as printed: dates as "Nov 3, 2026", nothing as blank."""
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        if timezone.is_aware(value):  # the community's day (D125), not UTC's
            value = timezone.localtime(value, _community_zone())
        value = value.date()
    if isinstance(value, datetime.date):
        return f"{value:%b} {value.day}, {value.year}"
    return str(value)


@dataclass
class ReportDoc:
    title: str
    org: str
    description: str = ""
    params_line: str = ""
    generated_on: datetime.date | None = None
    generated_by: str = ""
    landscape: bool = False
    pages: list = field(default_factory=list)

    def __post_init__(self):
        self.w, self.h = (792, 612) if self.landscape else (612, 792)
        self.left, self.right = MARGIN, self.w - MARGIN
        self.bottom = self.h - 48
        self.y = 0.0
        self._new_page(first=True)

    # --- drawing primitives (y counts down from the top of the sheet) ---

    def _text(self, x, y, text, size=9, bold=False, align="left"):
        self.pages[-1].append(pdf.Text(x, self.h - y, text, size=size, bold=bold, align=align))

    def _rule(self, y, x1=None, x2=None):
        self.pages[-1].append(
            pdf.Line(x1 if x1 is not None else self.left, self.h - y, x2 or self.right, self.h - y)
        )

    def _new_page(self, first=False):
        self.pages.append([])
        if first:
            self.y = MARGIN
            self._cover()
        else:
            self._text(self.left, MARGIN + 6, f"{self.org}  -  {self.title}", 8, True)
            self._text(self.right, MARGIN + 6, self.params_line, 8, align="right")
            self._rule(MARGIN + 12)
            self.y = MARGIN + 26

    def _cover(self):
        width = self.right - self.left
        # The shared letterhead (0.52.0): the logo and the name on one line.
        (_style, block), *_rest = pdf.letterhead(self.org)
        self.pages[-1].append(
            pdf.PlacedLetterhead(self.left, self.h - self.y - block.height, block, width)
        )
        self.y += block.height + 18
        self._text(self.left, self.y, self.title, 12, True)
        self.y += 15
        for line in pdf.wrap_text(self.description, 9, width):
            if line:
                self._text(self.left, self.y, line, 9)
                self.y += 12
        if self.params_line:
            self._text(self.left, self.y, self.params_line, 9, True)
            self.y += 12
        when = cell_text(self.generated_on or community_today())
        by = f" by {self.generated_by}" if self.generated_by else ""
        self._text(self.left, self.y, f"Generated {when}{by}", 9)
        self.y += 8
        self._rule(self.y)
        self.y += 14

    def _room(self, height) -> bool:
        return self.y + height <= self.bottom

    def _ensure(self, height):
        if not self._room(height):
            self._new_page()

    # --- blocks ---

    def summary(self, items: list[tuple[str, str]]):
        """Key totals at the top, two columns of "label ... value"."""
        if not items:
            return
        self._ensure(40)
        self._text(self.left, self.y, "Summary", 10, True)
        self.y += 6
        mid = (self.left + self.right) / 2
        half = (len(items) + 1) // 2
        columns = [items[:half], items[half:]]
        top = self.y
        ends = []
        for n, column in enumerate(columns):
            x1 = self.left if n == 0 else mid + 12
            x2 = mid - 12 if n == 0 else self.right
            y = top
            for label, value in column:
                y += 13
                if y > self.bottom:
                    break
                self._text(x1, y, pdf.fit_text(label, 9, (x2 - x1) * 0.62), 9)
                self._text(x2, y, pdf.fit_text(value, 9, (x2 - x1) * 0.38, True), 9, True, "right")
            ends.append(y)
        self.y = max(ends) + 8
        self._rule(self.y)
        self.y += 14

    def table(self, columns: list[Col], rows: list[Row], empty: str = "Nothing in this period."):
        if not rows:
            self._ensure(20)
            self._text(self.left, self.y + 8, empty, 9)
            self.y += 22
            return
        size, widths = self._fit(columns, rows)
        lead = size * 1.3

        def lines_of(row):
            if row.kind == "group":
                return [[pdf.fit_text(row.cells[0], size + 0.5, self.right - self.left, True)]]
            out = []
            for i, col in enumerate(columns):
                text = row.cells[i] if i < len(row.cells) else ""
                bold = row.kind != "row"
                out.append(
                    [text] if col.right else pdf.wrap_text(text, size, widths[i] - PAD, bold)
                )
            return out

        def height(row):
            return max(len(c) for c in lines_of(row)) * lead + 4 + (4 if row.kind == "group" else 0)

        def header():
            cells = [
                [col.head] if col.right else pdf.wrap_text(col.head, size, widths[i] - PAD, True)
                for i, col in enumerate(columns)
            ]
            need = max(len(c) for c in cells) * lead + 4
            self._ensure(need + 20)
            self._draw(cells, columns, widths, size, lead, bold=True, y=self.y)
            self.y += need
            self._rule(self.y - 1, x2=self.left + sum(widths))

        header()
        for n, row in enumerate(rows):
            need = height(row)
            if row.kind == "group" and n + 1 < len(rows):
                need += height(rows[n + 1])  # keep a heading with its first row
            if not self._room(need):
                self._new_page()
                header()
            if row.kind == "group":
                self.y += 4
                self._text(self.left, self.y + lead - 1, lines_of(row)[0][0], size + 0.5, True)
            else:
                if row.kind in ("subtotal", "total"):
                    self._rule(self.y, x2=self.left + sum(widths))
                self._draw(
                    lines_of(row),
                    columns,
                    widths,
                    size,
                    lead,
                    bold=row.kind != "row",
                    y=self.y,
                )
            self.y += height(row)
        self.y += 8

    def _draw(self, cells, columns, widths, size, lead, *, bold, y):
        x = self.left
        for i, col in enumerate(columns):
            for j, line in enumerate(cells[i]):
                base = y + lead * (j + 1) - 1
                if col.right:
                    self._text(x + widths[i] - PAD, base, line, size, bold, "right")
                else:
                    self._text(x, base, line, size, bold)
            x += widths[i]

    def _fit(self, columns, rows):
        avail = self.right - self.left
        for size in SIZES:
            nat = []
            for i, col in enumerate(columns):
                longest = pdf.text_width(col.head, size, True)
                for row in rows:
                    if row.kind == "group" or i >= len(row.cells):
                        continue
                    longest = max(longest, pdf.text_width(row.cells[i], size, row.kind != "row"))
                nat.append(longest + PAD * 2)
            fixed = sum(n for n, c in zip(nat, columns, strict=True) if c.right)
            flex = [n for n, c in zip(nat, columns, strict=True) if not c.right]
            minimum = sum(min(n, 70) for n in flex)
            if fixed + minimum <= avail or size == SIZES[-1]:
                break
        widths = []
        room = max(avail - fixed, 1)
        total_flex = sum(flex) or 1
        for n, col in zip(nat, columns, strict=True):
            if col.right:
                widths.append(n)
            else:
                widths.append(max(min(n, 70), room * n / total_flex))
        if sum(widths) > avail:  # only at the smallest size with many right columns
            scale = avail / sum(widths)
            widths = [w * scale for w in widths]
        return size, widths

    def signature(self):
        """Prepared by / reviewed by lines for financial reports."""
        self._ensure(SIGNATURE_HEIGHT)
        self.y += 18
        for label in ("Prepared by", "Reviewed by"):
            self._rule(self.y + 24, self.left, self.left + 240)
            self._rule(self.y + 24, self.left + 280, self.left + 400)
            self._text(self.left, self.y + 36, f"{label} (name and office)", 8)
            self._text(self.left + 280, self.y + 36, "Date", 8)
            self.y += 44

    def render(self) -> bytes:
        count = len(self.pages)
        when = cell_text(self.generated_on)
        for n, page in enumerate(self.pages, start=1):
            page.append(pdf.Text(self.left, 28, f"Generated from the portal on {when}", size=8))
            page.append(pdf.Text(self.right, 28, f"Page {n} of {count}", size=8, align="right"))
        return pdf.render_placed(self.pages, width=self.w, height=self.h, title=self.title)
