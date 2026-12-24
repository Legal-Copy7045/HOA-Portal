"""The request's plans and photos, printed behind the paper form (owner
2026-12-24, D-ARC-PAPER-FILES): a neighbor who signs on paper sees what a
neighbor who answers online sees.

The files are exactly those of the neighbor's own page
(``signoffs.neighbor_files``), and only once the safety scan has passed them.
The same file uploaded twice is printed once. Every file is somebody's
upload: a PDF is laid out in a process of its own (``documents.pdf_sheets``),
a photo is decoded within a pixel limit and saved afresh, so nothing hidden
in it (where it was taken) is printed along. A file that can't be printed is
named on the form with the reason; it never stops the form.
"""

from __future__ import annotations

import io
import logging
import threading
import time
from dataclasses import dataclass, field

from core import pdf
from core.text import single_line
from documents import pdf_sheets

logger = logging.getLogger(__name__)

MAX_SHEETS = 40  # pages of attachments behind one form
MAX_FILE_PAGES = 20  # pages of one PDF
MAX_BYTES = 40 * 1024 * 1024  # of PDFs, all together
MAX_PIXELS = 50_000_000  # a photo is refused above this, before it is decoded
MAX_PNG_PIXELS = 25_000_000  # a PNG can't be decoded smaller, as a JPEG can
PHOTO_SIDE = 1650  # about 200 dots an inch across the sheet
SECONDS = 25  # for all files together; what is left then is named, not printed
LABEL_SIZE = 9
PHOTOS = ("image/jpeg", "image/png")
_one = threading.Lock()  # one form's files at a time in a web process

IN_PORTAL = "see it in the portal"


@dataclass
class Printed:
    name: str
    sheets: bytes  # a PDF, one page a sheet
    pages: int
    total: int  # the file's own pages


@dataclass
class Files:
    printed: list[Printed] = field(default_factory=list)
    left_out: list[tuple[str, str]] = field(default_factory=list)  # (name, why)


class _NotPrinted(Exception):
    """Why, in words that follow the file's name."""


def distinct(req) -> list:
    """The files a neighbor sees, the first of any identical ones, oldest first."""
    from arc import signoffs

    found = {}
    for f in signoffs.neighbor_files(req).order_by("uploaded_at", "pk"):
        found.setdefault(f.sha256 or f"file {f.pk}", f)
    return list(found.values())


def gather(req, *, actor=None, request=None) -> Files:
    """Every file on its sheets. Each one printed is recorded as downloaded."""
    from audit.services import record_event
    from documents.attachments import current_scan

    out = Files()
    files = distinct(req)
    if not files:
        return out
    until = time.monotonic() + SECONDS
    room, bytes_left = MAX_SHEETS, MAX_BYTES
    mine = _one.acquire(timeout=SECONDS)
    try:
        for f in files:
            name = single_line(f.original_filename)
            try:
                if not mine or time.monotonic() > until:
                    raise _NotPrinted(f"there was no time to print it, {IN_PORTAL}")
                if room < 1:
                    raise _NotPrinted(f"over the limit of {MAX_SHEETS} pages, {IN_PORTAL}")
                made = _sheets(f, name, room, bytes_left, until - time.monotonic())
            except _NotPrinted as why:
                out.left_out.append((name, str(why)))
                continue
            room -= made.pages
            if f.content_type == "application/pdf":
                bytes_left -= f.size
            out.printed.append(made)
            record_event(
                "attachment.downloaded",
                request=request,
                actor=actor,
                target=req,
                metadata={
                    "owner_type": f.owner_type,
                    "scan": current_scan(f),
                    "view": "paper form",
                },
            )
    finally:
        if mine:
            _one.release()
    return out


def _sheets(f, name: str, room: int, bytes_left: int, seconds: float) -> Printed:
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    if not scan_allows_download(current_scan(f)):
        raise _NotPrinted("it has not passed the safety scan")
    is_pdf = f.content_type == "application/pdf"
    if not is_pdf and f.content_type not in PHOTOS:
        raise _NotPrinted(f"this kind of file can't be printed here, {IN_PORTAL}")
    if is_pdf and f.size > bytes_left:
        raise _NotPrinted(f"the files are too large to print together, {IN_PORTAL}")
    try:
        with f.file.open("rb") as handle:
            data = handle.read()
    except OSError as exc:
        logger.warning("arc.form_file_missing", extra={"attachment_id": f.pk})
        raise _NotPrinted("the file could not be opened") from exc
    if not is_pdf:
        return Printed(name, _photo_sheet(data), 1, 1)
    made = pdf_sheets.sheets(data, min(room, MAX_FILE_PAGES), seconds=seconds)
    if made.locked:
        raise _NotPrinted("it is locked with a password")
    if not made.printed:
        raise _NotPrinted(f"this PDF could not be printed here, {IN_PORTAL}")
    return Printed(name, made.data, made.printed, made.total)


def _photo(data: bytes) -> tuple[bytes, int, int]:
    """The photo upright, no larger than it prints, as a new JPEG."""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "MPO", "PNG")) as img:
            most = MAX_PNG_PIXELS if img.format == "PNG" else MAX_PIXELS
            if img.width * img.height > most:  # from the header, before decoding
                raise _NotPrinted(f"the photo is too large to print here, {IN_PORTAL}")
            if img.format != "PNG":
                img.draft("RGB", (PHOTO_SIDE, PHOTO_SIDE))
            img.load()
            img.thumbnail((PHOTO_SIDE, PHOTO_SIDE), Image.Resampling.LANCZOS)
            img = ImageOps.exif_transpose(img)
            if img.mode in ("RGBA", "LA", "PA", "P") or "transparency" in img.info:
                img = img.convert("RGBA")
                flat = Image.new("RGB", img.size, "white")
                flat.paste(img, mask=img.getchannel("A"))
                img = flat
            # The pixels alone: no place, date or camera goes along.
            bare = Image.new("RGB", img.size)
            bare.paste(img.convert("RGB"))
            out = io.BytesIO()
            bare.save(out, "JPEG", quality=82)
            return out.getvalue(), bare.width, bare.height
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise _NotPrinted("the photo could not be read") from exc


def _photo_sheet(data: bytes) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import (
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
        StreamObject,
    )

    jpeg, wide, tall = _photo(data)
    # Always an upright sheet: the photo as large as the sheet allows.
    room_w = pdf_sheets.SHORT - 2 * pdf_sheets.EDGE
    room_h = pdf_sheets.LONG - pdf_sheets.EDGE - pdf_sheets.LABEL_H
    scale = min(room_w / wide, room_h / tall)
    w, h = wide * scale, tall * scale
    picture = StreamObject()
    picture._data = jpeg
    picture.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Image"),
            NameObject("/Width"): NumberObject(wide),
            NameObject("/Height"): NumberObject(tall),
            NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
            NameObject("/BitsPerComponent"): NumberObject(8),
            NameObject("/Filter"): NameObject("/DCTDecode"),
        }
    )
    writer = PdfWriter()
    sheet = writer.add_blank_page(width=pdf_sheets.SHORT, height=pdf_sheets.LONG)
    content = DecodedStreamObject()
    left, low = (pdf_sheets.SHORT - w) / 2, pdf_sheets.LONG - pdf_sheets.LABEL_H - h
    content.set_data(f"q {w:.3f} 0 0 {h:.3f} {left:.3f} {low:.3f} cm /Photo Do Q".encode())
    sheet[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/XObject"): DictionaryObject(
                {NameObject("/Photo"): writer._add_object(picture)}
            )
        }
    )
    sheet[NameObject("/Contents")] = writer._add_object(content)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def behind(form: bytes, files: Files, *, reference: str) -> bytes:
    """The form, then every attachment's sheets, each with its label.
    ``reference``: the form's own, which also names the request."""
    if not files.printed:
        return form
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=io.BytesIO(form))
    count = len(files.printed)
    for n, one in enumerate(files.printed, start=1):
        for page_no, sheet in enumerate(PdfReader(io.BytesIO(one.sheets)).pages, start=1):
            words = f"{reference} · Attachment {n} of {count}"
            if one.total > 1:
                words += f", page {page_no} of {one.total}"
            page = writer.add_page(sheet)
            page.merge_page(_label(words, one.name, page.mediabox))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _label(words: str, name: str, box):
    from pypdf import PdfReader

    width, height = float(box.width), float(box.height)
    room = width - 2 * pdf_sheets.EDGE
    lines = [
        pdf.Text(pdf_sheets.EDGE, height - 26, words, size=LABEL_SIZE, bold=True),
        pdf.Text(
            pdf_sheets.EDGE, height - 38, pdf.fit_text(name, LABEL_SIZE, room), size=LABEL_SIZE
        ),
    ]
    made = pdf.render_placed([lines], width=width, height=height, title="Attachment")
    return PdfReader(io.BytesIO(made)).pages[0]
