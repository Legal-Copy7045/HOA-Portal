"""Documents that arrive by email (D-EMAIL-DOC, owner 2026-12-24): "if I get
an invoice, can I forward it to an email address and have the feature pick it
up? and can we auto process ARCs from the inbox too?"

1. ``read_new`` (the worker, every 2 minutes): new mail to a topic address the
   board switched reading on for (``InboxTopicAddress.read_since``, off until
   they do) is read like an upload to "Add a document"
   (``documents.add_document``): the same instruction, the same checks on the
   answer, only after a clean malware scan. "Read it and suggest" on an email's
   page does the same for one email (``read_email``).
2. What was read is a suggestion on an append-only ``InboundReading``; the
   email's page shows it (``rows_for``).
3. A person presses the button (``use``): a private copy of the file (or of
   the email's own words, as a PDF) becomes their ``AddedDocument`` and the
   portal's own form opens filled in. Its service, permission, checks and
   approvals are those of a typed-in one. An ARC request or an owner's
   question is made with "Make it a new item" instead, in the sender's own
   words, filled in by ``arc_values``.
4. ``filed``: once the form is saved, the email shows where its file went. A
   bill, policy or bank statement has a page of its own that is saved later:
   until then the email says "opened, not saved yet" and stays in the Inbox.

An email is outside input: nothing here approves, pays, files, answers or
changes anything, whatever the email says. The email's phishing reasons and
its sender go with a bill to its form (``notice``, ``operations.bills``).
Logs and audit carry ids, kinds, counts and field names only."""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from audit.services import record_event
from comms import inbox_audit  # noqa: F401 (registers the audit actions, in the worker too)
from comms.models import (
    InboundAttachment,
    InboundEmail,
    InboundReading,
    InboxAction,
    InboxActionKind,
    InboxAuth,
    InboxHold,
    InboxState,
    InboxTopicKind,
)
from core import policy
from core.scoping import system_access

log = logging.getLogger(__name__)

READ_RUN = "comms.inbox_documents"
MAX_FILES = 5  # files read in one email; the rest can still be filed by hand
MAX_EMAILS = 5  # emails read in one run of the worker
# Files and texts read by themselves in 24 hours: in all, for one sender, and for
# one mail domain. Senders the mail server could not check share one sender's
# limit; the board and the manager have none of their own. What is over waits, or
# a person presses "Read it and suggest".
DAY_LIMIT = 100
SENDER_LIMIT = 20
DOMAIN_LIMIT = 40
# Of the month's AI allowance: mail from outside never uses up the rest.
ALLOWANCE_SHARE = 50  # percent
RETRY = datetime.timedelta(minutes=30)  # how long new mail is tried when the AI service fails
RETRY_WAIT = datetime.timedelta(minutes=8)  # an email waits this long between two tries
SETTLE = datetime.timedelta(minutes=1)  # the reader first looks for a signed ballot in new mail
LATE_DAYS = 2  # older mail (the worker was off) is left for a person to ask for
SCAN_WAIT = datetime.timedelta(hours=1)  # how long a file may wait for its scan
SMALL_PICTURE = 20_000  # bytes: a logo in a signature, not a document
READABLE = frozenset({"pdf", "png", "jpg", "jpeg", "docx", "txt"})
TEXT = "text"  # the key of the email's own words, beside its files' ids
# What a saved form's record is called in the Inbox's history (item_url).
ITEM_KINDS = {
    "operations.billreading": "bill",
    "operations.contract": "contract",
    "operations.workorder": "work_order",
    "documents.document": "document",
    "ledger.statementimport": "bank_import",
    "operations.boardtask": "task",
}


class DocumentsError(ValueError):
    """A refusal in words the person can act on."""


# --- What can be read ----------------------------------------------------------------------


def _ext(attachment) -> str:
    return attachment.original_filename.rpartition(".")[2].lower()


def _small_picture(attachment) -> bool:
    return attachment.content_type.startswith("image/") and attachment.size < SMALL_PICTURE


def _files(email) -> list[InboundAttachment]:
    """The files that could be a document: not held back, not a logo."""
    return [a for a in email.attachments.all() if not a.quarantined and not _small_picture(a)]


def _scan_waiting(files) -> bool:
    from comms import inbox_receive
    from documents.models import ScanResult

    return any(inbox_receive.current_scan(a) != ScanResult.CLEAN for a in files)


def _has_words(email) -> bool:
    return bool(email.text.strip()) and not email.attachments_only and not email.encrypted


def ready() -> bool:
    """The AI service is set up and this month's allowance is not used up."""
    from core import ai_usage
    from documents.add_document import ai_ready

    return ai_ready() and ai_usage.available()


# --- Reading -------------------------------------------------------------------------------


def waiting(now=None):
    """New mail to be read by itself, oldest first."""
    now = now or timezone.now()
    from comms.inbox import in_state

    rows = InboundEmail.objects.filter(
        topic__active=True,
        topic__read_since__isnull=False,
        imported_at__gte=F("topic__read_since"),
        imported_at__gt=now - datetime.timedelta(days=LATE_DAYS),
        hold__in=(InboxHold.TOPIC, InboxHold.OTHER),
        noise="",
        encrypted=False,
        imported_at__lte=now - SETTLE,
    ).filter(~Exists(InboundReading.objects.filter(email=OuterRef("pk"))))
    # A signed ballot is its independent teller's alone (see _signed_ballot).
    from governance.models_amendment_paper import AmendmentPaperScan

    rows = rows.filter(~Exists(AmendmentPaperScan.objects.filter(email_id=OuterRef("pk"))))
    return in_state(rows, InboxState.INBOX).order_by("imported_at", "pk")


def _share_left() -> bool:
    from core import ai_usage

    return ready() and ai_usage.percent() < ALLOWANCE_SHARE


class _Today:
    """What was read by itself in the last 24 hours, by sender."""

    def __init__(self, now):
        self.all = 0
        self.by: dict[str, int] = {}
        rows = InboundReading.objects.filter(
            requested_by__isnull=True, at__gt=now - datetime.timedelta(days=1)
        ).exclude(model_name="")  # nothing was sent for those
        for row in rows.select_related("email"):
            self.add(row.email, 1)

    @staticmethod
    def _keys(email) -> tuple[str, str]:
        if email.auth != InboxAuth.CHECKED:
            return "unchecked", ""
        address = email.sender_address.strip().casefold()
        return address, "@" + address.rpartition("@")[2]

    def add(self, email, n: int) -> None:
        self.all += n
        for key in self._keys(email):
            self.by[key] = self.by.get(key, 0) + n

    def room_for(self, email, parts: int = 1) -> bool:
        """Room for every file of it: an email is read whole or not at all (#616)."""
        sender, domain = self._keys(email)
        if self.by.get(sender, 0) + parts <= SENDER_LIMIT and (
            not domain or self.by.get(domain, 0) + parts <= DOMAIN_LIMIT
        ):
            return True
        return _staff_sender(email) is not None


def read_new(now=None, reader=None) -> dict:
    """The worker's reading of new mail (``comms.tasks.read_inbox_documents``).
    Bounded per run, per day and per sender; with the AI off nothing is
    recorded, so the mail of the last days is read once it is back."""
    now = now or timezone.now()
    if not _share_left():
        return {"state": "off"}
    done, found = 0, []
    with system_access("inbox documents read by themselves"):
        today = _Today(now)
        # One sender's flood never hides the rest: mail there is no room for is passed over.
        for email in waiting(now).iterator(chunk_size=200):
            if done >= MAX_EMAILS or today.all >= DAY_LIMIT or not _share_left():
                break
            if not today.room_for(email):
                continue
            files = _files(email)
            parts = len(_parts(email, files))
            if today.all + parts > DAY_LIMIT or not today.room_for(email, parts):
                continue
            if _scan_waiting(files) and now - email.imported_at < SCAN_WAIT:
                continue
            if _tried(email, now):
                continue
            if _signed_ballot(email, [a for a in files if _ext(a) in READABLE][:MAX_FILES]):
                done += 1
                continue
            again = _first_try(email, now) + RETRY > now
            rows = read_email(email, reader=reader, retry=again)
            if not rows:
                _tried(email, now, wait=True)
            today.add(email, sum(1 for r in rows if r.model_name))
            done += 1
            found += [r for r in rows if r.kind == "bill" and not r.note and r.attachment_id]
    _take_bills(found)
    return {"state": "ok", "emails": done}


BALLOT_NOTE = "This looks like a signed ballot, so it was not sent to be read."
MAYBE_BALLOT = (
    "Paper ballots are out, and the portal can't tell whether this scan or photo is one, so "
    "it was not sent to be read. If it isn't a ballot, press Read it and suggest."
)


def _take_bills(readings) -> None:
    """Bills in mail to the bills address go on by themselves while the board
    has that on (``operations.bill_auto``); the rest wait in the Inbox."""
    from operations import bill_auto

    for r in readings:
        if r.email.topic_kind != InboxTopicKind.BILLS:
            continue
        try:
            with system_access("emailed bill taken in"):
                bill_auto.take_from_email(r.email, r.attachment)
        except Exception as exc:  # one bill never stops the others
            log.warning("emailed bill not taken in", extra={"exc_type": type(exc).__name__})


def _signed_ballot(email, files) -> bool:
    """A signed ballot is its independent teller's alone, never sent anywhere. One
    whose scan came late is matched now; one the portal can't file (two homes, a
    closed ballot) waits for a person, with a note, and is not read by itself."""
    from documents.models import ScanResult
    from governance import amendment_paper

    if any(a.scan_result != ScanResult.CLEAN for a in files):
        try:
            if amendment_paper.from_inbox(email) is not None:
                return True
        except Exception as exc:  # one email never stops the others
            log.warning("inbox ballot not matched", extra={"exc_type": type(exc).__name__})
    found, whole = amendment_paper.look_for_ballot(email, files)
    if not found and (whole or not amendment_paper.paper_out()):
        return False
    InboundReading.objects.create(email=email, note=BALLOT_NOTE if found else MAYBE_BALLOT)
    return True


def _first_try(email, now) -> datetime.datetime:
    """When the email was first tried, which can be long after it came (#616)."""
    from django.core.cache import cache

    key = f"inbox-documents-first-try:{email.pk}"
    cache.add(key, now.timestamp(), LATE_DAYS * 86_400)
    return datetime.datetime.fromtimestamp(cache.get(key) or now.timestamp(), datetime.UTC)


def _tried(email, now, *, wait: bool = False) -> bool:
    """Whether the email was tried a moment ago and the AI service failed, so
    that one email never holds up the others. ``wait``: note that it was."""
    from django.core.cache import cache

    key = f"inbox-documents-tried:{email.pk}"
    if wait:
        until = (now + RETRY_WAIT).timestamp()
        cache.set(key, until, int(RETRY.total_seconds()))
        return True
    return now.timestamp() < (cache.get(key) or 0)


def _passing(exc) -> bool:
    """A failure that is not the file's: the service could not be reached or was busy, or
    it refuses every file (a refused key, a retired model, no allowance left)."""
    from core.ai import AIUnreachable

    others = exc.status in (401, 403, 404, 429) or exc.status >= 500
    return isinstance(exc, AIUnreachable) or others or not ready()


def _parts(email, files) -> list:
    """What is read of an email: its files, and its own words (None) when it has no file
    to read or came to the ARC address."""
    parts: list = [a for a in files if _ext(a) in READABLE][:MAX_FILES]
    if not parts or email.topic_kind == InboxTopicKind.ARC:
        parts.append(None)
    return parts


def read_email(email, *, actor=None, reader=None, retry=False) -> list[InboundReading]:
    """Read one email's files, and its own words when it has no file to read
    or came to the ARC address. Every part gets a row, with a note when it
    could not be read, so mail is never read again and again; all of them at
    once, so a restart part way leaves none. ``retry``: when the AI service
    fails at the first part, record nothing, and a later run tries again; once
    a part was read, nothing is read twice. ``reader``: tests
    pass a fake in place of ``core.ai.sort_document``."""
    from core import ai, policy

    if actor is not None:  # they may have lost it since they asked
        policy.require(actor, "inbox.act")
    read = []
    from comms import inbox_receive
    from core.text import single_line
    from documents.add_document import NOT_READ
    from documents.models import ScanResult
    from governance import amendment_paper

    with system_access("inbox documents read"):
        parts = _parts(email, _files(email))
        files = [a for a in parts if a is not None]
        if actor is not None:  # read_new has looked already for the mail it reads
            clean = [a for a in files if inbox_receive.current_scan(a) == ScanResult.CLEAN]
            if amendment_paper.mentions_ballot(email, clean):
                row = {"email": email, "note": BALLOT_NOTE, "requested_by": actor}
                return [InboundReading.objects.create(**row)]
        for part in parts:
            try:
                kind, details, note = _read_part(email, part, reader or ai.sort_document)
                sent = not note
            except ai.AIError as exc:
                passing = _passing(exc)
                if retry and passing and not any(r["model_name"] for r in read):
                    log.info("inbox documents left for the next run", extra={"email_id": email.pk})
                    return []
                kind, details = "", {}
                sent = not passing  # a refused file counts toward the limits
                note = f"{NOT_READ['failed']} ({single_line(str(exc))[:150]})"
            read.append(
                {
                    "email": email,
                    "attachment": part,
                    "kind": kind,
                    "details": details,
                    "note": note[:300],
                    "model_name": ai.current_model()[:64] if sent else "",
                    "requested_by": actor,
                }
            )
        with transaction.atomic():
            out = [InboundReading.objects.create(**row) for row in read]
            record_event(
                "inbox.document_read",
                actor=actor,
                metadata={
                    "email_id": email.pk,
                    "count": len(out),
                    "kinds": ",".join(sorted({r.kind or "unsure" for r in out}))[:200],
                    "fields": ",".join(sorted({k for r in out for k in r.details}))[:200],
                    "automatic": actor is None,
                },
            )
    return out


def _read_part(email, attachment, reader) -> tuple[str, dict, str]:
    """``(kind, details, note)`` of one file, or of the email's own words.
    Raises ``core.ai.AIError`` when the AI service fails."""
    from comms import inbox_receive
    from documents.add_document import NOT_READ, clean, to_send
    from documents.models import ScanResult

    if attachment is None:
        if not _has_words(email):
            return "", {}, "There are no words or files to read in this email."
        sent: dict | str = {"text": f"Subject: {email.subject}\n\n{email.text}"}
    elif inbox_receive.current_scan(attachment) != ScanResult.CLEAN:
        return "", {}, "The file has not passed its malware scan yet, so it was not read."
    else:
        try:
            with attachment.file.open("rb") as handle:
                data = handle.read()
            sent = to_send(data, _ext(attachment), attachment.content_type)
        except Exception as exc:  # the file store is away, or an odd file
            log.warning("inbox document not opened", extra={"exc_type": type(exc).__name__})
            sent = "failed"
    if isinstance(sent, str):
        return "", {}, NOT_READ[sent]
    kind, details = clean(reader(**sent))
    return kind, details, ""


def start_reading(email, *, actor):
    """ "Read it and suggest" on the email's page: on the worker."""
    from django.urls import reverse

    from core import background

    policy.require(actor, "inbox.act")
    _open(email)
    if not ready():
        raise DocumentsError("AI reading is off, or this month's allowance is used up.")
    with system_access("inbox document readings counted"):
        before = email.readings.count()
    return background.start(
        READ_RUN,
        actor=actor,
        key=f"{email.pk}/{before}",
        params={"email_id": email.pk},
        page=reverse("inbox_email", args=[email.pk]),
    )


DELETED = "This email was deleted."


def deleted(email_id) -> bool:
    """Whether the email was deleted as junk; under its lock, so it isn't
    deleted while one of its documents is being filed."""
    from comms import inbox_staff_reply
    from comms.inbox import current_state

    with system_access("inbox document's email"):
        email = InboundEmail.objects.filter(pk=email_id).first()
        if email is None:
            return True
        inbox_staff_reply._lock(email.pk)
        return current_state(email) == InboxState.JUNK_DELETED


def _open(email) -> None:
    """Refuse an email nobody may sort: deleted, or a staff member's own
    reply still waiting for them."""
    from comms import inbox_staff_reply
    from comms.inbox import current_state

    if current_state(email) == InboxState.JUNK_DELETED:
        raise DocumentsError(DELETED)
    if inbox_staff_reply.waits_for_its_staff_member(email):
        raise DocumentsError("Only the staff member this reply was sent to can act on it.")


# --- What the email's page shows -----------------------------------------------------------


@dataclass
class Row:
    """One file of an email, or its own words (``key`` "text")."""

    key: str
    name: str
    place: object = None  # documents.add_places.Place suggested
    facts: list = field(default_factory=list)
    about: str = ""
    note: str = ""
    read: bool = False
    make: str = ""  # the kind of "Make it a new item" instead of a form
    filed: InboxAction | None = None
    done: bool = False
    busy: bool = False  # being opened at this moment
    started: bool = False  # a bill, policy or statement opened, not saved yet
    go_on: str = ""  # where this person finishes it
    failed: str = ""  # the newest reading failed; an earlier one is shown
    opened_by: str = ""  # someone else has its form open
    earlier: int | None = None  # an earlier email that had the same file
    usable: bool = False  # this person may open a form with it
    takes: bool = True  # the suggested form takes this type of file
    let_go: int | None = None  # their own page opened as a policy, by mistake perhaps

    @property
    def button(self) -> str:
        fits = self.place is not None and self.read and self.takes
        return self.place.button if fits else "Choose what it is"


def _newest(readings) -> dict:
    """The newest reading of each part of the email (None: its own words); a
    failed one never hides what was read before it."""
    out: dict = {}
    for r in sorted(readings, key=lambda r: (not r.note, r.at, r.pk)):
        out[r.attachment_id] = r
    return out


def rows_for(email, user) -> list[Row]:
    """The email's documents for its page, read or not; only what ``user``'s
    own scope of the Inbox shows."""
    from comms import inbox_receive
    from core.people import display_name
    from documents import add_document, add_places

    readings = list(InboundReading.objects.for_user(user).filter(email=email))
    read = _newest(readings)
    last = {r.attachment_id: r for r in sorted(readings, key=lambda r: (r.at, r.pk))}
    with system_access("inbox documents of an email"):
        files = _files(email)
        released = {a.pk for a in files if inbox_receive.downloadable(a)}
        copies = [
            (c, add_document.outcome(c))
            for c in add_document.copies_of(email.pk).select_related("created_by")
        ]
        shas = {a.pk: a.sha256 for a in files}
        before = {
            a.sha256: a.email_id
            for a in InboundAttachment.objects.filter(
                sha256__in=set(shas.values()), email_id__lt=email.pk
            ).order_by("-email_id")
        }
        visible = set(
            InboundEmail.objects.for_user(user)
            .filter(pk__in=set(before.values()))
            .values_list("pk", flat=True)
        )
    may = policy.can(user, "inbox.act") and policy.can(user, add_document.PERMISSION)
    parts: list = [*files]
    worded = email.topic_kind in (InboxTopicKind.BILLS, InboxTopicKind.ARC)
    if None in read or (not files and worded and _has_words(email)):
        parts.append(None)
    out = []
    for part in parts:
        pk = part.pk if part is not None else None
        row = Row(key=str(pk or TEXT), name=part.original_filename if part else "The email itself")
        reading = read.get(pk)
        if reading is not None:
            row.note = reading.note
            row.read = not reading.note
            row.failed = last[pk].note if row.read else ""
            row.place = add_places.place_of(reading.kind)
            row.facts = add_places.facts(SimpleNamespace(details=reading.details))
            row.about = reading.details.get("about", "")
            if row.place is not None:
                row.make = add_places.FROM_THE_EMAIL.get(row.place.key, "")
                row.takes = (_ext(part) if part is not None else "pdf") in row.place.types
        for copy, came_of in copies:
            if copy.email_file_id != pk:
                continue
            if came_of == add_document.SAVED:
                row.done = True
            elif came_of == add_document.BUSY:
                row.busy = True
            elif came_of == add_document.STARTED:
                if may and add_document.may_go_on(copy, user):
                    row.started, row.go_on = True, add_document.started_page(copy)
                    row.let_go = copy.pk if add_document.may_let_go(copy, user) else None
                elif add_document.taken(copy):
                    row.started = True
                else:
                    row.opened_by = display_name(copy.created_by)
            elif copy.is_open and copy.created_by_id != user.pk:
                row.opened_by = display_name(copy.created_by)
        there = pk in released if part is not None else _has_words(email)
        row.usable = may and there and not (row.done or row.busy or row.started)
        earlier = before.get(shas.get(pk))
        row.earlier = earlier if earlier in visible else None
        if part is None and row.make and any(r.make == row.make for r in out):
            continue  # the form attached and the words around it: one request
        out.append(row)
    return out


def worth_showing(rows, state, may_act) -> bool:
    """No Documents section on an email that is part of an item already, or
    for someone who can only read, unless something was read or filed."""
    if any(r.read or r.note or r.done or r.started for r in rows):
        return True
    return bool(rows) and may_act and state != InboxState.ON_THREAD


# --- Opening the form ----------------------------------------------------------------------


def use(email, key: str, *, actor, place: str | None = None, request=None) -> str:
    """The address of the form for one of the email's documents, filled in
    from what was read. The person gets their own private copy; the email and
    its file stay in the Inbox. Nothing is filed until they save the form.
    ``place``: the one the button named, "" for "Choose what it is"."""
    from django.http import Http404
    from django.urls import reverse

    from comms import inbox_receive
    from core.locks import lock
    from documents import add_document, add_places
    from documents.services import DocumentError

    policy.require(actor, "inbox.act")
    policy.require(actor, add_document.PERMISSION)
    _open(email)
    with system_access("inbox document opened"):
        part = None
        if key != TEXT:
            part = next((a for a in email.attachments.all() if str(a.pk) == key), None)
            if part is None or not inbox_receive.downloadable(part):
                raise Http404
        elif not _has_words(email):
            raise Http404
        pk = part.pk if part is not None else None
        reading = _newest(email.readings.all()).get(pk)
        read = reading is not None and not reading.note
        named = add_places.place_of(reading.kind) if read else None
        if place is not None and place != (named.key if named is not None else ""):
            raise DocumentsError("This page had changed: look at it again.")
        if page := _going_on(email, pk, actor):
            return page
    refused = None
    with transaction.atomic():
        lock("inbox_document_opened", actor.pk)  # a double press makes one copy
        if deleted(email.pk):  # under its lock: no copy of an email deleted meanwhile
            raise DocumentsError(DELETED)
        with system_access("inbox document opened"):
            page = _going_on(email, pk, actor)  # the first press may be further by now
        if page:
            return page
        try:
            added = _copy(email, part, reading if read else None, named, actor, request)
        except add_document.AddError as exc:
            refused = exc  # raised once the record of a blocked file is kept
    if refused is not None:
        raise refused
    # The person agreed to the place this page named; one that still asks
    # something (which account, which vendor) asks it on the next page.
    going = add_places.current(added, actor, request)
    if going is not None and not going.asks and not added.by_hand:
        try:
            return add_places.open_place(added, actor=actor, request=request)
        except DocumentError as exc:  # also a file the scanner blocks now
            if add_document.for_user(added.pk, actor) is None:  # filed meanwhile
                raise DocumentsError(str(exc)) from exc
            if request is not None:
                from django.contrib import messages

                messages.error(request, str(exc))
    return reverse("added_document", args=[added.pk])


def not_a_policy(email, copy_id, *, actor, request=None) -> None:
    """ "It isn't a policy" on their own page not saved yet."""
    from django.http import Http404

    from documents import add_document

    policy.require(actor, "inbox.act")
    text = str(copy_id or "")
    copies = add_document.copies_of(email.pk)
    copy = copies.filter(pk=int(text)).first() if text.isdecimal() else None
    if copy is None or copy.created_by_id != actor.pk:
        raise Http404
    add_document.let_go(copy, actor=actor, request=request)


def _going_on(email, file_id, actor) -> str:
    """The page where ``actor`` finishes this file's form, when it was opened
    already; "" when nobody has it. Refused when it is filed or someone else's."""
    from documents import add_document

    for copy in add_document.copies_of(email.pk).filter(email_file_id=file_id):
        came_of = add_document.outcome(copy)
        if came_of == add_document.SAVED:
            raise DocumentsError("This was already filed.")
        if came_of == add_document.BUSY:
            raise DocumentsError("This is being opened now. Try again in a minute.")
        if came_of == add_document.STARTED:
            if add_document.may_go_on(copy, actor):
                return add_document.started_page(copy)
            if add_document.taken(copy):
                raise DocumentsError("Someone else has opened this and not saved it yet.")
    return ""


def _copy(email, part, reading, named, actor, request):
    """The person's own open copy of the file, with what was read now."""
    from documents import add_document
    from documents.models import AddedDocument

    pk = part.pk if part is not None else None
    added = add_document.open_uploads(actor).filter(email_id=email.pk, email_file_id=pk).first()
    if added is None:
        if part is not None:
            try:
                with part.file.open("rb") as handle:
                    data = handle.read()
            except (OSError, ValueError) as exc:
                raise DocumentsError("The file could not be opened. Try again later.") from exc
            file = SimpleUploadedFile(part.original_filename, data, part.content_type)
        else:
            file = SimpleUploadedFile("email.pdf", words_as_pdf(email), "application/pdf")
        return add_document.upload(
            file,
            actor=actor,
            request=request,
            source=add_document.FromEmail(
                email_id=email.pk,
                file_id=pk,
                suggested=reading.kind if reading is not None else "",
                details=dict(reading.details) if reading is not None else {},
                read=reading is not None,
            ),
        )
    if named is not None:  # opened before: the button they pressed now counts
        # Only while it is open: never over the hand-over of an earlier press.
        AddedDocument.objects.filter(pk=added.pk, state__in=AddedDocument.OPEN).update(
            suggested=reading.kind,
            details=dict(reading.details),
            place="",
            by_hand=False,
            state=AddedDocument.State.CHOOSE,
        )
        added.refresh_from_db()
    return added


def words_as_pdf(email) -> bytes:
    """The email's own words as a file, so a bill written in an email can be
    read, checked and kept like any other."""
    from core import pdf

    sender = f"{email.sender_name} <{email.sender_address}>".strip()
    when = timezone.localtime(email.received_at)
    return pdf.render(
        [
            ("heading", pdf.safe_text(email.subject or "(no subject)")),
            ("small", pdf.safe_text(f"Email from {sender}")),
            ("small", f"Received {when:%B} {when.day}, {when.year}"),
            *pdf.paragraphs(pdf.plain(email.text)),
        ],
        title="Email",
    )


# --- After the form is saved ---------------------------------------------------------------


def filed(added, record, *, actor, request=None) -> None:
    """A form was saved, or a bill, policy or statement opened on its own page
    (``add_document.STARTED``; called again when that is saved): the email
    says where its document went, and is filed once every document in it was
    saved. An email that is part of an item stays so."""
    from comms import inbox_staff_reply
    from comms.inbox import current_state
    from documents import add_document
    from documents.add_places import BY_KEY

    label = record._meta.label_lower
    with system_access("inbox document filed"):
        email = InboundEmail.objects.filter(pk=added.email_id).first()
        if email is None:
            return
        inbox_staff_reply._lock(email.pk)
        state = current_state(email)
        added.refresh_from_db()
        started = add_document.outcome(added) == add_document.STARTED
        ends = state == InboxState.INBOX and not started and not _left(email)
        kind, subject_id = _item(record)
        file = email.attachments.filter(pk=added.email_file_id).first()
        name = file.original_filename if file is not None else "The email itself"
        where = BY_KEY[added.place].label if added.place in BY_KEY else "filed"
        InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.FILE_UNDER,
            actor=actor,
            state=InboxState.FILED if ends else "",
            subject_kind=kind,
            subject_id=subject_id,
            note=f"{name}: {where}{' (opened)' if started else ''}"[:300],
        )
    record_event(
        "inbox.filed_under",
        actor=actor,
        request=request,
        metadata={"email_id": email.pk, "kind": kind or label, "object_id": record.pk},
    )


def _item(record) -> tuple[str, int | None]:
    """What the Inbox's history links to for a saved form (``item_url``)."""
    label = record._meta.label_lower
    if label == "operations.workorderestimate":
        return "work_order", record.work_order_id
    if label == "operations.declarationsreading":
        return ("document", record.document_id) if record.document_id else ("", None)
    if getattr(record, "vendor_id", None) and label not in ITEM_KINDS:
        return "vendor", record.vendor_id  # a certificate
    kind = ITEM_KINDS.get(label, "")
    return kind, record.pk if kind else None


def _left(email) -> bool:
    """Something in it still waits: a file not read, one the portal wasn't
    sure of or one with a form of its own; or its own words, read as a
    request or a bill that none of its files is."""
    from documents import add_document
    from documents.add_places import place_of

    done = {
        c.email_file_id
        for c in add_document.copies_of(email.pk)
        if add_document.outcome(c) == add_document.SAVED
    }
    read = _newest(email.readings.all())
    kinds = set()
    for file in _files(email):
        reading = read.get(file.pk)
        kinds.add(reading.kind if reading is not None else "")
        if file.pk in done:
            continue
        if reading is None or reading.note or not reading.kind:
            return True
        if reading.kind != "other":  # minutes and governing documents count too
            return True
    words = read.get(None)
    if words is None or words.note or None in done or words.kind in kinds:
        return False
    place = place_of(words.kind)
    return place is not None and place.key != "library"


# --- Who sent it (shown on the form) --------------------------------------------------------


@dataclass(frozen=True)
class Notice:
    email_id: int
    address: str
    name: str
    forwarded_by: str | None  # a board member or the manager, sender checked
    reasons: tuple[str, ...]  # the Inbox's phishing check


def notice(email_id) -> Notice | None:
    """The email a document came in: its sender and its phishing reasons."""
    from comms import inbox_phishing

    if not email_id:
        return None
    with system_access("the email a document came in"):
        email = InboundEmail.objects.filter(pk=email_id).first()
        if email is None:
            return None
        return Notice(
            email_id=email.pk,
            address=email.sender_address,
            name=email.sender_name,
            forwarded_by=_staff_sender(email),
            reasons=tuple(inbox_phishing.warnings_for([email]).get(email.pk, ())),
        )


def _staff_sender(email) -> str | None:
    """The name of the board member or manager who sent it (``_staff_person``)."""
    person = _staff_person(email)
    return person.display_name if person is not None else None


def staff_user(email):
    """The login of the board member or manager who sent it, or None."""
    with system_access("who sent a bill on"):
        person = _staff_person(email)
    return person.user if person is not None else None


def sent_on_by(email_id):
    """``staff_user`` of an email by its id."""
    with system_access("who sent a bill on"):
        email = InboundEmail.objects.filter(pk=email_id).first()
    return staff_user(email) if email is not None else None


def _staff_person(email):
    """The board member or manager who sent it: the mail server checked the
    sender and the address is their own login's, nobody else's."""
    from comms import inbox
    from comms.inbox_match import own_staff_address

    if email.auth != InboxAuth.CHECKED:
        return None
    people = inbox.people_for_address(email.sender_address)
    if len(people) != 1 or not own_staff_address(email.sender_address, people[0]):
        return None
    person = people[0]
    if not policy.can(person.user, "document.add"):  # the board and the manager, never a grant
        return None
    return person


def senders(email_ids) -> set[str]:
    """The addresses these emails came from, where the mail server checked them."""
    with system_access("known senders of bills"):
        return {
            address.strip().casefold()
            for address in InboundEmail.objects.filter(
                pk__in=list(email_ids), auth=InboxAuth.CHECKED
            ).values_list("sender_address", flat=True)
            if address.strip()
        }


# --- An ARC request ------------------------------------------------------------------------


def sent_on(email) -> bool:
    """The board or the manager sent it, for somebody else: their own name
    and home are never taken for the owner's."""
    with system_access("who sent an owner's request on"):
        return _staff_sender(email) is not None


def arc_values(email, user, *, lot_id=None) -> dict:
    """What "Make it a new item" fills in for an ARC request from what was
    read: the project's name and type, the home, and the owner by name at
    that home. Never a description: those are the sender's own words."""
    from community.models import Lot
    from documents import add_places

    rows = _newest(InboundReading.objects.for_user(user).filter(email=email)).values()
    details: dict = {}
    # A filled-in form says more than the email around it, so its values win.
    for r in sorted(rows, key=lambda r: r.attachment_id is None):
        if r.kind == "arc_request":
            details = {**r.details, **details}
    if not details:
        return {}
    if lot_id:
        lot = Lot.objects.for_user(user).filter(pk=lot_id).first()
    else:
        lot = add_places.match_home(SimpleNamespace(details=details), user)
    person = add_places.match_owner(details.get("person", ""), lot)
    return {
        "title": details.get("title", ""),
        "project_type": add_places.match_project_type(details.get("project_type", "")),
        "lot": lot.pk if lot is not None else None,
        "person": person.pk if person is not None else None,
    }


def open_arc_requests(lot_id, user) -> list:
    """The home's ARC requests still open, so a second email about the same
    project doesn't become a second request."""
    from arc.models import OPEN_STATES, ArcRequest

    if not str(lot_id or "").isdecimal():
        return []
    return list(
        ArcRequest.objects.for_user(user)
        .filter(lot_id=lot_id, state__in=OPEN_STATES)
        .order_by("-pk")[:5]
    )
