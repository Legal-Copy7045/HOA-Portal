"""The changes booklet of an amendment ballot, easier to read (owner
2026-12-21: "is there anything we can do to make it easier to read? Its a bit
dry - I'm OK with a color version if everyone can get a color version through
email/the portal"; "bear in mind it needs a print version for postgrid").

Two editions from one layout:

- color (``color=True``): emailed as a PDF and downloaded from the ballot
  page. Taken-out words red and crossed out, added words green, bold and
  underlined, a colored tag for each type of change.
- print (``color=False``): what the print-and-mail service prints, in black
  and white (D-AMEND-PAPER: nothing relies on color): taken-out words in
  [square brackets], added words bold and underlined, gray boxes.

A cover page (the deadline, the meeting, why the board proposes them, "At a
glance" with one line per amendment, how to read the changes, how to vote),
then each amendment: its number, heading, where it is, a type tag, the one
line in brief, the change marked, Why, What it means for you, and the text
today and as it would read side by side.

The pages are drawn here as PDF operators (``core.pdf.render_pages`` and the
("ops", pages) part of ``render_parts``): the house flow layout has no color,
columns or crossed-out text."""

from __future__ import annotations

import re
from dataclasses import dataclass

from core import pdf
from governance.models_amendments import AmendDocument, AmendKind, Amendment, AmendmentBallot

W, H = pdf.PAGE_W, pdf.PAGE_H
MARGIN = 54
TOP = H - 50
FLOOR = 58  # the lowest baseline of the content (the footer sits below)
WIDTH = W - 2 * MARGIN

# Colors (r, g, b); the print edition maps each to black or a gray.
INK = (0.114, 0.141, 0.200)
MUTED = (0.353, 0.392, 0.459)
BRAND = (0.141, 0.329, 0.235)
RED = (0.706, 0.137, 0.094)
GREEN = (0.078, 0.424, 0.180)
LINE = (0.867, 0.886, 0.918)
WHITE = (1, 1, 1)
PANEL = (0.984, 0.988, 0.996)
WHY_BG, MEANS_BG, MEANS_BAR = (0.933, 0.965, 0.945), (1, 0.973, 0.910), (0.784, 0.541, 0.071)
MOVE_BG, MOVE_FG = (0.965, 0.937, 0.988), (0.365, 0.169, 0.541)

KIND_TAGS = {
    AmendKind.CHANGE: ("Wording change", (0.890, 0.937, 0.992), (0.086, 0.310, 0.549)),
    AmendKind.REWRITE: ("Rewritten", (0.992, 0.945, 0.863), (0.541, 0.322, 0.0)),
    AmendKind.STRIKE: ("Removed", (0.992, 0.902, 0.902), (0.608, 0.110, 0.110)),
    AmendKind.ADD: ("New section", (0.886, 0.961, 0.910), (0.110, 0.420, 0.220)),
    AmendKind.MOVE: ("Moved", MOVE_BG, MOVE_FG),
}

NORMAL, BOLD, DEL, INS = "n", "b", "del", "ins"
BREAK = "\n"  # a line break inside a run (a new paragraph or clause)


def tag_of(a: Amendment) -> str:
    """The type tag's words: "Moved and reworded" for a move that also
    changes its wording."""
    if a.reworded:
        return "Moved and reworded"
    return KIND_TAGS[a.kind][0]


def where_of(a: Amendment) -> str:
    """Where it is: "Bylaws § 3.2", "Bylaws § 11.6 (new)", or for a move
    "Declaration § 6.3 to Bylaws § 9.4"."""
    if a.kind == AmendKind.MOVE and a.moves_to_document:
        to = AmendDocument(a.moves_to_document).label
        return f"{a.label} to {to} § {a.moves_to_section}"
    if a.kind == AmendKind.ADD:
        return f"{a.label} (new)"
    return a.label


def in_brief(a: Amendment) -> str:
    """The amendment in one line: the board's own line, else its heading,
    else where it is."""
    return (a.summary or a.heading or where_of(a)).strip()


@dataclass
class _Seg:
    x: float
    text: str
    kind: str


class _Pages:
    """A page-by-page drawing with a cursor (``y``: the next line's top)."""

    def __init__(self, color: bool, title: str):
        self.color = color
        self.title = title
        self.pages: list[list[str]] = []
        self.ops: list[str] = []
        self.y = TOP
        self.new_page()

    # --- color ---------------------------------------------------------------

    def _gray(self, rgb) -> float:
        """The print edition's gray for a color: text black, fills light."""
        lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
        if lum < 0.75:
            return 0.0
        return 0.93 if lum < 0.97 else 1.0

    def fill(self, rgb) -> str:
        if self.color:
            return f"{rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg"
        return f"{self._gray(rgb):.2f} g"

    def stroke(self, rgb) -> str:
        if self.color:
            return f"{rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} RG"
        return f"{min(self._gray(rgb), 0.55):.2f} G"

    # --- pages ---------------------------------------------------------------

    def new_page(self) -> None:
        if self.ops or not self.pages:
            if self.pages or self.ops:
                self.pages.append(self.ops)
            self.ops = []
        self.y = TOP

    def need(self, h: float) -> None:
        if self.y - h < FLOOR and self.y < TOP:
            self.new_page()

    def finish(self) -> list[list[str]]:
        pages = [*self.pages, self.ops] if self.ops else list(self.pages)
        total = len(pages)
        out = []
        for n, ops in enumerate(pages, 1):
            text = f"{self.title} - page {n} of {total}"
            size = 8
            x = (W - pdf.text_width(text, size)) / 2
            out.append(
                [*ops, "q", self.fill(MUTED), *self._text_ops(x, 30, text, size, False), "Q"]
            )
        return out

    # --- shapes --------------------------------------------------------------

    def rect(self, x, y, w, h, fill=None, line=None, r: float = 0, width: float = 0.75):
        """A (rounded) rectangle with its bottom-left at (x, y)."""
        ops = ["q"]
        if fill is not None:
            ops.append(self.fill(fill))
        if line is not None:
            ops += [self.stroke(line), f"{width:.2f} w"]
        if r:
            k = 0.5523 * r
            x2, y2 = x + w, y + h

            def c(*pts) -> str:
                return " ".join(f"{v:.2f}" for v in pts) + " c"

            ops += [
                f"{x + r:.2f} {y:.2f} m",
                f"{x2 - r:.2f} {y:.2f} l",
                c(x2 - r + k, y, x2, y + r - k, x2, y + r),
                f"{x2:.2f} {y2 - r:.2f} l",
                c(x2, y2 - r + k, x2 - r + k, y2, x2 - r, y2),
                f"{x + r:.2f} {y2:.2f} l",
                c(x + r - k, y2, x, y2 - r + k, x, y2 - r),
                f"{x:.2f} {y + r:.2f} l",
                c(x, y + r - k, x + r - k, y, x + r, y),
                "h",
            ]
        else:
            ops.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re")
        ops.append("B" if fill is not None and line is not None else ("f" if fill else "S"))
        ops.append("Q")
        self.ops += ops

    def hline(self, x1, x2, y, rgb, width: float = 0.75) -> None:
        self.ops += ["q", self.stroke(rgb), f"{width:.2f} w"]
        self.ops += [f"{x1:.2f} {y:.2f} m", f"{x2:.2f} {y:.2f} l", "S", "Q"]

    def arrow(self, x, y, length: float, rgb) -> None:
        """A right arrow from (x, y), its shaft at height y."""
        self.ops += ["q", self.stroke(rgb), self.fill(rgb), "1.4 w"]
        self.ops += [f"{x:.2f} {y:.2f} m", f"{x + length - 5:.2f} {y:.2f} l", "S"]
        self.ops += [
            f"{x + length:.2f} {y:.2f} m",
            f"{x + length - 6:.2f} {y + 3.5:.2f} l",
            f"{x + length - 6:.2f} {y - 3.5:.2f} l",
            "h",
            "f",
            "Q",
        ]

    # --- text ----------------------------------------------------------------

    @staticmethod
    def _text_ops(x, y, text, size, bold) -> list[str]:
        font = "/F2" if bold else "/F1"
        return [
            "BT",
            f"{font} {size:.2f} Tf",
            f"{x:.2f} {y:.2f} Td",
            f"({pdf.escape(text)}) Tj",
            "ET",
        ]

    def text(self, x, y, text, size, rgb=INK, bold=False) -> None:
        self.ops += ["q", self.fill(rgb), *self._text_ops(x, y, text, size, bold), "Q"]

    def runs_for_print(self, runs):
        """The print edition's marks: taken-out words in [brackets]."""
        if self.color:
            return runs
        out = []
        for text, kind in runs:
            if kind == DEL and text.strip():
                # The spaces and line breaks around stay outside the brackets (review SIR-505).
                lead = text[: len(text) - len(text.lstrip())]
                trail = text[len(text.rstrip()) :]
                text = f"{lead}[{text.strip()}]{trail}"
            out.append((text, kind))
        return out

    def wrap(self, runs, size: float, width: float) -> list[list[_Seg]]:
        """Runs of (text, kind) wrapped to ``width``: each line a list of
        segments (x from the line's start, text, kind); a run of words in one
        kind is one segment, so its line or underline crosses the spaces."""
        runs = self.runs_for_print(runs)
        atoms: list[tuple[str, str, bool]] = []  # (word or BREAK, kind, space before)
        pending = False
        for text, kind in runs:
            text = text.replace("\r\n", "\n")
            for piece in re.split(r"(\n|[^\S\n]+)", text):
                if not piece:
                    continue
                if piece == "\n":
                    # Paragraphs and clauses keep their own lines (review SIR-505).
                    atoms.append((BREAK, kind, False))
                    pending = False
                    continue
                if piece.isspace():
                    pending = True
                    continue
                # A taken-out word right beside an added one gets a space
                # ("in out of view", never "inout of view").
                if atoms and atoms[-1][1] != kind and {atoms[-1][1], kind} == {DEL, INS}:
                    pending = True
                atoms.append((piece, kind, pending))
                pending = False
        lines: list[list[_Seg]] = [[]]
        x = 0.0
        # safe_text trims a lone space, so measure one between two letters.
        space = pdf.text_width("a a", size) - 2 * pdf.text_width("a", size)
        breaks = 0
        for word, kind, before in atoms:
            if word == BREAK:
                breaks += 1
                if breaks <= 2:  # at most one empty line between paragraphs
                    lines.append([])
                    x = 0.0
                continue
            breaks = 0
            bold = kind in (BOLD, INS)
            for part in self._fit_word(word, size, bold, width):
                w = pdf.text_width(part, size, bold)
                line = lines[-1]
                gap = space if (before and line) else 0.0
                if line and x + gap + w > width:
                    lines.append([])
                    line, x, gap = lines[-1], 0.0, 0.0
                if line and line[-1].kind == kind:
                    line[-1].text += (" " if gap else "") + part
                else:
                    line.append(_Seg(x + gap, part, kind))
                x += gap + w
                before = False
        while lines and not lines[-1]:
            lines.pop()
        while lines and not lines[0]:
            lines.pop(0)
        return lines

    @staticmethod
    def _fit_word(word: str, size: float, bold: bool, width: float) -> list[str]:
        """A word wider than the line (a long web address) cut into pieces that
        fit (review SIR-506); any other word as it is."""
        if pdf.text_width(word, size, bold) <= width:
            return [word]
        parts, current = [], ""
        for ch in word:
            if current and pdf.text_width(current + ch, size, bold) > width:
                parts.append(current)
                current = ""
            current += ch
        return [*parts, current] if current else parts

    def draw_line(self, segs: list[_Seg], x0: float, y: float, size: float, rgb=INK) -> None:
        for seg in segs:
            bold = seg.kind in (BOLD, INS)
            color = {DEL: RED, INS: GREEN}.get(seg.kind, rgb)
            x = x0 + seg.x
            self.text(x, y, seg.text, size, color, bold)
            w = pdf.text_width(seg.text, size, bold)
            if seg.kind == INS:
                self.hline(x, x + w, y - 1.6, color, 0.8)
            elif seg.kind == DEL and self.color:
                self.hline(x, x + w, y + size * 0.3, color, 0.9)

    def para(self, runs, size=10.5, lead=None, rgb=INK, x=MARGIN, width=WIDTH, after=6.0):
        lead = lead or size * 1.42
        for segs in self.wrap(runs, size, width):
            self.need(lead)
            self.y -= lead
            self.draw_line(segs, x, self.y + (lead - size) * 0.5, size, rgb)
        self.y -= after

    def heading(self, text: str, size=13.0, rgb=BRAND, before=10.0) -> None:
        self.need(before + size * 1.4 + 30)
        self.y -= before + size * 1.2
        self.text(MARGIN, self.y, text, size, rgb, True)
        self.y -= 6

    def tag(self, x: float, baseline: float, text: str, bg, fg) -> float:
        """A small rounded tag; returns its width."""
        size = 7.5
        w = pdf.text_width(text, size, True) + 12
        if self.color:
            self.rect(x, baseline - 3.5, w, 12.5, fill=bg, r=6)
        else:
            self.rect(x, baseline - 3.5, w, 12.5, line=INK, r=6, width=0.7)
        self.text(x + 6, baseline, text, size, fg, True)
        return w

    def box(self, label: str, runs, bg, bar=None, border=None, size=10.5) -> None:
        """A shaded box: a small label, then the text; split across pages
        when it is taller than the room left."""
        pad, lead, label_h = 9.0, size * 1.42, 14.0
        inner = WIDTH - 2 * pad - (4 if bar else 0)
        lines = self.wrap(runs, size, inner)
        rows: list = [("label", label)] + [("line", s) for s in lines]
        i = 0
        first = True
        while i < len(rows):
            room = self.y - FLOOR - 2 * pad - 6
            take, h = 0, 0.0
            for kind, _v in rows[i:]:
                step = label_h if kind == "label" else lead
                if h + step > room and take:
                    break
                take, h = take + 1, h + step
            if first and take < min(len(rows), 3) and self.y < TOP:
                self.new_page()
                first = False
                continue
            first = False
            top = self.y - 4
            bottom = top - h - 2 * pad
            self.rect(MARGIN, bottom, WIDTH, top - bottom, fill=bg, line=border, r=6, width=0.6)
            if bar:
                self.ops += [
                    "q",
                    self.fill(bar),
                    f"{MARGIN:.2f} {bottom:.2f} 3.5 {top - bottom:.2f} re",
                    "f",
                    "Q",
                ]
            x = MARGIN + pad + (4 if bar else 0)
            y = top - pad
            for kind, value in rows[i : i + take]:
                if kind == "label":
                    y -= label_h
                    self.text(x, y + 3, value.upper(), 7.5, MUTED, True)
                else:
                    y -= lead
                    self.draw_line(value, x, y + (lead - size) * 0.5, size)
            i += take
            self.y = bottom - 6
            if i < len(rows):
                self.new_page()

    def two_boxes(self, left: tuple[str, str], right: tuple[str, str], size=9.5) -> None:
        """Today's text and the text as it would read, side by side; stacked
        when they would not fit on one page."""
        gap, pad, lead, label_h = 10.0, 8.0, size * 1.38, 13.0
        col = (WIDTH - gap) / 2
        l_lines = self.wrap([(left[1], NORMAL)], size, col - 2 * pad)
        r_lines = self.wrap([(right[1], NORMAL)], size, col - 2 * pad)
        h = label_h + max(len(l_lines), len(r_lines)) * lead + 2 * pad
        if h > TOP - FLOOR - 20:
            for label, text in (left, right):
                self.box(label, [(text, NORMAL)], WHITE, border=LINE, size=size)
            return
        self.need(h + 8)
        top = self.y - 4
        for i, ((label, _t), lines) in enumerate(((left, l_lines), (right, r_lines))):
            x = MARGIN + i * (col + gap)
            self.rect(x, top - h, col, h, fill=WHITE, line=LINE, r=5, width=0.6)
            y = top - pad - label_h
            self.text(x + pad, y + 3, label.upper(), 7.5, MUTED, True)
            for segs in lines:
                y -= lead
                self.draw_line(segs, x + pad, y + (lead - size) * 0.5, size, (0.227, 0.263, 0.329))
        self.y = top - h - 8


# --- The booklet ---------------------------------------------------------------------------


def _association() -> str:
    from core.site_name import short_name

    return short_name()


def _vote_by(ballot: AmendmentBallot) -> str:
    from governance import amendments, window

    meeting = ballot.meeting
    parts = []
    closes = amendments.closes_at(ballot) or meeting.starts_at
    if closes:
        parts.append(f"Vote by {window.when(closes)}")
    where = meeting.title + (f", {meeting.location}" if meeting.location else "")
    parts.append(where)
    return " - ".join(parts)


def _redline(before: str, after: str) -> list:
    from governance import redline

    kinds = {redline.SAME: NORMAL, redline.REMOVED: DEL, redline.ADDED: INS}
    return [(text, kinds[kind]) for kind, text in redline.pieces(before, after)]


def _plain(text: str) -> list:
    """Text as one run, its paragraphs kept (review SIR-505)."""
    lines = [" ".join(line.split()) for line in (text or "").strip().splitlines()]
    return [("\n".join(lines), NORMAL)]


def _cover(p: _Pages, ballot: AmendmentBallot, rows: list[Amendment]) -> None:
    # The band.
    title_lines = p.wrap([(ballot.title, BOLD)], 20, WIDTH - 36)
    h = 24 + 12 + len(title_lines) * 25 + 20
    top = p.y
    p.rect(MARGIN, top - h, WIDTH, h, fill=BRAND if p.color else (0.93, 0.93, 0.93), r=8)
    fg = WHITE if p.color else INK
    p.text(MARGIN + 18, top - 22, f"{_association()} - Proposed amendments".upper(), 8.5, fg, True)
    y = top - 26
    for segs in title_lines:
        y -= 25
        for s in segs:
            p.text(MARGIN + 18 + s.x, y, s.text, 20, fg, True)
    p.text(MARGIN + 18, y - 20, _vote_by(ballot), 10, fg)
    p.y = top - h - 4

    p.heading("Why the board proposes these")
    p.para(_plain(ballot.purpose))
    n = len(rows)
    p.para(
        _plain(
            f"There {'are' if n != 1 else 'is'} {n} amendment{'s' if n != 1 else ''}. "
            + (
                "Each is its own question: you can vote For some and Against others."
                if n != 1
                else "It is one question: vote For or Against."
            )
        )
    )

    p.heading("At a glance")
    cols = (22, 248, 120)  # number, what changes, where; the tag takes the rest
    xs = [MARGIN, MARGIN + cols[0], MARGIN + cols[0] + cols[1] + 8]
    xs.append(xs[2] + cols[2] + 6)
    p.need(20)
    p.y -= 12
    for x, label in zip(xs, ("", "WHAT CHANGES", "WHERE", "TYPE"), strict=True):
        p.text(x, p.y, label, 7.5, MUTED, True)
    p.y -= 5
    p.hline(MARGIN, MARGIN + WIDTH, p.y, BRAND, 1.6)
    for a in rows:
        what = p.wrap(_plain(in_brief(a)), 10, cols[1])
        where = p.wrap(_plain(where_of(a)), 9.5, cols[2])
        lead = 13.5
        h = max(len(what), len(where), 1) * lead + 10
        p.need(h)
        top = p.y - 5
        p.text(xs[0], top - 12, str(a.position), 13, BRAND, True)
        for i, segs in enumerate(what):
            p.draw_line(segs, xs[1], top - 11 - i * lead, 10)
        for i, segs in enumerate(where):
            p.draw_line(segs, xs[2], top - 11 - i * lead, 9.5, MUTED)
        _label, bg, fg = KIND_TAGS[a.kind]
        p.tag(xs[3], top - 11, tag_of(a), bg, fg)
        p.y = top - h + 5
        p.hline(MARGIN, MARGIN + WIDTH, p.y, LINE, 0.6)

    p.heading("How to read the changes")
    if p.color:
        legend = [
            ("Red, crossed-out words", DEL),
            (" are taken out. ", NORMAL),
            ("Green, underlined words", INS),
            (" are added. Black words stay the same. ", NORMAL),
        ]
    else:
        legend = [
            ("Words in square brackets", DEL),
            (" are taken out. ", NORMAL),
            ("Bold, underlined words", INS),
            (" are added. Other words stay the same. ", NORMAL),
        ]
    legend.append(
        ("Each amendment also shows its text today and as it would read, in full.", NORMAL)
    )
    p.box("Key", legend, PANEL, border=LINE, size=10)

    p.heading("How to vote")
    p.para(
        _plain(
            "Online: sign in to the portal and open Votes. On paper: mark For or Against for "
            "each amendment on your home's paper ballot, sign it, and send it back as the "
            "ballot says. The first ballot received for your home counts; if it votes "
            "online before the teller checks its paper ballot, the online ballot counts."
        )
    )


def _amendment(p: _Pages, a: Amendment) -> None:
    p.need(150)
    top = p.y
    num = str(a.position)
    p.text(MARGIN, top - 26, num, 28, BRAND, True)
    x = MARGIN + pdf.text_width(num, 28, True) + 12
    heading = a.heading or ("New section" if a.kind == AmendKind.ADD else a.label)
    # A long heading wraps (review SIR-001/SIR-506); where and the tag go under it.
    head_lines = p.wrap([(heading, BOLD)], 15, W - MARGIN - x)
    y = top - 12
    for i, segs in enumerate(head_lines):
        if i:
            y -= 18
        for seg in segs:
            p.text(x + seg.x, y, seg.text, 15, INK, True)
    where = where_of(a)
    tag = tag_of(a)
    _label, bg, fg = KIND_TAGS[a.kind]
    y -= 15
    tag_w = pdf.text_width(tag, 7.5, True) + 12
    where_room = W - MARGIN - x - tag_w - 8
    where_lines = p.wrap(_plain(where), 9.5, where_room)
    for i, segs in enumerate(where_lines):
        p.draw_line(segs, x, y - i * 12, 9.5, MUTED)
    last = where_lines[-1] if where_lines else []
    end = max((s.x + pdf.text_width(s.text, 9.5) for s in last), default=0)
    p.tag(x + end + 8, y - (len(where_lines) - 1) * 12, tag, bg, fg)
    p.y = min(top - 34, y - (len(where_lines) - 1) * 12 - 7)
    p.hline(MARGIN, MARGIN + WIDTH, p.y, BRAND, 2)
    p.y -= 4
    p.para([(in_brief(a), BOLD)], size=12, after=4)

    if a.kind == AmendKind.MOVE:
        to = AmendDocument(a.moves_to_document).label if a.moves_to_document else ""
        h = 30
        p.need(h + 8)
        top = p.y - 4
        p.rect(MARGIN, top - h, WIDTH, h, fill=MOVE_BG, r=6)
        left = f"{a.label}"
        p.text(MARGIN + 12, top - 19, left, 10.5, INK, True)
        ax = MARGIN + 12 + pdf.text_width(left, 10.5, True) + 10
        p.arrow(ax, top - 15.5, 24, MOVE_FG)
        p.text(ax + 34, top - 19, f"{to} § {a.moves_to_section}", 10.5, INK, True)
        note = (
            "Moved and reworded. One vote covers both."
            if a.reworded
            else "Moved word for word. The wording does not change."
        )
        p.text(MARGIN + WIDTH - 12 - pdf.text_width(note, 9), top - 19, note, 9, MUTED)
        p.y = top - h - 6

    if a.kind == AmendKind.CHANGE or a.reworded:
        p.box("The change", _redline(a.current_text, a.proposed_text), PANEL, border=LINE)
    elif a.kind == AmendKind.STRIKE:
        p.box("Taken out", [(_plain(a.current_text)[0][0], DEL)], PANEL, border=LINE)
        p.para(
            [
                ("Once taken out, the section reads ", NORMAL),
                (f"§ {a.section} Deleted by amendment.", BOLD),
                (" Its number is kept and never reused.", NORMAL),
            ],
            size=10,
        )
        if a.applies_instead.strip():
            p.box("What applies instead", _plain(a.applies_instead), PANEL, border=LINE)
    elif a.kind == AmendKind.ADD:
        p.box(f"The new section § {a.section}", _plain(a.proposed_text), PANEL, border=LINE)

    p.box("Why", _plain(a.reason), WHY_BG, bar=BRAND)
    p.box("What it means for you", _plain(a.impact), MEANS_BG, bar=MEANS_BAR)

    if a.kind == AmendKind.MOVE:
        to = AmendDocument(a.moves_to_document).label if a.moves_to_document else ""
        p.two_boxes(
            (f"Today - {a.label}", a.current_text),
            (f"As it would read - {to} § {a.moves_to_section}", a.proposed_text or a.current_text),
        )
    elif a.kind in (AmendKind.CHANGE, AmendKind.REWRITE):
        right = "Rewritten in full" if a.kind == AmendKind.REWRITE else "As it would read"
        p.two_boxes(("Today", a.current_text), (right, a.proposed_text))


def pages(ballot: AmendmentBallot, *, color: bool) -> list[list[str]]:
    """The booklet's pages as PDF operators: the cover, then every amendment."""
    from governance import amendments

    rows = amendments.amendments(ballot)
    p = _Pages(color, "Proposed amendments")
    _cover(p, ballot, rows)
    for a in rows:
        # One amendment per page (owner 2026-12-21: "putting one change per
        # page in the booklet"); a long one runs on to the next.
        p.new_page()
        _amendment(p, a)
    return p.finish()


def pdf_bytes(ballot: AmendmentBallot, *, color: bool = True) -> bytes:
    """The booklet alone as a PDF (the ballot page's Download the booklet)."""
    return pdf.render_pages(pages(ballot, color=color), title="Proposed amendments")
