"""Receiving for the association inbox (part 1, 0.70.0): storing what the
reader brings in, and the actions ``comms.inbox`` exposes (docs/claude/inbox.md).

Storing: one append-only ``InboundEmail`` per message (kept once, by its
Message-ID), its matched people, its attachments (type and size checked,
scanned by ClamAV, quarantined when they fail) and the full original in the
private file store. When the three-part match passes, the words go on the
thread at once (``InboundEmail.thread_message``); otherwise the email waits in
the Inbox with the reason.

Nothing here approves, votes, pays or changes anyone's details. Logs and
audit carry ids, counts and keyed hashes only.
"""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import logging
import re
import time

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.db.models import F, OuterRef, Q, Subquery
from django.utils import timezone

from audit.models import Channel
from audit.services import record_event
from comms import inbox
from comms.inbox_parse import Parsed, dedupe_key
from comms.models import (
    InboundAttachment,
    InboundAttachmentScan,
    InboundEmail,
    InboundEmailPerson,
    InboxAction,
    InboxActionKind,
    InboxAuth,
    InboxBlockedSender,
    InboxHold,
    InboxState,
    ThreadMessage,
)
from core import policy
from core.scoping import system_access

logger = logging.getLogger(__name__)

# Attachments: the same allowed types as uploads (documents.validation).
ALLOWED_TYPES = {"pdf", "png", "jpg", "jpeg", "docx", "xlsx", "txt", "csv"}
# A HEIC (phone) or WebP photo becomes a JPEG in a second or two. Photos made to be slow
# never hold up everyone's mail: past this, one email's others are not kept.
CONVERT_SECONDS = 60
BODY_NOTE = "\n\n(Shortened: the full text is in the Inbox.)"
# An email a staff member put on a thread as their own internal note (the
# sender is not confirmed as the person): never shown as the owner's words.
STAFF_ADDED = "(Received by email and added by staff; not confirmed as the sender's own words.)\n\n"


# --- Storing an email ------------------------------------------------------------------------


def _reserve_email_pk() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(pg_get_serial_sequence('comms_inboundemail', 'id'))")
        return int(cursor.fetchone()[0])


def _body(parsed_text: str, prefix: str = "") -> str:
    from comms.threads import MAX_BODY

    text = parsed_text or "(no text)"
    room = MAX_BODY - len(prefix)
    if len(text) > room:
        text = text[: room - len(BODY_NOTE)].rstrip() + BODY_NOTE
    return prefix + text


class StorageDown(Exception):
    """The portal's own file store did not take a file: nothing is wrong with
    the email, which is read again once the store answers."""


def _store(field, name: str, data: bytes) -> None:
    """Keep ``data`` under ``field``. Every failure here is the store's (its
    library has its own error types, most of them no ``OSError``)."""
    try:
        field.save(name, ContentFile(data), save=False)
    except Exception as exc:
        raise StorageDown(type(exc).__name__) from exc


@dataclasses.dataclass
class Converted:
    """Seconds one check of the mailbox has spent converting photos."""

    seconds: float = 0.0

    def must_wait(self, parsed: Parsed) -> bool:
        """This email's photos are for the next check: nothing is lost, and
        many emails of slow photos never add up in one."""
        return self.seconds >= CONVERT_SECONDS and any(_to_convert(i) for i in parsed.attachments)


def _to_convert(item) -> bool:
    from documents import heic

    return heic.sniff(item.data[:16]) in heic.KINDS


OVER_LIMIT = "over_limit"  # ``InboundAttachment.quarantine_reason``


def _over_limit(email: InboundEmail, item) -> InboundAttachment:
    """A file past the number or size an email may bring: named on the email's
    page, so nobody takes the ones that show for all of them (#688)."""
    from documents.models import ScanResult
    from documents.validation import safe_filename

    # Its own ending, so the sender can be asked for it by name; nothing is stored.
    name = item.filename or "attachment"
    ending = re.search(r"\.([A-Za-z0-9]{1,5})$", name)
    return InboundAttachment.objects.create(
        email=email,
        original_filename=safe_filename(name, ending[1] if ending else "bin")[:200],
        content_type="application/octet-stream",
        size=0,
        sha256=hashlib.sha256(b"").hexdigest(),
        scan_result=ScanResult.UNSCANNED,
        quarantined=True,
        quarantine_reason=OVER_LIMIT,
    )


def _scan_attachment(email: InboundEmail, item, *, convert: bool = True) -> InboundAttachment:
    """``convert``: a HEIC or WebP photo may still be made a JPEG (D-HEIC)."""
    from documents import heic
    from documents.models import ScanResult
    from documents.scanning import detail_of, scan
    from documents.validation import (
        UploadRejected,
        safe_filename,
        take_upload,
    )

    data = item.data
    upload = SimpleUploadedFile(item.filename or "attachment", data, item.content_type)
    kind, outcome, reason = None, None, "type"
    try:
        if _to_convert(item) and not convert:
            reason = "not_converted"
        else:
            upload, kind = take_upload(
                upload, allowed=ALLOWED_TYPES, max_pixels=heic.WORKER_MAX_PIXELS
            )
            data = upload.read()  # a HEIC photo is a JPEG from here on (D-HEIC)
    except UploadRejected as exc:
        outcome, reason = getattr(exc, "outcome", None), exc.reason
    sha = hashlib.sha256(data).hexdigest()
    name = safe_filename(item.filename or "attachment", kind.ext if kind else "bin")[:200]
    if kind is None:
        # Not an allowed type, or a photo that was not converted: held,
        # never stored on its own (the original still holds it until it is purged).
        return InboundAttachment.objects.create(
            email=email,
            original_filename=name,
            content_type="application/octet-stream",
            size=len(data),
            sha256=sha,
            scan_result=outcome[0] if outcome else ScanResult.UNSCANNED,
            scan_detail=detail_of(outcome) if outcome else "",
            quarantined=True,
            quarantine_reason=reason,
        )
    upload.seek(0)
    outcome = scan(upload)
    result = outcome[0]
    if result == ScanResult.INFECTED:
        return InboundAttachment.objects.create(
            email=email,
            original_filename=name,
            content_type=kind.content_type,
            size=len(data),
            sha256=sha,
            scan_result=result,
            scan_detail=detail_of(outcome),
            quarantined=True,
            quarantine_reason="infected",
        )
    attachment = InboundAttachment(
        email=email,
        original_filename=name,
        content_type=kind.content_type,
        size=len(data),
        sha256=sha,
        scan_result=result,
        scan_detail=detail_of(outcome),
    )
    _store(attachment.file, "attachment", data)
    attachment.save()
    return attachment


def store(
    parsed: Parsed,
    raw: bytes,
    route,
    match,
    *,
    mailbox_uid: str = "",
    now=None,
    converted: Converted | None = None,
) -> tuple[InboundEmail | None, bool]:
    """Keep one email (``route`` and ``match`` from comms.inbox_match).
    ``converted`` counts the time its photos took, for the whole check.
    Returns (email, new): ``new`` False when the same message was already
    kept (recognized by its Message-ID). Never raises for the email's content."""
    now = now or timezone.now()
    dedupe = dedupe_key(parsed.message_id, raw)
    with system_access("inbox store"):
        found = InboundEmail.objects.filter(dedupe=dedupe).first()
        if found is not None:
            if found.thread_message_id and not _told(found):
                # The worker stopped after the reply was posted and before the
                # people waiting for it were told (#688): told now.
                _tell(found, match, found.thread_message)
            return found, False
        if parsed.noise or getattr(match, "stop", False):
            state, hold = InboxState.FILED, InboxHold.NONE
        elif match.hold:
            state, hold = InboxState.INBOX, match.hold
        else:
            state, hold = InboxState.ON_THREAD, InboxHold.NONE
        # Files written to the store while keeping this email: removed again
        # when the row is not kept (a duplicate, or any error), so a failed
        # import never leaves an orphaned copy behind.
        written: list[str] = []
        try:
            with transaction.atomic():
                pk = _reserve_email_pk()
                message = None
                if state == InboxState.ON_THREAD:
                    # FKs are checked at commit (deferred), so the message can
                    # name the email row inserted just after it.
                    message = ThreadMessage.objects.create(
                        subject_kind=match.kind,
                        subject_id=match.subject_id,
                        author=match.user,
                        body=_body(parsed.text),
                        internal=match.internal,
                        inbound_email_id=pk,
                        created_at=now,
                        outside_code=getattr(match, "outside_code", None),
                        # D185: a staff member's own reply is written with
                        # their powers ("Sent as the board"); every other
                        # emailed reply is the owner side's (never None, so
                        # a board member on their own matter is never shown
                        # as the board).
                        as_board=bool(getattr(match, "staff_reply", False))
                        and match.kind != "committee_mail",
                    )
                email = InboundEmail(
                    pk=pk,
                    dedupe=dedupe,
                    message_id=parsed.message_id[:255],
                    in_reply_to=" ".join(parsed.references)[:4000],
                    sender_address=parsed.sender_address,
                    sender_name=parsed.sender_name,
                    sender_hash=inbox.address_hash(parsed.sender_address),
                    to_address=route.to_address,
                    topic=route.topic,
                    topic_kind=route.topic_kind or "",
                    subject=parsed.subject,
                    text=parsed.text,
                    attachments_only=parsed.text == "(attachments only)",
                    encrypted=parsed.encrypted,
                    received_at=parsed.date if parsed.date and parsed.date <= now else now,
                    imported_at=now,
                    auth=InboxAuth.CHECKED if parsed.auth.checked else InboxAuth.NOT_CHECKED,
                    auth_detail=parsed.auth.detail[:120],
                    state=state,
                    hold=hold,
                    noise=parsed.noise,
                    reply_code=match.reply_code,
                    outgoing=match.outgoing,
                    outside_code=getattr(match, "outside_code", None),
                    subject_kind=match.kind or "",
                    subject_id=match.subject_id,
                    thread_message=message,
                    after_closed=bool(message and match.after_closed),
                    original_size=len(raw),
                    mailbox_uid=mailbox_uid[:40],
                )
                _store(email.original, "original", raw)
                written.append(email.original.name)
                email.save()
                people = inbox.people_for_address(parsed.sender_address)
                # The reply code's owner is linked only when the email was
                # accepted as theirs (CodeRabbit sweep; SIR-003): a held email
                # (unknown sender, staff to confirm, can't post) sent from
                # another address is never recorded as that person's.
                if match.person is not None and match.person not in people and not match.hold:
                    people.insert(0, match.person)
                for person in people[:10]:
                    InboundEmailPerson.objects.create(email=email, person=person)
                converting = 0.0  # seconds spent on this email's photos
                for item in parsed.attachments:
                    began = time.monotonic()
                    attachment = _scan_attachment(email, item, convert=converting < CONVERT_SECONDS)
                    if _to_convert(item):
                        took = time.monotonic() - began
                        converting += took
                        if converted is not None:
                            converted.seconds += took
                    if attachment.file:
                        written.append(attachment.file.name)
                for item in parsed.left_out:
                    _over_limit(email, item)
                if message is not None:
                    InboxAction.objects.create(
                        email=email,
                        kind=InboxActionKind.ADD_TO_ITEM,
                        state=InboxState.ON_THREAD,
                        subject_kind=match.kind,
                        subject_id=match.subject_id,
                        person=match.person,
                        thread_message=message,
                        at=now,
                    )
        except IntegrityError:  # read twice at the same moment
            _forget(written)
            return InboundEmail.objects.filter(dedupe=dedupe).first(), False
        except Exception:
            _forget(written)
            raise
    if getattr(match, "stop", False) and match.outside_code is not None:
        # 0.73.0 (review F6): the outside address asked to stop.
        from comms import thread_people

        thread_people.stop_code(match.outside_code, email)
    if message is not None:
        _tell(email, match, message)
    elif hold == InboxHold.STAFF_CONFIRM:
        record_event(
            "inbox.staff_reply_held",
            actor=None,
            channel=Channel.WORKER,
            metadata={
                "email_id": email.pk,
                "kind": match.kind,
                "object_id": match.subject_id,
                "reason": staff_hold_reason(email, match.person),
            },
        )
    return email, True


def _told(email: InboundEmail) -> bool:
    """Whether the notices for this emailed reply went (``_tell`` audits last)."""
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(
        action="inbox.add_to_thread", metadata__email_id=email.pk
    ).exists()


def _tell(email: InboundEmail, match, message) -> None:
    """Tell the people waiting for an emailed reply that it is on the thread,
    then audit it: the audit event says the notices were done, so a worker
    stopped between the two does them on the next read."""
    same = (match.kind, match.subject_id) == (email.subject_kind, email.subject_id)
    if same and getattr(match, "staff_reply", False):
        _staff_reply_posted(email, match, message)
    elif same:
        _notify(match.kind, match.subject, match.user, internal=message.internal, message=message)
    else:  # the thread it was for can't take replies any more: nobody to tell
        logger.warning("inbox.notify_skipped", extra={"email_id": email.pk})
    record_event(
        "inbox.add_to_thread",
        actor=None,
        channel=Channel.WORKER,
        metadata={
            "email_id": email.pk,
            "kind": email.subject_kind,
            "object_id": email.subject_id,
            "confirmed": False,
            "automatic": True,
            "internal": message.internal,
        },
    )


def staff_hold_reason(email: InboundEmail, person) -> str:
    """Why a staff member's emailed reply waits for them (D185), as a code:
    ``not_checked`` (the mail server could not confirm the sender),
    ``several_senders`` (more than one From), ``unknown_sender`` (an address
    not known for them: a look-alike, a forwarded copy, a display-name
    trick), ``shared_address`` (known for them, but shared with someone else
    or not their own login address), ``appeal_notice`` (a reply to the notice of an appeal,
    which only the board got: ``inbox_match.to_the_board_alone``), else ``rate_limit``."""
    from comms import inbox_match
    from comms.inbox_parse import SEVERAL_SENDERS

    if email.auth != InboxAuth.CHECKED:
        return "several_senders" if email.auth_detail == SEVERAL_SENDERS else "not_checked"
    address = inbox.normalize_address(email.sender_address)
    if person is None or not address or address not in inbox.known_addresses(person):
        return "unknown_sender"
    if not inbox_match.own_staff_address(address, person):
        return "shared_address"
    if inbox_match.to_the_board_alone(email.outgoing):
        return "appeal_notice"
    return "rate_limit"


def _staff_reply_posted(email: InboundEmail, match, message) -> None:
    """A staff member's emailed reply landed as their public reply (D185):
    audited (ids only), then what a reply typed on the page does: the
    request's response clock, the owner side's "The board has replied"
    email, and the people added to the thread."""
    from comms import threads

    record_event(
        "inbox.staff_reply_posted",
        actor=match.user,
        channel=Channel.WORKER,
        metadata={
            "email_id": email.pk,
            "kind": match.kind,
            "object_id": match.subject_id,
            "message_id": message.pk,
        },
    )
    try:
        threads._after_post(match.kind, match.subject, message, actor=match.user, staff=True)
    except Exception as exc:  # the message is on the thread; only the email failed
        logger.warning("inbox.notify_failed", extra={"exc_type": type(exc).__name__})


def _forget(names: list[str]) -> None:
    """Remove files written for an email whose row was not kept."""
    for name in names:
        _delete_file(name)


def _notify(kind: str, obj, user, *, internal: bool, message=None) -> None:
    """The usual "new message" email to the other side (never the text);
    an internal note tells nobody, as in the portal. 0.73.0: and the people
    the board added to the thread (``comms.thread_people``)."""
    if obj is None or internal:
        return
    from comms import thread_people, threads

    try:
        threads.notify_staff(kind, obj, exclude=user)
    except Exception as exc:  # the message is on the thread; only the email failed
        logger.warning("inbox.notify_failed", extra={"exc_type": type(exc).__name__})
    thread_people.after_message(kind, obj, message)


def rescan_waiting(limit: int = 20) -> int:
    """Scan again inbound files whose scan gave no answer (scanner down)."""
    from documents.models import ScanResult
    from documents.scanning import detail_of, scan

    done = 0
    with system_access("inbox rescan"):
        newest = InboundAttachmentScan.objects.filter(attachment=OuterRef("pk")).order_by(
            "-scanned_at", "-id"
        )
        # Only those whose newest scan still has no answer, the longest
        # untried first, so files already answered never fill the batch.
        waiting = (
            InboundAttachment.objects.filter(quarantined=False, scan_result=ScanResult.ERROR)
            .annotate(
                newest_result=Subquery(newest.values("result")[:1]),
                newest_at=Subquery(newest.values("scanned_at")[:1]),
            )
            .filter(Q(newest_result__isnull=True) | Q(newest_result=ScanResult.ERROR))
            .order_by(F("newest_at").asc(nulls_first=True), "pk")
        )
        for attachment in waiting:
            if done >= limit:
                break
            try:
                with attachment.file.open("rb") as handle:
                    outcome = scan(handle)
            except (OSError, ValueError):
                continue
            InboundAttachmentScan.objects.create(
                attachment=attachment,
                result=outcome[0],
                scanner=outcome[1][:50],
                detail=detail_of(outcome),
            )
            if outcome[0] == ScanResult.INFECTED:
                _delete_file(attachment.file.name)
            done += 1
    return done


def current_scan(attachment: InboundAttachment) -> str:
    latest = attachment.scans.first()
    return latest.result if latest else attachment.scan_result


def downloadable(attachment: InboundAttachment) -> bool:
    """Served only when not quarantined and its newest scan allows it (the
    same gate as uploads: documents.services.scan_allows_download)."""
    from documents.services import scan_allows_download

    return (
        not attachment.quarantined
        and bool(attachment.file)
        and scan_allows_download(current_scan(attachment))
    )


# --- Actions ---------------------------------------------------------------------------------


def _actor_or_none(actor):
    return None if actor is policy.SYSTEM else actor


def _person_user(person):
    user = getattr(person, "user", None) if person is not None else None
    return user if user is not None and user.is_active else None


def add_to_thread(
    email: InboundEmail,
    actor,
    *,
    kind: str | None = None,
    subject_id: int | None = None,
    person=None,
    confirmed: bool = False,
    request=None,
    staff_note: str = "",
    staff_only: bool = False,
) -> ThreadMessage:
    """Put a waiting email on a thread (docs/claude/inbox.md). The actor needs
    ``inbox.act`` and the right to post on that thread as staff; the message
    is written as the person the email is from (their login) when that person
    may post there, otherwise as the actor, marked by email either way. An
    email the mail server could not confirm needs ``confirmed`` ("Confirm and
    add to the thread"). Records the action and the audit event."""
    from comms import threads

    policy.require(actor, "inbox.act")
    with system_access("inbox add to thread"):
        email = InboundEmail.objects.for_user(actor).filter(pk=email.pk).first()
    if email is None:
        raise inbox.InboxError("Not found.")
    state = inbox.current_state(email)
    if state in (InboxState.ON_THREAD, InboxState.JUNK_DELETED):
        raise inbox.InboxError("This email is already on a thread or was deleted.")
    from comms import inbox_staff_reply

    if inbox_staff_reply.waits_for_its_staff_member(email):
        # D185: nobody acts in another person's name: only the staff member
        # it was sent to confirms it (My items), or says it is not theirs.
        raise inbox.InboxError(
            "This is a staff member's emailed reply waiting for them to confirm it. "
            "Only they can post it; if they say it is not from them, it can be sorted here."
        )
    # ``staff_only`` (bulk File under..., owner 2026-12-04, review F1): always the
    # actor's own internal note, never the sender's words, so mail the server
    # could not check needs no confirmation there.
    if email.auth != InboxAuth.CHECKED and not confirmed and not staff_only:
        raise inbox.InboxError(
            "The mail server could not confirm the sender. Use Confirm and add to the thread."
        )
    kind = kind or email.subject_kind
    subject_id = subject_id or email.subject_id
    if kind not in threads.KINDS or not subject_id:
        raise inbox.InboxError("Choose the item to add it to.")
    obj = threads.subject_for(kind, subject_id, actor)  # 404 when out of scope
    staff = threads.access(kind, obj, actor)
    if not staff.post_internal:
        raise inbox.InboxError("Only the board, manager or reviewers can add email to a thread.")
    from core import conflicts

    if kind in ("request", "arc", "violation") and conflicts.own_matter(
        actor, obj, record=True, area="Inbox", action="add_to_thread"
    ):
        raise inbox.InboxError("This is your own matter: another board member adds it.")
    with system_access("inbox people"):
        rows = list(email.people.select_related("person__user"))
    matched = [row.person for row in rows]
    if person is not None and person not in matched:
        raise inbox.InboxError("That person is not linked to this email.")
    person = person or (matched[0] if len(matched) == 1 else None)
    author, internal = actor, True
    # Bulk File under... (``staff_only``) is always the actor's internal note,
    # even for a reply to an outside code (0.73.0 integration).
    outside = None if staff_only else _outside_writer(email, kind, obj)
    if outside is not None:
        return _add_outside(email, actor, kind, obj, outside, confirmed=confirmed, request=request)
    # The words go in the person's name only when the email is theirs by
    # the portal's own match (never a link a staff member made by hand) and
    # the mail server confirmed it or it came from an address already known
    # for them. Otherwise it is the actor's internal note, marked as staff-added.
    writer = _person_user(person) if not staff_only and may_write_as(email, person, rows) else None
    if writer is not None:
        writer_access = threads.access(kind, obj, writer) if _may_see(kind, obj, writer) else None
        # D185: never in a staff member's name from the Inbox (an emailed
        # reply is never an internal note, and nobody posts a staff member's
        # reply for them): the actor's own internal note, marked staff-added.
        if writer_access is not None and writer_access.post and not writer_access.post_internal:
            author, internal = writer, False
    with transaction.atomic(), system_access("inbox add to thread"):
        _lock_and_recheck(email)
        message = ThreadMessage.objects.create(
            subject_kind=kind,
            subject_id=obj.pk,
            author=author,
            body=_body(email.text, (staff_note or STAFF_ADDED) if author is actor else ""),
            internal=internal,
            inbound_email=email,
            added_by=_actor_or_none(actor),
        )
        InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.CONFIRM_ADD if confirmed else InboxActionKind.ADD_TO_ITEM,
            actor=_actor_or_none(actor),
            state=InboxState.ON_THREAD,
            subject_kind=kind,
            subject_id=obj.pk,
            person=person,
            thread_message=message,
        )
    record_event(
        "inbox.add_to_thread",
        actor=actor,
        request=request,
        target=obj,
        metadata={
            "email_id": email.pk,
            "kind": kind,
            "object_id": obj.pk,
            "confirmed": confirmed,
            "automatic": False,
            "internal": internal,
            "bulk": bool(staff_note),
        },
    )
    if not internal and author is not actor:
        _notify(kind, obj, author, internal=False, message=message)
    return message


def _lock_and_recheck(email: InboundEmail) -> None:
    """Inside the add's transaction: one decision per email (Aikido #49). Two
    staff members at once, or a double submit, cannot put it on two threads.
    The staff-reply hold's advisory lock (the email row is append-only and
    never row-locked), then its state again."""
    from comms import inbox_staff_reply

    inbox_staff_reply._lock(email.pk)
    if inbox.current_state(email) in (InboxState.ON_THREAD, InboxState.JUNK_DELETED):
        raise inbox.InboxError("This email is already on a thread or was deleted.")


def _outside_writer(email: InboundEmail, kind: str, obj):
    """The outside code an email may be written as (0.73.0, D-MULTI-REPLY):
    it came to that code, for this very thread, from the address the code
    was issued for, and the code is still valid."""
    from comms import thread_people

    if not email.outside_code_id:
        return None
    from comms.models import ThreadOutsideCode

    with system_access("inbox outside code"):
        code = ThreadOutsideCode.objects.filter(pk=email.outside_code_id).first()
    if code is None or (code.subject_kind, code.subject_id) != (kind, obj.pk):
        return None
    if inbox.normalize_address(email.sender_address) != code.address:
        return None
    return code if thread_people.code_valid(code) else None


def _add_outside(email, actor, kind, obj, code, *, confirmed, request=None) -> ThreadMessage:
    """Put an outside address's held reply on its thread, marked "from
    outside" (e.g. after "Confirm and add to the thread")."""
    with transaction.atomic(), system_access("inbox add outside reply"):
        _lock_and_recheck(email)
        message = ThreadMessage.objects.create(
            subject_kind=kind,
            subject_id=obj.pk,
            author=None,
            body=_body(email.text),
            internal=False,
            as_board=False,
            inbound_email=email,
            outside_code=code,
            added_by=_actor_or_none(actor),
        )
        InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.CONFIRM_ADD if confirmed else InboxActionKind.ADD_TO_ITEM,
            actor=_actor_or_none(actor),
            state=InboxState.ON_THREAD,
            subject_kind=kind,
            subject_id=obj.pk,
            person=code.person,
            thread_message=message,
        )
    record_event(
        "inbox.add_to_thread",
        actor=actor,
        request=request,
        target=obj,
        metadata={
            "email_id": email.pk,
            "kind": kind,
            "object_id": obj.pk,
            "confirmed": confirmed,
            "automatic": False,
            "internal": False,
        },
    )
    _notify(kind, obj, None, internal=False, message=message)
    return message


def may_write_as(email: InboundEmail, person, rows=None) -> bool:
    """Whether words from ``email`` may be recorded as ``person``'s own: the
    person is among the email's matched people (not linked by hand) and the
    mail server confirmed the sender, or the address is already one of
    theirs. A hand-made link never makes someone the writer (two-person
    address rule: saving an address needs a second board member)."""
    if person is None:
        return False
    if rows is None:
        with system_access("inbox people"):
            rows = list(email.people.all())
    if not any(r.person_id == person.pk and r.linked_by_id is None for r in rows):
        return False
    if email.auth == InboxAuth.CHECKED:
        return True
    address = inbox.normalize_address(email.sender_address)
    return bool(address) and address in inbox.known_addresses(person)


def _may_see(kind, obj, user) -> bool:
    from django.http import Http404

    from comms import threads

    try:
        threads.subject_for(kind, obj.pk, user)
    except Http404:
        from comms import thread_people

        return thread_people.is_participant(kind, obj.pk, user)
    return True


def file_email(email: InboundEmail, actor, *, request=None, tags=()) -> InboxAction:
    """File it: it stays searchable and on the person's history. ``tags``
    (0.73.0): the board's categories, kept on the filing action."""
    policy.require(actor, "inbox.act")
    with system_access("inbox file"):
        email = InboundEmail.objects.for_user(actor).filter(pk=email.pk).first()
        if email is None:
            raise inbox.InboxError("Not found.")
        if inbox.current_state(email) != InboxState.INBOX:
            raise inbox.InboxError("Only an email waiting in the Inbox can be filed.")
        with transaction.atomic():
            action = InboxAction.objects.create(
                email=email, kind=InboxActionKind.FILE, actor=actor, state=InboxState.FILED
            )
            if tags:
                from comms import inbox_tags

                inbox_tags.attach(action, tags)
    metadata = {"email_id": email.pk}
    if tags:
        metadata["tag_ids"] = ",".join(str(t.pk) for t in sorted(tags, key=lambda t: t.pk))
    record_event("inbox.filed", actor=actor, request=request, metadata=metadata)
    return action


def _protected(address: str) -> bool:
    """An address of a known owner, contact or vendor (never blocked)."""
    from operations.services import vendor_uses_email

    return bool(inbox.people_for_address(address)) or vendor_uses_email(address)


def _protected_domain(domain: str) -> bool:
    from community.models import ContactMethod, Person

    suffix = "@" + domain
    with system_access("inbox domain check"):
        if Person.objects.filter(email__iendswith=suffix).exists():
            return True
        if Person.objects.filter(user__email__iendswith=suffix).exists():
            return True
        if ContactMethod.objects.filter(kind="email", value__iendswith=suffix).exists():
            return True
    from operations.services import vendor_uses_email

    return vendor_uses_email(suffix, domain=True)


def block_sender(value: str, actor, *, request=None) -> InboxBlockedSender:
    """Block an address or a whole domain (``@spam.example``): its mail stays
    in the mailbox and is never imported. Refused for a known owner, contact
    or vendor, and for a domain one of them uses (nobody is cut off from the
    board without anyone noticing), and for the association's own domain."""
    policy.require(actor, "inbox.junk")
    value = inbox.normalize_address(value)
    is_domain = value.startswith("@")
    domain = value[1:] if is_domain else value.rpartition("@")[2]
    if not domain or "." not in domain or (not is_domain and "@" not in value):
        raise inbox.InboxError("Enter an address, or @ and a domain.")
    own = inbox.configured_reply_address().rpartition("@")[2]
    if own and (domain == own or domain.endswith("." + own)):
        raise inbox.InboxError("The association's own addresses cannot be blocked.")
    if (is_domain and _protected_domain(domain)) or (not is_domain and _protected(value)):
        raise inbox.InboxError(
            "That address belongs to a known owner, contact or vendor and cannot be blocked."
        )
    value_hash = inbox.address_hash(value)
    with transaction.atomic():
        existing = InboxBlockedSender.objects.filter(
            value_hash=value_hash, unblocked_at__isnull=True
        ).first()
        if existing is not None:
            return existing
        block = InboxBlockedSender.objects.create(
            value=value, value_hash=value_hash, is_domain=is_domain, blocked_by=actor
        )
        InboxAction.objects.create(kind=InboxActionKind.BLOCK, actor=actor)
    record_event(
        "inbox.blocked",
        actor=actor,
        request=request,
        metadata={"value_hash": value_hash[:16], "domain": is_domain, "block_id": block.pk},
    )
    return block


def unblock_sender(block: InboxBlockedSender, actor, *, request=None) -> InboxBlockedSender:
    policy.require(actor, "inbox.configure")
    with transaction.atomic():
        block = InboxBlockedSender.objects.select_for_update().get(pk=block.pk)
        if block.unblocked_at is not None:
            return block
        block.unblocked_at = timezone.now()
        block.unblocked_by = actor
        block.save(update_fields=["unblocked_at", "unblocked_by"])
        InboxAction.objects.create(kind=InboxActionKind.UNBLOCK, actor=actor)
    record_event(
        "inbox.unblocked",
        actor=actor,
        request=request,
        metadata={
            "value_hash": block.value_hash[:16],
            "domain": block.is_domain,
            "block_id": block.pk,
        },
    )
    return block


RECORD_ACTIONS = (
    InboxActionKind.ADD_TO_ITEM,
    InboxActionKind.CONFIRM_ADD,
    InboxActionKind.NEW_ITEM,
    InboxActionKind.LINK_PERSON,
    InboxActionKind.FILE_UNDER,
)


def filed_automatically(email: InboundEmail) -> bool:
    """Bulk, marketing, automatic replies and bounces: filed at import
    (``noise``), never waiting in the Inbox (0.71.0)."""
    return bool(email.noise) and email.state == InboxState.FILED


def deletable(email: InboundEmail) -> bool:
    """Only junk can be deleted, never a record (0.71.0, owner 2026-12-04):
    filed automatically at import (``noise``) or held as "Other email"
    (waiting, or filed after); never on a thread, never part of an item
    (added, made into one, linked to a person) and never from an address
    known for any person (a matched person, or one known now)."""
    if email.thread_message_id:
        return False
    noise_filed = filed_automatically(email)
    if not noise_filed and email.hold != InboxHold.OTHER:
        return False
    with system_access("inbox deletable"):
        state = inbox.current_state(email)
        waiting_other = state == InboxState.INBOX and email.hold == InboxHold.OTHER
        if state != InboxState.FILED and not waiting_other:
            return False
        if email.actions.filter(kind__in=RECORD_ACTIONS).exists():
            return False
        if InboundEmailPerson.objects.filter(email=email).exists():
            return False
    return not inbox.people_for_address(email.sender_address)


def _delete_file(name: str) -> bool:
    if not name:
        return False
    try:
        if default_storage.exists(name):
            default_storage.delete(name)
            return True
    except Exception as exc:  # cleaning up never replaces the first error
        logger.warning("inbox.file_delete_failed", extra={"exc_type": type(exc).__name__})
    return False


def delete_junk(email: InboundEmail, actor, *, request=None) -> InboxAction:
    """Delete junk: hidden from the portal, its stored original and files
    removed; the worker moves the message to the mailbox's Trash."""
    from documents import add_document

    policy.require(actor, "inbox.junk")
    # The add and file steps take the same lock: an email that became part of a
    # record meanwhile is never deleted.
    with transaction.atomic(), system_access("inbox junk"):
        email = InboundEmail.objects.for_user(actor).filter(pk=email.pk).first()
        if email is None:
            raise inbox.InboxError("Not found.")
        _lock_and_recheck(email)
        if not deletable(email):
            raise inbox.InboxError(
                "Only junk can be deleted (Not yet sorted, or bulk mail filed automatically); "
                "this one is a record."
            )
        if add_document.being_filed(email.pk):  # its bill would stay, with no email (#616)
            raise inbox.InboxError(
                "A document of this email was opened as a bill, a policy or a bank statement. "
                "Save it or set it aside first."
            )
        action = InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.DELETE_JUNK,
            actor=actor,
            state=InboxState.JUNK_DELETED,
        )
        files = [email.original.name] + [a.file.name for a in email.attachments.all()]
        transaction.on_commit(lambda: [_delete_file(n) for n in files])
        transaction.on_commit(
            lambda: add_document.email_deleted(email.pk, actor=actor, request=request)
        )
    record_event(
        "inbox.junk_deleted",
        actor=actor,
        request=request,
        metadata={"email_id": email.pk, "sender_hash": email.sender_hash[:16]},
    )
    return action


# --- Stored originals: purge and the keeping period ------------------------------------------


def originals_cutoff() -> datetime.datetime | None:
    """Originals imported before this are gone (the newest purge or
    retention run's cutoff), else None. Purges and the keeping period go by
    when the portal imported the email (``imported_at``, the portal's own
    clock), never by the sender's Date header, which a sender can backdate."""
    with system_access("inbox originals cutoff"):
        return (
            InboxAction.objects.filter(
                kind__in=[InboxActionKind.PURGE_ORIGINALS, InboxActionKind.RETENTION]
            )
            .exclude(range_to__isnull=True)
            .order_by("-range_to")
            .values_list("range_to", flat=True)
            .first()
        )


def original_kept(email: InboundEmail) -> bool:
    """Whether the full original is still stored (not purged, not past the
    keeping period, not junk deleted)."""
    if not email.original:
        return False
    cutoff = originals_cutoff()
    if cutoff is not None and email.imported_at < cutoff:
        return False
    return inbox.current_state(email) != InboxState.JUNK_DELETED


def _remove_originals(cutoff: datetime.datetime) -> tuple[int, object, object]:
    """Delete every stored original imported before ``cutoff``; the records
    and what the portal shows stay. (count, oldest, newest). By import time:
    every email imported before the previous cutoff was already imported
    when that run happened, so it was removed then."""
    previous = originals_cutoff()
    with system_access("inbox purge"):
        qs = InboundEmail.objects.filter(imported_at__lt=cutoff).exclude(original="")
        if previous is not None:
            qs = qs.filter(imported_at__gte=previous)
        count, oldest, newest = 0, None, None
        for name, received in qs.values_list("original", "imported_at").iterator():
            if _delete_file(name):
                count += 1
                oldest = received if oldest is None or received < oldest else oldest
                newest = received if newest is None or received > newest else newest
    return count, oldest, newest


def _check_months(months) -> int:
    try:
        months = int(months)
    except (TypeError, ValueError):
        raise inbox.InboxError("Enter a number of months.") from None
    if not 1 <= months <= 120:
        raise inbox.InboxError("Choose between 1 and 120 months.")
    return months


def _cutoff_for(months: int, now=None) -> datetime.datetime:
    return (now or timezone.now()) - datetime.timedelta(days=round(months * 30.44))


PURGE_KIND = "inbox_purge"  # core.delayed
PURGE_RULE = "inbox.purge"  # its approval rule (D181, core.approval_rules)
PURGE_EXPIRES_HOURS = 7 * 24  # a purge nobody agreed to within 7 days lapses


def purge_originals(months, actor, *, request=None) -> InboxAction:
    """ "Purge originals older than X months": a board member with a fresh
    second factor. At the High security level a second board member agrees
    through ``core.delayed`` (``inbox_purge``: the board is told, it is in
    their My items, it lapses after 7 days; the action returned is then the
    proposal); in initial setup mode one board member completes it alone
    (D112). What the portal shows is never touched."""
    from core import approval_rules, fresh_mfa

    policy.require(actor, "inbox.purge")
    if approval_rules.fresh_on(PURGE_RULE):
        fresh_mfa.require(
            request, error=inbox.InboxError, seconds=approval_rules.fresh_seconds(PURGE_RULE)
        )
    months = _check_months(months)
    # Its approval rule (D181): by default a second board member at High.
    alone = approval_rules.fallback(PURGE_RULE, actor, request)
    if approval_rules.needs_second(PURGE_RULE) and not alone:
        with transaction.atomic(), system_access("inbox purge proposal"):
            proposal = InboxAction.objects.create(
                kind=InboxActionKind.PURGE_PROPOSE, actor=actor, months=months
            )
            pending = approval_rules.propose(
                PURGE_RULE,
                PURGE_KIND,
                actor=actor,
                request=request,
                target=proposal,
                payload={"proposal_id": proposal.pk, "months": months},
                summary=f"Purge stored original emails older than {months} months",
                delay_hours=0,
                approvals_needed=1,
            )
        record_event(
            "inbox.purge_proposed",
            actor=actor,
            request=request,
            metadata={"action_id": proposal.pk, "months": months, "delayed_id": pending.pk},
        )
        return proposal
    # One board member by the rule's own value: always with a check, and recorded (#589).
    alone = alone or approval_rules.starter_alone(
        PURGE_RULE,
        actor,
        request,
        is_starter=True,
        error=inbox.InboxError,
        words="Another board member must remove these originals.",
    )
    done = _purge(months, actor, request=request, alone=bool(alone))
    if alone:
        approval_rules.record_alone(PURGE_RULE, actor, request, "inbox.purge", done, basis=alone)
    return done


def purge_pending_for(proposal: InboxAction):
    """The open ``core.delayed`` action of a purge proposal, else None."""
    from core import delayed

    for action in delayed.open_actions(PURGE_KIND):
        if action.payload.get("proposal_id") == proposal.pk:
            return action
    return None


def approve_purge(proposal: InboxAction, actor, *, request=None) -> InboxAction:
    """A second board member agrees to a purge proposed at High (never the
    proposer), with a fresh second factor; a proposal is answered once, and
    one that lapsed can no longer be agreed to."""
    from core import approval_rules, delayed, fresh_mfa

    policy.require(actor, "inbox.purge_approve")
    if approval_rules.fresh_on(PURGE_RULE):
        fresh_mfa.require(
            request, error=inbox.InboxError, seconds=approval_rules.fresh_seconds(PURGE_RULE)
        )
    with system_access("inbox purge approval"):
        proposal = InboxAction.objects.filter(
            pk=proposal.pk, kind=InboxActionKind.PURGE_PROPOSE
        ).first()
    if proposal is None:
        raise inbox.InboxError("Not found.")
    pending = purge_pending_for(proposal)
    if pending is None:
        raise inbox.InboxError("This purge was already decided or has lapsed.")
    if proposal.actor_id == actor.pk and not delayed.could_agree(pending, actor):
        raise inbox.InboxError("Another board member approves this purge.")
    try:
        delayed.agree(pending, actor=actor, request=request)
    except delayed.DelayedError as exc:
        raise inbox.InboxError(str(exc)) from exc
    with system_access("inbox purge approval"):
        done = InboxAction.objects.filter(
            kind=InboxActionKind.PURGE_ORIGINALS, answers=proposal
        ).first()
    if done is None:
        raise inbox.InboxError("The purge did not take effect.")
    return done


def _apply_purge(action) -> str:
    """``core.delayed`` handler: the second board member agreed."""
    from core import delayed
    from core.locks import lock
    from core.models import DelayedActionEvent

    # Fresh from the database: the caller's copy of the action may hold its
    # events from before this agreement.
    st = delayed.state(action, list(DelayedActionEvent.objects.filter(action=action)))
    with system_access("inbox purge apply"):
        proposal = InboxAction.objects.filter(
            pk=action.payload.get("proposal_id"), kind=InboxActionKind.PURGE_PROPOSE
        ).first()
        if proposal is None:
            return "The proposal is no longer there."
        lock(InboxAction, proposal.pk)
        if InboxAction.objects.filter(answers=proposal).exists():
            return "This purge was already decided."
        agreed = None
        if st.agreed_by_id:
            from django.contrib.auth import get_user_model

            agreed = get_user_model().objects.filter(pk=st.agreed_by_id).first()
    _purge(proposal.months, agreed, answers=proposal, alone=st.alone)
    return ""


def _purge_url(action) -> str:
    from django.urls import reverse

    return reverse("community_settings") + "#sec-inbox"


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        PURGE_KIND,
        delayed.Handler(
            apply=_apply_purge,
            url=_purge_url,
            area="Inbox",
            agree_needs_fresh=True,
            expires_hours=PURGE_EXPIRES_HOURS,
            rule_key=PURGE_RULE,
        ),
    )


def _purge(months, actor, *, request=None, alone=False, answers=None) -> InboxAction:
    cutoff = _cutoff_for(months)
    with transaction.atomic(), system_access("inbox purge"):
        count, oldest, newest = _remove_originals(cutoff)
        action = InboxAction.objects.create(
            kind=InboxActionKind.PURGE_ORIGINALS,
            actor=actor,
            months=months,
            count=count,
            range_from=oldest,
            range_to=cutoff,
            answers=answers,
        )
    record_event(
        "inbox.purged",
        actor=actor,
        request=request,
        metadata={
            "action_id": action.pk,
            "months": months,
            "count": count,
            "range_from": oldest.date().isoformat() if oldest else "",
            "range_to": newest.date().isoformat() if newest else "",
            "alone": alone,
        },
    )
    return action


def retention(now=None) -> int:
    """The daily job: remove stored originals older than "Keep full original
    emails for" (Community settings, 6-84 months). Records and what the
    portal shows stay. Returns how many were removed."""
    from community.models import CommunityProfile

    months = CommunityProfile.get().inbox_keep_originals_months or inbox.KEEP_MONTHS_DEFAULT
    months = max(inbox.KEEP_MONTHS_MIN, min(inbox.KEEP_MONTHS_MAX, int(months)))
    cutoff = _cutoff_for(months, now)
    previous = originals_cutoff()
    if previous is not None and previous >= cutoff:
        return 0
    with transaction.atomic(), system_access("inbox retention"):
        count, oldest, _newest = _remove_originals(cutoff)
        if count or previous is None:
            InboxAction.objects.create(
                kind=InboxActionKind.RETENTION,
                months=months,
                count=count,
                range_from=oldest,
                range_to=cutoff,
            )
    if count:
        record_event(
            "inbox.retention",
            actor=None,
            channel=Channel.WORKER,
            metadata={"count": count, "months": months},
        )
    return count
