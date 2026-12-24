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
4. ``filed``: once the form is saved, the email shows where its file went.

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
from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from audit.services import record_event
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
DAY_LIMIT = 100  # files and texts read by themselves in 24 hours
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
    ).filter(~Exists(InboundReading.objects.filter(email=OuterRef("pk"))))
    return in_state(rows, InboxState.INBOX).order_by("imported_at", "pk")


def read_new(now=None, reader=None) -> dict:
    """The worker's reading of new mail (``comms.tasks.read_inbox_documents``).
    Bounded per run and per day; with the AI off nothing is recorded, so the
    mail of the last days is read once it is back."""
    now = now or timezone.now()
    if not ready():
        return {"state": "off"}
    done = 0
    with system_access("inbox documents read by themselves"):
        used = InboundReading.objects.filter(
            requested_by__isnull=True, at__gt=now - datetime.timedelta(days=1)
        ).count()
        for email in waiting(now)[: MAX_EMAILS * 4]:
            if done >= MAX_EMAILS or used >= DAY_LIMIT:
                break
            files = _files(email)
            if _scan_waiting(files) and now - email.imported_at < SCAN_WAIT:
                continue
            used += len(read_email(email, reader=reader))
            done += 1
    return {"state": "ok", "emails": done}


def read_email(email, *, actor=None, reader=None) -> list[InboundReading]:
    """Read one email's files, and its own words when it has no file to read
    or came to the ARC address. Every part gets a row, with a note when it
    could not be read, so mail is never read again and again. ``reader``:
    tests pass a fake in place of ``core.ai.sort_document``."""
    from core import ai

    out = []
    with system_access("inbox documents read"):
        files = [a for a in _files(email) if _ext(a) in READABLE][:MAX_FILES]
        parts: list = list(files)
        if not files or email.topic_kind == InboxTopicKind.ARC:
            parts.append(None)
        for part in parts:
            kind, details, note = _read_part(email, part, reader or ai.sort_document)
            out.append(
                InboundReading.objects.create(
                    email=email,
                    attachment=part,
                    kind=kind,
                    details=details,
                    note=note[:300],
                    model_name="" if note else ai.current_model()[:64],
                    requested_by=actor,
                )
            )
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
    """``(kind, details, note)`` of one file, or of the email's own words."""
    from comms import inbox_receive
    from core import ai
    from core.text import single_line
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
    try:
        kind, details = clean(reader(**sent))
    except ai.AIError as exc:
        return "", {}, f"{NOT_READ['failed']} ({single_line(str(exc))[:150]})"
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


def _open(email) -> None:
    """Refuse an email nobody may sort: deleted, or a staff member's own
    reply still waiting for them."""
    from comms import inbox_staff_reply
    from comms.inbox import current_state

    if current_state(email) == InboxState.JUNK_DELETED:
        raise DocumentsError("This email was deleted.")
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
    opened_by: str = ""  # someone else has its form open
    earlier: int | None = None  # an earlier email that had the same file
    usable: bool = False  # this person may open a form with it

    @property
    def button(self) -> str:
        return self.place.button if self.place is not None and self.read else "Choose what it is"


def _newest(readings) -> dict:
    """The newest reading of each part of the email (None: its own words)."""
    out: dict = {}
    for r in sorted(readings, key=lambda r: (r.at, r.pk)):
        out[r.attachment_id] = r
    return out


def rows_for(email, user) -> list[Row]:
    """The email's documents for its page, read or not; only what ``user``'s
    own scope of the Inbox shows."""
    from comms import inbox_receive
    from core.people import display_name
    from documents import add_places
    from documents.add_document import PERMISSION
    from documents.models import AddedDocument

    read = _newest(InboundReading.objects.for_user(user).filter(email=email))
    with system_access("inbox documents of an email"):
        files = _files(email)
        released = {a.pk for a in files if inbox_receive.downloadable(a)}
        copies = list(AddedDocument.objects.filter(email_id=email.pk).select_related("created_by"))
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
    may = policy.can(user, "inbox.act") and policy.can(user, PERMISSION)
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
            row.place = add_places.place_of(reading.kind)
            row.facts = add_places.facts(SimpleNamespace(details=reading.details))
            row.about = reading.details.get("about", "")
            if row.place is not None:
                row.make = add_places.FROM_THE_EMAIL.get(row.place.key, "")
        for copy in copies:
            if copy.email_file_id != pk:
                continue
            if copy.state in (copy.State.FILED, copy.State.HANDING):
                row.done = True
            elif copy.is_open and copy.created_by_id != user.pk:
                row.opened_by = display_name(copy.created_by)
        row.usable = may and not row.done and (part is None or pk in released)
        earlier = before.get(shas.get(pk))
        row.earlier = earlier if earlier in visible else None
        if part is None and row.make and any(r.make == row.make for r in out):
            continue  # the form attached and the words around it: one request
        out.append(row)
    return out


def worth_showing(rows, state, may_act) -> bool:
    """No Documents section on an email that is part of an item already, or
    for someone who can only read, unless something was read or filed."""
    if any(r.read or r.note or r.done for r in rows):
        return True
    return bool(rows) and may_act and state != InboxState.ON_THREAD


# --- Opening the form ----------------------------------------------------------------------


def use(email, key: str, *, actor, request=None) -> str:
    """The address of the form for one of the email's documents, filled in
    from what was read. The person gets their own private copy; the email and
    its file stay in the Inbox. Nothing is filed until they save the form."""
    from django.http import Http404
    from django.urls import reverse

    from comms import inbox_receive
    from documents import add_document, add_places
    from documents.models import AddedDocument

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
        copies = AddedDocument.objects.filter(email_id=email.pk, email_file_id=pk)
        if copies.filter(state=AddedDocument.State.FILED).exists():
            raise DocumentsError("This was already filed.")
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
        read = reading is not None and not reading.note
        added = add_document.upload(
            file,
            actor=actor,
            request=request,
            source=add_document.FromEmail(
                email_id=email.pk,
                file_id=pk,
                suggested=reading.kind if read else "",
                details=dict(reading.details) if read else {},
                read=read,
            ),
        )
    place = add_places.current(added, actor, request)
    # The person agreed to the place this page named; one that still asks
    # something (which account, which vendor) asks it on the next page.
    if place is not None and not place.asks and not added.by_hand:
        try:
            return add_places.open_place(added, actor=actor, request=request)
        except add_document.AddError as exc:
            if request is not None:
                from django.contrib import messages

                messages.error(request, str(exc))
    return reverse("added_document", args=[added.pk])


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
            *pdf.paragraphs(pdf.safe_text(email.text)),
        ],
        title="Email",
    )


# --- After the form is saved ---------------------------------------------------------------


def filed(added, record, *, actor, request=None) -> None:
    """The form was saved: the email says where its document went, and is
    filed once no other document in it waits. An email that is part of an
    item stays so."""
    from comms import inbox_staff_reply
    from comms.inbox import current_state
    from documents.add_places import BY_KEY

    label = record._meta.label_lower
    with system_access("inbox document filed"):
        email = InboundEmail.objects.filter(pk=added.email_id).first()
        if email is None:
            return
        inbox_staff_reply._lock(email.pk)
        state = current_state(email)
        ends = state == InboxState.INBOX and not _left(email)
        kind = ITEM_KINDS.get(label, "")
        name = added.original_filename if added.email_file_id else "The email itself"
        place = BY_KEY.get(added.place)
        InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.FILE_UNDER,
            actor=actor,
            state=InboxState.FILED if ends else "",
            subject_kind=kind,
            subject_id=record.pk if kind else None,
            note=f"{name}: {place.label if place else 'filed'}"[:300],
        )
    record_event(
        "inbox.filed_under",
        actor=actor,
        request=request,
        metadata={"email_id": email.pk, "kind": kind or label, "object_id": record.pk},
    )


def _left(email) -> bool:
    """Another of its files still waits: not read, or read as something that
    has a form of its own."""
    from documents.add_places import place_of
    from documents.models import AddedDocument

    done = set(
        AddedDocument.objects.filter(
            email_id=email.pk, state__in=(AddedDocument.State.FILED, AddedDocument.State.HANDING)
        ).values_list("email_file_id", flat=True)
    )
    read = _newest(email.readings.all())
    for file in _files(email):
        if file.pk in done:
            continue
        reading = read.get(file.pk)
        if reading is None or reading.note:
            return True
        place = place_of(reading.kind)
        if place is not None and place.key != "library":
            return True
    return False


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
    return person.display_name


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


def arc_values(email, user, *, lot_id=None) -> dict:
    """What "Make it a new item" fills in for an ARC request from what was
    read: the project's name and type, the home, and the owner by name at
    that home. Never a description: those are the sender's own words. When a
    board member or the manager sent it on (``sent_on``), the home and owner
    named in it count, not theirs."""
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
    lot = add_places.match_home(SimpleNamespace(details=details), user)
    sent_on = lot is not None and lot.pk != lot_id and _staff_sender(email) is not None
    if lot_id and not sent_on:
        lot = Lot.objects.for_user(user).filter(pk=lot_id).first()
    person = add_places.match_owner(details.get("person", ""), lot)
    return {
        "title": details.get("title", ""),
        "project_type": add_places.match_project_type(details.get("project_type", "")),
        "lot": lot.pk if lot is not None else None,
        "person": person.pk if person is not None else None,
        "sent_on": sent_on,
    }


def open_arc_requests(lot_id, user) -> list:
    """The home's ARC requests still open, so a second email about the same
    project doesn't become a second request."""
    from arc.models import OPEN_STATES, ArcRequest

    if not lot_id:
        return []
    return list(
        ArcRequest.objects.for_user(user)
        .filter(lot_id=lot_id, state__in=OPEN_STATES)
        .order_by("-pk")[:5]
    )
