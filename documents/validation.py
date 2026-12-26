"""Upload checks: treat every file as hostile (CLAUDE.md).

Allowed types are checked by extension *and* by the file's first bytes, so a
renamed executable is refused. Stored content type always comes from this
table, never from the browser.
"""

from __future__ import annotations

import codecs
import lzma
import os
import re
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass, replace

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile

from documents import heic


class UploadRejected(ValueError):
    """``reason``: a word for the record (``InboundAttachment.quarantine_reason``)."""

    reason = "type"


class UploadInfected(UploadRejected):
    """The malware scan flagged a photo before it was converted. ``outcome``:
    the scan's own answer."""

    reason = "infected"

    def __init__(self, outcome):
        super().__init__("The file was flagged by the malware scanner and was not stored.")
        self.outcome = outcome


class UploadNotScanned(UploadRejected):
    """A photo that has to be converted got no answer from the malware scan."""

    reason = "not_scanned"


@dataclass(frozen=True)
class FileType:
    content_type: str
    magic: tuple[bytes, ...] = ()
    zip_member: str | None = None  # Office files are zip archives with this entry
    text: bool = False
    ext: str = ""  # the extension that was validated (set by check_upload)
    # Text that must appear (any case) in the first 8 KB, for text formats
    # with no fixed first bytes (bank statement files).
    contains: tuple[bytes, ...] = ()
    encodings: tuple[str, ...] = ("utf-8",)


TYPES: dict[str, FileType] = {
    "pdf": FileType("application/pdf", (b"%PDF-",)),
    "png": FileType("image/png", (b"\x89PNG\r\n\x1a\n",)),
    "jpg": FileType("image/jpeg", (b"\xff\xd8\xff",)),
    "jpeg": FileType("image/jpeg", (b"\xff\xd8\xff",)),
    "docx": FileType(
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        (b"PK\x03\x04",),
        zip_member="word/document.xml",
    ),
    "xlsx": FileType(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        (b"PK\x03\x04",),
        zip_member="xl/workbook.xml",
    ),
    "txt": FileType("text/plain", text=True),
    "csv": FileType("text/csv", text=True),
    # Bank statement files (bank feed import only, never the document library).
    # Banks still write OFX 1.x in Windows-1252.
    "ofx": FileType(
        "application/x-ofx",
        text=True,
        contains=(b"ofxheader", b"<ofx>"),
        encodings=("utf-8", "cp1252"),
    ),
    "qfx": FileType(
        "application/x-ofx",
        text=True,
        contains=(b"ofxheader", b"<ofx>"),
        encodings=("utf-8", "cp1252"),
    ),
    # A historic data package (D129, the historic import only): a zip of CSV
    # files and a manifest; its members are checked by ledger.historic.package.
    "zip": FileType("application/zip", (b"PK\x03\x04",)),
}
# Accepted only where a caller names them in ``allowed``.
EXPLICIT_ONLY = frozenset({"ofx", "qfx", "zip"})


# Office parts that can run or fetch code when the file is opened.
_OFFICE_FORBIDDEN_MEMBER = re.compile(
    r"(^|/)(macros|activex|embeddings|externallinks)(/|$)|vbaproject|\.bin$|vbadata",
    re.IGNORECASE,
)
_OFFICE_FORBIDDEN_CONTENT = (
    b"macroEnabled",
    b"vnd.ms-office.vbaProject",
    b"vnd.ms-office.activeX",
    b"oleObject",
    b"externalLink",
)
# Field codes that pull in or run outside content (DDE, linked files).
_FIELD_CODE = re.compile(
    rb"""(instr\s*=\s*["'][^"']*|<\s*w:instrText[^>]*>[^<]*)"""
    rb"""\b(DDEAUTO|DDE|INCLUDETEXT|INCLUDEPICTURE|LINK|IMPORT)\b""",
    re.IGNORECASE,
)
_MAX_PART = 20 * 1024 * 1024


def _office_problem(archive: zipfile.ZipFile, kind: FileType) -> str | None:
    names = archive.namelist()
    if kind.zip_member not in names:
        return "damaged"
    total = 0
    for info in archive.infolist():
        total += info.file_size
        if total > 200 * 1024 * 1024 or (
            info.compress_size and info.file_size / info.compress_size > 200
        ):
            return "too large when unpacked"
        if _OFFICE_FORBIDDEN_MEMBER.search(info.filename):
            return "macros or embedded objects"
    if "[Content_Types].xml" in names:
        types = archive.read("[Content_Types].xml")
        if any(marker.lower() in types.lower() for marker in _OFFICE_FORBIDDEN_CONTENT):
            return "macros or embedded objects"
    for info in archive.infolist():
        name = info.filename
        if not name.lower().endswith((".rels", ".xml")):
            continue
        if info.file_size > _MAX_PART:
            # Never let one through unread: padding would hide an outside link.
            return "a part too large to check"
        data = archive.read(name)
        if name.lower().endswith(".rels"):
            # Any relationship to something outside the file, except a plain
            # hyperlink: remote templates, linked images on file shares, frames.
            # Read with a hardened XML parser (CodeRabbit sweep): it decodes
            # character references and any encoding as Office does, in linear
            # time; a part it cannot read is refused.
            refused = _external_relationship(data)
            if refused:
                return refused
        elif _FIELD_CODE.search(data):
            return "fields that load outside content"
    return None


def _external_relationship(data: bytes) -> str | None:
    """Why a relationships part is refused, or None."""
    from defusedxml import DefusedXmlException
    from defusedxml.ElementTree import ParseError, fromstring

    try:
        root = fromstring(data)
    except (ParseError, DefusedXmlException, ValueError, LookupError):  # LookupError: encoding
        return "damaged"
    for element in root.iter():
        if str(element.tag).rsplit("}", 1)[-1].lower() != "relationship":
            continue
        attrs = {str(k).rsplit("}", 1)[-1].lower(): v for k, v in element.attrib.items()}
        external = (attrs.get("targetmode") or "").strip().lower() == "external"
        hyperlink = (attrs.get("type") or "").rstrip("/").lower().endswith("/hyperlink")
        if external and not hyperlink:
            return "links to outside content"
    return None


def _check_text(uploaded, encodings=("utf-8",)) -> None:
    for n, encoding in enumerate(encodings):
        decoder = codecs.getincrementaldecoder(encoding)()
        uploaded.seek(0)
        try:
            for chunk in uploaded.chunks():
                if b"\x00" in chunk:
                    raise UploadRejected("Text files must not contain binary data.")
                decoder.decode(chunk)
            decoder.decode(b"", final=True)
            return
        except UnicodeDecodeError as exc:
            if n == len(encodings) - 1:
                raise UploadRejected("Text files must be UTF-8.") from exc
        finally:
            uploaded.seek(0)


# What reading a damaged, encrypted or oddly packed archive raises.
ARCHIVE_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    OSError,
    RuntimeError,
    ValueError,
)


def _extension(uploaded) -> str:
    name = (uploaded.name or "").lower()
    return name.rsplit(".", 1)[-1] if "." in name else ""


def _check_size(uploaded) -> None:
    if uploaded.size > settings.DOCUMENT_MAX_BYTES:
        mb = settings.DOCUMENT_MAX_BYTES // (1024 * 1024)
        raise UploadRejected(f"Files must be {mb} MB or smaller.")
    if uploaded.size == 0:
        raise UploadRejected("The file is empty.")


# What to do with a file people often have but no place takes: the endings,
# what it is, and what it can be saved as (only what the place accepts is named).
_INSTEAD = (
    ({"dwg", "dxf", "dwf", "skp", "rvt"}, "the drawing", ("pdf",)),
    ({"tif", "tiff", "bmp", "gif", "avif", "dng"}, "the picture", ("pdf", "jpg")),
    ({"doc", "docm", "dot", "odt", "rtf", "pages"}, "the document", ("docx", "pdf")),
    ({"xls", "xlsm", "xlsb", "ods", "numbers"}, "the spreadsheet", ("xlsx", "csv", "pdf")),
    ({"ppt", "pptx", "key", "odp"}, "the slides", ("pdf",)),
)
_VIDEO = {"mp4", "mov", "m4v", "avi", "wmv", "mkv", "webm", "3gp", "mpg", "mpeg"}
_SAVE_AS = {
    "pdf": "a PDF",
    "jpg": "a JPEG",
    "docx": "a Word .docx file",
    "xlsx": "an Excel .xlsx file",
    "csv": "a CSV file",
}


def _instead(ext: str, allowed) -> str:
    """What to upload instead of a file of this kind, or ''."""
    if ext in _VIDEO and "jpg" in allowed:
        return " Videos are not taken: upload a few photos instead."
    for endings, thing, targets in _INSTEAD:
        names = [_SAVE_AS[t] for t in targets if t in allowed]
        if ext in endings and names:
            return f" Save {thing} as {' or '.join(names)} and upload that."
    return ""


def _wrong_type(ext: str, allowed) -> UploadRejected:
    return UploadRejected(
        f"Only these file types are accepted: {', '.join(sorted(allowed))}."
        + _instead(ext, allowed)
    )


def take_upload(uploaded, *, allowed: set[str] | None = None, max_pixels: int = heic.MAX_PIXELS):
    """``check_upload`` for a place that keeps the file: ``(file, kind)``, where
    ``file`` is what to scan, hash and store. Wherever a JPEG is accepted, so is
    a HEIC or WebP photo: it is scanned, converted (``documents.heic``) and handed back
    as a JPEG, and the original is not kept (D-HEIC). Phones and computers often
    give a photo the wrong one of the two endings, so its content decides."""
    allowed = allowed or set(TYPES) - EXPLICIT_ONLY
    if "jpg" not in allowed:
        return uploaded, check_upload(uploaded, allowed=allowed)
    ext = _extension(uploaded)
    if ext not in allowed | heic.EXTENSIONS:
        raise _wrong_type(ext, allowed | heic.EXTENSIONS)
    if ext in heic.EXTENSIONS or ext in ("jpg", "jpeg", "png"):
        _check_size(uploaded)
        uploaded.seek(0)
        found = heic.sniff(uploaded.read(16))
        uploaded.seek(0)
        stem = os.path.basename(uploaded.name).rsplit(".", 1)[0] or "photo"
        if found in heic.KINDS:
            jpeg = getattr(uploaded, AHEAD, None) or _converted(uploaded, max_pixels)
            if isinstance(jpeg, UploadRejected):
                raise jpeg
            uploaded = SimpleUploadedFile(f"{stem}.jpg", jpeg, "image/jpeg")
        elif ext in heic.EXTENSIONS:
            real = {"jpeg": "jpg", "png": "png"}.get(found)
            if real not in allowed:
                refused = UploadRejected(heic.UNREADABLE_WORDS)
                refused.reason = "unreadable"
                raise refused
            uploaded.name = f"{stem}.{real}"
    return uploaded, check_upload(uploaded, allowed=allowed)


AHEAD = "converted_ahead"  # on an upload: its JPEG, or why there is none


def convert_ahead(*uploads) -> None:
    """Convert the HEIC and WebP photos among ``uploads`` now, for a caller about
    to take a lock: ``take_upload`` then answers at once, with the JPEG or the
    refusal. Nothing else is checked here."""
    for uploaded in uploads:
        if not uploaded or _extension(uploaded) not in heic.EXTENSIONS | {"jpg", "jpeg", "png"}:
            continue
        try:
            _check_size(uploaded)
            uploaded.seek(0)
            if heic.sniff(uploaded.read(16)) not in heic.KINDS:
                continue
            setattr(uploaded, AHEAD, _converted(uploaded, heic.MAX_PIXELS))
        except UploadRejected as exc:
            setattr(uploaded, AHEAD, exc)
        finally:
            uploaded.seek(0)


def _converted(uploaded, max_pixels: int) -> bytes:
    from documents import scanning
    from documents.models import ScanResult
    from documents.services import scan_allows_download

    outcome = scanning.scan(uploaded)  # before anything decodes it
    if outcome[0] == ScanResult.INFECTED:
        raise UploadInfected(outcome)
    if not scan_allows_download(outcome[0]):
        raise UploadNotScanned(
            "The photo could not be checked for malware just now. Try again in a few minutes."
        )
    uploaded.seek(0)
    try:
        return heic.to_jpeg(uploaded.read(), max_pixels=max_pixels)
    except heic.HeicError as exc:
        refused = UploadRejected(str(exc))
        refused.reason = exc.reason
        raise refused from exc


def check_upload(uploaded, *, allowed: set[str] | None = None) -> FileType:
    ext = _extension(uploaded)
    allowed = allowed or set(TYPES) - EXPLICIT_ONLY
    if ext not in allowed:
        raise _wrong_type(ext, allowed)
    _check_size(uploaded)
    kind = replace(TYPES[ext], ext=ext)
    uploaded.seek(0)
    head = uploaded.read(8192)
    uploaded.seek(0)
    if kind.magic and not any(head.startswith(m) for m in kind.magic):
        raise UploadRejected("The file's contents do not match its type.")
    if kind.contains and not any(m in head.lower() for m in kind.contains):
        raise UploadRejected("The file's contents do not match its type.")
    if kind.text:
        _check_text(uploaded, kind.encodings)
    if kind.zip_member:
        try:
            with zipfile.ZipFile(uploaded) as archive:
                problem = _office_problem(archive, kind)
        except ARCHIVE_ERRORS as exc:
            raise UploadRejected("The file's contents do not match its type.") from exc
        finally:
            uploaded.seek(0)
        if problem:
            raise UploadRejected(
                "Office files with macros, embedded objects, outside links, or damaged "
                "files are not accepted, nor ones too large to check once unpacked."
            )
    return kind


_EXT_FOR_TYPE = {t.content_type: e for e, t in TYPES.items() if e not in ("jpeg", "qfx")}


def safe_filename(name: str, ext: str) -> str:
    """A stored or downloaded name always ends in the *validated* extension,
    however the original was spelled or shortened (no ``x.hta…x.pdf`` tricks)."""
    base = os.path.basename((name or "").replace("\\", "/")) or "file"
    stem = base.rsplit(".", 1)[0] if "." in base else base
    stem = unicodedata.normalize("NFKC", stem)
    stem = "".join(c for c in stem if c.isalnum() or c in "_- ")
    stem = stem.replace(".", "_").strip(" -_")[:120] or "file"
    return f"{stem}.{ext}"


def download_filename(stored_name: str, content_type: str) -> str:
    return safe_filename(stored_name, _EXT_FOR_TYPE.get(content_type, "bin"))
