"""The Signing Details sheet (D-VERIFY-REDESIGN, owner 2026-12-29: "a bit of a
mess"): who signed, their signatures, when, and what they agreed to, on a page
with the facts first. It ends a signed PDF whose signatures are not all on its
own pages, and the board and the signers download it by itself for any completed
signing (``esign.record_pdf``). Not the public certificate
(``verify_certificate``), which shows less."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.utils import timezone

from core import pdf
from documents import drawn_page as dp

W, H = pdf.PAGE_W, pdf.PAGE_H
LEFT, RIGHT = 45.0, W - 45.0
TOP, FOOT = H - 40.0, 58.0  # under FOOT is the signing's own line (``esign_pdf``)
RED = "#9d1c12"
COLS = (LEFT + 8, LEFT + 158, LEFT + 296, LEFT + 412)
ROOM = (142, 128, 108, 100)
NUMBERS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]


@dataclass
class Row:
    name: str
    under: str  # the office or capacity signed in
    at: object
    method: str
    same: bool  # shown the document that was signed
    shown: str = ""  # the start of the fingerprint of the file shown, when it differs
    wording: str = ""  # the version of the consent agreed to
    picture: object = None  # core.pdf.SignatureBox


@dataclass
class Facts:
    ref: str
    title: str
    completed: object
    pages: int
    asked: int  # signers in all
    sent: str  # who sent it and when
    order: str
    file: str  # library version and file name
    fingerprint: str
    consent: list[tuple[str, str]]  # (version or "", the wording agreed to)
    capacity: str = ""  # who they signed for, when the same for everyone
    rows: list[Row] = field(default_factory=list)
    history: list[str] = field(default_factory=list)
    seal: str = ""  # about the digital seal
    by_code: bool = True  # Verify finds it by its code (not an executive session's)
    record: bool = False  # the sheet by itself, beside the signed PDF


class _Sheet:
    """The pages so far and how far down the last one is."""

    def __init__(self, ref: str, accent: str):
        self.ref, self.accent = ref, accent
        self.pages: list[dp.Page] = []
        self.y = 0.0
        self.new()

    def new(self) -> None:
        self.page = dp.Page(W, H)
        self.pages.append(self.page)
        self.y = TOP
        if len(self.pages) > 1:
            words = f"Signing Details, continued · {self.ref}"
            self.page.text(LEFT, TOP - 8, words, dp.SANS, 8, dp.MUTED)
            self.y = TOP - 30

    def need(self, height: float) -> bool:
        """Room for ``height`` more points, on a new page if not here."""
        if self.y - height >= FOOT:
            return False
        self.new()
        return True

    def lines(self, words: str, size=9.0, font=dp.SANS, color=dp.INK) -> None:
        for line in dp.whole(words, font, size, RIGHT - LEFT - 16):
            self.need(size * 1.45)
            self.y -= size * 1.45
            self.page.text(LEFT + 8, self.y, line, font, size, color)

    def part(self, heading: str, *paragraphs: str) -> None:
        self.need(52)
        self.y -= 24
        self.page.text(LEFT + 8, self.y, heading, dp.SANS_BOLD, 10, self.accent)
        self.y -= 2
        for n, words in enumerate(paragraphs):
            self.y -= 4 if n and len(words) > 200 else 0
            self.lines(words)


def _number(n: int) -> str:
    return NUMBERS[n] if n < len(NUMBERS) else str(n)


def _agreed(rows: list[Row], version: str) -> str:
    return f" ({', '.join(r.name for r in rows if r.wording == version)})"


def _everyone(f: Facts) -> str:
    n = len(f.rows)
    if any(not r.same for r in f.rows):
        return "Somebody was shown another file than the one signed here: see DIFFERS above."
    if n == 1:
        words = "The signer was shown this document and agreed to sign it electronically."
    else:
        who = "Both" if n == 2 else f"All {_number(n)}"
        words = f"{who} signers were shown the same document and agreed to sign it electronically."
    if f.capacity:
        words += f" {'The signer' if n == 1 else 'Each'} signed for {f.capacity}."
    return words


def _top(s: _Sheet, f: Facts, logo, image: str, name: str) -> None:
    page = s.page
    right = RIGHT
    if logo is not None:
        w = logo.logo_size()[0]
        page.ops += pdf._letterhead_ops(logo, right - w, TOP - 33, w, image)
        right -= w + 8
    if name:
        size = 9.0
        while size > 5 and len(dp.whole(name, dp.SANS, size, 150)) > 3:
            size -= 0.5
        lines = dp.whole(name, dp.SANS, size, 150)
        for i, line in enumerate(lines):
            y = TOP - 19 + 5.5 * (len(lines) - 1) - 11 * i
            page.text(right, y, line, dp.SANS, size, align="right")
        right -= 158
    page.text(LEFT, TOP - 18, "Signing Details", dp.SANS_BOLD, 21, s.accent)
    lines = dp.whole(f.title, dp.SANS_BOLD, 12, max(right - LEFT, 200))
    s.y = TOP - 20
    for line in lines:
        s.y -= 16
        page.text(LEFT, s.y, line, dp.SANS_BOLD, 12)
    s.y -= 10
    page.line(LEFT, RIGHT, s.y, s.accent, 1.5)
    s.y -= 56
    page.tint(LEFT, s.y, RIGHT - LEFT, 43)
    y = s.y + 28
    page.fact(LEFT + 12, y, "Verification code", f.ref, 130, dp.MONO_BOLD)
    done = f"{dp.day(f.completed)}, {dp.clock(f.completed)}"
    page.fact(LEFT + 158, y, "Completed", done, 210)
    page.fact(LEFT + 384, y, "Pages signed", str(f.pages), 45)
    page.fact(LEFT + 442, y, "Signatures", f"{len(f.rows)} of {f.asked}", 70)
    s.y -= 8


def _head(s: _Sheet) -> None:
    s.y -= 14
    heads = ("Signer", "Signature", "Signed", "Confirmed with")
    for x, label in zip(COLS, heads, strict=True):
        s.page.text(x, s.y, label, dp.SANS, 8, dp.MUTED)
    s.y -= 6
    s.page.line(LEFT, RIGHT, s.y, s.accent, 1)


def _whole(words: str, font: str, size: float, room: float) -> tuple[list[str], float]:
    """(lines, size) with nothing cut: smaller type for a word wider than the column,
    and at the smallest size it goes on over the next line."""
    longest = max((dp.width(w, font, 1) for w in words.split()), default=0)
    size = max(min(size, int(room / longest * 10) / 10 if longest else size), 7)
    return dp.whole(words, font, size, room), size


def _row(s: _Sheet, r: Row, names: dict) -> None:
    # A record: names and offices are printed whole, on as many lines as they take.
    said, size = _whole(r.name, dp.SANS_BOLD, 11, ROOM[0])
    lines = [(x, dp.SANS_BOLD, size, dp.INK) for x in said]
    if r.under:
        under, size = _whole(r.under, dp.SANS, 8.5, ROOM[0])
        lines += [(x, dp.SANS, size, dp.MUTED) for x in under]
    height = max(38.0, 13.0 + 12 * len(lines))
    if s.need(height):
        _head(s)
    page, mid = s.page, s.y - height / 2
    y = mid + 6 * len(lines) - 9
    for words, font, size, color in lines:
        page.text(COLS[0], y, words, font, size, color)
        y -= 12
    if r.picture is not None:
        w, h = pdf.fit_box(r.picture.logo, ROOM[1], 24)
        page.picture(COLS[1], mid - h / 2, w, h, names[id(r.picture.logo)])
    else:
        typed, size = _whole(f"/s/ {r.name}", dp.SANS, 10, ROOM[1])
        for n, line in enumerate(typed):
            page.text(COLS[1], mid - 9 + 6 * len(typed) - 12 * n, line, dp.SANS, size)
    page.text(COLS[2], mid + 2, dp.day(r.at), dp.SANS, 10)
    page.text(COLS[2], mid - 11, dp.clock(r.at), dp.SANS, 10)
    if r.same:
        page.yes(COLS[3], mid - 3, r.method, s.accent)
    else:
        page.text(COLS[3], mid + 5, r.method, dp.SANS, 9.5)
        page.text(COLS[3], mid - 5, "File shown: DIFFERS", dp.SANS_BOLD, 9, RED)
        page.text(COLS[3], mid - 15, f"({r.shown}...)", dp.SANS, 8, RED)
    s.y -= height
    page.line(LEFT, RIGHT, s.y)


def make(f: Facts) -> bytes:
    """The sheet's pages as a PDF."""
    ((_style, head),) = pdf.letterhead(footer=False)
    logo = pdf.Letterhead("", head.logo, 33) if head.logo is not None else None
    boxes = [r.picture for r in f.rows if r.picture is not None]
    blocks = ([logo] if logo else []) + boxes
    images, alphas = pdf._resources(blocks)
    names = pdf._image_names(images, blocks)
    s = _Sheet(f.ref, dp.accent())
    image = names.get(id(logo.logo), "/Im1") if logo else "/Im1"
    _top(s, f, logo, image, head.name or "")
    _head(s)
    for r in f.rows:
        _row(s, r, names)
    s.y -= 6
    s.lines(f"{_everyone(f)} Sent for signing by {f.sent}. Order of signing: {f.order}.")
    if f.history:
        s.part("What happened before everyone signed", *f.history)
    one = len(f.consent) == 1
    s.part(
        "What the signer agreed to" if len(f.rows) == 1 else "What each signer agreed to",
        *(f"Wording {v}{'' if one else _agreed(f.rows, v)}: “{words}”" for v, words in f.consent),
    )
    here = "add the signed PDF (not this sheet)" if f.record else "add this PDF"
    s.part(
        "How to check the signed PDF" if f.record else "How to check this file",
        f"Go to {pdf.portal_address()}/verify and "
        + (f"type the code, or {here}. " if f.by_code else f"{here}. ")
        + ("" if f.by_code else "The code alone finds nothing for a private document. ")
        + f.seal,
    )
    s.need(56)
    s.y -= 22
    label = "Fingerprint of the document before signing (SHA-256)"
    s.page.text(LEFT + 8, s.y, label, dp.SANS, 8, dp.MUTED)
    s.lines(f.fingerprint, 9, dp.MONO)
    s.lines(f.file, 8, color=dp.MUTED)
    if f.record:
        made = f"Made from the portal's records on {pdf.long_date(timezone.localdate())}"
        for n, page in enumerate(s.pages, start=1):
            words = f"{made} · sheet {n} of {len(s.pages)}"
            page.text(W / 2, 34, words, dp.SANS, 8, dp.MUTED, "center")
    title = f"Signing Details {f.ref}"
    ops = [p.ops for p in s.pages]
    return pdf._document(ops, W, H, title, images=images, alphas=alphas, serif=True)
