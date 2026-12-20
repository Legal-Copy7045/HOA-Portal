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


def qr_texts(data: bytes, content_type: str) -> list[str]:
    """The QR texts found in one file; [] when none, or on any problem."""
    if not data or len(data) > MAX_BYTES:
        return []
    texts: list[str] = []
    try:
        if content_type in IMAGE_TYPES:
            picture = _open_picture(data)
            if picture is not None:
                texts += _decode_picture(picture)
        elif content_type == PDF_TYPE:
            for raw in _pdf_pictures(data):
                try:
                    picture = _open_picture(raw)
                    if picture is not None:
                        texts += _decode_picture(picture)
                except Exception as exc:  # one bad picture: try the next
                    logger.info("arc.paper_qr_image_failed", extra={"exc_type": type(exc).__name__})
                if len(texts) >= MAX_RESULTS:
                    break
    except Exception as exc:
        # A damaged or hostile file never stops the Inbox: no result.
        logger.info("arc.paper_qr_failed", extra={"exc_type": type(exc).__name__})
    return texts[:MAX_RESULTS]
