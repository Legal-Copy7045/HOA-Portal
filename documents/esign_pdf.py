"""The signed PDF of an envelope (D121): the original pages unchanged, then
a certificate of completion, with a footer stamped on every page
("Signing <ID> · page x of n · fingerprint <first 12 hex>"). Reading a copy
back for the verification page.

pypdf reads the original and writes the result; the certificate page and the
footer overlays are drawn by ``core.pdf`` (escaped Latin-1 text only, so
nothing a person typed reaches the PDF operators). Copies uploaded to the
verification page are hostile: parsing is capped (size, pages) and any error
means "could not be read", never a failed page.
"""

from __future__ import annotations

import io
import re
import time
from dataclasses import dataclass, field

from core import pdf as portal_pdf

MAX_PAGES = 500  # a signed copy is read up to this page
# An original longer than this is refused: its signed copy also holds the certificate.
MAX_ORIGINAL = 450
INSPECT_SECONDS = 10  # reading a copy's footers stops after this long (hostile files)
FOOTER_SIZE = 7
# The footer line's baseline. A print-and-mail service cuts off the lowest quarter inch
# (18 pt) of a page, and so do many printers; the portal's own page footers start above it.
FOOT_Y = 21
FOOT_MIN = 6.0  # a footer line that says how to check the file is never set smaller
FOOT_SIDE = 18.0  # and keeps this far from the page's sides
# A board letter's own footer (D-ONE-SHEET): how to check it, with the code; its
# page number is the letter's, and the fingerprint is in the file's keywords.
LETTER_RE = re.compile(r"enter\s+code\s*(S-[0-9A-Z]{10})")
# Spaces only, never \s: a hostile file's long run of blank lines would be read over and over.
PAGE_RE = re.compile(r"^[ \t]*Page (\d{1,4}) of (\d{1,4})[ \t]*(?:$|To check this letter)", re.M)
# An uploaded PDF signed on its own pages (D-ONE-SHEET-UPLOADS): how to check it
# and the page number on one line; the fingerprint is in the keywords here too.
PAGES_RE = re.compile(r"enter\s+code\s*(S-[0-9A-Z]{10})\W{1,9}page (\d{1,4}) of (\d{1,4})(?!\d)")
KEYWORDS_RE = re.compile(r"esign (S-[0-9A-Z]{10}) ([0-9a-f]{64})")
FOOTER_RE = re.compile(
    r"Signing (S-[0-9A-Z]{10})\W+page (\d{1,4}) of (\d{1,4})\W+fingerprint ([0-9a-f]{12})"
)


class PdfProblem(ValueError):
    """The file is not a PDF the portal can send for signature. ``kind``: why, for a page
    that says it in its own words (password, long, or unreadable)."""

    def __init__(self, message: str, kind: str = "unreadable"):
        super().__init__(message)
        self.kind = kind


def _reader(data: bytes):
    from pypdf import PdfReader

    return PdfReader(io.BytesIO(data), strict=False)


def page_count(data: bytes, limit: int | None = MAX_ORIGINAL) -> int:
    """Pages of a PDF to send. Refuses an unreadable, encrypted, empty or
    over-long file (``limit=None``: any length, for the portal's own signed
    copy)."""
    try:
        reader = _reader(data)
        if reader.is_encrypted:
            raise PdfProblem("The PDF is password-protected: send an unprotected copy.", "password")
        n = len(reader.pages)
        for page in reader.pages[:limit]:
            # A page whose size or turn can't be read can't be signed.
            _seen(page), page.rotation % 180
    except PdfProblem:
        raise
    except Exception as exc:
        raise PdfProblem("The file could not be read as a PDF.") from exc
    if n < 1:
        raise PdfProblem("The PDF has no pages.")
    if limit is not None and n > limit:
        raise PdfProblem(f"The PDF has more than {limit} pages.", "long")
    return n


def footer_text(ref: str, page: int, pages: int, fingerprint: str) -> str:
    return f"Signing {ref} · page {page} of {pages} · fingerprint {fingerprint[:12]}"


MAX_SIDE = 1224.0  # the largest page side drawn on (11 x 17 inches, Tabloid)


def _clamp(v: float) -> float:
    return float(min(max(v, 72.0), MAX_SIDE))


def _overlay(text: str, width: float, height: float):
    width, height = _clamp(width), _clamp(height)
    data = portal_pdf.render_placed(
        [[portal_pdf.Text(width / 2, FOOT_Y, text, size=FOOTER_SIZE, align="center")]],
        width=width,
        height=height,
        title="Footer",
    )
    return _reader(data).pages[0]


def _check_overlay(pieces: list, width: float, height: float):
    """The footer line of a board letter: (words, bold) pieces, centered."""
    from documents.letter_sheet import CHECK_SIZE

    room = _clamp(width) - 2 * (portal_pdf.HOUSE_MARGIN + 52)  # clear of the page number
    return _line_overlay(pieces, width, height, size=CHECK_SIZE, y=portal_pdf.FOOTER_Y, room=room)


def _line_width(pieces: list, size: float) -> tuple[float, float]:
    """(width of the whole line, the gap between two pieces)."""
    gap = portal_pdf.text_width("i i", size) - 2 * portal_pdf.text_width("i", size)
    words = sum(portal_pdf.text_width(t, size, bold) for t, bold in pieces)
    return words + gap * (len(pieces) - 1), gap


def _line_overlay(pieces: list, width: float, height: float, *, size: float, y: float, room: float):
    width, height = _clamp(width), _clamp(height)
    size = float(size)
    while size > FOOT_MIN and _line_width(pieces, size)[0] > room:
        size -= 0.25
    total, gap = _line_width(pieces, size)
    x, items = (width - total) / 2, []
    for text, bold in pieces:
        items.append(portal_pdf.Text(x, y, text, size=size, bold=bold))
        x += portal_pdf.text_width(text, size, bold) + gap
    data = portal_pdf.render_placed([items], width=width, height=height, title="Footer")
    return _reader(data).pages[0]


def foot_fits(data: bytes, pieces: list) -> bool:
    """Whether every page is wide enough for ``pieces`` at its foot."""
    need = _line_width(pieces, FOOT_MIN)[0] + 2 * FOOT_SIDE
    for page in _reader(data).pages:
        _left, _bottom, width, height = _seen(page)
        if (height if page.rotation % 180 else width) < need:
            return False
    return True


def signed_before(data: bytes) -> bool:
    """Whether the document is, or holds, a signed copy: a second line at the foot
    would print over the first, and only one of them could be read back. True
    too when its pages can't all be read in time."""
    started = time.monotonic()
    try:
        for page in _reader(data).pages:
            if time.monotonic() - started >= INSPECT_SECONDS:
                return True
            text = page.extract_text() or ""
            if any(r.search(text) for r in (FOOTER_RE, PAGES_RE, LETTER_RE)):
                return True
    except Exception:  # words that can't be read: the certificate page stays
        return True
    return False


def _notes_overlay(notes: list, width: float, height: float):
    """Small lines at fixed places: (page, x, y, words, size, room)."""
    items = []
    for _page, x, y, text, size, room in notes:
        while size > 6 and portal_pdf.text_width(text, size) > room:
            size -= 0.25
        items.append(portal_pdf.Text(x, y, portal_pdf.fit_text(text, size, room), size=size))
    data = portal_pdf.render_placed(
        [items], width=_clamp(width), height=_clamp(height), title="Signatures"
    )
    return _reader(data).pages[0]


def _seen(page) -> tuple[float, float, float, float]:
    """(left, bottom, width, height) of what is seen and printed of a page:
    its crop box, inside the page itself (a file may give a bigger one)."""

    def corners(box):  # a file may name any two opposite corners
        xs, ys = sorted((box.left, box.right)), sorted((box.bottom, box.top))
        return xs[0], ys[0], xs[1], ys[1]

    whole, crop = corners(page.mediabox), corners(page.cropbox)
    left, bottom = max(whole[0], crop[0]), max(whole[1], crop[1])
    right, top = min(whole[2], crop[2]), min(whole[3], crop[3])
    if right <= left or top <= bottom:  # nothing in common: the page itself
        left, bottom, right, top = whole
    return float(left), float(bottom), float(right - left), float(top - bottom)


def last_page_size(data: bytes) -> tuple[int, float, float]:
    """(pages, width, height) of a PDF's last page, rotation applied, in points."""
    try:
        reader = _reader(data)
        page = reader.pages[-1]
        _left, _bottom, width, height = _seen(page)
        if page.rotation % 180:
            width, height = height, width
        return len(reader.pages), width, height
    except Exception as exc:
        raise PdfProblem("The file could not be read as a PDF.") from exc


def _stamp_overlay(stamps: list, width: float, height: float):
    """The signature pictures for one page, as a page to merge on it."""
    width, height = _clamp(width), _clamp(height)
    items = []
    for _page, x, y, w, h, logo in stamps:
        # A place made on a bigger page is kept inside this one.
        x = min(max(float(x), 0.0), max(width - float(w), 0.0))
        y = min(max(float(y), 0.0), max(height - float(h), 0.0))
        items.append(
            portal_pdf.PlacedImage(x, y, min(float(w), width), min(float(h), height), logo)
        )
    data = portal_pdf.render_placed([items], width=width, height=height, title="Signatures")
    return _reader(data).pages[0]


def build(
    original: bytes,
    certificate: list,
    *,
    ref: str,
    fingerprint: str,
    title: str,
    stamps: list | None = None,
    notes: list | None = None,
    check: list | None = None,
    foot=None,
) -> bytes:
    """The original's pages, then the certificate pages (``core.pdf.render``
    paragraphs), each page stamped with its footer. ``stamps``: signature
    pictures ``(page, x, y, w, h, LogoBlock)`` drawn on the original's pages
    (D-ESIGN-ART), over the page's own content and under the footer.
    A board letter (D-ONE-SHEET) has ``notes`` (small lines on its pages), its
    own footer line ``check`` in place of the signing footer, and usually no
    certificate (an empty list). ``foot``: (page, pages) -> the pieces of each
    page's footer line in place of the signing footer (D-ONE-SHEET-UPLOADS)."""
    from pypdf import PdfWriter

    source = _reader(original)
    writer = PdfWriter()
    for page in source.pages:
        writer.add_page(page)
    if certificate:
        cert = _reader(portal_pdf.render(certificate, title="Certificate of completion"))
        for page in cert.pages:
            writer.add_page(page)
    n = len(writer.pages)
    originals = len(source.pages)
    for i, page in enumerate(writer.pages):
        page.transfer_rotation_to_content()
        left, bottom, width, height = _seen(page)
        mine = [s for s in stamps or () if s[0] == i + 1] if i < originals else []
        if mine:
            pictures = _stamp_overlay(mine, width, height)
            page.merge_translated_page(pictures, left, bottom)
        small = [x for x in notes or () if x[0] == i + 1] if i < originals else []
        if small:
            page.merge_translated_page(_notes_overlay(small, width, height), left, bottom)
        if check and i < originals:
            overlay = _check_overlay(check, width, height)
        elif foot is not None:
            room = _clamp(width) - 2 * FOOT_SIDE
            overlay = _line_overlay(
                foot(i + 1, n), width, height, size=FOOTER_SIZE, y=FOOT_Y, room=room
            )
        else:
            overlay = _overlay(footer_text(ref, i + 1, n, fingerprint), width, height)
        page.merge_translated_page(overlay, left, bottom)
    writer.add_metadata(
        {
            "/Title": portal_pdf.safe_text(title)[:200],
            "/Subject": f"Signing {ref}",
            "/Keywords": f"esign {ref} {fingerprint}",
            "/Producer": "HOA portal electronic signatures",
        }
    )
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def page_size(data: bytes, number: int) -> tuple[float, float]:
    """(width, height) in points of page ``number`` (from 1) as it is seen:
    its crop box, rotation applied. The signature places count from here."""
    try:
        page = _reader(data).pages[number - 1]
        _left, _bottom, width, height = _seen(page)
        return (height, width) if page.rotation % 180 else (width, height)
    except Exception as exc:
        raise PdfProblem("That page could not be read.") from exc


@dataclass
class Inspection:
    readable: bool
    pages: int = 0
    # (ref, page, of, fingerprint prefix) found in each page's footer, by page.
    footers: list = field(default_factory=list)
    refs: set = field(default_factory=set)
    keywords: str = ""
    looked: int = 0  # how many pages were read for a footer, from the first on

    @property
    def page_numbers(self) -> list[int]:
        return [f[1] for f in self.footers if f]

    @property
    def stated_total(self) -> int | None:
        totals = {f[2] for f in self.footers if f}
        return totals.pop() if len(totals) == 1 else None


def inspect(data: bytes) -> Inspection:
    """What a copy says about itself: its page count, the footers it carries
    and the envelope IDs they name. Never raises."""
    try:
        reader = _reader(data)
        if reader.is_encrypted:
            return Inspection(False)
        pages = len(reader.pages)
        footers = []
        refs = set()
        looked = 0
        started = time.monotonic()
        try:
            keywords = str((reader.metadata or {}).get("/Keywords", ""))[:200]
        except Exception:
            keywords = ""
        named = KEYWORDS_RE.search(keywords)
        for page in list(reader.pages)[:MAX_PAGES]:
            text = ""
            if time.monotonic() - started < INSPECT_SECONDS:
                looked += 1
                try:
                    text = page.extract_text() or ""
                except Exception:
                    text = ""
            found = FOOTER_RE.findall(text)
            if found:
                ref, num, of, fp = found[-1]
                footers.append((ref, int(num), int(of), fp))
                refs.add(ref)
            elif on_pages := PAGES_RE.findall(text):
                ref, num, of = on_pages[-1]
                fp = named[2][:12] if named and named[1] == ref else ""
                footers.append((ref, int(num), int(of), fp))
                refs.add(ref)
            elif letter := LETTER_RE.findall(text):
                ref = letter[-1]
                of_pages = PAGE_RE.findall(text)
                num, of = of_pages[-1] if of_pages else (1, 1)
                fp = named[2][:12] if named and named[1] == ref else ""
                footers.append((ref, int(num), int(of), fp))
                refs.add(ref)
            else:
                footers.append(None)
        return Inspection(True, pages, footers, refs, keywords, looked)
    except Exception:
        return Inspection(False)
