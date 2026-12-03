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

import datetime
import hashlib
import logging

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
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
BODY_NOTE = "\n\n(Shortened: the full text is in the Inbox.)"


# --- Storing an email ------------------------------------------------------------------------


def _reserve_email_pk() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(pg_get_serial_sequence('comms_inboundemail', 'id'))")
        return int(cursor.fetchone()[0])


def _body(parsed_text: str) -> str:
    from comms.threads import MAX_BODY

    text = parsed_text or "(no text)"
    if len(text) > MAX_BODY:
        text = text[: MAX_BODY - len(BODY_NOTE)].rstrip() + BODY_NOTE
    return text


def _scan_attachment(email: InboundEmail, item) -> InboundAttachment:
    from documents.models import ScanResult
    from documents.scanning import detail_of, scan
    from documents.validation import UploadRejected, check_upload, safe_filename

    data = item.data
    upload = SimpleUploadedFile(item.filename or "attachment", data, item.content_type)
    sha = hashlib.sha256(data).hexdigest()
    try:
        kind = check_upload(upload, allowed=ALLOWED_TYPES)
    except UploadRejected:
        kind = None
    name = safe_filename(item.filename or "attachment", kind.ext if kind else "bin")[:200]
    if kind is None:
        # Not an allowed type: held, never stored on its own (the original
        # still holds it until it is purged).
        return InboundAttachment.objects.create(
            email=email,
            original_filename=name,
            content_type="application/octet-stream",
            size=len(data),
            sha256=sha,
            scan_result=ScanResult.UNSCANNED,
            quarantined=True,
            quarantine_reason="type",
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
    attachment.file.save("attachment", ContentFile(data), save=False)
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
) -> tuple[InboundEmail | None, bool]:
    """Keep one email (``route`` and ``match`` from comms.inbox_match).
    Returns (email, new): ``new`` False when the same message was already
    kept (recognized by its Message-ID). Never raises for the email's content."""
    now = now or timezone.now()
    dedupe = dedupe_key(parsed.message_id, raw)
    with system_access("inbox store"):
        found = InboundEmail.objects.filter(dedupe=dedupe).first()
        if found is not None:
            return found, False
        if parsed.noise:
            state, hold = InboxState.FILED, InboxHold.NONE
        elif match.hold:
            state, hold = InboxState.INBOX, match.hold
        else:
            state, hold = InboxState.ON_THREAD, InboxHold.NONE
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
                    subject_kind=match.kind or "",
                    subject_id=match.subject_id,
                    thread_message=message,
                    after_closed=bool(message and match.after_closed),
                    original_size=len(raw),
                    mailbox_uid=mailbox_uid[:40],
                )
                email.original.save("original", ContentFile(raw), save=False)
                email.save()
                people = inbox.people_for_address(parsed.sender_address)
                if match.person is not None and match.person not in people:
                    people.insert(0, match.person)
                for person in people[:10]:
                    InboundEmailPerson.objects.create(email=email, person=person)
                for item in parsed.attachments:
                    _scan_attachment(email, item)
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
            return InboundEmail.objects.filter(dedupe=dedupe).first(), False
    if message is not None:
        record_event(
            "inbox.add_to_thread",
            actor=None,
            channel=Channel.WORKER,
            metadata={
                "email_id": email.pk,
                "kind": match.kind,
                "object_id": match.subject_id,
                "confirmed": False,
                "automatic": True,
                "internal": match.internal,
            },
        )
        _notify(match.kind, match.subject, match.user, internal=match.internal)
    return email, True


def _notify(kind: str, obj, user, *, internal: bool) -> None:
    """The usual "new message" email to the other side (never the text);
    an internal note tells nobody, as in the portal."""
    if obj is None or internal:
        return
    from comms import threads

    try:
        threads.notify_staff(kind, obj, exclude=user)
    except Exception as exc:  # the message is on the thread; only the email failed
        logger.warning("inbox.notify_failed", extra={"exc_type": type(exc).__name__})


def rescan_waiting(limit: int = 20) -> int:
    """Scan again inbound files whose scan gave no answer (scanner down)."""
    from documents.models import ScanResult
    from documents.scanning import detail_of, scan

    done = 0
    with system_access("inbox rescan"):
        waiting = InboundAttachment.objects.filter(
            quarantined=False, scan_result__in=[ScanResult.ERROR]
        ).order_by("pk")[: limit * 3]
        for attachment in waiting:
            if done >= limit:
                break
            latest = attachment.scans.first()
            if latest is not None and latest.result != ScanResult.ERROR:
                continue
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
    if email.auth != InboxAuth.CHECKED and not confirmed:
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

    if kind in ("request", "arc", "violation") and conflicts.own_matter(actor, obj):
        raise inbox.InboxError("This is your own matter: another board member adds it.")
    with system_access("inbox people"):
        matched = [p.person for p in email.people.select_related("person__user")]
    if person is not None and person not in matched:
        raise inbox.InboxError("That person is not linked to this email.")
    person = person or (matched[0] if len(matched) == 1 else None)
    author, internal = actor, True
    writer = _person_user(person)
    if writer is not None:
        writer_access = threads.access(kind, obj, writer) if _may_see(kind, obj, writer) else None
        if writer_access is not None and writer_access.post:
            author, internal = writer, writer_access.post_internal
    with transaction.atomic(), system_access("inbox add to thread"):
        message = ThreadMessage.objects.create(
            subject_kind=kind,
            subject_id=obj.pk,
            author=author,
            body=_body(email.text),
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
        },
    )
    if not internal and author is not actor:
        _notify(kind, obj, author, internal=False)
    return message


def _may_see(kind, obj, user) -> bool:
    from django.http import Http404

    from comms import threads

    try:
        threads.subject_for(kind, obj.pk, user)
    except Http404:
        return False
    return True


def file_email(email: InboundEmail, actor, *, request=None) -> InboxAction:
    """File it: it stays searchable and on the person's history."""
    policy.require(actor, "inbox.act")
    with system_access("inbox file"):
        email = InboundEmail.objects.for_user(actor).filter(pk=email.pk).first()
        if email is None:
            raise inbox.InboxError("Not found.")
        if inbox.current_state(email) != InboxState.INBOX:
            raise inbox.InboxError("Only an email waiting in the Inbox can be filed.")
        action = InboxAction.objects.create(
            email=email, kind=InboxActionKind.FILE, actor=actor, state=InboxState.FILED
        )
    record_event("inbox.filed", actor=actor, request=request, metadata={"email_id": email.pk})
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


def deletable(email: InboundEmail) -> bool:
    """Only junk in "Other email" can be deleted: waiting in the Inbox, held
    as "Other email", never part of an item."""
    if email.hold != InboxHold.OTHER or email.thread_message_id:
        return False
    with system_access("inbox deletable"):
        if inbox.current_state(email) != InboxState.INBOX:
            return False
        return not email.actions.filter(
            kind__in=[
                InboxActionKind.ADD_TO_ITEM,
                InboxActionKind.CONFIRM_ADD,
                InboxActionKind.NEW_ITEM,
                InboxActionKind.LINK_PERSON,
            ]
        ).exists()


def _delete_file(name: str) -> bool:
    if not name:
        return False
    try:
        if default_storage.exists(name):
            default_storage.delete(name)
            return True
    except OSError as exc:
        logger.warning("inbox.file_delete_failed", extra={"exc_type": type(exc).__name__})
    return False


def delete_junk(email: InboundEmail, actor, *, request=None) -> InboxAction:
    """Delete junk: hidden from the portal, its stored original and files
    removed; the worker moves the message to the mailbox's Trash."""
    policy.require(actor, "inbox.junk")
    with system_access("inbox junk"):
        email = InboundEmail.objects.for_user(actor).filter(pk=email.pk).first()
        if email is None:
            raise inbox.InboxError("Not found.")
        if not deletable(email):
            raise inbox.InboxError(
                "Only email in Other email can be deleted; this one is a record. File it instead."
            )
        action = InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.DELETE_JUNK,
            actor=actor,
            state=InboxState.JUNK_DELETED,
        )
        files = [email.original.name] + [a.file.name for a in email.attachments.all()]
    transaction.on_commit(lambda: [_delete_file(n) for n in files])
    record_event(
        "inbox.junk_deleted",
        actor=actor,
        request=request,
        metadata={"email_id": email.pk, "sender_hash": email.sender_hash[:16]},
    )
    return action


# --- Stored originals: purge and the keeping period ------------------------------------------


def originals_cutoff() -> datetime.datetime | None:
    """Originals received before this are gone (the newest purge or
    retention run's cutoff), else None."""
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
    if cutoff is not None and email.received_at < cutoff:
        return False
    return inbox.current_state(email) != InboxState.JUNK_DELETED


def _remove_originals(cutoff: datetime.datetime) -> tuple[int, object, object]:
    """Delete every stored original received before ``cutoff``; the records
    and what the portal shows stay. (count, oldest, newest)."""
    previous = originals_cutoff()
    with system_access("inbox purge"):
        qs = InboundEmail.objects.filter(received_at__lt=cutoff).exclude(original="")
        if previous is not None:
            qs = qs.filter(received_at__gte=previous)
        count, oldest, newest = 0, None, None
        for name, received in qs.values_list("original", "received_at").iterator():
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


def purge_originals(months, actor, *, request=None) -> InboxAction:
    """ "Purge originals older than X months": a board member with a fresh
    second factor. At the High security level a second board member approves
    (the action returned is then a proposal); in initial setup mode one board
    member completes it alone (D112). What the portal shows is never touched."""
    from core import fresh_mfa, security_level, setup_mode

    policy.require(actor, "inbox.purge")
    fresh_mfa.require(request, error=inbox.InboxError)
    months = _check_months(months)
    alone = setup_mode.may_act_alone(actor, request)
    if security_level.is_high() and not alone:
        with system_access("inbox purge proposal"):
            proposal = InboxAction.objects.create(
                kind=InboxActionKind.PURGE_PROPOSE, actor=actor, months=months
            )
        record_event(
            "inbox.purge_proposed",
            actor=actor,
            request=request,
            metadata={"action_id": proposal.pk, "months": months},
        )
        return proposal
    return _purge(months, actor, request=request, alone=alone)


def approve_purge(proposal: InboxAction, actor, *, request=None) -> InboxAction:
    """A second board member approves a purge proposed at High (never the
    proposer), with a fresh second factor; a proposal is answered once."""
    from core import fresh_mfa
    from core.locks import lock

    policy.require(actor, "inbox.purge_approve")
    fresh_mfa.require(request, error=inbox.InboxError)
    with transaction.atomic(), system_access("inbox purge approval"):
        lock(InboxAction, proposal.pk)
        proposal = InboxAction.objects.filter(
            pk=proposal.pk, kind=InboxActionKind.PURGE_PROPOSE
        ).first()
        if proposal is None:
            raise inbox.InboxError("Not found.")
        if proposal.actor_id == actor.pk:
            raise inbox.InboxError("Another board member approves this purge.")
        if InboxAction.objects.filter(answers=proposal).exists():
            raise inbox.InboxError("This purge was already decided.")
        return _purge(proposal.months, actor, request=request, answers=proposal)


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
