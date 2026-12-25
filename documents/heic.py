"""HEIC photos (iPhones and some Android phones) and WebP pictures (saved from
web pages) become JPEGs (D-HEIC).

``to_jpeg`` runs this file as a separate Python with a processor, memory and
time limit, one at a time on the server, like ``documents/pdf_cut.py``: the photo's decoder
is a large C library fed with a file somebody else made, so it never runs
beside the portal's keys, and one that fails or runs out of memory costs that
photo only. The child imports nothing of the portal.

The JPEG is upright and as large as the photo. Its details (when and where it
was taken, the camera) are carried over, because a JPEG upload keeps them too:
places that strip them (profile photo, vendor reviews, inspections) re-encode
every photo themselves.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import subprocess  # nosec B404 - one fixed command, no shell
import sys
import tempfile
import threading
import time

EXTENSIONS = frozenset({"heic", "heif", "webp"})
KINDS = frozenset({"heic", "webp"})  # what ``sniff`` calls them
SECONDS = 30
WAIT = 30  # for another photo to finish
MEMORY = 1024 * 1024 * 1024  # address space; a 48 megapixel photo needs about 400 MB
MAX_PIXELS = 50_000_000  # a phone's largest setting is 48 megapixels
# The worker's container is smaller than the web site's: what a phone takes
# unless asked for more (24 megapixels, about 230 MB to convert).
WORKER_MAX_PIXELS = 25_000_000
# Well under what the AI reader and the mail service take in one file.
TARGET_BYTES = 10 * 1024 * 1024
QUALITIES = (88, 80, 70)
# Uploads of one process that may convert or wait to at the same time: the web
# site's other requests always keep half of its threads.
PLACES = threading.BoundedSemaphore(2)
PLACE_WAIT = 3
UNREADABLE, TOO_LARGE = 1, 11  # the child's exit codes
EXIF_MAX = 65533  # what a JPEG has room for
EXIF_MARK = b"Exif\0\0"
# Content brands of HEIC/HEIF files (ISO base media "ftyp" box).
BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}

# Why a photo by email was not kept (``InboundAttachment.quarantine_reason``).
NOT_KEPT = ("unreadable", "too_large", "not_scanned", "not_converted")


class HeicError(ValueError):
    """The photo was not converted; the message is safe to show. ``reason``:
    a word for the record (``InboundAttachment.quarantine_reason``)."""

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


UNREADABLE_WORDS = (
    "This photo could not be read. Save it as a JPEG or take a new photo, then try again."
)
TOO_LARGE_WORDS = (
    "This photo is too large to convert (over {} megapixels). Send a smaller version or "
    "save it as a JPEG."
)
BUSY_WORDS = (
    "This photo could not be converted just now. Try again in a minute, or save it as a JPEG first."
)


def sniff(head: bytes) -> str:
    """The kind of picture by its first bytes: jpeg, png, heic, webp or ''."""
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[4:8] == b"ftyp" and head[8:12] in BRANDS:
        return "heic"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    return ""


@contextlib.contextmanager
def _one_at_a_time():
    """One conversion in the container, whichever process asks: two large
    photos together would not fit in its memory."""
    import fcntl

    path = os.path.join(tempfile.gettempdir(), f"heic-{os.getuid()}.lock")
    handle = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        until = time.monotonic() + WAIT
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > until:
                    raise
                time.sleep(0.05)
        yield
    finally:
        os.close(handle)  # and with it the lock


def to_jpeg(data: bytes, *, max_pixels: int = MAX_PIXELS) -> bytes:
    """The photo as an upright JPEG. The caller has had ``data`` scanned."""
    from core.child_env import loader_env
    from core.pdf_reader import shut_out_children

    if sniff(data[:16]) == "webp":
        max_pixels //= 2  # its decoder needs twice the memory for each pixel
    if not PLACES.acquire(timeout=PLACE_WAIT):
        _log("busy")
        raise HeicError(BUSY_WORDS, "not_converted")
    shut_out_children()  # the child runs as this user: nothing of ours to read in /proc
    try:
        with _one_at_a_time():
            done = subprocess.run(  # noqa: S603  # nosec B603
                [sys.executable, "-I", __file__, str(int(max_pixels))],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=SECONDS,
                check=False,
                env=loader_env(),  # none of the portal's settings or keys
            )
    except (subprocess.TimeoutExpired, OSError) as exc:
        _log(type(exc).__name__)
        raise HeicError(BUSY_WORDS, "not_converted") from exc
    finally:
        PLACES.release()
    if done.returncode == 0 and done.stdout.startswith(b"\xff\xd8\xff"):
        return done.stdout
    _log(f"exit {done.returncode}")
    if done.returncode == TOO_LARGE:
        raise HeicError(TOO_LARGE_WORDS.format(max_pixels // 1_000_000), "too_large")
    # Below zero: stopped by a signal (out of memory or processor time).
    if done.returncode < 0:
        raise HeicError(BUSY_WORDS, "not_converted")
    raise HeicError(UNREADABLE_WORDS, "unreadable")


def _log(why: str) -> None:
    logging.getLogger(__name__).warning("heic not converted", extra={"exc_type": why})


def _details(img) -> bytes | None:
    """The photo's EXIF block, or, when it is too big for a JPEG, the same
    without the camera maker's own notes: the date and place always stay."""
    exif = img.info.get("exif")
    if exif and not exif.startswith(EXIF_MARK):  # a WebP's has none, a JPEG's must
        exif = EXIF_MARK + exif
    if not exif or len(exif) <= EXIF_MAX:
        return exif or None
    details = img.getexif()
    for block in (0x8769, 0x8825):  # date and camera, place
        entries = details.get_ifd(block)
        for tag in [t for t, v in entries.items() if len(repr(v)) > 1000]:
            del entries[tag]
    for tag in [t for t, v in details.items() if len(repr(v)) > 1000 and t not in (0x8769, 0x8825)]:
        del details[tag]
    exif = details.tobytes()
    return exif if len(exif) <= EXIF_MAX else None


def _convert(data: bytes, max_pixels: int) -> bytes | None:
    """In the child: the JPEG, or None when the photo has too many pixels."""
    import pillow_heif
    from PIL import Image, ImageOps

    pillow_heif.register_heif_opener(thumbnails=False, depth_images=False, aux_images=False)
    Image.MAX_IMAGE_PIXELS = None  # the limit is checked below, before decoding
    with Image.open(io.BytesIO(data), formats=["HEIF", "WEBP"]) as img:
        if img.width * img.height > max_pixels:
            return None
        img.load()  # the first picture of a moving one
        # The HEIC plugin turns the photo upright and sets its orientation tag
        # to match, so nothing is turned (or copied) again here.
        if img.format == "WEBP":
            ImageOps.exif_transpose(img, in_place=True)
        kept = {"icc_profile": img.info.get("icc_profile")}
        exif = _details(img)
        if exif:
            kept["exif"] = exif
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            img = Image.new("RGB", rgba.size, (255, 255, 255))
            img.paste(rgba, mask=rgba.getchannel("A"))
        elif img.mode != "RGB":
            img = img.convert("RGB")
            kept["icc_profile"] = None  # it described the other kind of color
    while True:
        for quality in QUALITIES:
            out = io.BytesIO()
            img.save(out, "JPEG", quality=quality, **kept)
            if out.tell() <= TARGET_BYTES:
                return out.getvalue()
        img = img.reduce(2)


def _child(max_pixels: int) -> int:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    # Should the server run out of memory, this process goes, not the portal's.
    with contextlib.suppress(OSError), open("/proc/self/oom_score_adj", "w") as score:
        score.write("1000")
    try:
        jpeg = _convert(sys.stdin.buffer.read(), max_pixels)
    except MemoryError:
        return TOO_LARGE
    except Exception:  # whatever an odd file raises: not converted
        return UNREADABLE
    if jpeg is None:
        return TOO_LARGE
    sys.stdout.buffer.write(jpeg)
    return 0


if __name__ == "__main__":
    sys.exit(_child(int(sys.argv[1])))
