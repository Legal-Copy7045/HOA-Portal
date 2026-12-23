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


def _only_fields(page) -> bool:
    notes = page.get("/Annots")
    notes = notes.get_object() if notes is not None else []
    return bool(notes) and all(x.get_object().get("/Subtype") == "/Widget" for x in notes)


def clear_address_zone(data: bytes) -> bytes:
    """The PDF with the address zone of its first page empty (D-ONE-SHEET): the
    portal's copy shows the return address and the recipient there, and the
    print-and-mail service prints its own, so neither shows twice."""
    from pypdf import PdfReader, PdfWriter

    from core import pdf

    cover = PdfReader(io.BytesIO(pdf.address_zone_cover())).pages[0]
    writer = PdfWriter(clone_from=io.BytesIO(data))
    writer.pages[0].merge_page(cover)
    # A sealed file's seal no longer holds on this copy, which is only printed:
    # it goes without it rather than with a broken one.
    for key in ("/Perms", "/AcroForm"):
        if key in writer.root_object:
            del writer.root_object[key]
    for page in writer.pages:
        page.annotations = None if _only_fields(page) else page.annotations
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
