"""The request's plans and photos, printed behind the paper form (owner
2026-12-24, D-ARC-PAPER-FILES): a neighbor who signs on paper sees what a
neighbor who answers online sees.

The files are exactly those of the neighbor's own page
(``signoffs.neighbor_files``), and only once the safety scan has passed them.
The same file uploaded twice is printed once. Every file is somebody's
upload: it is opened and laid out in a process of its own
(``documents.pdf_sheets``). A file that can't be printed is named on the form
with the reason; it never stops the form.
"""

from __future__ import annotations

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
MAX_BYTES = 30 * 1024 * 1024  # of all the sheets together, held in the web process
SECONDS = 25  # for all files together; what is left then is named, not printed
WAIT = 2  # for another form being made; a waiting request holds a web thread
LABEL_SIZE = 9
PHOTOS = ("image/jpeg", "image/png")
_one = threading.Lock()  # one form's files at a time in a web process

IN_PORTAL = "see it in the portal"
NOT_CLEARED = "it has not passed the safety scan"


@dataclass
class Printed:
    name: str
    sheets: bytes  # a PDF, one page a sheet
    pages: int
    total: int  # the file's own pages
    wide: tuple[bool, ...]  # for each page: is its sheet on its side
    owner_type: str
    scan: str
    pk: int = 0  # the file itself, for the last check (``still``)


@dataclass
class Files:
    printed: list[Printed] = field(default_factory=list)
    left_out: list[tuple[str, str]] = field(default_factory=list)  # (name, why)


class _NotPrinted(Exception):
    """Why, in words that follow the file's name."""


def distinct(req) -> list:
    """The files a neighbor sees, oldest first; of identical ones the first
    that passed the safety scan."""
    from arc import signoffs

    found = {}
    for f in signoffs.neighbor_files(req).order_by("uploaded_at", "pk"):
        key = f.sha256 or f"file {f.pk}"
        if key not in found or (not _cleared(found[key]) and _cleared(f)):
            found[key] = f
    return list(found.values())


def prints(f) -> bool:
    """Whether this file of the request comes behind the form, as far as can be
    told without opening it (the card's words)."""
    from arc.signoff_views import SIGNED_FORM_LABELS

    kind = f.content_type == "application/pdf" or f.content_type in PHOTOS
    return kind and f.label not in SIGNED_FORM_LABELS and _cleared(f)


def _cleared(f) -> bool:
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    return scan_allows_download(current_scan(f))


def gather(req) -> Files:
    """Every file on its sheets."""
    out = Files()
    files = distinct(req)
    if not files:
        return out
    until = time.monotonic() + SECONDS
    room, bytes_left = MAX_SHEETS, MAX_BYTES
    mine = _one.acquire(timeout=WAIT)
    try:
        for f in files:
            name = single_line(f.original_filename)
            try:
                if not mine:
                    raise _NotPrinted("the portal was busy, print the form again in a minute")
                if time.monotonic() > until:
                    raise _NotPrinted(f"there was no time to print it, {IN_PORTAL}")
                if room < 1:
                    raise _NotPrinted(f"over the limit of {MAX_SHEETS} pages, {IN_PORTAL}")
                made = _sheets(f, name, room, bytes_left, until - time.monotonic())
            except _NotPrinted as why:
                out.left_out.append((name, str(why)))
                continue
            room -= made.pages
            bytes_left -= len(made.sheets)
            out.printed.append(made)
    finally:
        if mine:
            _one.release()
    return out


def _sheets(f, name: str, room: int, bytes_left: int, seconds: float) -> Printed:
    from documents.attachments import current_scan

    if not _cleared(f):
        raise _NotPrinted(NOT_CLEARED)
    is_pdf = f.content_type == "application/pdf"
    if not is_pdf and f.content_type not in PHOTOS:
        raise _NotPrinted(f"files of this type can't be printed here, {IN_PORTAL}")
    try:
        with f.file.open("rb") as handle:
            data = handle.read()
    except Exception as exc:  # gone, or the file store does not answer
        logger.warning(
            "arc.form_file_not_read",
            extra={"attachment_id": f.pk, "exc_type": type(exc).__name__},
        )
        raise _NotPrinted("the file could not be opened") from exc
    if is_pdf:
        made = pdf_sheets.sheets(data, min(room, MAX_FILE_PAGES), seconds=seconds)
    else:
        made = pdf_sheets.photo(data, seconds=seconds)
    if made.too_large:
        raise _NotPrinted(f"it is too large to print here, {IN_PORTAL}")
    if made.locked:
        raise _NotPrinted("it is locked with a password")
    if not made.printed:
        what = "this PDF" if is_pdf else "this photo"
        raise _NotPrinted(f"{what} could not be printed here, {IN_PORTAL}")
    if len(made.data) > bytes_left:
        raise _NotPrinted(f"the files are too large to print together, {IN_PORTAL}")
    return Printed(
        name, made.data, made.printed, made.total, made.wide, f.owner_type, current_scan(f), f.pk
    )


def behind(form: bytes, files: Files, *, reference: str) -> bytes | None:
    """The form, then every attachment's sheets, each with its label.
    ``reference``: the form's own, which also names the request. None when they
    could not be put together (``not_joined`` then says so on the form)."""
    if not files.printed:
        return form
    count, labels = len(files.printed), {False: [], True: []}
    for n, one in enumerate(files.printed, start=1):
        for page_no, wide in enumerate(one.wide, start=1):
            words = f"{reference} · Attachment {n} of {count}"
            if one.total > 1:
                words += f", page {page_no} of {one.total}"
            labels[wide].append(_label(words, one.name, wide))
    if not _one.acquire(timeout=WAIT):
        return None
    try:
        joined = pdf_sheets.join(
            form,
            [f.sheets for f in files.printed],
            upright=pdf.render_placed(labels[False], title="Attachment"),
            wide=pdf.render_placed(
                labels[True], width=pdf_sheets.LONG, height=pdf_sheets.SHORT, title="Attachment"
            ),
        )
        return joined or None
    finally:
        _one.release()


def still(req, files: Files) -> Files:
    """``files`` as they may be handed out now: making the sheets takes a while, and a file
    can be taken off the request or stopped by a newer scan meanwhile (#635). One taken off
    isn't named any more; ``files`` itself when nothing changed."""
    from arc import signoffs

    now = {f.pk: f for f in signoffs.neighbor_files(req)}
    stopped = [
        (f.name, NOT_CLEARED) for f in files.printed if f.pk in now and not _cleared(now[f.pk])
    ]
    keep = [f for f in files.printed if f.pk in now and _cleared(now[f.pk])]
    if len(keep) == len(files.printed):
        return files
    return Files(printed=keep, left_out=[*stopped, *files.left_out])


def not_joined(files: Files) -> Files:
    """The same files, all named as not printed."""
    why = f"it could not be printed just now, {IN_PORTAL}"
    return Files(left_out=[*((f.name, why) for f in files.printed), *files.left_out])


def record(req, files: Files, *, actor=None, request=None) -> None:
    """Each file that was printed is recorded as downloaded."""
    from audit.services import record_event

    for one in files.printed:
        record_event(
            "attachment.downloaded",
            request=request,
            actor=actor,
            target=req,
            metadata={"owner_type": one.owner_type, "scan": one.scan, "view": "paper form"},
        )


def _label(words: str, name: str, wide: bool) -> list:
    width, height = pdf_sheets.SHORT, pdf_sheets.LONG
    if wide:
        width, height = height, width
    name = pdf.fit_text(name, LABEL_SIZE, width - 2 * pdf_sheets.EDGE)
    return [
        pdf.Text(pdf_sheets.EDGE, height - 26, words, size=LABEL_SIZE, bold=True),
        pdf.Text(pdf_sheets.EDGE, height - 38, name, size=LABEL_SIZE),
    ]
