"""The printed alteration request form (ARC-<n>-signoffs.pdf), laid out on
``core.pdf``'s fixed-position renderer (owner 2026-12-02: "this needs some
layout work").

A clean form: the association's letterhead and footer (house style), the
fields as a two-column table (label, answer), tick-box options laid out in
columns so an option never splits, the owner's answers in a readable size,
and each section kept together on one page where it fits. The neighbor
blocks carry no tick boxes: a neighbor's signature shows they have been told
about the alteration; a neighbor who objects does so in the owners' portal
or to the board.

Text goes through ``core.pdf``'s escaping like every other PDF here, so
nothing a person typed can reach the drawing operators.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from core import pdf

W_PAGE, H_PAGE = pdf.PAGE_W, pdf.PAGE_H
MARGIN = 54  # 0.75 in
LEFT, RIGHT = MARGIN, W_PAGE - MARGIN
WIDTH = RIGHT - LEFT
FLOOR = MARGIN + 6  # nothing is drawn below this (the footer sits under it)
NUM_W = 20  # the item number's column
LABEL_W = 190  # the field label's column, after the number
VALUE_X = LEFT + NUM_W + LABEL_W
VALUE_W = RIGHT - VALUE_X

LABEL_SIZE, LABEL_LEAD = 9.5, 12
VALUE_SIZE, VALUE_LEAD = 10.5, 13.5
TEXT_SIZE, TEXT_LEAD = 10.5, 14
NOTE_SIZE, NOTE_LEAD = 9, 11.5
ROW_PAD = 5

NEIGHBOR_NOTE = (
    "Your signature shows you have been told about this proposed alteration. If you "
    "object, please say so in the owners' portal or contact the board."
)


@dataclass
class Row:
    """A strip of the page ``height`` points high; ``draw(top)`` gives its
    items with the strip's top edge at ``top`` (points from the bottom)."""

    height: float
    draw: object


@dataclass
class Flow:
    """Places blocks of rows down the pages: a block that does not fit what
    is left of a page starts the next one (when it fits on a page at all);
    a longer block flows, its first rows kept with its heading."""

    continued: str
    top: float
    pages: list = field(default_factory=lambda: [[]])

    def __post_init__(self):
        self.y = self.top

    def _new_page(self):
        self.pages.append([pdf.Text(LEFT, H_PAGE - MARGIN + 14, self.continued, size=NOTE_SIZE)])
        self.y = H_PAGE - MARGIN

    def space(self, points: float):
        self.y -= points

    def block(self, rows: list[Row], *, keep_first: int = 3):
        total = sum(r.height for r in rows)
        page_room = H_PAGE - MARGIN - FLOOR
        if total > self.y - FLOOR:
            head = sum(r.height for r in rows[:keep_first])
            if total <= page_room or head > self.y - FLOOR:
                self._new_page()
        for row in rows:
            if row.height > self.y - FLOOR:
                self._new_page()
            self.pages[-1] += row.draw(self.y)
            self.y -= row.height


# --- Rows ---------------------------------------------------------------------------


def _lines_row(lines, x, size, lead, *, bold=False, pad=0.0) -> Row:
    def draw(top):
        return [
            pdf.Text(x, top - pad - size - i * lead, line, size=size, bold=bold)
            for i, line in enumerate(lines)
            if line
        ]

    return Row(len(lines) * lead + pad, draw)


def paragraph(text: str, *, x=LEFT, width=WIDTH, size=TEXT_SIZE, lead=TEXT_LEAD, bold=False):
    """A wrapped paragraph as one row per line (so a long one can flow)."""
    rows = []
    for raw in (text or "").splitlines() or [""]:
        for line in pdf.wrap_text(raw, size, width, bold):
            rows.append(_lines_row([line], x, size, lead, bold=bold))
    return rows


def heading(number: str, text: str) -> list[Row]:
    """An item's heading: its number, then the words (bold), wrapped."""
    lines = pdf.wrap_text(text, TEXT_SIZE, WIDTH - NUM_W, True)

    def draw(top):
        base = top - 4 - TEXT_SIZE
        items = [pdf.Text(LEFT, base, number, size=TEXT_SIZE, bold=True)] if number else []
        items += [
            pdf.Text(LEFT + NUM_W, base - i * TEXT_LEAD, line, size=TEXT_SIZE, bold=True)
            for i, line in enumerate(lines)
        ]
        return items

    return [Row(len(lines) * TEXT_LEAD + 4, draw)]


def field_row(number: str, label: str, value: str, *, rule_above=False) -> Row:
    """One line of the field table: the number, the label, and the answer
    (bold: filled in from the portal) or a line to write on."""
    labels = pdf.wrap_text(label, LABEL_SIZE, LABEL_W - 10)
    values = pdf.wrap_text(value, VALUE_SIZE, VALUE_W, True) if value else []
    height = max(len(labels) * LABEL_LEAD, max(len(values), 1) * VALUE_LEAD) + 2 * ROW_PAD

    def draw(top):
        base = top - ROW_PAD - VALUE_SIZE
        items = []
        if rule_above:
            items.append(pdf.Line(LEFT, top, RIGHT, top))
        if number:
            items.append(pdf.Text(LEFT, base, number, size=LABEL_SIZE, bold=True))
        items += [
            pdf.Text(LEFT + NUM_W, base - i * LABEL_LEAD, line, size=LABEL_SIZE)
            for i, line in enumerate(labels)
        ]
        # A blank answer is written on the row's own rule.
        items += [
            pdf.Text(VALUE_X, base - i * VALUE_LEAD, line, size=VALUE_SIZE, bold=True)
            for i, line in enumerate(values)
        ]
        items.append(pdf.Line(LEFT, top - height, RIGHT, top - height))
        return items

    return Row(height, draw)


BOX = 9


def _box(x, base, checked) -> list:
    items = [pdf.Rect(x, base - 1.5, BOX, BOX, dashed=False)]
    if checked:
        items.append(pdf.Text(x + BOX / 2, base, "X", size=9, bold=True, align="center"))
    return items


def options(choices: list[tuple[str, bool]], *, x=LEFT + NUM_W) -> list[Row]:
    """Tick boxes in columns: as many columns as the longest option allows,
    each option whole in its cell (wrapped inside it if it must)."""
    width = RIGHT - x
    longest = max((pdf.text_width(label, VALUE_SIZE) for label, _c in choices), default=0)
    cols = 1
    for n in (4, 3, 2):
        if longest + BOX + 6 <= width / n - 10:
            cols = n
            break
    cell = width / cols
    rows = []
    for start in range(0, len(choices), cols):
        chunk = choices[start : start + cols]
        wrapped = [pdf.wrap_text(label, VALUE_SIZE, cell - BOX - 16) for label, _c in chunk]
        height = max(len(w) for w in wrapped) * VALUE_LEAD + 4

        def draw(top, chunk=chunk, wrapped=wrapped):
            base = top - 2 - VALUE_SIZE
            items = []
            for i, ((_label, checked), lines) in enumerate(zip(chunk, wrapped, strict=True)):
                cx = x + i * cell
                items += _box(cx, base, checked)
                items += [
                    pdf.Text(cx + BOX + 6, base - j * VALUE_LEAD, line, size=VALUE_SIZE)
                    for j, line in enumerate(lines)
                ]
            return items

        rows.append(Row(height, draw))
    return rows


def writing_lines(count: int, *, x=LEFT + NUM_W, gap=22.0) -> list[Row]:
    def draw(top):
        return [pdf.Line(x, top - gap, RIGHT, top - gap)]

    return [Row(gap + 2, draw) for _ in range(count)]


def signature_row(fields: list[tuple[str, float]], *, x=LEFT + NUM_W, gap=26.0, right_note=""):
    """Lines to sign or write on, each with its caption beneath; ``fields``
    are (caption, share of the width)."""
    width = RIGHT - x
    spacing = 18

    def draw(top):
        base = top - gap
        items, cx = [], x
        usable = width - spacing  # the same widths whether one field or two
        for caption, share in fields:
            w = usable * share
            items.append(pdf.Line(cx, base, cx + w, base))
            items.append(pdf.Text(cx, base - NOTE_SIZE - 2, caption, size=NOTE_SIZE))
            cx += w + spacing
        if right_note:
            items.append(
                pdf.Text(RIGHT, base - NOTE_SIZE - 2, right_note, size=NOTE_SIZE, align="right")
            )
        return items

    return Row(gap + NOTE_LEAD + 4, draw)


# --- The form -----------------------------------------------------------------------


def long_date(day) -> str:
    return f"{day:%B} {day.day}, {day.year}" if day else ""


def recorded_line(response) -> str:
    """An answer already recorded, without its position (the printed form
    shows acknowledgements, never objections)."""
    from django.utils import timezone

    from core.text import single_line

    when = response.signed_on or timezone.localtime(response.created_at).date()
    return (
        f"Already recorded: {single_line(response.signer_name)}, "
        f"{response.signing_as_display}, on {long_date(when)}"
    )


REF_SIZE = 22  # the reference, large enough to copy into an email's subject
QR_MODULE = 2.5


def paper_row(paper: dict) -> Row:
    """The send-it-back box (0.71.0): the reference in large type, its QR
    code, how to email the signed form to the association's inbox, and how
    to answer online instead. ``paper`` from ``arc.paper.form_paper_block``."""
    qr = pdf.QrBlock(paper["qr"], module_pt=QR_MODULE)
    pad = 8
    text_w = WIDTH - qr.side - 3 * pad
    steps = pdf.wrap_text(paper["steps"], VALUE_SIZE, text_w, True)
    online = pdf.wrap_text(paper["online"], NOTE_SIZE, text_w)
    text_h = NOTE_LEAD + REF_SIZE + 6 + len(steps) * VALUE_LEAD + 4 + len(online) * NOTE_LEAD
    height = max(qr.side, text_h) + 2 * pad

    def draw(top):
        x = LEFT + pad
        y = top - pad - NOTE_SIZE
        items = [
            pdf.Rect(LEFT, top - height, WIDTH, height, dashed=False),
            pdf.Text(x, y, "Reference (put it in the email's subject):", size=NOTE_SIZE),
        ]
        y -= REF_SIZE + 4
        items.append(pdf.Text(x, y, paper["reference"], size=REF_SIZE, bold=True))
        y -= 6
        for line in steps:
            y -= VALUE_LEAD
            items.append(pdf.Text(x, y, line, size=VALUE_SIZE, bold=True))
        y -= 4
        for line in online:
            y -= NOTE_LEAD
            items.append(pdf.Text(x, y, line, size=NOTE_SIZE))
        items.append(pdf.PlacedQr(RIGHT - pad - qr.side, top - pad, qr))
        return items

    return Row(height + 4, draw)


WANTED = (
    "a drawing of the proposed alteration, including a site or plot plan, material samples, "
    "photographs, manufacturer's literature and color chips (if applicable), and two 'before' "
    "pictures of the area"
)


def additional_information(files: dict | None) -> list[str]:
    """Item 9. ``files``: the request's plans and photos (``printed`` and
    ``left_out`` lines, or ``not_with_this_copy``); None on a blank paper
    application, which has no request yet."""
    if files is None:
        return [
            f"Please attach {WANTED}. Files you uploaded with this request in the owner "
            "portal are already on file: no need to send them again."
        ]
    if files.get("not_with_this_copy"):
        return [files["not_with_this_copy"]]
    printed, left_out = files.get("printed") or [], files.get("left_out") or []
    if not printed and not left_out:
        return [f"Please attach {WANTED}."]
    lines = []
    if printed:
        lines += [
            "The plans and photos uploaded with this request follow this form. Drawings may be "
            "reduced to fit the page, so don't measure from them:",
            *printed,
        ]
    if left_out:
        lines += ["Uploaded with this request, but not printed here:", *left_out]
    lines.append(f"If it is not among them, please attach {WANTED}.")
    return lines


def draw_form(data: dict) -> bytes:
    """``data``: what ``arc.signoffs.signoff_form_pdf`` gathers."""
    (_style, block), *_rest = pdf.letterhead(data["legal_name"])
    ref = data["reference"]
    letter_top = H_PAGE - 0.6 * 72
    first = [pdf.PlacedLetterhead(LEFT, letter_top - block.height, block, WIDTH)]
    continued = f"{ref} alteration request form (continued)"
    if data.get("paper"):
        continued += f" · Reference {data['paper']['reference']}"
    flow = Flow(continued, letter_top - block.height - 16)
    flow.pages = [first]
    flow.block(paragraph(data["return_to"], size=NOTE_SIZE, lead=NOTE_LEAD))
    flow.space(10)
    flow.block(
        [
            _lines_row(["ALTERATION REQUEST FORM"], LEFT, 15, 19, bold=True),
            *paragraph(
                data.get("intro")
                or f"Reference {ref}. Prefilled from the request in the owners' portal.",
                size=NOTE_SIZE,
                lead=NOTE_LEAD,
            ),
        ]
    )
    flow.space(8)
    if data.get("paper"):
        flow.block([paper_row(data["paper"])])
        flow.space(10)

    flow.block(
        [
            field_row("1.", "Name of owner requesting approval", data["owner"], rule_above=True),
            field_row("", "Approximate date to begin alteration", data["start"]),
            field_row("2.", "Address of unit where alteration will occur", data["address"]),
            field_row("", "Approximate date of completion", data["finish"]),
            field_row("3.", "Phone of applicant", data["phone"]),
            field_row("", "Email address", data["email"]),
        ]
    )
    flow.space(12)
    rows = heading("4.", "Type of alteration") + options(data["types"])
    if data["other_type"]:
        rows += paragraph(
            f"If other, please explain: {data['other_type']}",
            x=LEFT + NUM_W,
            width=WIDTH - NUM_W,
        )
    flow.block(rows)
    flow.space(10)
    rows = heading("5.", "Location (from the nearest unit)") + options(data["locations"])
    if data["location_detail"]:
        rows += paragraph(data["location_detail"], x=LEFT + NUM_W, width=WIDTH - NUM_W)
    flow.block(rows)
    flow.space(10)
    for number, title, answer, blank_lines in (
        (
            "6.",
            "Scope of alteration (what you are asking to do, with approximate dimensions)",
            data["scope"],
            3,
        ),
        (
            "7.",
            "Materials to be used and contractors (materials or shrubs installed or removed, "
            "and quantities)",
            data["materials"],
            2,
        ),
    ):
        rows = heading(number, title)
        if answer:
            rows += paragraph(answer, x=LEFT + NUM_W, width=WIDTH - NUM_W)
        else:
            rows += writing_lines(blank_lines)
        flow.block(rows)
        flow.space(10)

    # 8. The neighbors: a signature that they have been told; no objection boxes.
    intro = heading(
        "8.",
        "Signature of the nearest owners (residing there) to the right and left of your "
        "home, to show they have been made aware of this alteration (not necessary for "
        "like-kind replacement requests)",
    ) + paragraph(
        NEIGHBOR_NOTE, x=LEFT + NUM_W, width=WIDTH - NUM_W, size=NOTE_SIZE, lead=NOTE_LEAD
    )
    for n, neighbor in enumerate(data["neighbors"]):
        rows = intro if n == 0 else []  # the item's heading stays with its first neighbor
        rows.append(Row(8, lambda top: []))
        rows += paragraph(
            neighbor["heading"],
            x=LEFT + NUM_W,
            width=WIDTH - NUM_W,
            size=VALUE_SIZE,
            lead=VALUE_LEAD,
            bold=True,
        )
        for line in neighbor["recorded"]:
            rows += paragraph(
                line, x=LEFT + NUM_W, width=WIDTH - NUM_W, size=NOTE_SIZE, lead=NOTE_LEAD
            )
        rows.append(signature_row([("Name (print)", 0.68), ("Date", 0.32)]))
        rows.append(signature_row([("Signature", 0.68)], right_note=neighbor["reference"]))
        if data.get("paper") and neighbor.get("reference"):
            # The neighbor's own row shows the form's reference too, so a
            # page emailed on its own still names its request.
            rows += paragraph(
                f"Form reference {data['paper']['reference']}",
                x=LEFT + NUM_W,
                width=WIDTH - NUM_W,
                size=NOTE_SIZE,
                lead=NOTE_LEAD,
            )
        flow.block(rows, keep_first=len(rows))
    flow.space(12)

    rows = heading("9.", "Additional information")
    for line in additional_information(data.get("files")):
        rows += paragraph(line, x=LEFT + NUM_W, width=WIDTH - NUM_W)
    flow.block(rows)
    flow.space(10)
    flow.block(
        heading("10.", "Conditions")
        + paragraph(
            data["conditions"],
            x=LEFT + NUM_W,
            width=WIDTH - NUM_W,
            size=LABEL_SIZE,
            lead=LABEL_LEAD,
        ),
        keep_first=6,
    )
    flow.space(10)
    flow.block(
        heading("", "Notes")
        + writing_lines(2)
        + [signature_row([("Owner signature", 0.68), ("Date", 0.32)], gap=34)],
        keep_first=4,
    )
    pages = flow.pages
    for n, page in enumerate(pages, start=1):
        page += pdf.footer_items(block.footer, n, len(pages), MARGIN)
    return pdf.render_placed(pages, title=f"{ref} alteration request form")
