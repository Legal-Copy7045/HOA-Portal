"""Reading the QR code on a scanned or photographed paper ARC form (0.71.0).

The printed form carries its reference (``ARC-<request>-<code>``) in large
type and as a QR code. When an emailed scan's subject and text do not name
it, the QR code is tried: in a photo (PNG or JPEG) or in the pictures inside
a scanned PDF (a scanner stores each page as one picture). Everything here is
outside input, so every step has a limit and nothing raises:

* only files that already passed the upload checks and the safety scan are
  read (the caller passes released files only);
* at most ``MAX_BYTES`` of a file, ``MAX_PIXELS`` per picture (a larger one is
  skipped before decoding: Pillow's decompression-bomb guard stays on), the
  first ``MAX_PDF_PAGES`` pages and ``MAX_PDF_IMAGES`` pictures of a PDF, and
  at most ``MAX_RESULTS`` QR texts, each at most ``MAX_TEXT`` characters;
* a picture is made smaller (``DECODE_SIDE``) before decoding;
* any error (a damaged file, an unreadable code, the reader missing) gives
  no result for that file, never an exception: the Inbox goes on.

A decoded text is only a candidate: ``arc.paper`` still checks the reference
and its random code, and a reviewer still confirms what the form shows.
"""

from __future__ import annotations

import io
import logging

logger = logging.getLogger(__name__)

MAX_BYTES = 15 * 1024 * 1024  # the Inbox's per-email attachment limit
MAX_PIXELS = 40_000_000  # about a 600 dpi Letter page; larger pictures are skipped
DECODE_SIDE = 2400  # longest side, in pixels, a picture is decoded at
MAX_PDF_PAGES = 4
MAX_PDF_IMAGES = 8
MAX_RESULTS = 10
MAX_TEXT = 200

IMAGE_TYPES = {"image/png", "image/jpeg"}
PDF_TYPE = "application/pdf"


def _decode_picture(picture) -> list[str]:
    """QR texts in one Pillow picture (already opened, size checked)."""
    try:
        import zxingcpp
    except ImportError:  # the reader is optional: no QR, the subject still works
        return []
    picture.thumbnail((DECODE_SIDE, DECODE_SIDE))
    gray = picture.convert("L")
    found = zxingcpp.read_barcodes(gray, formats=zxingcpp.BarcodeFormat.QRCode)
    texts = []
    for code in found[:MAX_RESULTS]:
        text = (getattr(code, "text", "") or "")[:MAX_TEXT]
        if text:
            texts.append(text)
    return texts


def _open_picture(data: bytes):
    """A Pillow picture from ``data``, or None when it is too large or not
    a picture. Only the header is read before the size check."""
    from PIL import Image

    picture = Image.open(io.BytesIO(data))
    width, height = picture.size
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
        return None
    picture.load()
    return picture


def _pdf_pictures(data: bytes):
    """The pictures inside the first pages of a PDF (a scan), each as bytes
    Pillow can open; at most ``MAX_PDF_IMAGES``."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        return
    count = 0
    for page in reader.pages[:MAX_PDF_PAGES]:
        for image in page.images:
            if count >= MAX_PDF_IMAGES:
                return
            count += 1
            yield image.data


def _pdf_within_limits(data: bytes) -> bool:
    """Every picture of the PDF is one ``_pdf_pictures`` gives, and every page
    has one: a code drawn on the page (the portal's own forms, saved instead
    of printed) is not read (stand-in SIR-6154)."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted or len(reader.pages) > MAX_PDF_PAGES:
            return False
        counts = [len(page.images) for page in reader.pages]
    except Exception as exc:  # a damaged page: the codes on the others are still read (#522)
        logger.info("arc.paper_qr_page_failed", extra={"exc_type": type(exc).__name__})
        return False
    return all(counts) and sum(counts) <= MAX_PDF_IMAGES


def is_one_page(data: bytes, content_type: str) -> bool:
    """A picture, or a PDF of one page: it can hold one home's paper only."""
    if content_type in IMAGE_TYPES:
        return True
    if content_type != PDF_TYPE:
        return False
    from pypdf import PdfReader

    try:
        return len(PdfReader(io.BytesIO(data)).pages) == 1
    except Exception:  # damaged: nobody knows
        return False


def read_texts(data: bytes, content_type: str) -> tuple[list[str], bool]:
    """(QR texts, whether all of the file was looked at). False: damaged,
    encrypted, too large, longer than the limits above or of another kind, so a
    code may have been missed."""
    if not data:
        return [], True
    if len(data) > MAX_BYTES:
        return [], False
    texts: list[str] = []
    whole = True
    try:
        if content_type in IMAGE_TYPES:
            picture = _open_picture(data)
            whole = picture is not None
            if picture is not None:
                texts += _decode_picture(picture)
        elif content_type == PDF_TYPE:
            whole = _pdf_within_limits(data)
            for raw in _pdf_pictures(data):
                try:
                    picture = _open_picture(raw)
                    if picture is None:
                        whole = False
                    else:
                        texts += _decode_picture(picture)
                except Exception as exc:  # one bad picture: try the next
                    whole = False
                    logger.info("arc.paper_qr_image_failed", extra={"exc_type": type(exc).__name__})
                if len(texts) >= MAX_RESULTS:
                    whole = False
                    break
        else:
            whole = False  # a file of another kind is not looked at
    except Exception as exc:
        # A damaged or hostile file never stops the Inbox: no result.
        whole = False
        logger.info("arc.paper_qr_failed", extra={"exc_type": type(exc).__name__})
    return texts[:MAX_RESULTS], whole


def qr_texts(data: bytes, content_type: str) -> list[str]:
    """The QR texts found in one file; [] when none, or on any problem."""
    return read_texts(data, content_type)[0]
