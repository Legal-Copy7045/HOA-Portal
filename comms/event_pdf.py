"""Printed lists for an event a committee runs (owner 2026-12-05, 0.77.0).

* "Who's bringing what": the sign-up sheet, for the committee and the board
  (columns Item, Requested, Bringing, Who, Still needed, Arrived with a tick
  box; a totals line; one portrait page where it fits).
* The RSVP head count per household, for the committee and the board.

Both are made with ``core.report_pdf`` on ``core.pdf`` like the community's
other PDFs: the house fonts, the community's logo and letterhead (named for
the committee's sender name when it has one), text escaped so nothing a
person typed reaches the drawing operators.
"""

from __future__ import annotations

from django.http import HttpResponse
from django.utils import timezone

from core import pdf
from core.report_pdf import MARGIN, PAD, ReportDoc, cell_text, community_today

ROW = 15  # one table row, baseline to baseline
DOT = " \u00b7 "  # a middle dot, in the PDF fonts (Latin-1)
KIDS = "Kids 5\u201312"  # an en dash (WinAnsi)


def _org(event) -> str:
    """The letterhead's name: the committee's sender name, else the committee
    and the community, else the community's own."""
    from comms import social

    committee = social.event_committee(event)
    if committee is not None:
        if committee.sender_name:
            return committee.sender_name
        from core.pdf import house_lines

        return f"{house_lines()[0]} {committee.name} Committee"
    from core.pdf import house_lines

    return house_lines()[0]


def _when(event) -> str:
    start = timezone.localtime(event.starts_at)
    text = f"{start:%A, %B} {start.day}, {start.year}{DOT}{start.strftime('%I:%M %p').lstrip('0')}"
    if event.location:
        text += f"{DOT}{event.location}"
    return text


class _Sheet(ReportDoc):
    """A one-table page with the event's heading in place of a report cover."""

    event = None
    heading = ""

    def _cover(self):
        width = self.right - self.left
        (_style, block), *_rest = pdf.letterhead(self.org)
        self.pages[-1].append(
            pdf.PlacedLetterhead(self.left, self.h - self.y - block.height, block, width)
        )
        self.y += block.height + 20
        self._text(self.left, self.y, pdf.fit_text(self.title, 16, width, True), 16, True)
        self.y += 16
        self._text(self.left, self.y, pdf.fit_text(_when(self.event), 10, width), 10)
        self.y += 24
        self._text(self.left, self.y, self.heading, 11, True)
        printed = f"Printed {cell_text(self.generated_on)}"
        self._text(self.right, self.y, printed, 8.5, align="right")
        self.y += 5
        self._rule(self.y)
        self._rule(self.y + 0.8)
        self.y += 16

    def _new_page(self, first=False):
        if first:
            return super()._new_page(first=True)
        self.pages.append([])
        self._text(self.left, MARGIN + 6, f"{self.title}{DOT}{self.heading}", 8, True)
        self._rule(MARGIN + 12)
        self.y = MARGIN + 26

    def grid(self, columns, rows, *, boxes: str = ""):
        """Rows of one line each (cut to fit), the header repeated on a new
        page. ``columns``: (head, width share, right-aligned). A row is a list
        of cells plus flags: bold item name, a top rule, a tick box."""
        width = self.right - self.left
        share = sum(c[1] for c in columns)
        widths = [width * c[1] / share for c in columns]

        def header():
            x = self.left
            for (head, _w, right), w in zip(columns, widths, strict=True):
                self._text(
                    x + w - PAD if right else x, self.y, head, 9, True, "right" if right else "left"
                )
                x += w
            self.y += 5
            self._rule(self.y)
            self.y += ROW - 2

        header()
        for n, (cells, bold, rule, box) in enumerate(rows):
            if self.y + ROW > self.bottom:
                self._new_page()
                header()
            if rule and n:
                self._rule(self.y - ROW + 5)
            x = self.left
            for i, ((_head, _w, right), w) in enumerate(zip(columns, widths, strict=True)):
                text = pdf.fit_text(
                    cells[i] if i < len(cells) else "", 9.5, w - 2 * PAD, bold and i == 0
                )
                if right:
                    self._text(x + w - PAD, self.y, text, 9.5, align="right")
                elif text:
                    self._text(x, self.y, text, 9.5, bold and i == 0)
                x += w
            if box and boxes:
                bx = self.left + sum(widths[:-1])
                self.pages[-1].append(pdf.Rect(bx + 2, self.h - self.y - 1.5, 9, 9, dashed=False))
            self.y += ROW
        self.y += 4

    def foot(self, text: str):
        if self.y + 20 > self.bottom:
            self._new_page()
        self._rule(self.y - ROW + 7)
        self._text(self.left, self.y + 2, text, 9.5, True)
        self.y += ROW


def _doc(event, heading: str) -> _Sheet:
    doc = _Sheet.__new__(_Sheet)
    doc.event, doc.heading = event, heading
    ReportDoc.__init__(doc, title=event.title, org=_org(event), generated_on=community_today())
    return doc


def bring_pdf(event, wants: list, extra_lines: list) -> bytes:
    """ "Who's bringing what": every item wanted with each sign-up on its own
    row (quantity and who), what is still needed, a tick box for "Arrived";
    then what people offered on their own."""
    doc = _doc(event, "WHO'S BRINGING WHAT")
    columns = [
        ("Item", 3.2, False),
        ("Requested", 1.3, True),
        ("Bringing", 1.2, True),
        ("Who", 3.4, False),
        ("Still needed", 1.4, True),
        ("Arrived", 1.0, False),
    ]
    rows = []
    people = set()
    still = 0
    for w in wants:
        if not w.lines:
            rows.append(
                ([w.want.item, str(w.want.needed), "-", "-", str(w.left), ""], True, True, False)
            )
        for n, line in enumerate(w.lines):
            people.add(line.line.person_id)
            last = n == len(w.lines) - 1
            rows.append(
                (
                    [
                        w.want.item if n == 0 else "",
                        str(w.want.needed) if n == 0 else "",
                        str(line.line.quantity),
                        line.who,
                        (str(w.left) if w.left else "-") if last else "",
                        "",
                    ],
                    True,
                    n == 0,
                    True,
                )
            )
        if w.left:
            still += 1
    for r in extra_lines:
        people.add(r.line.person_id)
        rows.append(([r.line.item, "", str(r.line.quantity), r.who, "", ""], True, True, True))
    if rows:
        doc.grid(columns, rows, boxes="Arrived")
    else:
        doc._text(doc.left, doc.y, "Nothing is on the list yet.", 9.5)
        doc.y += ROW
    items = len(wants) + len(extra_lines)
    doc.foot(
        f"{items} item{'s' if items != 1 else ''}{DOT}{still} still need"
        f"{'s' if still == 1 else ''} people{DOT}"
        f"{len(people)} {'person' if len(people) == 1 else 'people'} signed up"
    )
    return doc.render()


def head_count_pdf(event, rows: list, totals: dict) -> bytes:
    """The head count per household with its people by age, and the totals."""
    doc = _doc(event, "RSVP HEAD COUNT")
    columns = [
        ("Household", 4.2, False),
        ("Answer", 1.6, False),
        ("Adults and teens", 1.6, True),
        (KIDS, 1.2, True),
        ("Under 5", 1.1, True),
        ("People", 1.1, True),
    ]
    lines = []
    for r in rows:
        counted = r["status"] in ("going", "maybe")
        label = r["label"]
        if r.get("partial"):
            label += f" ({r['going_count']} of {r['members']} going)"
        lines.append(
            (
                [
                    label,
                    r["status_label"],
                    str(r["adults"]) if counted else "-",
                    str(r["kids"]) if counted else "-",
                    str(r["under5"]) if counted else "-",
                    str(r["people"]) if counted else "-",
                ],
                False,
                False,
                False,
            )
        )
    if lines:
        doc.grid(columns, lines)
    else:
        doc._text(doc.left, doc.y, "No answers yet.", 9.5)
        doc.y += ROW
    adults = "adult or teen" if totals["adults"] == 1 else "adults and teens"
    doc.foot(
        f"Going: {totals['going']} {'person' if totals['going'] == 1 else 'people'} "
        f"({totals['adults']} {adults}, {totals['kids']} kid{'' if totals['kids'] == 1 else 's'} "
        f"5\u201312, {totals['under5']} under 5){DOT}Maybe {totals['maybe']}{DOT}"
        f"Not going {totals['not_going']}"
    )
    return doc.render()


def response(data: bytes, filename: str) -> HttpResponse:
    out = HttpResponse(data, content_type="application/pdf")
    out["Content-Disposition"] = f'inline; filename="{filename}"'
    out["Cache-Control"] = "private, no-store"
    out["X-Content-Type-Options"] = "nosniff"
    return out
