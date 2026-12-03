"""The Inbox pages and the person's Communication tab (0.70.0 part 3).

The contract is ``docs/claude/inbox.md``; the approved design is
``docs/claude/inbox-spec.md``. This module holds the part-3 services the
contract names (``comms.inbox`` forwards its stubs here):

* the Inbox's tabs: one per active topic address, "Other email" (``hold ==
  other``), "Held replies" (everything else that waits) and "Filed";
* the four actions: add to an item (``comms.inbox.add_to_thread``, part 1),
  make a new item (prefilled; nothing saved until Save), link to a person
  (saving the address needs a second board member, ``core.delayed``), file;
* "Other email" only: block the sender (address or domain) and delete junk
  (part 1's services; refused for known owners, contacts and vendors);
* the Community settings: topic addresses, the block list (unblock), the
  management company name, "Keep full original emails for" and "Purge
  originals older than X months" (a fresh second factor; at High a second
  board member agrees first, ``core.delayed``);
* ``communication_for``: everything to and from one person, newest first.

Who: ``inbox.view`` reads (the auditor read-only), ``inbox.act`` sorts, and
the scoped querysets narrow ARC reviewers to the ARC topic (out of scope is
404). An email only adds words: no action here approves or decides anything;
an ARC request made from an email waits for "Received complete" by a board
member or ARC reviewer before its clock starts (``arc.services``).

Audit and logs: ids, counts, kinds and keyed hashes only.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from comms import inbox_audit  # noqa: F401 (registers the audit actions)
from comms.models import (
    InboundEmail,
    InboundEmailPerson,
    InboxAction,
    InboxActionKind,
    InboxBlockedSender,
    InboxHold,
    InboxState,
    InboxTopicAddress,
    InboxTopicKind,
)
from core import policy
from core.scoping import system_access

SAVE_ADDRESS_KIND = "inbox_save_address"
PURGE_KIND = "inbox_purge"
PURGE_MONTHS_MIN, PURGE_MONTHS_MAX = 1, 84
PAGE_SIZE = 50
FIRST_LINE_CHARS = 140


class InboxUIError(ValueError):
    """A refused step; the message is safe to show."""


# --- Who sees what ---------------------------------------------------------------------------


def sees_all(user) -> bool:
    """Board, manager and auditor see every tab; an ARC reviewer who is none
    of these sees the ARC topic's tabs only (and nothing of Other email)."""
    return policy.can(user, "lot.view_all")


def may_act(user) -> bool:
    return policy.can(user, "inbox.act")


def visible_emails(user):
    """Every email ``user`` may read, junk deletes left out (scoped)."""
    from comms.inbox import in_state, with_current_state

    rows = InboundEmail.objects.for_user(user)
    junk = in_state(rows, InboxState.JUNK_DELETED).values("pk")
    return with_current_state(rows.exclude(pk__in=junk))


def email_for(user, pk: int) -> InboundEmail:
    """One email through the scoped queryset: out of scope (or junk deleted)
    is 404."""
    from django.http import Http404

    email = visible_emails(user).filter(pk=pk).first()
    if email is None:
        raise Http404
    return email


def topics_for(user) -> list[InboxTopicAddress]:
    rows = list(InboxTopicAddress.objects.filter(active=True))
    if sees_all(user):
        return rows
    return [t for t in rows if t.kind == InboxTopicKind.ARC]


@dataclass
class Tab:
    key: str
    label: str
    count: int
    help: str = ""


def _waiting(user):
    from comms.inbox import in_state

    return in_state(visible_emails(user), InboxState.INBOX)


def tab_rows(user, key: str):
    """The rows of one tab (newest first), or None for an unknown tab."""
    from comms.inbox import in_state

    waiting = _waiting(user)
    if key.startswith("t-"):
        topic = next((t for t in topics_for(user) if t.local_part == key[2:]), None)
        if topic is None:
            return None
        return waiting.filter(topic=topic)
    if not sees_all(user):
        return None  # ARC reviewers: the ARC tabs only
    if key == "other":
        return waiting.filter(hold=InboxHold.OTHER)
    if key == "held":
        return waiting.filter(topic__isnull=True).exclude(hold=InboxHold.OTHER)
    if key == "filed":
        return in_state(visible_emails(user), InboxState.FILED)
    return None


def tabs(user) -> list[Tab]:
    out = []
    for topic in topics_for(user):
        key = f"t-{topic.local_part}"
        out.append(
            Tab(
                key,
                f"{topic.local_part}@",
                tab_rows(user, key).count(),
                topic.label or topic.get_kind_display(),
            )
        )
    if sees_all(user):
        out.append(Tab("held", "Held replies", tab_rows(user, "held").count(), "Replies that wait"))
        out.append(
            Tab(
                "other",
                "Other email",
                tab_rows(user, "other").count(),
                "Not to a topic address and not from a known person",
            )
        )
        out.append(Tab("filed", "Filed", tab_rows(user, "filed").count(), "Sorted and kept"))
    return out


def search(rows, q: str):
    from django.db.models import Q

    q = " ".join((q or "").split())[:100]
    if not q:
        return rows
    return rows.filter(
        Q(subject__icontains=q)
        | Q(sender_address__icontains=q)
        | Q(sender_name__icontains=q)
        | Q(text__icontains=q)
    )


def first_line(email: InboundEmail) -> str:
    if email.encrypted:
        return "Encrypted: open in your mail program"
    if email.attachments_only and not (email.text or "").strip():
        return "(attachments only)"
    for line in (email.text or "").splitlines():
        line = line.strip()
        if line:
            return line[:FIRST_LINE_CHARS] + ("…" if len(line) > FIRST_LINE_CHARS else "")
    return ""


def people_of(email: InboundEmail) -> list:
    with system_access("inbox email people"):
        return [
            row.person
            for row in InboundEmailPerson.objects.filter(email=email).select_related("person")
        ]


def files_of(email: InboundEmail, user) -> list:
    """The email's files through the scoped queryset, each with ``scan`` (the
    newest scan result) and ``released`` (clean, not quarantined)."""
    from comms.models import InboundAttachment, InboundAttachmentScan
    from documents.models import ScanResult

    rows = list(InboundAttachment.objects.for_user(user).filter(email=email))
    for row in rows:
        latest = InboundAttachmentScan.objects.for_user(user).filter(attachment=row).first()
        row.scan = latest.result if latest else row.scan_result
        row.released = not row.quarantined and row.scan == ScanResult.CLEAN and bool(row.file)
    return rows


def is_other(email: InboundEmail) -> bool:
    return email.hold == InboxHold.OTHER


def is_deletable(email: InboundEmail) -> bool:
    """Only junk in "Other email" that never became part of an item."""
    from comms.inbox import current_state

    if not is_other(email) or email.thread_message_id:
        return False
    if current_state(email) not in (InboxState.INBOX, InboxState.FILED):
        return False
    with system_access("inbox deletable"):
        return not InboxAction.objects.filter(
            email=email,
            kind__in=(
                InboxActionKind.ADD_TO_ITEM,
                InboxActionKind.CONFIRM_ADD,
                InboxActionKind.NEW_ITEM,
            ),
        ).exists()


# --- Link to a person ------------------------------------------------------------------------


def link_person(email: InboundEmail, person, actor, *, request=None) -> InboxAction:
    """Link an email to a person (an address the portal did not know). It
    shows on their Communication tab from now on; nothing else changes."""
    policy.require(actor, "inbox.act")
    if person.merged_into_id:
        raise InboxUIError("That record is merged into another; link the kept record.")
    try:
        with transaction.atomic():
            InboundEmailPerson.objects.create(email=email, person=person, linked_by=actor)
            action = InboxAction.objects.create(
                email=email, kind=InboxActionKind.LINK_PERSON, actor=actor, person=person
            )
    except IntegrityError as exc:
        raise InboxUIError("This email is already linked to that person.") from exc
    record_event(
        "inbox.person_linked",
        actor=actor,
        request=request,
        metadata={"email_id": email.pk, "person_id": person.pk},
    )
    return action


def propose_save_address(email: InboundEmail, person, actor, *, request=None) -> InboxAction:
    """Propose saving the sender's address as one of ``person``'s addresses.
    A saved address lets future emails land on threads, so a second board
    member agrees first (``core.delayed``; never the proposer; in initial
    setup mode one board member with a fresh second factor completes it)."""
    from comms.inbox import address_hash, known_addresses, normalize_address
    from core import delayed

    policy.require(actor, "inbox.save_address_propose")
    address = normalize_address(email.sender_address)
    if not address or "@" not in address:
        raise InboxUIError("This email has no sender address to save.")
    if address in known_addresses(person):
        raise InboxUIError("That address is already one of theirs.")
    if person.merged_into_id:
        raise InboxUIError("That record is merged into another; use the kept record.")
    for action in delayed.open_actions(SAVE_ADDRESS_KIND, target=email):
        if action.payload.get("person_id") == person.pk:
            raise InboxUIError("Saving this address is already waiting for a board member.")
    with transaction.atomic():
        proposal = InboxAction.objects.create(
            email=email, kind=InboxActionKind.SAVE_ADDRESS_PROPOSE, actor=actor, person=person
        )
        delayed.propose(
            SAVE_ADDRESS_KIND,
            actor=actor,
            request=request,
            target=email,
            payload={"person_id": person.pk, "proposal_id": proposal.pk},
            summary=f"Save an emailed address for {person.display_name} (Inbox email #{email.pk})",
            delay_hours=0,
            approvals_needed=1,
        )
        record_event(
            "inbox.save_address_proposed",
            actor=actor,
            request=request,
            metadata={
                "email_id": email.pk,
                "person_id": person.pk,
                "address_hash": address_hash(address),
                "proposal_id": proposal.pk,
            },
        )
    return proposal


def _delayed_for(proposal: InboxAction):
    from core import delayed

    for action in delayed.open_actions(SAVE_ADDRESS_KIND):
        if action.payload.get("proposal_id") == proposal.pk:
            return action
    return None


def decide_save_address(proposal: InboxAction, actor, *, approve: bool, request=None):
    """A second board member approves (fresh second factor: it changes
    someone's contact details) or refuses a proposed address. Never the
    proposer, except alone in initial setup mode (``core.delayed``)."""
    from core import delayed

    if proposal.kind != InboxActionKind.SAVE_ADDRESS_PROPOSE:
        raise InboxUIError("Not a proposed address.")
    policy.require(actor, "inbox.save_address_approve")
    action = _delayed_for(proposal)
    if action is None:
        raise InboxUIError("This proposal has already been decided.")
    try:
        if approve:
            delayed.agree(action, actor=actor, request=request)
        else:
            delayed.cancel(action, actor=actor, request=request)
    except delayed.DelayedError as exc:
        raise InboxUIError(str(exc)) from exc
    st = delayed.state(action)
    if not approve:
        with system_access("inbox address refused"):
            InboxAction.objects.create(
                email_id=proposal.email_id,
                kind=InboxActionKind.SAVE_ADDRESS_REFUSE,
                actor=actor,
                person_id=proposal.person_id,
                answers=proposal,
            )
    record_event(
        "inbox.save_address_decided",
        actor=actor,
        request=request,
        metadata={
            "email_id": proposal.email_id,
            "person_id": proposal.person_id,
            "proposal_id": proposal.pk,
            "approved": bool(approve and st.state == delayed.APPLIED),
            "alone_in_setup_mode": bool(st.alone),
        },
    )
    return st


def _apply_save_address(action) -> str:
    """``core.delayed`` handler: the second board member agreed."""
    from comms.inbox import known_addresses, normalize_address
    from community import services as community
    from community.models import ContactMethodKind, Person

    with system_access("inbox save address"):
        email = InboundEmail.objects.filter(pk=int(action.target_id)).first()
        person = Person.objects.filter(pk=action.payload.get("person_id")).first()
        proposal = InboxAction.objects.filter(pk=action.payload.get("proposal_id")).first()
    if email is None or person is None or proposal is None:
        return "The email or the person is no longer there."
    address = normalize_address(email.sender_address)
    if address in known_addresses(person):
        return "That address is already one of theirs."
    try:
        community.add_contact_method(
            person,
            kind=ContactMethodKind.EMAIL,
            value=address,
            label="From the Inbox",
            actor=policy.SYSTEM,
        )
    except Exception as exc:  # a refusal from the contact service: recorded as failed
        return str(exc)[:200] or "The address could not be saved."
    with system_access("inbox address saved"):
        InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.SAVE_ADDRESS_APPROVE,
            actor=None,
            person=person,
            answers=proposal,
        )
    return ""


def _url_email(action) -> str:
    from django.urls import reverse

    try:
        return reverse("inbox_email", args=[int(action.target_id)])
    except (TypeError, ValueError):
        return reverse("inbox")


def pending_addresses(user) -> list[dict]:
    """Open proposals to save an address, for the Inbox page."""
    from community.models import Person
    from core import delayed

    if not policy.can(user, "inbox.view"):
        return []
    out = []
    for action in delayed.open_actions(SAVE_ADDRESS_KIND):
        with system_access("inbox pending addresses"):
            proposal = InboxAction.objects.filter(pk=action.payload.get("proposal_id")).first()
            person = Person.objects.filter(pk=action.payload.get("person_id")).first()
        if proposal is None or person is None:
            continue
        out.append(
            {
                "proposal": proposal,
                "person": person,
                "email_id": proposal.email_id,
                "mine": action.proposed_by_id == user.pk,
                "may_decide": policy.can(user, "inbox.save_address_approve")
                and action.proposed_by_id != user.pk,
                "by": delayed.name(action.proposed_by),
                "at": action.proposed_at,
            }
        )
    return out


# --- File, block, delete (part 1's services, checked here first) ----------------------------


def file_email(email: InboundEmail, actor, *, request=None):
    from comms import inbox

    policy.require(actor, "inbox.act")
    return inbox.file_email(email, actor, request=request)


def block_from(email: InboundEmail, *, domain: bool) -> str:
    from comms.inbox import normalize_address

    address = normalize_address(email.sender_address)
    if "@" not in address:
        raise InboxUIError("This email has no sender address to block.")
    return "@" + address.split("@", 1)[1] if domain else address


def blocking_refusal(value: str) -> str:
    """Words when ``value`` (an address or ``@domain``) belongs to a known
    owner, contact or vendor: they are never blocked from the Inbox."""
    from comms.inbox import people_for_address

    if value.startswith("@"):
        from django.db.models import Q

        from community.models import ContactMethod, ContactMethodKind, Person

        with system_access("inbox block check"):
            known = (
                Person.objects.filter(
                    Q(email__iendswith=value) | Q(user__email__iendswith=value)
                ).exists()
                or ContactMethod.objects.filter(
                    kind=ContactMethodKind.EMAIL, value__iendswith=value
                ).exists()
            )
        if known or _vendor_known(value):
            return (
                "Someone the portal knows (an owner, a contact or a vendor) has an address at "
                "this domain, so it cannot be blocked here."
            )
        return ""
    if people_for_address(value) or _vendor_known(value):
        return (
            "This address belongs to an owner, a contact or a vendor the portal knows, so it "
            "cannot be blocked: nobody is cut off from the board without anyone noticing."
        )
    return ""


def _vendor_known(value: str) -> bool:
    from operations.services import vendor_email_known

    return vendor_email_known(value)


def block_sender(email: InboundEmail, actor, *, domain: bool, request=None):
    from comms import inbox

    policy.require(actor, "inbox.junk")
    if not is_other(email):
        raise InboxUIError("Only senders of Other email can be blocked here.")
    value = block_from(email, domain=domain)
    why = blocking_refusal(value)
    if why:
        raise InboxUIError(why)
    return inbox.block_sender(value, actor, request=request)


def unblock_sender(block: InboxBlockedSender, actor, *, request=None):
    from comms import inbox

    policy.require(actor, "inbox.configure")
    if block.unblocked_at:
        raise InboxUIError("This sender is no longer blocked.")
    return inbox.unblock_sender(block, actor, request=request)


def delete_junk(email: InboundEmail, actor, *, request=None):
    from comms import inbox

    policy.require(actor, "inbox.junk")
    if not is_deletable(email):
        raise InboxUIError(
            "Only junk in Other email can be deleted. Mail that is part of an item, or came "
            "to a topic address from a known person, is a record: file it instead."
        )
    return inbox.delete_junk(email, actor, request=request)


# --- Add to an item --------------------------------------------------------------------------

ADD_KINDS = (
    ("request", "Request"),
    ("arc", "ARC request"),
    ("violation", "Notice (violation)"),
    ("work_order", "Work order"),
)


def add_to_item(
    email: InboundEmail,
    actor,
    *,
    kind: str,
    subject_id: int,
    person=None,
    confirmed: bool = False,
    request=None,
):
    """Put the email on an item's thread as a message by email. The item is
    fetched through its own scoping (404 out of scope); staff may not add to
    their own matter (D65)."""
    from comms import inbox, threads
    from core import conflicts

    policy.require(actor, "inbox.act")
    if kind not in dict(ADD_KINDS):
        raise InboxUIError("Choose the kind of item.")
    obj = threads.subject_for(kind, subject_id, actor)
    conflicts.refuse(actor, obj, area="Inbox", action="add_to_item", request=request)
    if not threads.access(kind, obj, actor).post_internal:
        raise PermissionDenied("inbox add to item")
    return inbox.add_to_thread(
        email,
        actor,
        kind=kind,
        subject_id=subject_id,
        person=person,
        confirmed=confirmed,
        request=request,
    )


# --- Make it a new item ----------------------------------------------------------------------

# kind -> (label, permission the actor needs)
NEW_KINDS = {
    "request": ("A request", "request.manage"),
    "arc": ("An architectural (ARC) request", "arc.intake"),
    "records": ("A records request", "records_request.manage"),
    "topic": ("A topic for the board", "request.manage"),
}
TOPIC_DEFAULT = {
    InboxTopicKind.ARC: "arc",
    InboxTopicKind.FINANCE: "request",
    InboxTopicKind.RECORDS: "records",
    InboxTopicKind.GENERAL: "topic",
}


def new_kinds_for(user) -> list[tuple[str, str]]:
    if not may_act(user):
        return []
    return [(k, label) for k, (label, perm) in NEW_KINDS.items() if policy.can(user, perm)]


def default_kind(email: InboundEmail) -> str:
    return TOPIC_DEFAULT.get(email.topic_kind, "request")


def lots_of(person) -> list:
    """The homes ``person`` is on the deed of today."""
    from community.models import Ownership

    with system_access("inbox new item lots"):
        return [
            o.lot
            for o in Ownership.objects.active()
            .filter(person=person)
            .select_related("lot")
            .order_by("lot__street_address")
        ]


def new_item_prefill(email: InboundEmail, kind: str, actor) -> dict:
    """The values "Make it a new item" opens with: the email's subject and
    text, the person it matched (when one) and their home. Nothing is saved
    here; the form saves only when a person presses Save."""
    policy.require(actor, "inbox.act")
    if kind not in NEW_KINDS:
        raise InboxUIError("Choose the kind of item.")
    people = people_of(email)
    person = people[0] if len(people) == 1 else None
    lots = lots_of(person) if person is not None else []
    text = (email.text or "").strip()
    if not text and email.attachments_only:
        text = "(attachments only)"
    subject = " ".join((email.subject or "").split())[:200] or "Email to the association"
    request_type = "billing" if email.topic_kind == InboxTopicKind.FINANCE else "general"
    return {
        "kind": kind,
        "person": person.pk if person is not None else None,
        "lot": lots[0].pk if len(lots) == 1 else None,
        "subject": subject,
        "title": subject,
        "description": text,
        "request_type": request_type,
    }


def _copy_attachments(email: InboundEmail, obj, actor, request) -> int:
    """The email's clean, released files come along to the new item (checked
    and scanned again on the way in). Quarantined files never do."""
    from django.core.files.base import File

    from documents import attachments as doc_attachments
    from documents.models import ScanResult
    from documents.services import DocumentError

    copied = 0
    with system_access("inbox new item files"):
        files = list(email.attachments.filter(quarantined=False))
    for att in files:
        with system_access("inbox new item file scan"):
            scans = list(att.scans.all()[:1])
        result = scans[0].result if scans else att.scan_result
        if result != ScanResult.CLEAN or not att.file:
            continue
        try:
            with att.file.open("rb") as handle:
                upload = File(handle, name=att.original_filename)
                upload.size = att.size
                doc_attachments.attach(
                    obj,
                    upload,
                    actor=actor,
                    label="From email",
                    allowed={"pdf", "png", "jpg", "jpeg"},
                    request=request,
                )
            copied += 1
        except (DocumentError, OSError, ValueError):
            continue
    return copied


def make_new_item(email: InboundEmail, kind: str, actor, *, data: dict, request=None):
    """Save the new item the person filled in (the Save button). Returns the
    item. Records ``InboxAction(new_item)``: the email is part of the item
    from now on (a record, never deleted)."""
    from comms.inbox import current_state
    from community.models import Lot, Person

    policy.require(actor, "inbox.act")
    if kind not in NEW_KINDS:
        raise InboxUIError("Choose the kind of item.")
    policy.require(actor, NEW_KINDS[kind][1])
    if current_state(email) == InboxState.JUNK_DELETED:
        raise InboxUIError("This email was deleted.")
    person = Person.objects.for_user(actor).filter(pk=data.get("person") or 0).first()
    if person is None:
        raise InboxUIError("Choose the person this is for.")
    lot = None
    if kind in ("request", "topic", "arc"):
        lot = Lot.objects.for_user(actor).filter(pk=data.get("lot") or 0).first()
        if lot is None:
            raise InboxUIError("Choose the home this is about.")
    if kind in ("request", "topic"):
        from operations import services as operations

        item = operations.submit_request_for_person(
            person=person,
            lot=lot,
            request_type="general" if kind == "topic" else data.get("request_type", "general"),
            subject=data.get("subject", ""),
            description=data.get("description", ""),
            actor=actor,
            request=request,
        )
        subject_kind = "request"
    elif kind == "arc":
        from arc import services as arc

        item = arc.create_request_for_owner(
            person=person,
            lot=lot,
            title=data.get("title", ""),
            description=data.get("description", ""),
            project_type=data.get("project_type", ""),
            actor=actor,
            request=request,
        )
        subject_kind = "arc"
    else:
        from governance import services as governance

        item = governance.submit_records_request_for_owner(
            person=person, description=data.get("description", ""), actor=actor, request=request
        )
        subject_kind = "records_request"
    files = 0
    if kind != "records":
        files = _copy_attachments(email, item, actor, request)
    with system_access("inbox new item"):
        InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.NEW_ITEM,
            actor=actor,
            state=InboxState.ON_THREAD,
            subject_kind=subject_kind,
            subject_id=item.pk,
            person=person,
        )
    record_event(
        "inbox.new_item",
        actor=actor,
        request=request,
        target=item,
        metadata={"email_id": email.pk, "kind": subject_kind, "item_id": item.pk, "files": files},
    )
    return item


def made_from_email(kind: str, pk: int) -> bool:
    """Whether the item was made from an Inbox email (an ARC request made so
    waits for "Received complete" by a board member or ARC reviewer)."""
    with system_access("inbox item made from email"):
        return InboxAction.objects.filter(
            kind=InboxActionKind.NEW_ITEM, subject_kind=kind, subject_id=pk
        ).exists()


def item_url(kind: str, pk) -> str:
    from django.urls import NoReverseMatch, reverse

    from comms.threads import DETAIL_URLS

    name = DETAIL_URLS.get(kind) or {"records_request": "records_request_detail"}.get(kind)
    if not name or pk is None:
        return ""
    try:
        return reverse(name, args=[pk])
    except NoReverseMatch:
        return ""


# --- History of one email --------------------------------------------------------------------


def history(email: InboundEmail) -> list[dict]:
    """Who did what with this email, oldest first."""
    from core import delayed

    with system_access("inbox email history"):
        rows = list(
            InboxAction.objects.filter(email=email)
            .select_related("actor", "person")
            .order_by("at", "id")
        )
    return [
        {
            "at": r.at,
            "what": r.get_kind_display(),
            "who": delayed.name(r.actor) if r.actor_id else "The portal",
            "person": r.person,
            "url": item_url(r.subject_kind, r.subject_id),
        }
        for r in rows
    ]


# --- The person's Communication tab ----------------------------------------------------------


def communication_for(person, user) -> list[dict]:
    """Everything to and from ``person``, newest first: emails in (matched by
    an address known for them, or linked by hand), portal emails out (what
    it was about and the date, never the text), thread messages on their
    items and paper letters to their homes; each linking to its item.
    ``user`` must hold ``inbox.view`` and see every row (board, manager,
    auditor)."""
    from comms.inbox import known_addresses
    from comms.models import Mailing, MailPiece, OutgoingEmail, ThreadMessage
    from comms.threads import KINDS, LABELS

    if not (policy.can(user, "inbox.view") and sees_all(user)):
        raise PermissionDenied("communication")
    out: list[dict] = []
    addresses = known_addresses(person)
    linked = InboundEmailPerson.objects.for_user(user).filter(person=person).values("email_id")
    from django.db.models import Q

    emails = visible_emails(user).filter(Q(pk__in=linked) | Q(sender_address__in=sorted(addresses)))
    for e in emails[:200]:
        out.append(
            {
                "kind": "in",
                "at": e.received_at,
                "title": e.subject or "(no subject)",
                "detail": first_line(e),
                "checked": e.auth == "checked",
                "url": _email_url(e),
                "item": item_url(e.subject_kind, e.subject_id),
            }
        )
    for o in OutgoingEmail.objects.for_user(user).filter(person=person)[:200]:
        from comms.inbox import thread_of_about

        thread = thread_of_about(o.about)
        out.append(
            {
                "kind": "out",
                "at": o.sent_at,
                "title": f"Email from the portal: {o.get_mail_kind_display().lower()}",
                "detail": (LABELS.get(thread.kind, "") if thread else ""),
                "url": item_url(thread.kind, thread.subject_id) if thread else "",
            }
        )
    if person.user_id:
        with system_access("communication thread messages"):
            own = list(
                ThreadMessage.objects.filter(author_id=person.user_id, subject_kind__in=KINDS)
                .order_by("-created_at")[:200]
                .values_list("subject_kind", "subject_id")
            )
            threads_of = {(k, i) for k, i in own}
            q = Q(pk__in=[])
            for k, i in threads_of:
                q |= Q(subject_kind=k, subject_id=i)
            msgs = list(
                ThreadMessage.objects.filter(q, internal=False)
                .select_related("author")
                .order_by("-created_at")[:300]
            )
        for m in msgs:
            theirs = m.author_id == person.user_id
            out.append(
                {
                    "kind": "thread",
                    "at": m.created_at,
                    "title": (
                        f"{'Their message' if theirs else 'Reply'} on the "
                        f"{LABELS.get(m.subject_kind, 'item')} #{m.subject_id}"
                    ),
                    "detail": ("by email" if m.inbound_email_id else ""),
                    "url": item_url(m.subject_kind, m.subject_id),
                }
            )
    lot_ids = [lot.pk for lot in lots_of(person)]
    if lot_ids:
        pieces = MailPiece.objects.for_user(user).filter(lot_id__in=lot_ids)[:100]
        mailings = {
            m.pk: m
            for m in Mailing.objects.for_user(user).filter(pk__in=[p.mailing_id for p in pieces])
        }
        for p in pieces:
            mailing = mailings.get(p.mailing_id)
            if mailing is None:
                continue
            out.append(
                {
                    "kind": "paper",
                    "at": _noon(mailing.letter_date),
                    "title": f"Paper letter: {mailing.subject}",
                    "detail": "",
                    "url": _paper_url(mailing.pk),
                }
            )
    out.sort(key=lambda r: r["at"], reverse=True)
    return out


def _noon(day) -> datetime.datetime:
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(12)))


def _email_url(email) -> str:
    from django.urls import reverse

    return reverse("inbox_email", args=[email.pk])


def _paper_url(pk) -> str:
    from django.urls import reverse

    return reverse("paper_mail_detail", args=[pk])


# --- Settings (Community settings) -----------------------------------------------------------


def settings_context(user) -> dict:
    from comms.inbox import KEEP_MONTHS_MAX, KEEP_MONTHS_MIN
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    domain = reply_domain()
    return {
        "company": profile.management_company_name,
        "keep_months": profile.inbox_keep_originals_months,
        "keep_min": KEEP_MONTHS_MIN,
        "keep_max": KEEP_MONTHS_MAX,
        "topics": list(InboxTopicAddress.objects.all()),
        "topic_kinds": InboxTopicKind.choices,
        "domain": domain,
        "blocks": list(InboxBlockedSender.objects.filter(unblocked_at__isnull=True)),
        "may_configure": policy.can(user, "inbox.configure"),
        "may_purge": policy.can(user, "inbox.purge"),
        "purge_min": PURGE_MONTHS_MIN,
        "purge_max": PURGE_MONTHS_MAX,
        "purge_pending": _purge_pending(user),
    }


def save_settings(*, actor, company: str | None = None, months=None, request=None) -> None:
    from comms.inbox import KEEP_MONTHS_MAX, KEEP_MONTHS_MIN
    from community.models import CommunityProfile

    policy.require(actor, "inbox.configure")
    profile = CommunityProfile.get()
    fields = []
    if company is not None:
        company = " ".join(company.split())[:120]
        if company != profile.management_company_name:
            profile.management_company_name = company
            fields.append("management_company_name")
    if months is not None:
        try:
            months = int(months)
        except (TypeError, ValueError) as exc:
            raise InboxUIError("Enter a whole number of months.") from exc
        if not KEEP_MONTHS_MIN <= months <= KEEP_MONTHS_MAX:
            raise InboxUIError(f"Keep originals for {KEEP_MONTHS_MIN} to {KEEP_MONTHS_MAX} months.")
        if months != profile.inbox_keep_originals_months:
            profile.inbox_keep_originals_months = months
            fields.append("inbox_keep_originals_months")
    if not fields:
        return
    profile.save(update_fields=fields)
    for field in fields:
        record_event(
            "inbox.settings_changed",
            actor=actor,
            request=request,
            metadata={
                "field": field,
                **({"months": months} if field == "inbox_keep_originals_months" else {}),
            },
        )


def _reply_address() -> str:
    """The reply address on Keys and connections, or "" when it is not set
    (or the Association inbox card is not there)."""
    from comms.inbox import configured_reply_address

    try:
        return configured_reply_address()
    except KeyError:
        return ""


def reply_domain() -> str:
    return _reply_address().partition("@")[2]


def _reply_local() -> str:
    return _reply_address().partition("@")[0]


LOCAL_PART_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789.-_")


def add_topic(*, local_part: str, kind: str, label: str = "", actor, request=None):

    policy.require(actor, "inbox.configure")
    local_part = (local_part or "").strip().lower().split("@", 1)[0]
    if not local_part or not set(local_part) <= LOCAL_PART_CHARS or len(local_part) > 64:
        raise InboxUIError("Enter the part before the @, letters and numbers only (e.g. arc).")
    if local_part == _reply_local():
        raise InboxUIError("That is the reply address itself; choose another name.")
    if kind not in InboxTopicKind.values:
        raise InboxUIError("Choose what mail to it is about.")
    if InboxTopicAddress.objects.filter(local_part=local_part).exists():
        raise InboxUIError("That topic address is already on the list (switch it on there).")
    topic = InboxTopicAddress.objects.create(
        local_part=local_part,
        kind=kind,
        label=" ".join((label or "").split())[:80],
        arc_reviewers_see=kind == InboxTopicKind.ARC,
        created_by=actor,
    )
    _audit_topic(topic, actor, request)
    return topic


def set_topic_active(topic: InboxTopicAddress, *, active: bool, actor, request=None):
    policy.require(actor, "inbox.configure")
    if topic.active == active:
        return topic
    topic.active = active
    topic.save(update_fields=["active"])
    _audit_topic(topic, actor, request)
    return topic


def _audit_topic(topic, actor, request) -> None:
    record_event(
        "inbox.topic_saved",
        actor=actor,
        request=request,
        metadata={
            "topic_id": topic.pk,
            "kind": topic.kind,
            "active": topic.active,
            "arc_reviewers_see": topic.arc_reviewers_see,
        },
    )


def published_topics() -> list[tuple[str, str]]:
    """(address, what it is for) of the active topic addresses, for owners
    (help page, welcome letter, My requests); empty while the inbox is off
    or not set up."""
    from comms.inbox import feature_on

    if not feature_on():
        return []
    domain = reply_domain()
    if not domain:
        return []
    return [
        (f"{t.local_part}@{domain}", t.label or t.get_kind_display())
        for t in InboxTopicAddress.objects.filter(active=True)
    ]


# --- Purge originals -------------------------------------------------------------------------


def _clean_months(months) -> int:
    try:
        months = int(months)
    except (TypeError, ValueError) as exc:
        raise InboxUIError("Enter a whole number of months.") from exc
    if not PURGE_MONTHS_MIN <= months <= PURGE_MONTHS_MAX:
        raise InboxUIError(f"Choose {PURGE_MONTHS_MIN} to {PURGE_MONTHS_MAX} months.")
    return months


def request_purge(months, actor, *, request=None):
    """ "Purge originals older than X months": a board member with a fresh
    second factor. At High a second board member agrees first (``core.delayed``,
    never the proposer; one board member alone in initial setup mode). Only
    the stored originals go: what the portal shows (text, attachments,
    thread messages and every action) stays. Returns ("done", result) or
    ("waiting", the delayed action)."""
    from comms import inbox
    from core import delayed, fresh_mfa, security_level

    policy.require(actor, "inbox.purge")
    months = _clean_months(months)
    fresh_mfa.require(request)
    if security_level.is_high():
        if delayed.open_actions(PURGE_KIND):
            raise InboxUIError("A purge is already waiting for a second board member.")
        action = delayed.propose(
            PURGE_KIND,
            actor=actor,
            request=request,
            payload={"months": months},
            summary=f"Purge stored original emails older than {months} months",
            delay_hours=0,
            approvals_needed=1,
        )
        st = delayed.state(action)
        if st.state == delayed.APPLIED:  # alone in initial setup mode
            return "done", None
        record_event(
            "inbox.purge_approval_requested",
            actor=actor,
            request=request,
            metadata={"proposal_id": action.pk, "months": months},
        )
        return "waiting", action
    return "done", inbox.purge_originals(months, actor, request=request)


def decide_purge(action, actor, *, approve: bool, request=None):
    """A second board member (never the proposer) agrees to or refuses a
    purge waiting at High; agreeing needs a fresh second factor."""
    from core import delayed

    if action.kind != PURGE_KIND:
        raise InboxUIError("Not a purge.")
    policy.require(actor, "inbox.purge_approve")
    try:
        if approve:
            delayed.agree(action, actor=actor, request=request)
        else:
            delayed.cancel(action, actor=actor, request=request)
    except delayed.DelayedError as exc:
        raise InboxUIError(str(exc)) from exc
    record_event(
        "inbox.purge_approval_decided",
        actor=actor,
        request=request,
        metadata={
            "proposal_id": action.pk,
            "months": int(action.payload.get("months") or 0),
            "approved": approve,
        },
    )
    return delayed.state(action)


def _apply_purge(action) -> str:
    """``core.delayed`` handler: the second board member agreed. The purge
    runs as the proposer (the agreement is on the delayed action's record)."""
    from comms import inbox

    months = int(action.payload.get("months") or 0)
    if not PURGE_MONTHS_MIN <= months <= PURGE_MONTHS_MAX:
        return "The number of months is not valid."
    try:
        inbox.purge_originals(months, action.proposed_by or policy.SYSTEM)
    except Exception as exc:  # the purge refused: recorded as failed
        return str(exc)[:200] or "The purge did not run."
    return ""


def _purge_pending(user) -> list[dict]:
    from core import delayed

    out = []
    for action in delayed.open_actions(PURGE_KIND):
        out.append(
            {
                "action": action,
                "months": action.payload.get("months"),
                "by": delayed.name(action.proposed_by),
                "may_decide": policy.can(user, "inbox.purge_approve")
                and action.proposed_by_id != user.pk,
            }
        )
    return out


def _url_settings(action) -> str:
    from django.urls import reverse

    return reverse("community_settings") + "#sec-inbox"


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        SAVE_ADDRESS_KIND,
        delayed.Handler(
            apply=_apply_save_address, url=_url_email, area="Inbox", agree_needs_fresh=True
        ),
    )
    delayed.register(
        PURGE_KIND,
        delayed.Handler(
            apply=_apply_purge, url=_url_settings, area="Inbox", agree_needs_fresh=True
        ),
    )
