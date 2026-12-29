"""Reading scanned governing documents (D-SCAN-TEXT, owner 2026-12-21).

A governing document whose file is a scan (pictures of pages) has no text,
so the help assistant, search and the amendment tools could not use it. When
such a document is listed in Community setup (Governing documents), the
background worker reads every page twice:

1. Tesseract on our own server, through OCRmyPDF, in a small container of
   its own without keys or network (``core.pdf_reader``). It also writes a hidden
   text layer into a copy of the PDF, filed as the document's next version
   ("Searchable copy"), so the copy owners download can be searched. The page
   pictures are unchanged.
2. Gemini (``core.ai.read_scanned_pages``), on the association's paid
   account through the portal's usual Gemini set-up: usage counted, the
   busy-fallback chain, the month's limit.

The two readings are compared word by word (``community.scancompare``). Where
they agree, the text is used. Where they disagree, the line goes on a short
list for the board to check against the page picture; until it is checked
the line reads "[line not checked yet]". When Gemini is off, busy or over its
limit, the Tesseract reading is used alone and the document says so ("read
once, not compared"); the sweep tries the comparison again later.

Never in a web request: the reading is a ``procrastinate`` job. Who checks:
the board (``community.manage_rules``, as for the rest of the Governing
documents step). Logs and audit events carry ids and counts, never the text.
"""

from __future__ import annotations

import datetime
import io
import logging
import re
import time

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from audit.services import record_event
from community import scancompare
from core import pdf_reader, policy
from core.leftover_files import removed_on_failure

log = logging.getLogger(__name__)

PERMISSION = "community.manage_rules"
PLACEHOLDER = "[line not checked yet]"
CHUNK_PAGES = 8  # pages per Gemini request
MAX_PAGES = 300
IMAGE_DPI = pdf_reader.IMAGE_DPI
STALE_MINUTES = 480  # a queued or running reading older than this no longer blocks: above
# the longest run (OCR_TIMEOUT, MAX_PAGES / CHUNK_PAGES Gemini requests, PICTURES_TIME; SIR-502)
RETRY_FAILED_HOURS = 1
TOO_LONG = "The file has"  # a refusal for length: the sweep never retries it (SIR-603)
NO_READER = "The server's scan reader is not answering"  # its outage uses up no try of the sweep's
PICTURE_WAITS = (2, 10, 30)  # seconds before asking a reader that is away for a picture again
PICTURES_TIME = 30 * 60  # seconds for all pictures of one reading; later pages get none
MAX_PICTURES = 64 * 1024 * 1024  # all pictures of one reading, in memory until it is stored
RETRY_ONE_READER_HOURS = 6
MAX_ATTEMPTS = 4  # readings of one scan the sweep starts by itself
MIN_PAGE_CHARS = 40  # a page with fewer letters than this has no real text
TYPED_LIMIT = 4000


class ScanTextError(ValueError):
    """A refusal people can read."""


def _models():
    from community import models

    return models


def _limit() -> int:
    return settings.DOCUMENT_MAX_BYTES


# --- Which version, and whether it is a scan -----------------------------------------------


def source_version(version):
    """The scan behind ``version``: itself, or the scan a searchable copy was
    made from."""
    m = _models()
    reading = m.ScanReading.objects.filter(output_version=version).select_related("version").first()
    return reading.version if reading is not None else version


def has_text(pages: list[str] | None) -> bool:
    """Whether a file's own text is real text: at least half its pages carry
    a few words (a scan with a typed cover page is still a scan)."""
    if not pages:
        return False
    full = sum(1 for p in pages if len("".join(p.split())) >= MIN_PAGE_CHARS)
    return full * 2 >= len(pages)


def _read_file(version) -> bytes | None:
    with version.file.open("rb") as fh:
        data = fh.read(_limit() + 1)
    return None if len(data) > _limit() else data


# --- Queueing ------------------------------------------------------------------------------


def _busy(source) -> bool:
    m = _models()
    since = timezone.now() - datetime.timedelta(minutes=STALE_MINUTES)
    return m.ScanReading.objects.filter(
        version=source,
        state__in=[m.ScanReading.State.QUEUED, m.ScanReading.State.RUNNING],
        created_at__gte=since,
    ).exists()


def _end_stale(source) -> None:
    """A reading left queued or running past STALE_MINUTES (the worker
    restarted mid-reading) is marked failed, so it is retried and the board
    can press Read again (SIR-002)."""
    m = _models()
    since = timezone.now() - datetime.timedelta(minutes=STALE_MINUTES)
    m.ScanReading.objects.filter(
        version=source,
        state__in=[m.ScanReading.State.QUEUED, m.ScanReading.State.RUNNING],
        created_at__lt=since,
    ).update(
        state=m.ScanReading.State.FAILED,
        error="The reading stopped before it finished. It is tried again.",
        finished_at=timezone.now(),
    )


def _last(source):
    """The newest reading of this scan, or None."""
    return (
        _models().ScanReading.objects.filter(version=source).order_by("-created_at", "-id").first()
    )


def _too_long(reading) -> bool:
    """Whether it failed for the file's length: the same file can't get shorter."""
    failed = _models().ScanReading.State.FAILED
    return reading is not None and reading.state == failed and reading.error.startswith(TOO_LONG)


def _due(source) -> bool:
    """Whether the sweep should start a reading of this scan now: never read,
    or the last one failed (an hour ago) or was read once only (six hours
    ago, with Gemini ready now); at most MAX_ATTEMPTS readings by itself."""
    m = _models()
    readings = m.ScanReading.objects.filter(version=source)
    last = readings.order_by("-created_at", "-id").first()
    if last is None:
        return True
    # The board's own "Read again" presses never use up the sweep's tries (#433 SIR-506).
    tries = readings.filter(requested_by__isnull=True).exclude(error__startswith=NO_READER)
    if tries.count() >= MAX_ATTEMPTS or _busy(source):
        return False
    age = timezone.now() - last.created_at
    if last.state == m.ScanReading.State.FAILED:
        if _too_long(last):
            return False  # the same file can't get shorter (stand-in SIR-603)
        return age >= datetime.timedelta(hours=RETRY_FAILED_HOURS)
    if last.state == m.ScanReading.State.DONE and last.pages and once_only_pages(last):
        return age >= datetime.timedelta(hours=RETRY_ONE_READER_HOURS) and _ai_ready()
    return False


def _ai_ready() -> bool:
    from core import ai

    return ai.papers_ready()


def nothing_to_gain(earlier) -> str:
    """Why a scan already read isn't read again while Gemini can't be asked: the portal's own
    reader would find the same (#612). "" when it may be."""
    from core import ai

    if earlier is None or _ai_ready():
        return ""
    return (
        f"{ai.NOT_CONFIRMED} What was read and checked before is kept."
        if ai.papers_stopped()
        else "Gemini isn't set up (Keys and connections). What was read and checked before is kept."
    )


def queue(document, *, actor=None, request=None, again: bool = False):
    """Queue a reading of the document's current file (its scan, when the
    file is a searchable copy). ``again``: the board asked (a failed or
    one-reader reading, or a newer key); otherwise only when due. Returns
    the reading, or None when nothing was queued."""
    from documents.services import downloadable

    version = document.current_version
    if version is None or version.content_type != "application/pdf":
        return None
    source = source_version(version)
    if not downloadable(source):
        return None
    m = _models()
    with transaction.atomic():
        # One active reading per scan: a sweep and a board press wait here for each other
        # (release review SIR-502).
        # An advisory lock: DocumentVersion is append-only, so the runtime role may not
        # row-lock it (D8; stand-in SIR-101/SIR-601).
        from core import locks

        locks.lock(source)
        _end_stale(source)
        if _busy(source) or not (again or _due(source)):
            return None
        reading = m.ScanReading.objects.create(
            document=document, version=source, requested_by=actor
        )
        record_event(
            "setup.scan_text_requested",
            actor=actor,
            request=request,
            target=document,
            metadata={"reading": reading.pk, "version": source.number, "again": again},
        )
    from community.tasks import read_scanned_document

    transaction.on_commit(lambda: read_scanned_document.defer(reading_id=reading.pk))
    return reading


def request_again(document, *, actor, request=None):
    """The board's "Read the scanned pages again" button."""
    policy.require(actor, PERMISSION)
    from community import docread

    if not any(d.pk == document.pk for _kind, d in docread.sources().all()):
        raise ScanTextError("That document is not on the list.")
    version = document.current_version
    if version is None or version.content_type != "application/pdf":
        raise ScanTextError("Only a PDF can be read.")
    _end_stale(source_version(version))
    if _busy(source_version(version)):
        raise ScanTextError("The pages are being read already. Refresh in a few minutes.")
    last = _last(source_version(version))
    if _too_long(last):
        raise ScanTextError(f"{last.error} Reading it again would end the same way.")
    if why := nothing_to_gain(_finished(source_version(version))):
        raise ScanTextError(why)
    reading = queue(document, actor=actor, request=request, again=True)
    if reading is None:
        raise ScanTextError("The file can be read once its malware scan has passed.")
    return reading


def sweep() -> int:
    """The worker's sweep: queue every listed governing document whose scan
    is due a reading (just listed, its malware scan just passed, or a retry).
    Returns the number queued."""
    from community import docread

    queued = 0
    for _kind, document in docread.sources().all():
        try:
            if queue(document) is not None:
                queued += 1
        except Exception as exc:  # one broken document never stops the others
            log.warning("scan text sweep: queue failed", extra={"exc_type": type(exc).__name__})
    return queued


# --- The worker's job ----------------------------------------------------------------------


def run(reading_id: int, *, ocr=None, reader=None, image=None) -> int:
    """Read one scan. Returns the number of lines left for the board to
    check. ``ocr``, ``reader`` and ``image`` replace OCRmyPDF, Gemini and the
    page picture only in tests and the fictional demo data."""
    m = _models()
    claimed = m.ScanReading.objects.filter(pk=reading_id, state=m.ScanReading.State.QUEUED).update(
        state=m.ScanReading.State.RUNNING
    )
    if not claimed:
        return 0
    reading = m.ScanReading.objects.select_related("version", "document").get(pk=reading_id)
    try:
        return _read(reading, ocr or tesseract, reader, image or page_image)
    except ScanTextError as exc:
        _fail(reading, str(exc))
    except Exception as exc:  # recorded as failed; the type only, never content
        log.warning("scan text reading failed", extra={"exc_type": type(exc).__name__})
        _fail(reading, f"Reading failed ({type(exc).__name__}). It is tried again later.")
    return 0


def _fail(reading, message: str) -> None:
    m = _models()
    # Only a reading still running: a finished one is never turned into a failure (SIR-501).
    if not m.ScanReading.objects.filter(pk=reading.pk, state=m.ScanReading.State.RUNNING).update(
        state=m.ScanReading.State.FAILED, error=message[:200], finished_at=timezone.now()
    ):
        return
    record_event(
        "setup.scan_text_done",
        target=reading.document,
        metadata={"reading": reading.pk, "outcome": "failed", "pages": 0, "to_check": 0},
    )


def _finish_no_scan(reading) -> int:
    m = _models()
    if not m.ScanReading.objects.filter(pk=reading.pk, state=m.ScanReading.State.RUNNING).update(
        state=m.ScanReading.State.DONE,
        error="The file has text already: nothing to read.",
        finished_at=timezone.now(),
    ):
        return 0  # ended meanwhile: no outcome recorded (SIR-604)
    record_event(
        "setup.scan_text_done",
        target=reading.document,
        metadata={"reading": reading.pk, "outcome": "has_text", "pages": 0, "to_check": 0},
    )
    return 0


def _earlier(reading):
    """A finished earlier reading of the same scan: its first reading and
    searchable copy are used again (only the comparison is made again)."""
    return _finished(reading.version, but=reading.pk)


def _finished(source, but=None):
    """The newest finished reading of a scan."""
    m = _models()
    return (
        m.ScanReading.objects.filter(version=source, state=m.ScanReading.State.DONE, pages__gt=0)
        .exclude(pk=but)
        .order_by("-created_at", "-id")
        .first()
    )


def _with_earlier_answers(earlier, second: list[str | None]) -> list[str | None]:
    """``second`` with the pages missing from it as Gemini read them the last time."""
    before = {
        page.number: page.gemini
        for page in earlier.page_rows.all()
        # A page Gemini answered as blank has its lines listed; without them it was never read.
        if page.gemini or page.lines.exists()
    }
    return [
        before.get(number) if page is None else page for number, page in enumerate(second, start=1)
    ]


def _filed_copy(version):
    """The searchable copy any earlier reading of this scan filed (#433 SIR-002)."""
    m = _models()
    found = (
        m.ScanReading.objects.filter(version=version, output_version__isnull=False)
        .order_by("-created_at", "-id")
        .first()
    )
    return found.output_version if found is not None else None


def _read(reading, ocr, reader, image) -> int:
    from community import docread
    from core import ai
    from documents.services import downloadable

    version = reading.version
    if not downloadable(version):
        raise ScanTextError("Waiting for its malware scan.")
    data = _read_file(version)
    if data is None:
        raise ScanTextError("Too large to read.")
    if has_text(docread.extract_pages(data, version.content_type)):
        return _finish_no_scan(reading)
    count = _page_count(data)
    if count is not None and count > MAX_PAGES:
        # Refused before OCR, so a long file never holds the worker (release review SIR-003).
        raise ScanTextError(
            f"{TOO_LONG} {count} pages; the portal reads at most {MAX_PAGES}. "
            "Split it and list the governing document part."
        )
    earlier = _earlier(reading)
    searchable = None
    if earlier is not None:
        first = [p.tesseract for p in earlier.page_rows.order_by("number")]
        output = earlier.output_version or _filed_copy(version)
    else:
        first, searchable = ocr(data)
        output = None
    first = first[:MAX_PAGES]
    if not any(p.strip() for p in first):
        raise ScanTextError("No text was found on the pages (blank, or too faint to read).")
    second: list[str | None] = [None] * len(first)
    note = ""
    if not _ai_ready():
        note = (
            "The Gemini key isn't confirmed as paid (Outside service costs), so the pages "
            "were read once."
            if ai.papers_stopped()
            else "Gemini isn't set up (Keys and connections), so the pages were read once."
        )
    else:
        second, problem = _second_reading(data, len(first), reader or ai.read_scanned_pages)
        if problem:
            note = f"The second reading wasn't finished: {problem}"[:200]
    # A page Gemini didn't answer for this time (busy, or the key stopped counting) keeps its
    # answer from the earlier reading, so its lines and the board's checks stay in use.
    if earlier is not None:
        second = _with_earlier_answers(earlier, second)
    readers = _models().ScanReading.Readers.BOTH
    if all(page is None for page in second):
        readers = _models().ScanReading.Readers.TESSERACT
    return _store(reading, first, second, readers, note, data, searchable, output, image)


def _page_count(data: bytes) -> int | None:
    """The PDF's number of pages, or None when pypdf can't tell (OCRmyPDF then decides)."""
    import pypdf

    try:
        return len(pypdf.PdfReader(io.BytesIO(data)).pages)
    except Exception:  # a damaged file: no count, never a crash
        return None


def _second_reading(data: bytes, pages: int, reader) -> tuple[list[str | None], str]:
    """(Gemini's reading, why it stopped early or ""), CHUNK_PAGES pages per
    request (the file split with pypdf). A page missing from an answer, or
    after a request that failed, stays None (read once); the pages already
    read are kept (SIR-508)."""
    import pypdf

    from core import ai

    out: list[str | None] = [None] * pages
    try:
        source = pypdf.PdfReader(io.BytesIO(data))
        total = len(source.pages)
    except Exception:  # the first reading is kept as read once (release review SIR-507)
        return out, "the file couldn't be split into pages for it."
    for start in range(0, pages, CHUNK_PAGES):
        stop = min(start + CHUNK_PAGES, pages, total)
        if stop <= start:
            break
        try:
            writer = pypdf.PdfWriter()
            for i in range(start, stop):
                writer.add_page(source.pages[i])
            buf = io.BytesIO()
            writer.write(buf)
        except Exception:  # SIR-507: keep what was read
            return out, "the file couldn't be split into pages for it."
        try:
            found = reader(buf.getvalue(), stop - start)
        except ai.AIError as exc:
            return out, str(exc)
        for number, text in (found or {}).items():
            if isinstance(number, int) and 1 <= number <= stop - start:
                out[start + number - 1] = scancompare.clean(text, 40_000)
    return out, ""


def _picture(image, data: bytes, number: int) -> bytes | None:
    """A page's picture for the check list. The page was read (and Gemini paid
    for) by now, so a reader that is away a moment is asked again, and a
    picture that can't be had leaves the line to be checked against the PDF."""
    for wait in (*PICTURE_WAITS, None):
        try:
            return image(data, number)
        except pdf_reader.ReaderAway:
            if wait is None:
                raise
            time.sleep(wait)
        except pdf_reader.ReaderError:
            return None
    return None


def _store(reading, first, second, readers, note, data, searchable, output, image) -> int:
    m = _models()
    plans = []
    to_check, room = 0, MAX_PICTURES
    until = time.monotonic() + PICTURES_TIME
    for number, raw in enumerate(first, start=1):
        # Compared exactly as stored, so a line's number is the stored page's line (SIR-001).
        text = scancompare.clean(raw, 40_000)
        other = second[number - 1] if number - 1 < len(second) else None
        runs = scancompare.compare(text, other) if other is not None else []
        to_check += len(runs)
        picture = None
        if runs and room and time.monotonic() < until:
            try:
                picture = _picture(image, data, number)
            except pdf_reader.ReaderAway:
                room = 0  # it stayed away: the other pages don't wait for it again
        room = max(0, room - len(picture or b""))
        plans.append((number, text, other, runs, picture))
    # The pictures and copy already stored go again when the reading isn't kept (#433 SIR-508).
    with removed_on_failure() as written, transaction.atomic():
        transaction.on_commit(written.clear)
        # The scan's lock first, as in ``queue`` (never after the reading's row). A check takes
        # it too: one made meanwhile is carried over or refused, never lost (#433 SIR-505).
        from core import locks

        locks.lock(reading.version)
        # A reading ended meanwhile (marked stale, or another finished) stores nothing
        # (release review SIR-502).
        from community.models_scantext import ScanReading

        if not (
            ScanReading.objects.select_for_update()
            .filter(pk=reading.pk, state=ScanReading.State.RUNNING)
            .exists()
        ):
            raise ScanTextError("This reading was ended before it finished.")
        earlier_checks = _earlier_checks(reading)
        pictures = _earlier_pictures(reading)
        for number, text, other, runs, picture in plans:
            page = m.ScanPage(reading=reading, number=number, tesseract=text, gemini=other or "")
            # The scan reader was away: the same page's picture from before (#612).
            picture = picture or (_kept_picture(pictures.get(number)) if runs else None)
            if picture:
                page.image.save("page.png", ContentFile(picture), save=False)
                written.append(page.image)
            page.save()
            for run_ in runs:
                line = m.ScanLine.objects.create(
                    page=page,
                    first=run_.first,
                    count=run_.count,
                    tesseract=run_.first_reading,
                    gemini=run_.second_reading,
                )
                _carry_check(line, earlier_checks.get((number, run_.first, run_.count, text)))
        if output is None and searchable is not None:
            output = _file_searchable_copy(reading, searchable)
            if output is not None:
                written.append(output.file)
        m.ScanReading.objects.filter(pk=reading.pk).update(
            state=m.ScanReading.State.DONE,
            readers=readers,
            second_note=note[:200],
            pages=len(first),
            lines_to_check=to_check,
            output_version=output,
            finished_at=timezone.now(),
            error="",
        )
        record_event(
            "setup.scan_text_done",
            target=reading.document,
            metadata={
                "reading": reading.pk,
                "outcome": "done",
                "readers": readers,
                "pages": len(first),
                "to_check": to_check,
            },
        )
    _refresh_library()
    return to_check


def _refresh_library() -> None:
    """Rebuild the help assistant's library (which search and the amendment
    tools read too) once the change is saved, in the worker (SIR-509)."""
    from community.tasks import refresh_assistant_library

    def defer() -> None:
        from procrastinate import exceptions as procrastinate_exceptions

        try:
            with transaction.atomic():  # a refused duplicate never aborts the caller
                refresh_assistant_library.defer()
        except procrastinate_exceptions.AlreadyEnqueued:
            pass  # a refresh is already waiting: it reads this change too (SIR-501)
        except Exception as exc:  # the next ensure_library call catches up
            log.warning(
                "scan text: library refresh not queued", extra={"exc_type": type(exc).__name__}
            )

    transaction.on_commit(defer)


def _earlier_checks(reading) -> dict:
    """(page, first line, count, page text) -> the newest check of that line in
    the newest earlier reading of the same scan: reading again keeps what the
    board already checked (SIR-003)."""
    earlier = _earlier(reading)
    if earlier is None:
        return {}
    lines = list(_models().ScanLine.objects.filter(page__reading=earlier).select_related("page"))
    checks = _newest_checks(lines)
    return {
        (line.page.number, line.first, line.count, line.page.tesseract): checks[line.pk]
        for line in lines
        if line.pk in checks
    }


def _earlier_pictures(reading) -> dict:
    """page number -> the page as the newest earlier reading of the same scan kept it."""
    earlier = _earlier(reading)
    if earlier is None:
        return {}
    pages = _models().ScanPage.objects.filter(reading=earlier).exclude(image="")
    return {page.number: page for page in pages}


def _kept_picture(page) -> bytes | None:
    if page is None:
        return None
    try:
        with page.image.open("rb") as handle:
            return handle.read()
    except Exception as exc:  # the store is away: the line can still be checked in the PDF
        log.warning("scan picture not copied", extra={"exc_type": type(exc).__name__})
        return None


def _carry_check(line, check) -> None:
    if check is None:
        return
    Choice = _models().ScanLineCheck.Choice
    choice = (
        Choice.TESSERACT
        if check.text == line.tesseract
        else Choice.GEMINI
        if check.text == line.gemini
        else Choice.TYPED
    )
    _models().ScanLineCheck.objects.create(line=line, choice=choice, text=check.text, by=check.by)


def _file_searchable_copy(reading, searchable: bytes):
    """File the searchable copy as the document's next version, only while
    the scan is still its current file (a newer upload is never replaced)."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from core.policy import SYSTEM
    from core.scoping import system_access
    from documents import services as documents
    from documents.models import Document

    with system_access("searchable copy of a scanned governing document"):
        # Locked until the copy is filed: an upload in between waits, then becomes the newer
        # version (SIR-506).
        document = Document.objects.select_for_update().get(pk=reading.document_id)
    if document.current_version_id != reading.version_id or len(searchable) > _limit():
        return None
    name = (reading.version.original_filename or "document.pdf").rsplit(".", 1)[0]
    upload = SimpleUploadedFile(
        f"{name[:150]} (searchable).pdf", searchable, content_type="application/pdf"
    )
    try:
        return documents.add_version(
            document,
            file=upload,
            note="Searchable copy: text added by the portal; the page pictures are unchanged",
            actor=SYSTEM,
        )
    except documents.DocumentError as exc:
        log.warning("scan text: searchable copy refused", extra={"reason": str(exc)[:80]})
        return None


# --- OCRmyPDF and the page picture -----------------------------------------------------------


def _reader() -> str:
    """The scan reader's socket (D-SCAN-READER). "" runs the programs here:
    development and tests only. In production this process holds the portal's
    keys, so without the reader nothing is read."""
    address = settings.SCAN_READER_SOCKET
    if not address and not settings.SCAN_READER_LOCAL:
        raise pdf_reader.ReaderAway("no scan reader is set")
    return address


def tesseract(data: bytes) -> tuple[list[str], bytes | None]:
    """(text of each page, the searchable PDF) from OCRmyPDF (Tesseract,
    English): pages that already have text keep it (their text is taken with
    pypdf); the page pictures are left as they are."""
    from community import docread

    try:
        text, searchable = pdf_reader.read_text(data, limit=_limit(), address=_reader())
    except pdf_reader.ReaderAway as exc:
        raise ScanTextError(f"{NO_READER}. The reading is tried again later.") from exc
    except pdf_reader.ReaderError as exc:
        log.warning("scan reader gave no answer", extra={"why": str(exc)})
        raise ScanTextError(
            "The server's scan reader did not finish. The reading is tried again later."
        ) from exc
    except pdf_reader.Unreadable as exc:
        log.warning("ocrmypdf failed", extra={"code": exc.code})
        raise ScanTextError(f"The text reader couldn't read the file (code {exc.code}).") from exc
    pages = text.decode("utf-8", errors="replace").split("\f", MAX_PAGES + 1)
    if searchable is not None and not searchable.startswith(b"%PDF"):
        searchable = None
    if pages and not pages[-1].strip():
        pages = pages[:-1]
    own = docread.extract_pages(data, "application/pdf") or []
    return [
        (own[i] if i < len(own) else "") if p.lstrip().startswith("[OCR skipped on page") else p
        for i, p in enumerate(pages)
    ], searchable


def page_image(data: bytes, number: int, *, as_seen: bool = False) -> bytes | None:
    """One page as a grayscale PNG (Ghostscript, which OCRmyPDF installs),
    for checking a line against it. None when it can't be drawn; no answer
    from the scan reader raises, so it is tried again. ``as_seen``: only the
    page's crop box, at one point per PDF unit, as the signed copy counts it
    (documents.esign_place)."""
    try:
        return pdf_reader.draw_page(data, number, as_seen=as_seen, address=_reader())
    except pdf_reader.Unreadable:
        return None


# --- The text the portal uses ---------------------------------------------------------------


def reading_for(version):
    """The newest finished reading with pages of this version's scan (the version itself, or
    the scan its searchable copy was made from: #433 SIR-002), or None."""
    if version is None:
        return None
    m = _models()
    return (
        m.ScanReading.objects.filter(state=m.ScanReading.State.DONE, pages__gt=0)
        .filter(version=source_version(version))
        .order_by("-created_at", "-id")
        .first()
    )


def _newest_checks(lines) -> dict[int, object]:
    m = _models()
    out: dict[int, object] = {}
    for check in m.ScanLineCheck.objects.filter(line__in=lines).order_by("line_id", "-at", "-id"):
        out.setdefault(check.line_id, check)
    return out


def pages_for(version) -> list[str] | None:
    """The text of each page as the portal may use it: agreed text, checked
    lines, and PLACEHOLDER for a line not checked yet. None when the version
    has no finished reading (the caller reads the file's own text)."""
    reading = reading_for(version)
    if reading is None:
        return None
    m = _models()
    pages = list(
        reading.page_rows.order_by("number").prefetch_related(
            Prefetch("lines", queryset=m.ScanLine.objects.order_by("-first"))
        )
    )
    checks = _newest_checks([line for p in pages for line in p.lines.all()])
    out = []
    for page in pages:
        lines = page.tesseract.split("\n")
        for line in page.lines.all():  # from the bottom up: indexes stay right
            check = checks.get(line.pk)
            text = check.text if check is not None else PLACEHOLDER
            lines[line.first : line.first + line.count] = [text]
        out.append("\n".join(lines))
    return out if any(p.strip() for p in out) else None


def marker(document) -> str:
    """Changes when the text the portal uses changes (a new reading or a
    check): part of the help assistant library's fingerprint."""
    reading = reading_for(getattr(document, "current_version", None))
    if reading is None:
        return ""
    m = _models()
    checks = m.ScanLineCheck.objects.filter(line__page__reading=reading)
    newest = checks.order_by("-id").values_list("id", flat=True).first()
    return f"scan:{reading.pk}:{checks.count()}:{newest or 0}"


# --- What the board sees, and checking a line ------------------------------------------------


def unchecked(reading) -> int:
    m = _models()
    return (
        m.ScanLine.objects.filter(page__reading=reading)
        .exclude(pk__in=m.ScanLineCheck.objects.values("line_id"))
        .count()
    )


def once_only_pages(reading) -> int:
    """Pages read by Tesseract alone (Gemini off or busy, or a page missing
    from its answer): their text is used but was not compared."""
    m = _models()
    if reading.readers == m.ScanReading.Readers.TESSERACT:
        return reading.pages
    # A page Gemini answered as blank while Tesseract found words is compared (its lines are
    # listed), not "read once".
    return reading.page_rows.filter(gemini="", lines__isnull=True).exclude(tesseract="").count()


def read_once(reading, text: str) -> bool:
    """Whether ``text`` is on a page that one reader read and nothing compared."""
    m = _models()
    if reading.readers == m.ScanReading.Readers.TESSERACT:
        return True

    def plain(words: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", words.lower())

    start = plain(text)[:60]
    alone = reading.page_rows.filter(gemini="", lines__isnull=True).exclude(tesseract="")
    return bool(start) and any(start in plain(page.tesseract) for page in alone)


def status(document) -> dict | None:
    """The scan line on the Governing documents step, or None when the
    document is not a PDF that was (or will be) read as a scan."""
    m = _models()
    version = getattr(document, "current_version", None)
    if version is None or version.content_type != "application/pdf":
        return None
    source = source_version(version)
    last = m.ScanReading.objects.filter(version=source).order_by("-created_at", "-id").first()
    done = reading_for(version)
    if last is None and done is None:
        return None
    out = {"reading": done or last, "to_check": 0, "once": 0, "can_again": False}
    if last is not None and last.state in (m.ScanReading.State.QUEUED, m.ScanReading.State.RUNNING):
        stale = last.created_at < timezone.now() - datetime.timedelta(minutes=STALE_MINUTES)
        out.update(
            tone="warning" if stale else "neutral",
            text="The reading stopped before it finished."
            if stale
            else "Reading the scanned pages. Refresh in a few minutes.",
            can_again=stale,
        )
        return out
    if done is None:
        if last.state == m.ScanReading.State.DONE:
            return None  # the file had text already
        out.update(
            tone="warning",
            text=f"The scanned pages couldn't be read: {last.error}",
            can_again=not _too_long(last),
        )
        return out
    out["to_check"] = unchecked(done)
    out["once"] = once_only_pages(done)
    out["can_again"] = out["once"] > 0 and not nothing_to_gain(done)
    if out["to_check"]:
        out.update(
            tone="warning",
            text=f"Scanned pages read. {out['to_check']} line"
            f"{'s' if out['to_check'] != 1 else ''} to check against the page.",
        )
    elif out["once"]:
        out.update(
            tone="warning",
            text=f"Scanned pages read once, not compared ({out['once']} of {done.pages} pages): "
            + (done.second_note or "the second reading is missing for those pages."),
        )
    else:
        out.update(tone="success", text=f"Scanned pages read and checked ({done.pages} pages).")
    return out


def check_line(line, *, choice: str, typed: str = "", actor, request=None):
    """Record what the line really reads: the first reading, the second, or
    text typed from the page. A correction is a newer check."""
    policy.require(actor, PERMISSION)
    m = _models()
    reading = line.page.reading
    Choice = m.ScanLineCheck.Choice
    if choice == Choice.TESSERACT:
        text = line.tesseract
    elif choice == Choice.GEMINI:
        text = line.gemini
    elif choice == Choice.TYPED:
        text = scancompare.clean(typed, TYPED_LIMIT)
        if not text:
            raise ScanTextError("Type the line as it reads on the page.")
    else:
        raise ScanTextError("Choose which reading is right, or type the line.")
    from core import locks

    with transaction.atomic():
        locks.lock(reading.version)  # waits for a reading being stored (#433 SIR-505)
        if reading_for(reading.version) != reading:
            raise ScanTextError("A newer reading replaced this one. Use the newer list.")
        check = m.ScanLineCheck.objects.create(line=line, choice=choice, text=text, by=actor)
        record_event(
            "setup.scan_line_checked",
            actor=actor,
            request=request,
            target=reading.document,
            metadata={"reading": reading.pk, "line": line.pk, "choice": choice},
        )
        _refresh_library()
    return check


def check_list(reading) -> list[dict]:
    """Pages with lines to check, for the check page: each line with both
    readings (the differing words marked) and its newest check."""
    m = _models()
    pages = (
        reading.page_rows.filter(lines__isnull=False)
        .distinct()
        .order_by("number")
        .prefetch_related(Prefetch("lines", queryset=m.ScanLine.objects.order_by("first")))
    )
    pages = list(pages)
    checks = _newest_checks([line for p in pages for line in p.lines.all()])
    out = []
    for page in pages:
        lines = [
            {
                "obj": line,
                "first": scancompare.marked_words(line.tesseract, line.gemini),
                "second": scancompare.marked_words(line.gemini, line.tesseract),
                "check": checks.get(line.pk),
                "number": line.first + 1,
            }
            for line in page.lines.all()
        ]
        out.append({"page": page, "lines": lines, "open": sum(1 for x in lines if not x["check"])})
    return out
