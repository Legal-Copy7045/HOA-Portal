"""HEIC photos (iPhones and some Android phones) become JPEGs (D-HEIC).

``to_jpeg`` runs this file as a separate Python with a processor, memory and
time limit, one at a time, like ``documents/pdf_cut.py``: the photo's decoder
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
import subprocess  # nosec B404 - one fixed command, no shell
import sys
import threading

EXTENSIONS = frozenset({"heic", "heif"})
SECONDS = 30
MEMORY = 1024 * 1024 * 1024  # address space; a 48 megapixel photo needs about 400 MB
MAX_PIXELS = 50_000_000  # a phone's largest setting is 48 megapixels
# Well under what the AI reader and the mail service take in one file.
TARGET_BYTES = 10 * 1024 * 1024
QUALITIES = (88, 80, 70)
UNREADABLE, TOO_LARGE = 1, 11  # the child's exit codes
# Content brands of HEIC/HEIF files (ISO base media "ftyp" box).
BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
_one = threading.Lock()


class HeicError(ValueError):
    """The photo was not converted; the message is safe to show."""


UNREADABLE_WORDS = (
    "This HEIC photo could not be read. Save it as a JPEG or take a new photo, then try again."
)
TOO_LARGE_WORDS = (
    "This HEIC photo is too large to convert (over 50 megapixels). Send a smaller version or "
    "save it as a JPEG."
)
BUSY_WORDS = (
    "This HEIC photo could not be converted just now. Try again in a minute, or save it as a "
    "JPEG first."
)


def sniff(head: bytes) -> str:
    """The kind of picture by its first bytes: jpeg, png, heic or ''."""
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[4:8] == b"ftyp" and head[8:12] in BRANDS:
        return "heic"
    return ""


def to_jpeg(data: bytes) -> bytes:
    """The photo as an upright JPEG. The caller has had ``data`` scanned."""
    if not _one.acquire(timeout=2 * SECONDS):
        raise HeicError(BUSY_WORDS)
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [sys.executable, "-I", __file__],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=SECONDS,
            check=False,
            env={},
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        _log(type(exc).__name__)
        raise HeicError(BUSY_WORDS) from exc
    finally:
        _one.release()
    if done.returncode == 0 and done.stdout.startswith(b"\xff\xd8\xff"):
        return done.stdout
    _log(f"exit {done.returncode}")
    if done.returncode == TOO_LARGE:
        raise HeicError(TOO_LARGE_WORDS)
    # Below zero: stopped by a signal (out of memory or processor time).
    raise HeicError(BUSY_WORDS if done.returncode < 0 else UNREADABLE_WORDS)


def _log(why: str) -> None:
    logging.getLogger(__name__).warning("heic not converted", extra={"exc_type": why})


def _convert(data: bytes) -> bytes | None:
    """In the child: the JPEG, or None when the photo has too many pixels."""
    import pillow_heif
    from PIL import Image, ImageOps

    pillow_heif.register_heif_opener(thumbnails=False, depth_images=False, aux_images=False)
    Image.MAX_IMAGE_PIXELS = None  # the limit is checked below, before decoding
    with Image.open(io.BytesIO(data), formats=["HEIF"]) as img:
        if img.width * img.height > MAX_PIXELS:
            return None
        img.load()
        img = ImageOps.exif_transpose(img)
        kept = {"icc_profile": img.info.get("icc_profile")}
        exif = img.info.get("exif")
        if exif and len(exif) <= 65533:  # what a JPEG has room for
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


def _child() -> int:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    # Should the server run out of memory, this process goes, not the portal's.
    with contextlib.suppress(OSError), open("/proc/self/oom_score_adj", "w") as score:
        score.write("1000")
    try:
        jpeg = _convert(sys.stdin.buffer.read())
    except Exception:  # whatever an odd file raises: not converted
        return UNREADABLE
    if jpeg is None:
        return TOO_LARGE
    sys.stdout.buffer.write(jpeg)
    return 0


if __name__ == "__main__":
    sys.exit(_child())
