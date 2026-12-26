"""Add a document (D-ADD-DOC, owner 2026-12-22): "Upload it, Gemini works out
what it is, it suggests what to do with it ... then if agreed, prepopulate
whatever is needed."

1. ``upload``: a board member or the manager (``document.add``) uploads any
   file. It goes through the usual upload checks and the malware scan and is
   kept privately in an ``AddedDocument``.
2. A bank's OFX or QFX file, or a spreadsheet with a statement's columns, is
   recognized here. Anything else that can be read is read by Gemini on the
   worker (``read``), after a clean scan, with a fixed instruction
   (``core.ai.sort_document``), unless the person chose to file it by hand.
3. ``clean``: the answer is data only. A known kind, strict dates, exact
   cents, short single-line words with long numbers taken out; anything else,
   and anything the model was not sure of, is dropped. An unsure answer
   suggests nothing: the page asks the person.
4. The person agrees or picks another place (``documents.add_places``, only
   the places they may use) and the portal's own form opens filled in. That
   form's own service, permission and approvals apply; nothing is filed, sent
   or shown to owners until the person saves it.
5. ``filing``: the form's save files the upload once, in the same
   transaction. The upload's own file and what was read are then deleted.

An upload nobody finishes is deleted after ``KEEP_DAYS`` days (``purge``).
Only its uploader can open it meanwhile (``for_user``). Logs and audit carry
ids, kinds and field names, never a value or a file name.
"""

from __future__ import annotations

import csv
import datetime
import io
import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass, field

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from audit.services import record_event
from core.locks import lock
from core.policy import SYSTEM, can, require
from core.text import single_line
from documents.models import AddedDocument, ScanResult
from documents.pdf_cut import first_pages
from documents.services import (
    DocumentError,
    InfectedUpload,
    record_infected,
    scan_allows_download,
)
from documents.validation import UploadInfected, UploadRejected, safe_filename, take_upload

log = logging.getLogger(__name__)

PERMISSION = "document.add"
READ_RUN = "documents.added_read"
KEEP_DAYS = 7
HAND_OVER_MINUTES = 10  # a hand-over older than this was interrupted
MAX_OPEN = 20  # unfinished uploads one person may have
READ_PAGES = 15  # pages of a long PDF that are read
CONFIDENT = 70  # a kind or value the model is less sure of is not used
PICTURES_AND_PDF = frozenset({"pdf", "png", "jpg", "jpeg"})
TABLES = frozenset({"csv", "xlsx"})
BANK_FILES = frozenset({"ofx", "qfx"})
ALLOWED = PICTURES_AND_PDF | TABLES | BANK_FILES | {"docx", "txt"}
TEXT_LIMITS = {
    "title": 200,
    "company": 200,
    "insurer": 200,
    "person": 150,
    "home_address": 200,
    "reference": 60,
    "about": 300,
    "project_type": 60,
}
DATES = ("document_date", "starts_on", "ends_on", "deadline")
MONEY = {"amount": "amount_cents", "total_amount": "total_cents"}
NUMBERS = {"cancel_notice_days": (0, 730), "renews_for_months": (1, 120)}
CODES = {
    "billing_schedule": ("monthly", "quarterly", "annual"),
    "renewal": ("automatic", "manual"),
}

NOT_READ = {
    "off": "AI reading is off, so choose what it is yourself.",
    "type": "The portal can't tell what this type of file is, so choose it yourself.",
    "scan": (
        "The file has not passed its malware scan yet, so it was not read. Try the scan "
        "again, or choose what it is yourself."
    ),
    "failed": "The file could not be read, so choose what it is yourself.",
    "empty": "No words were found in the file, so choose what it is yourself.",
}


class AddError(DocumentError):
    """A refusal in words the person can act on."""


# --- Uploading ----------------------------------------------------------------------------


@dataclass(frozen=True)
class FromEmail:
    """A copy of an Inbox email's file, with what was already read in it
    (``comms.inbox_documents``). It is never sent to be sorted again."""

    email_id: int
    file_id: int | None
    suggested: str = ""
    details: dict = field(default_factory=dict)
    read: bool = False


def upload(
    uploaded, *, actor, by_hand: bool = False, request=None, source: FromEmail | None = None
) -> AddedDocument:
    """Keep the file and start reading it (or, by hand, go straight to the
    choice). Nothing is kept when the file is refused."""
    from documents.scanning import scan

    require(actor, PERMISSION)
    try:
        uploaded, kind = take_upload(uploaded, allowed=set(ALLOWED))
    except UploadInfected as exc:
        _record_blocked(actor, request)
        raise AddError(str(exc)) from exc
    except UploadRejected as exc:
        raise AddError(str(exc)) from exc
    _room(actor)
    result = scan(uploaded)[0]
    if result == ScanResult.INFECTED:
        _record_blocked(actor, request)
        raise AddError("The file was flagged by the malware scanner and was not stored.")
    added = AddedDocument(
        original_filename=safe_filename(uploaded.name, kind.ext),
        ext=kind.ext,
        content_type=kind.content_type,
        size=uploaded.size,
        scan_result=result,
        by_hand=by_hand,
        created_by=actor,
    )
    if source is not None:
        added.email_id, added.email_file_id = source.email_id, source.file_id
        added.suggested, added.details = source.suggested, source.details
        added.by_hand = not source.read
    uploaded.seek(0)
    added.file.save("upload", uploaded, save=False)
    try:
        with transaction.atomic():
            lock(actor)  # uploads sent together are counted one after the other
            _room(actor)
            added.save()
            record_event(
                "document.added",
                actor=actor,
                request=request,
                target=added,
                metadata={
                    "type": kind.ext,
                    "scan": result,
                    "by_hand": added.by_hand,
                    **({"email_id": source.email_id} if source is not None else {}),
                },
            )
    except Exception:
        added.file.storage.delete(added.file.name)  # no row was kept, so no file is either
        raise
    begin(added, actor=actor)
    added.refresh_from_db()
    return added


def _record_blocked(actor, request) -> None:
    record_event(
        "document.upload_blocked", actor=actor, request=request, metadata={"reason": "malware"}
    )


def _room(actor) -> None:
    if open_uploads(actor).count() >= MAX_OPEN:
        raise AddError(
            f"You have {MAX_OPEN} documents waiting already. File or remove some of them first."
        )


def begin(added: AddedDocument, *, actor) -> None:
    """Recognize the file here, or ask the worker to read it, or say why not."""
    if added.email_id is not None:  # read, or not, in the Inbox: never from here
        table = added.ext in TABLES and _clean(added) and _statement_table(added)
        if _clean(added) and (added.ext in BANK_FILES or table):
            _choose(added, suggested="bank_statement")
        return
    if added.by_hand:
        return
    if not _clean(added):
        _choose(added, note=NOT_READ["scan"])
    elif added.ext in BANK_FILES or (added.ext in TABLES and _statement_table(added)):
        _choose(added, suggested="bank_statement")
    elif added.ext in TABLES:
        _choose(added, note=NOT_READ["type"])
    elif not ai_ready():
        _choose(added, note=NOT_READ["off"])
    else:
        from django.urls import reverse

        from core import background

        with transaction.atomic():
            _open_rows(added).update(state=AddedDocument.State.READING, note="")
            background.start(
                READ_RUN,
                actor=actor,
                key=run_key(added),
                params={"added_id": added.pk},
                page=reverse("added_document", args=[added.pk]),
            )


def run_key(added) -> str:
    """Ends in a mark, so upload 1's reading is never found for upload 12's."""
    return f"{added.pk}/"


def ai_ready() -> bool:
    from core import ai

    return ai.private_ready()  # any paper may hold owners' details


def _open_rows(added):
    return AddedDocument.objects.filter(pk=added.pk, state__in=AddedDocument.OPEN)


def _choose(added, *, suggested: str = "", details: dict | None = None, note: str = "") -> bool:
    """The reading is over: the page asks the person. A row already filed or
    removed, or already waiting for the person, is left as it is."""
    return bool(
        _open_rows(added)
        .filter(place="")
        .update(
            state=AddedDocument.State.CHOOSE,
            suggested=suggested,
            details=details or {},
            note=note[:300],
        )
    )


def _clean(added) -> bool:
    """Strictly clean: only then is the file read here or sent to the AI."""
    return added.scan_result == ScanResult.CLEAN


def rescan(added: AddedDocument, *, actor) -> AddedDocument:
    """ "Try the scan again": when it is clean now, the file is read as it
    would have been; an infected file is removed."""
    from documents.scanning import scan

    _own(added, actor)
    if not _clean(added):
        with added.file.open("rb") as handle:
            result = scan(handle)[0]
        # The note, if any, said the scan had not passed.
        note = {"note": ""} if result == ScanResult.CLEAN else {}
        AddedDocument.objects.filter(pk=added.pk).update(scan_result=result, **note)
        added.scan_result = result
        if result == ScanResult.INFECTED:
            finish_removed(added, actor=actor, reason="malware")
            raise AddError("The file was flagged by the malware scanner and was removed.")
        added.refresh_from_db()  # a place may have been chosen during the scan
        if _clean(added) and not added.place and added.state in AddedDocument.OPEN:
            begin(added, actor=actor)
    added.refresh_from_db()
    return added


def _bytes(added) -> bytes:
    with added.file.open("rb") as handle:
        return handle.read()


def _statement_table(added) -> bool:
    """A CSV or Excel file whose heading row has a statement's columns: a
    date, a description, and an amount (or debits and credits)."""
    from ledger.bankfeeds import csvfile, imports
    from ledger.bankfeeds.base import BankFeedError

    if added.size > imports.MAX_BYTES[added.ext]:
        return False
    data = _bytes(added)
    try:
        rows = imports.xlsx_rows(data, head=True) if added.ext == "xlsx" else _csv_head(data)
    except (BankFeedError, ValueError, csv.Error):
        return False
    if not rows:
        return False
    found = csvfile.guess(rows[0])
    money = found["amount"] is not None or found["debit"] is not None
    return found["date"] is not None and found["description"] is not None and money


def _csv_head(data: bytes) -> list[list[str]]:
    text = data[:20_000].decode("utf-8-sig", errors="replace")
    for row in csv.reader(io.StringIO(text)):
        if any(cell.strip() for cell in row):
            return [row]
    return []


# --- Reading (worker) ---------------------------------------------------------------------


def read(added_id: int, *, actor, reader=None) -> str:
    """The worker's reading of one upload. ``reader``: tests pass a fake in
    place of ``core.ai.sort_document``. Always leaves the page asking the
    person; a failed reading says why."""
    from core import ai

    added = for_user(added_id, actor)
    if added is None:
        return "The document is no longer waiting."
    if added.state != AddedDocument.State.READING:
        return "The document was already read."
    if not _clean(added):
        _choose(added, note=NOT_READ["scan"])
        return NOT_READ["scan"]
    try:
        sent = _to_send(added)
    except Exception as exc:  # the file store is away, or an odd file
        log.warning("added document not opened", extra={"exc_type": type(exc).__name__})
        sent = "failed"
    if isinstance(sent, str):
        _choose(added, note=NOT_READ[sent])
        return NOT_READ[sent]
    try:
        raw = (reader or ai.sort_document)(**sent)
    except ai.AIError as exc:
        _choose(added, note=f"{NOT_READ['failed']} ({single_line(str(exc))[:150]})")
        return NOT_READ["failed"]
    suggested, details = clean(raw)
    _choose(added, suggested=suggested, details=details)
    record_event(
        "document.added_read",
        actor=actor,
        target=added,
        metadata={
            "kind": suggested or "unsure",
            "fields": ",".join(sorted(details))[:200],
            "model": ai.current_model(),
        },
    )
    return "Read. Check what the portal suggests."


def _to_send(added) -> dict | str:
    """What Gemini is given, or why nothing is (a key of ``NOT_READ``)."""
    return to_send(_bytes(added), added.ext, added.content_type)


def to_send(data: bytes, ext: str, content_type: str) -> dict | str:
    """The same for any file's bytes (also an Inbox email's)."""
    if ext in ("docx", "txt"):
        from community.docread import extract_pages

        text = "\n".join(extract_pages(data, content_type) or []).strip()
        return {"text": text} if text else "empty"
    if ext == "pdf":
        # Never more than the page said: a file that can't be cut isn't sent.
        data = first_pages(data, READ_PAGES)
        if data is None:
            return "failed"
    return {"data": data, "content_type": content_type}


_ADDRESS = re.compile(r"://|\bwww\.|\S@\S|\b[\w-]+\.[a-z]{2,}\b", re.I)


def clean(raw) -> tuple[str, dict]:
    """``(kind, details)`` from the model's answer: a known kind it was sure
    of (else ""), and only the values that pass every check."""
    from core.ai import SORT_KINDS
    from ledger.bankfeeds.base import redact_numbers
    from operations.declarations import parse_cents, parse_date

    if not isinstance(raw, dict):
        return "", {}
    kind = raw.get("kind")
    if kind not in SORT_KINDS or kind == "unsure" or _sure(raw.get("confidence")) < CONFIDENT:
        kind = ""
    details: dict = {}

    def value(name) -> str:
        item = raw.get(name)
        if not isinstance(item, dict) or _sure(item.get("confidence")) < CONFIDENT:
            return ""
        text = item.get("value")
        return single_line(text) if isinstance(text, str) else ""

    for name, limit in TEXT_LIMITS.items():
        # Long numbers (an account, a card, a tax number) are never kept.
        said = value(name)
        if name == "reference":  # a masked one is no use; one with few digits is no account
            digits = sum(c.isdigit() for c in said)
            text = said if digits <= 8 and not re.search(r"\d{6}", said) else ""
        else:
            text = redact_numbers(said, limit) if said else ""
        if name == "about" and _ADDRESS.search(text):
            text = ""  # never a link or an email address in the portal's own page
        if text:
            details[name] = text[:limit]
    for name in DATES:
        day = parse_date(value(name))
        if day is not None:
            details[name] = day.isoformat()
    if "starts_on" in details and details.get("ends_on", "9") < details["starts_on"]:
        del details["starts_on"], details["ends_on"]
    for name, key in MONEY.items():
        cents = parse_cents(value(name))
        if cents is not None:
            details[key] = cents
    for name, (low, high) in NUMBERS.items():
        text = value(name)
        if text.isascii() and text.isdigit() and len(text) <= 4 and low <= int(text) <= high:
            details[name] = int(text)
    for name, allowed in CODES.items():
        if value(name).lower() in allowed:
            details[name] = value(name).lower()
    return kind, details


def _sure(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, min(value, 100))


# --- Whose it is --------------------------------------------------------------------------


def settle(added) -> AddedDocument:
    """A reading that ended without an answer (the worker stopped, the store
    was away) leaves the choice to the person."""
    from core import background

    if added.state == AddedDocument.State.READING:
        run = background.latest(READ_RUN, run_key(added))
        if run is None or run.state in ("failed", "done"):
            # Only while it is still being read: an answer that came in since stays.
            _open_rows(added).filter(state=AddedDocument.State.READING).update(
                state=AddedDocument.State.CHOOSE, note=NOT_READ["failed"]
            )
            added.refresh_from_db()
    return added


def _give_back_cut_off(rows, now=None) -> None:
    """A hand-over cut off by a restart while its reader worked: the person can finish
    that upload again, unless the bill, policy or statement was already made (#617)."""
    late = (now or timezone.now()) - datetime.timedelta(minutes=HAND_OVER_MINUTES)
    cut_off = rows.filter(state=AddedDocument.State.HANDING, handed_at__lt=late)
    # One the portal took from an email itself is nobody's to finish: it ends,
    # and the file waits in the Inbox.
    cut_off.filter(filed_id="", created_by__isnull=True).update(
        state=AddedDocument.State.REMOVED, finished_at=timezone.now()
    )
    cut_off.filter(filed_id="").update(state=AddedDocument.State.CHOOSE)
    for pk in list(cut_off.exclude(filed_id="").values_list("pk", flat=True)):
        _end_hand_over(pk, wait=False)


def _end_hand_over(pk, *, handed_at=None, actor=None, request=None, wait=True) -> None:
    """The record the hand-over made is the file's now; a page made and set aside again
    (nothing in it could be read) gives the upload back. Once, whoever comes first;
    ``handed_at``: only the attempt that took the upload then. ``wait``: False for the
    clean-up, whose caller may hold the email's lock that the other end takes after the
    row's: whoever has the row is ending it already."""
    from django.apps import apps

    with transaction.atomic():
        rows = AddedDocument.objects.select_for_update(skip_locked=not wait)
        added = rows.filter(pk=pk).first()
        if added is None or added.state != AddedDocument.State.HANDING:
            return
        if handed_at is not None and added.handed_at != handed_at:
            return
        if not added.filed_id or _became(added) == FREE:
            if added.created_by_id is None:  # the portal's own: the file waits in the Inbox
                _finish(added, AddedDocument.State.REMOVED)
                return
            AddedDocument.objects.filter(pk=pk).update(
                state=AddedDocument.State.CHOOSE, filed_type="", filed_id=""
            )
            return
        record = apps.get_model(added.filed_type)._base_manager.get(pk=added.filed_id)
        _filed(added, record, actor=actor or added.created_by, request=request)


def expires_at(added) -> datetime.datetime:
    return added.created_at + datetime.timedelta(days=KEEP_DAYS)


def open_uploads(user):
    """The person's own unfinished uploads. A copy from an email they may no longer
    see (now a paper of their own private matter) is closed with it."""
    from comms.models import InboundEmail

    _give_back_cut_off(AddedDocument.objects.filter(created_by=user))
    return AddedDocument.objects.filter(
        Q(email_id__isnull=True) | Q(email_id__in=InboundEmail.objects.for_user(user).values("pk")),
        created_by=user,
        state__in=AddedDocument.OPEN,
        created_at__gt=timezone.now() - datetime.timedelta(days=KEEP_DAYS),
    )


def for_user(pk, user) -> AddedDocument | None:
    """The unfinished upload, only for the person who uploaded it while they
    may still add documents; None (a 404) for anyone else."""
    if not can(user, PERMISSION):
        return None
    text = str(pk or "")
    if not (text.isascii() and text.isdigit() and len(text) <= 18):
        return None
    return open_uploads(user).filter(pk=int(text)).first()


def _own(added, actor) -> AddedDocument:
    found = for_user(added.pk, actor)
    if found is None:
        raise AddError("This document was already filed or removed.")
    return found


def from_request(request, *places: str) -> AddedDocument | None:
    """The upload a form was opened with (``?added=`` or the form's hidden
    field), when its person sent it to one of ``places``. None when the form
    was opened without one; any other id is a 404."""
    from django.http import Http404

    raw = request.POST.get("added") or request.GET.get("added") or ""
    if not raw:
        return None
    added = for_user(raw, request.user)
    if added is None or added.place not in places:
        raise Http404
    return added


# --- Filing -------------------------------------------------------------------------------


class Filing:
    """One form's save: ``file`` to pass to the form's own service, and
    ``done(record)`` once that service has made the record."""

    def __init__(self, file=None):
        self.file = file
        self.record = None

    def done(self, record) -> None:
        self.record = record


def as_upload(added) -> SimpleUploadedFile:
    """The file as an upload for the form's service, which checks and scans
    it again. Refused until its malware scan allows it to be opened."""
    if not scan_allows_download(added.scan_result):
        raise AddError(
            "The file has not passed its malware scan yet. Open Add a document and try the "
            "scan again."
        )
    try:
        data = _bytes(added)
    except Exception as exc:  # whatever the file store raises
        raise AddError(
            "The file could not be opened. Try again in a few minutes, or upload it again."
        ) from exc
    return SimpleUploadedFile(added.original_filename, data, content_type=added.content_type)


@contextmanager
def filing(added: AddedDocument | None, *, actor, request=None):
    """File an upload through a form, once: the row is locked, the form's
    service runs inside this transaction, and the upload is finished with the
    record it made. Without an upload it does nothing, so a form can always
    save inside it."""
    if added is None:
        yield Filing()
        return
    try:
        with transaction.atomic():
            locked = AddedDocument.objects.select_for_update().filter(pk=added.pk).first()
            if locked is None or for_user(added.pk, actor) is None:
                raise AddError("This document was already filed or removed.")
            _only_once(locked)
            step = Filing(as_upload(locked))
            yield step
            if step.record is not None:
                _filed(locked, step.record, actor=actor, request=request)
    except Exception as exc:
        _note_infected(exc, actor, request)  # undone with the rest (#617)
        raise


def _note_infected(exc, actor, request) -> None:
    """Keep the record of a file flagged by the malware scan, also when the form's own
    service said so in its own words (a quote, a bank statement)."""
    while exc is not None and not isinstance(exc, InfectedUpload):
        exc = exc.__cause__
    if exc is not None:
        record_infected(None, actor=actor, request=request)


def _maker(pk, handed_at):
    """``made`` for ``hand_over``: ties this attempt's upload to its record."""

    def made(record) -> None:
        mine = AddedDocument.objects.filter(
            pk=pk, state=AddedDocument.State.HANDING, handed_at=handed_at
        )
        if not mine.update(filed_type=record._meta.label_lower, filed_id=str(record.pk)):
            raise AddError("This took too long and was given back. Try again.")

    return made


def hand_over(added: AddedDocument, start, *, actor, request=None):
    """Give the file to a reader of the portal's own (an insurance policy, a
    bank statement, a bill), once. ``start(file, made)`` returns the record it
    made, and calls ``made(record)`` in the transaction that makes it. That
    reader may ask Gemini, so no transaction is held open: the upload is taken
    first, and given back if the reader refuses the file. A restart meanwhile
    leaves the upload tied to its record, never free to make a second one."""
    now = timezone.now()
    with transaction.atomic():
        locked = AddedDocument.objects.select_for_update().filter(pk=added.pk).first()
        if locked is None or for_user(added.pk, actor) is None:
            raise AddError("This document was already filed or removed.")
        _only_once(locked)
        file = as_upload(locked)
        AddedDocument.objects.filter(pk=added.pk).update(
            state=AddedDocument.State.HANDING, handed_at=now, filed_type="", filed_id=""
        )
    try:
        return start(file, _maker(added.pk, now))
    except Exception as exc:
        _note_infected(exc, actor, request)
        raise
    finally:  # also after a failure: what was made by then is kept
        _end_hand_over(added.pk, handed_at=now, actor=actor, request=request)


def take_from_email(email, attachment, *, place: str, start):
    """The portal itself gives a file of an email to its reader (D-BILL-AUTO), as
    a person's "Open the form" would. ``start`` as in ``hand_over``.
    Refused when someone has the file open, or filed it."""
    with attachment.file.open("rb") as handle:
        file = SimpleUploadedFile(
            attachment.original_filename, handle.read(), attachment.content_type
        )
    with transaction.atomic():
        added = AddedDocument(email_id=email.pk, email_file_id=attachment.pk)
        _only_once(added)
        if (
            copies_of(email.pk)
            .filter(email_file_id=attachment.pk, state__in=AddedDocument.OPEN)
            .exists()
        ):
            raise AddError("Someone has this open.")
        added.state, added.handed_at = AddedDocument.State.HANDING, timezone.now()
        added.ext = attachment.original_filename.rpartition(".")[2].lower()[:5]
        added.content_type, added.size = attachment.content_type, attachment.size
        added.scan_result = attachment.scan_result
        added.suggested = added.place = place
        added.save()
    try:
        return start(file, _maker(added.pk, added.handed_at))
    except Exception as exc:
        _note_infected(exc, None, None)
        raise
    finally:
        _end_hand_over(added.pk, handed_at=added.handed_at)


def _only_once(added) -> None:
    """Two people may each open an email's file; only one files it, and
    nobody once the email was deleted as junk."""
    from comms import inbox_documents

    if added.email_id is None:
        return
    lock("documents_added_email", added.email_id)
    if inbox_documents.deleted(added.email_id):
        raise AddError("The email this came in was deleted.")
    others = copies_of(added.email_id).filter(email_file_id=added.email_file_id)
    if any(taken(c) for c in others.exclude(pk=added.pk)):
        raise AddError(
            "Someone has already filed this from the email. Open the email in the Inbox to see "
            "where it went."
        )


# What became of one copy of an email's file: "" while its form is only open.
SAVED = "saved"
BUSY = "busy"  # its reader works on it at this moment
STARTED = "started"  # a bill, policy or statement on its own page, not saved yet
FREE = "free"  # that one was set aside or discarded: the file can be filed again


def copies_of(email_id):
    """Every copy made of an email's files, whoever made them."""
    rows = AddedDocument.objects.filter(email_id=email_id)
    _give_back_cut_off(rows)
    return rows


def outcome(added) -> str:
    """A bill, policy or bank statement is handed to its own page first, so
    it counts as filed only once that page was saved."""
    if added.state == AddedDocument.State.HANDING:
        return BUSY
    if added.state != AddedDocument.State.FILED:
        return "" if added.is_open else FREE
    return _became(added)


def _became(added) -> str:
    """The same for the record a copy was handed to or filed as."""
    if added.filed_type == "operations.billreading":
        from operations.models import BillReading

        bill = BillReading.objects.get(pk=added.filed_id)
        if bill.invoice_id or bill.filed_with_month:
            return SAVED
        return FREE if bill.set_aside_at else STARTED
    if added.filed_type == "operations.declarationsreading":
        from operations.models import DeclarationsReading

        page = DeclarationsReading.objects.get(pk=added.filed_id)
        return SAVED if page.document_id or page.saved_at else STARTED
    if added.filed_type == "ledger.statementimport":
        from ledger.bankfeeds.models import StatementImport

        status = StatementImport.objects.get(pk=added.filed_id).status
        return {"committed": SAVED, "discarded": FREE}.get(status, STARTED)
    return SAVED


def started_page(added) -> str:
    """Where a started bill, policy or statement is finished."""
    from django.urls import reverse

    from operations import bills, declarations
    from operations.models import BillReading, DeclarationsReading

    if added.filed_type == "operations.billreading":
        return bills.check_url(BillReading.objects.get(pk=added.filed_id))
    if added.filed_type == "operations.declarationsreading":
        return declarations.form_url(DeclarationsReading.objects.get(pk=added.filed_id))
    return reverse("bank_import_review", args=[added.filed_id])


def taken(added) -> bool:
    """Nobody else may file the same file of the email now. A policy's
    unfinished page is only its opener's, so it holds up nobody."""
    came_of = outcome(added)
    if came_of == STARTED:
        return added.filed_type != "operations.declarationsreading"
    return came_of in (SAVED, BUSY)


def may_let_go(added, user) -> bool:
    """A page opened as an insurance policy that is something else: a bill and a
    statement are set aside on their own pages, a policy's page has no such button."""
    return (
        added.filed_type == "operations.declarationsreading"
        and added.created_by_id == user.pk
        and outcome(added) == STARTED
    )


def let_go(added, *, actor, request=None) -> None:
    """It isn't a policy: the email's file can be opened as something else (#616)."""
    with transaction.atomic():
        lock("documents_added_email", added.email_id)
        locked = AddedDocument.objects.select_for_update().get(pk=added.pk)
        if not may_let_go(locked, actor):
            raise AddError("This page was already saved, or opened as something else.")
        AddedDocument.objects.filter(pk=added.pk).update(state=AddedDocument.State.REMOVED)
        record_event(
            "document.added_removed",
            actor=actor,
            request=request,
            target=locked,
            metadata={"reason": "not_a_policy"},
        )


def being_filed(email_id) -> bool:
    """A bill, policy or statement of this email is on its own page, not saved yet."""
    return any(outcome(c) in (BUSY, STARTED) for c in copies_of(email_id))


def may_go_on(added, user) -> bool:
    """A policy's page is only its opener's; a bill or a statement is on a
    list of everybody who may enter them."""
    if added.filed_type == "operations.declarationsreading":
        return added.created_by_id == user.pk
    needs = "invoice.enter" if added.filed_type == "operations.billreading" else "bank_feed.import"
    return can(user, needs)


def _emailed(record) -> AddedDocument | None:
    """The copy of an email's file this record was started from, if any."""
    return AddedDocument.objects.filter(
        state=AddedDocument.State.FILED,
        filed_type=record._meta.label_lower,
        filed_id=str(record.pk),
        email_id__isnull=False,
    ).first()


NOT_A_POLICY = "You said this page isn't a policy. Open the file again from its email."


@contextmanager
def saving(record):
    """Save a policy from the page read for it. When that page came by email,
    two people may each have it open: only one saves it, in one transaction
    under the email's lock. Any other save is left as it is."""
    if (
        record is not None
        and AddedDocument.objects.filter(
            state=AddedDocument.State.REMOVED,
            filed_type=record._meta.label_lower,
            filed_id=str(record.pk),
        ).exists()
    ):
        raise AddError(NOT_A_POLICY)
    added = _emailed(record) if record is not None else None
    if added is None:
        yield
        return
    with transaction.atomic():
        lock("documents_added_email", added.email_id)
        if _emailed(record) is None:  # let go while this waited
            raise AddError(NOT_A_POLICY)
        others = copies_of(added.email_id).filter(email_file_id=added.email_file_id)
        if any(taken(c) for c in others.exclude(pk=added.pk)):
            raise AddError(
                "Someone has already filed this from the email. Open the email in the Inbox to "
                "see where it went."
            )
        yield


def record_saved(record, *, actor, request=None) -> None:
    """A bill, policy or bank statement was saved from its own page: the
    email it came in, if any, is told."""
    added = _emailed(record)
    if added is not None:
        from comms import inbox_documents

        inbox_documents.filed(added, record, actor=actor, request=request)


def email_deleted(email_id, *, actor, request=None) -> None:
    """The email was deleted as junk: the copies of its files go too."""
    for added in copies_of(email_id).filter(state__in=AddedDocument.OPEN):
        finish_removed(added, actor=actor, reason="email_deleted", request=request)


def made(label: str, pk) -> bool:
    """Whether a record ("arc.arcrequest", 12) was made from an added document."""
    return AddedDocument.objects.filter(
        state=AddedDocument.State.FILED, filed_type=label, filed_id=str(pk)
    ).exists()


def _filed(added, record, *, actor, request) -> None:
    label = record._meta.label_lower
    _finish(added, AddedDocument.State.FILED, filed_type=label, filed_id=str(record.pk))
    record_event(
        "document.added_filed",
        actor=actor,
        request=request,
        target=added,
        metadata={
            "place": added.place,
            "suggested": added.suggested,
            "record": label,
            "record_id": str(record.pk),
        },
    )
    if added.email_id is not None:
        from comms import inbox_documents

        inbox_documents.filed(added, record, actor=actor, request=request)


def _finish(added, state, **fields) -> None:
    """End the upload: what was read and the file's name go now, the file
    itself once this commits (``purge`` tries again if the store refuses)."""
    AddedDocument.objects.filter(pk=added.pk).update(
        state=state,
        details={},
        original_filename="",
        note="",
        finished_at=timezone.now(),
        **fields,
    )
    transaction.on_commit(lambda: _drop_file(added.pk))


def _drop_file(pk: int) -> bool:
    added = (
        AddedDocument.objects.filter(pk=pk, state__in=AddedDocument.ENDED).exclude(file="").first()
    )
    if added is None:
        return False
    try:
        added.file.storage.delete(added.file.name)
    except Exception as exc:  # the store is away: tonight's purge tries again
        log.warning("added document file not deleted", extra={"exc_type": type(exc).__name__})
        return False
    AddedDocument.objects.filter(pk=pk).update(file="", details={}, original_filename="", note="")
    return True


def finish_removed(added, *, actor, reason: str, request=None) -> bool:
    with transaction.atomic():
        locked = (
            AddedDocument.objects.select_for_update()
            .filter(pk=added.pk, state__in=AddedDocument.OPEN)
            .first()
        )
        if locked is None:
            return False
        _finish(locked, AddedDocument.State.REMOVED)
        record_event(
            "document.added_removed",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=locked,
            metadata={"reason": reason},
        )
    return True


def remove(added: AddedDocument, *, actor, request=None) -> None:
    """The person takes their upload away: the file is deleted."""
    finish_removed(_own(added, actor), actor=actor, reason="person", request=request)


def purge(now=None) -> int:
    """Nightly: delete uploads nobody finished within ``KEEP_DAYS`` days, and
    any file a finished upload still has. Returns how many ended."""
    now = now or timezone.now()
    cutoff = now - datetime.timedelta(days=KEEP_DAYS)
    ended = 0
    _give_back_cut_off(AddedDocument.objects, now)
    for added in AddedDocument.objects.filter(state__in=AddedDocument.OPEN, created_at__lte=cutoff):
        ended += finish_removed(added, actor=SYSTEM, reason="not_finished")
    left = AddedDocument.objects.filter(state__in=AddedDocument.ENDED).exclude(file="")
    for pk in list(left.values_list("pk", flat=True)):
        _drop_file(pk)
    return ended
