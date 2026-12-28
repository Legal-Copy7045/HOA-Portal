"""Every page of a mailed PDF on one US letter portrait sheet (0.106.0).

Print-and-mail services refuse a PDF whose pages differ in size (PostGrid:
``pdf_inconsistent_page_dimensions_error``, owner 2026-12-13, a resale
certificate with a landscape page among its letter pages). ``letter_portrait``
puts each page on an 8.5 x 11 inch portrait sheet:

* a letter portrait page is kept as it is;
* a landscape page (a wide table, a site plan) is turned a quarter turn on
  its own portrait sheet, so the reader turns the sheet to read it. A letter
  landscape page fills the sheet exactly: nothing is shrunk (owner
  2026-12-13: "a wide table goes on its own page, rotated 90°; don't shrink
  it");
* any other size (A4, legal, a scan) is centered on the sheet, shrunk only
  as far as it must to fit, never enlarged.
"""

from __future__ import annotations

import io

PAGE_W, PAGE_H = 612.0, 792.0  # US letter, points
_TOLERANCE = 1.0  # points; PDF makers round sizes
# 0.106.0 review EXP-007: the page-turning step works on at most this many
# pages; a longer PDF (far past what any mail service takes) is returned as
# it is, and the service refuses it with its own message as before.
MAX_PAGES = 300


def _size(page) -> tuple[float, float]:
    box = page.mediabox
    return float(box.width), float(box.height)


def _is_letter_portrait(page) -> bool:
    w, h = _size(page)
    rotate = int(page.get("/Rotate", 0) or 0) % 360
    return rotate == 0 and abs(w - PAGE_W) <= _TOLERANCE and abs(h - PAGE_H) <= _TOLERANCE


def sizes(data: bytes) -> list[tuple[float, float]]:
    """Each page's shown (width, height) in points, its /Rotate applied."""
    from pypdf import PdfReader

    out = []
    for page in PdfReader(io.BytesIO(data)).pages:
        w, h = _size(page)
        if int(page.get("/Rotate", 0) or 0) % 180:
            w, h = h, w
        out.append((round(w, 1), round(h, 1)))
    return out


def is_uniform_letter(data: bytes) -> bool:
    return all(
        abs(w - PAGE_W) <= _TOLERANCE and abs(h - PAGE_H) <= _TOLERANCE for w, h in sizes(data)
    )


def _place(writer, page) -> None:
    """``page`` (its /Rotate already in its content) on a new portrait sheet
    at the end of ``writer``."""
    from pypdf import Transformation

    box = page.mediabox
    x0, y0 = float(box.left), float(box.bottom)
    w, h = float(box.width), float(box.height)
    landscape = w > h
    shown_w, shown_h = (h, w) if landscape else (w, h)
    scale = min(1.0, PAGE_W / shown_w, PAGE_H / shown_h)
    if landscape and abs(w - PAGE_H) <= _TOLERANCE and abs(h - PAGE_W) <= _TOLERANCE:
        scale = 1.0  # a letter landscape page fills the sheet exactly
    t = Transformation().translate(-x0, -y0).scale(scale, scale)
    if landscape:
        # A quarter turn anticlockwise: (x, y) -> (-y, x); the page's top
        # edge ends on the sheet's left, read by turning the sheet clockwise.
        t = t.rotate(90).translate(h * scale, 0)
    off_x = (PAGE_W - shown_w * scale) / 2
    off_y = (PAGE_H - shown_h * scale) / 2
    t = t.translate(off_x, off_y)
    sheet = writer.add_blank_page(width=PAGE_W, height=PAGE_H)
    sheet.merge_transformed_page(page, t)


def letter_portrait(data: bytes) -> bytes:
    """``data`` with every page on a US letter portrait sheet; the same bytes
    when every page already is one."""
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(data))
    if len(reader.pages) > MAX_PAGES or all(_is_letter_portrait(p) for p in reader.pages):
        return data
    source = PdfWriter(clone_from=reader)
    writer = PdfWriter()
    for page in source.pages:
        if _is_letter_portrait(page):
            writer.add_page(page)
            continue
        if int(page.get("/Rotate", 0) or 0) % 360:
            page.transfer_rotation_to_content()
        _place(writer, page)
    if reader.metadata and reader.metadata.title:
        writer.add_metadata({"/Title": reader.metadata.title})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def followed_by(letters: list[bytes], sheets: bytes, *, duplex: bool = False) -> bytes:
    """One PDF: each of ``letters`` with ``sheets`` after it (D-MAIL-ATTACH). ``duplex``:
    a blank page where the next letter would start on the back of a sheet."""
    from pypdf import PdfReader, PdfWriter

    behind = PdfReader(io.BytesIO(sheets))
    writer = PdfWriter()
    for letter in letters:
        reader = PdfReader(io.BytesIO(letter))
        for page in (*reader.pages, *behind.pages):
            writer.add_page(page)
        if duplex and len(writer.pages) % 2:
            writer.add_blank_page(width=PAGE_W, height=PAGE_H)
        if reader.metadata and reader.metadata.title:
            writer.add_metadata({"/Title": reader.metadata.title})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _only_fields(page) -> bool:
    notes = page.get("/Annots")
    notes = notes.get_object() if notes is not None else []
    return bool(notes) and all(x.get_object().get("/Subtype") == "/Widget" for x in notes)


def _without_addresses(page) -> list:
    """The page's operations without the text in the address zone."""
    from core import pdf_check

    found = pdf_check.operations(page)
    drop = {run.op for run in pdf_check._read_page(page).runs if pdf_check.in_address_zone(run)}
    if -1 in drop:
        raise ValueError("text of a page within the page is in the address zone")
    out, block, shows, dropped = [], [], 0, 0
    for n, (operands, operator) in enumerate(found):
        block.append((operands, operator))
        if operator in (b"Tj", b"TJ", b"'", b'"'):
            shows += 1
            if n in drop:
                dropped += 1
                block.pop()
        elif operator == b"BT":
            out += block[:-1]
            block, shows, dropped = block[-1:], 0, 0
        elif operator == b"ET":
            if shows and shows == dropped:  # nothing left to show: no empty text either
                places = (b"BT", b"ET", b"Td", b"TD", b"Tm", b"T*")
                block = [x for x in block if x[1] not in places]
            out += block
            block = []
    return out + block


def clear_address_zone(data: bytes) -> bytes:
    """The PDF with nothing in the address zone of its first page (D-ONE-SHEET): the
    portal's copy has the return address and the recipient there, and the
    print-and-mail service prints its own. They are taken out, not covered:
    PostGrid canceled a letter with a white box over them (owner 2026-12-23).
    ValueError when anything is left there, or anything else on the page changed."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ContentStream, DecodedStreamObject, NameObject

    from core import pdf_check

    writer = PdfWriter(clone_from=io.BytesIO(data))
    first = writer.pages[0]
    content = ContentStream(None, writer)
    content.operations = _without_addresses(first)
    stream = DecodedStreamObject()
    stream.set_data(content.get_data())
    first[NameObject("/Contents")] = writer._add_object(stream.flate_encode())
    # A sealed file's seal no longer holds on this copy, which is only printed:
    # it goes without it rather than with a broken one.
    for key in ("/Perms", "/AcroForm"):
        if key in writer.root_object:
            del writer.root_object[key]
    for page in writer.pages:
        page.annotations = None if _only_fields(page) else page.annotations
    # The old page is not kept in the file either.
    writer.compress_identical_objects(remove_unreferenced=True)
    out = io.BytesIO()
    writer.write(out)
    sent = out.getvalue()
    before = pdf_check._read_page(PdfReader(io.BytesIO(data)).pages[0])
    after = pdf_check._read_page(PdfReader(io.BytesIO(sent)).pages[0])
    kept = [run for run in before.runs if not pdf_check.in_address_zone(run)]
    if after.runs != kept or after.shapes != before.shapes:
        raise ValueError("the page changed outside the address zone")
    if not pdf_check.address_zone_empty(sent) or _notes_in_zone(sent):
        raise ValueError("something is left in the address zone")
    return sent


def _notes_in_zone(data: bytes) -> bool:
    """Whether a link, note or stamp of the first page lies in the zone."""
    from pypdf import PdfReader

    from core import pdf

    notes = PdfReader(io.BytesIO(data)).pages[0].annotations or []
    rects = [[float(v) for v in x.get_object()["/Rect"]] for x in notes]
    return any(
        min(r[0], r[2]) < pdf.ZONE_RIGHT and max(r[1], r[3]) > pdf.PAGE_H - pdf.ZONE_BOTTOM
        for r in rects
    )
