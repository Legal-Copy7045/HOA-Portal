"""The Inbox pages and the person's Communication tab (0.70.0 part 3).

The contract is ``docs/claude/inbox.md``; the approved design is
``docs/claude/inbox-spec.md``. This module holds the part-3 services the
contract names (``comms.inbox`` forwards its stubs here):

* the Inbox's tabs: one per active topic address, "Other email" (``hold ==
  other``), "Held replies" (everything else that waits) and "Filed";
* the four actions: add to an item (``comms.inbox.add_to_thread``, part 1),
  make a new item (prefilled; nothing saved until Save), link to a person
  (saving the address needs a second board member, ``core.delayed``), file;
* "Other email" and Filed: block the sender (address or domain), delete junk
  (never a record: ``comms.inbox_receive.deletable``) or both in one step
  (0.71.0; part 1's services; refused for known owners, contacts and vendors);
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
    InboxFilingRule,
    InboxHold,
    InboxRuleMatch,
    InboxSavedReply,
    InboxState,
    InboxTag,
    InboxTopicAddress,
    InboxTopicKind,
)
from core import policy
from core.scoping import system_access

SAVE_ADDRESS_KIND = "inbox_save_address"
SAVE_ADDRESS_RULE = "inbox.address"  # its approval rule (D181, core.approval_rules)
PURGE_MONTHS_MIN, PURGE_MONTHS_MAX = 1, 120  # part 1 checks the same
PAGE_SIZE = 50
FIRST_LINE_CHARS = 140


STAFF_FILED = "(Filed by staff from an email; the sender is not confirmed as this person.)\n\n"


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
    """Emails waiting in the Inbox, snoozed ones left out until their date
    (0.74.0): the tabs, the count chip and the daily email."""
    from comms import inbox_speed
    from comms.inbox import in_state

    return inbox_speed.without_snoozed(in_state(visible_emails(user), InboxState.INBOX))


def _snoozed(user):
    from comms import inbox_speed
    from comms.inbox import in_state

    return inbox_speed.only_snoozed(in_state(visible_emails(user), InboxState.INBOX))


def tab_rows(user, key: str):
    """The rows of one tab (newest first), or None for an unknown tab."""
    from comms.inbox import in_state

    waiting = _waiting(user)
    if key.startswith("t-"):
        topic = next((t for t in topics_for(user) if t.local_part == key[2:]), None)
        if topic is None:
            return None
        # D186 (0.86.0): from an unknown sender it stays in Other email until
        # a reviewer moves it here.
        from django.db.models import Exists, OuterRef, Q

        moved_here = InboxAction.objects.unscoped("topic move lookup").filter(
            email=OuterRef("pk"), kind=InboxActionKind.MOVE_TOPIC, topic=topic
        )
        return waiting.filter((Q(topic=topic) & ~Q(hold=InboxHold.OTHER)) | Exists(moved_here))
    if key == "snoozed":
        return _snoozed(user)  # 0.74.0: everyone sees what is snoozed in their scope
    if not sees_all(user):
        return None  # ARC reviewers: the ARC tabs only
    if key == "other":
        from comms import inbox_topic_move

        return inbox_topic_move.not_moved(waiting.filter(hold=InboxHold.OTHER))
    if key == "held":
        return waiting.filter(topic__isnull=True).exclude(hold=InboxHold.OTHER)
    if key == "filed":
        return in_state(visible_emails(user), InboxState.FILED)
    if key == "all":
        return visible_emails(user)  # D200: "Everything" (junk deletes stay hidden)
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
                "Not yet sorted",  # D200 (0.90.0): was "Other email"
                tab_rows(user, "other").count(),
                "Not to a topic address and not from a known person",
            )
        )
        out.append(Tab("filed", "Filed", tab_rows(user, "filed").count(), "Sorted and kept"))
    if out:
        snoozed = _snoozed(user).count()
        if snoozed:
            out.append(Tab("snoozed", "Snoozed", snoozed, "Back in the Inbox on its date"))
    return out


def search(rows, q: str):
    from django.db.models import Q

    from comms import inbox_tags

    q = " ".join((q or "").split())[:100]
    if not q:
        return rows
    rows, by_tag = inbox_tags.search(rows, q)
    return rows.filter(
        Q(subject__icontains=q)
        | Q(sender_address__icontains=q)
        | Q(sender_name__icontains=q)
        | Q(text__icontains=q)
        | by_tag  # a current tag's name (0.73.0)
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
    newest scan result) and ``released`` (part 1's ``downloadable``: never
    when quarantined)."""
    from comms import inbox_receive
    from comms.models import InboundAttachment

    rows = list(InboundAttachment.objects.for_user(user).filter(email=email))
    with system_access("inbox file scans"):
        for row in rows:
            row.scan = inbox_receive.current_scan(row)
            row.released = inbox_receive.downloadable(row)
    return rows


# D200 (0.90.0): the words shown for a hold, matching the Inbox's views. The
# stored choice labels stay as they are (changing them would need a
# migration); every page that names a hold reads this.
HOLD_WORDS = {InboxHold.OTHER: "Not yet sorted"}


def hold_label(email: InboundEmail) -> str:
    """Why an email waits, in the Inbox's words ("" when it is not held)."""
    if not email.hold:
        return ""
    return HOLD_WORDS.get(email.hold) or email.get_hold_display()


def is_other(email: InboundEmail) -> bool:
    return email.hold == InboxHold.OTHER


BULK_LABEL = "Bulk or marketing (filed automatically)"


def filed_automatically(email: InboundEmail) -> bool:
    """Filed at import as bulk, marketing, an automatic reply or a bounce."""
    from comms import inbox_receive

    return inbox_receive.filed_automatically(email)


def filed_bulk(rows):
    """Narrow Filed rows to those filed automatically at import (0.71.0)."""
    return rows.exclude(noise="").filter(state=InboxState.FILED)


def is_deletable(email: InboundEmail) -> bool:
    """Only junk, never a record (part 1's rule,
    ``comms.inbox_receive.deletable``): "Other email" or bulk mail filed
    automatically, never part of an item or from a known person."""
    from comms import inbox_receive

    return inbox_receive.deletable(email)


def may_block(email: InboundEmail) -> bool:
    """Block sender is offered on "Other email" and on filed email (0.71.0);
    the service still refuses known owners, contacts and vendors."""
    from comms.inbox import current_state

    state = current_state(email)
    if state == InboxState.JUNK_DELETED:
        return False
    return is_other(email) or state == InboxState.FILED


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


ADDRESS_NOTE_DAYS = 30


def mask_address(address: str) -> str:
    """``pat@else.example`` -> ``p***@e***.example``: enough for the person
    to recognise it, not enough to read it off a screen or a mail log."""
    local, _, domain = (address or "").partition("@")
    host, dot, tld = domain.rpartition(".")
    if not host:
        host, dot, tld = domain, "", ""
    return f"{local[:1]}***@{host[:1]}***{dot}{tld}"


OWN_HOUSEHOLD_ADDRESS = (
    "That address is already known for your own household, so it cannot be saved "
    "for another owner. Another board member or the manager can check it."
)


def household_address(address: str, actor) -> bool:
    """Whether ``address`` is already known for the actor or anyone in the
    actor's own household (0.77.0, owner 2026-12-05): such an address is never
    saved onto another person by that actor."""
    from comms.inbox import people_for_address
    from core import conflicts

    if not address or actor is policy.SYSTEM or actor is None:
        return False
    if address == (getattr(actor, "email", "") or "").strip().lower():
        return True
    own = policy.roles_for(actor).person_id
    for known in people_for_address(address):
        if known.pk == own or conflicts.shares_a_home(actor, known):
            return True
    return False


def _refuse_own_household_address(address: str, person, actor, *, request=None) -> None:
    from core import conflicts

    if household_address(address, actor):
        conflicts.audit_refusal(
            actor, person, area="Inbox", action="save_household_address", request=request
        )
        raise InboxUIError(OWN_HOUSEHOLD_ADDRESS)


def save_address(email: InboundEmail, person, actor, *, request=None) -> InboxAction:
    """Save the sender's address as one of ``person``'s addresses at once
    (owner 2026-12-04, D-INBOX-ADDRESS): one board member or the manager, with a fresh
    passkey or authenticator check while its approval rule asks for one, never for
    their own household (D65). The person is emailed at the addresses already
    known for them (never the new one), the board is told, and emails from the
    address that land on a thread in the next 30 days show who added it. Audit:
    ids and the address's keyed hash only."""
    from comms.inbox import address_hash, known_addresses, normalize_address
    from comms.notify import send_now
    from community import services as community
    from community.models import ContactMethodKind
    from core import approval_rules, conflicts, delayed
    from core.people import display_name

    policy.require(actor, "inbox.save_address_propose")
    approval_rules.require_fresh(SAVE_ADDRESS_RULE, request, error=InboxUIError)
    address = normalize_address(email.sender_address)
    if not address or "@" not in address:
        raise InboxUIError("This email has no sender address to save.")
    if person.merged_into_id:
        raise InboxUIError("That record is merged into another; use the kept record.")
    if policy.roles_for(actor).person_id == person.pk or conflicts.shares_a_home(actor, person):
        conflicts.audit_refusal(actor, person, area="Inbox", action="save_address")
        raise InboxUIError(
            "This is your own household's address: another board member or the manager saves it."
        )
    conflicts.record_own_step(
        actor, person, area="Inbox", action="save_address", request=request, household=True
    )
    before = known_addresses(person)
    if address in before:
        raise InboxUIError("That address is already one of theirs.")
    _refuse_own_household_address(address, person, actor, request=request)
    with transaction.atomic():
        try:
            community.add_contact_method(
                person,
                kind=ContactMethodKind.EMAIL,
                value=address,
                label="From the Inbox",
                actor=policy.SYSTEM,
            )
        except (ValueError, PermissionDenied) as exc:
            raise InboxUIError(str(exc) or "The address could not be saved.") from exc
        action = InboxAction.objects.create(
            email=email, kind=InboxActionKind.SAVE_ADDRESS, actor=actor, person=person
        )
        hashed = address_hash(address)
        record_event(
            "inbox.address_saved",
            actor=actor,
            request=request,
            metadata={
                "email_id": email.pk,
                "person_id": person.pk,
                "address_hash": hashed,
                "action_id": action.pk,
            },
        )
        by = display_name(actor)
        masked = mask_address(address)
        send_now(
            sorted(before),
            subject="An email address was added to your account",
            body=(
                f"{by} added the email address {masked} to your account, after an email from it "
                "reached the association. Emails from that address now count as coming "
                "from you on your requests.\n\n"
                "If this address isn't yours, please tell the board right away."
            ),
        )
        delayed.tell_board(
            "An emailed address was saved for a person",
            f"{by} saved the address {masked} for {person.display_name} from Inbox email "
            f"#{email.pk}. They were emailed at the addresses already on file.",
            link=_url_email_pk(email.pk),
        )
    return action


def _url_email_pk(pk: int) -> str:
    from django.urls import reverse

    return reverse("inbox_email", args=[pk])


def address_added_note(email: InboundEmail, at) -> str:
    """ "Address added by <name> on <date>" when the email's address was
    saved from the Inbox within the 30 days before ``at`` (board side)."""
    from core.people import display_name

    if not email.sender_hash or at is None:
        return ""
    since = at - datetime.timedelta(days=ADDRESS_NOTE_DAYS)
    with system_access("inbox address note"):
        saved = (
            InboxAction.objects.filter(
                kind__in=[InboxActionKind.SAVE_ADDRESS, InboxActionKind.SAVE_ADDRESS_APPROVE],
                email__sender_hash=email.sender_hash,
                at__gte=since,
                at__lte=at,
            )
            .select_related("actor", "answers__actor")
            .order_by("-at", "-id")
            .first()
        )
        if saved is None:
            return ""
        who = saved.actor or (saved.answers.actor if saved.answers_id else None)
    when = timezone.localtime(saved.at).strftime("%b %-d, %Y")
    name = display_name(who) if who is not None else "a board member"
    return f"Address added by {name} on {when}"


def propose_save_address(email: InboundEmail, person, actor, *, request=None) -> InboxAction:
    """The path before D-INBOX-ADDRESS (0.71.0), no longer offered on the pages: kept so
    proposals already waiting can still be decided. Propose saving the
    sender's address as one of ``person``'s addresses; a second board
    member agrees first (``core.delayed``; never the proposer; in initial
    setup mode one board member with a fresh second factor completes it)."""
    from comms.inbox import address_hash, known_addresses, normalize_address
    from core import approval_rules, delayed

    policy.require(actor, "inbox.save_address_propose")
    address = normalize_address(email.sender_address)
    if not address or "@" not in address:
        raise InboxUIError("This email has no sender address to save.")
    if address in known_addresses(person):
        raise InboxUIError("That address is already one of theirs.")
    if person.merged_into_id:
        raise InboxUIError("That record is merged into another; use the kept record.")
    _refuse_own_household_address(address, person, actor, request=request)
    for action in delayed.open_actions(SAVE_ADDRESS_KIND, target=email):
        if action.payload.get("person_id") == person.pk:
            raise InboxUIError("Saving this address is already waiting for a board member.")
    with transaction.atomic():
        proposal = InboxAction.objects.create(
            email=email, kind=InboxActionKind.SAVE_ADDRESS_PROPOSE, actor=actor, person=person
        )
        approval_rules.propose(
            SAVE_ADDRESS_RULE,
            SAVE_ADDRESS_KIND,
            actor=actor,
            request=request,
            target=email,
            payload={"person_id": person.pk, "proposal_id": proposal.pk},
            summary=f"Save an emailed address for {person.display_name} (Inbox email #{email.pk})",
            delay_hours=0,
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
    visible = None
    for action in delayed.open_actions(SAVE_ADDRESS_KIND):
        with system_access("inbox pending addresses"):
            proposal = InboxAction.objects.filter(pk=action.payload.get("proposal_id")).first()
            person = Person.objects.filter(pk=action.payload.get("person_id")).first()
        if proposal is None or person is None:
            continue
        if visible is None:
            visible = set(visible_emails(user).values_list("pk", flat=True))
        if proposal.email_id not in visible:
            continue  # only about an email this viewer may open (Aikido #26)
        out.append(
            {
                "proposal": proposal,
                "person": person,
                "email_id": proposal.email_id,
                "mine": action.proposed_by_id == user.pk,
                "may_decide": policy.can(user, "inbox.save_address_approve")
                and delayed.could_agree(action, user),
                "by": delayed.name(action.proposed_by),
                "at": action.proposed_at,
            }
        )
    return out


# --- File, block, delete (part 1's services, checked here first) ----------------------------


def file_email(email: InboundEmail, actor, *, request=None, tags=()):
    from comms import inbox

    policy.require(actor, "inbox.act")
    return inbox.file_email(email, actor, request=request, tags=tags)


def block_from(email: InboundEmail, *, domain: bool) -> str:
    from comms.inbox import normalize_address

    address = normalize_address(email.sender_address)
    if "@" not in address:
        raise InboxUIError("This email has no sender address to block.")
    return "@" + address.split("@", 1)[1] if domain else address


def block_sender(email: InboundEmail, actor, *, domain: bool, request=None):
    from comms import inbox

    policy.require(actor, "inbox.junk")
    if not may_block(email):
        raise InboxUIError("Only senders of Other email or filed email can be blocked here.")
    # Known owners, contacts and vendors (and a domain one of them uses) are
    # refused by part 1's service.
    return inbox.block_sender(block_from(email, domain=domain), actor, request=request)


def block_and_delete(email: InboundEmail, actor, *, domain: bool, request=None):
    """Block the sender and delete this email in one step (0.71.0): only
    when the email is junk (``is_deletable``); all or nothing. Blocking
    never deletes anything else: earlier mail from the sender stays."""
    policy.require(actor, "inbox.junk")
    if not is_deletable(email):
        raise InboxUIError("This email is a record: it can be blocked but not deleted.")
    with transaction.atomic():
        block = block_sender(email, actor, domain=domain, request=request)
        delete_junk(email, actor, request=request)
    return block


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
            "Only junk can be deleted: Other email, or bulk mail filed automatically. Mail on "
            "a thread, part of an item or from a known person is a record: file it instead."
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
        raise InboxUIError("Choose the type of item.")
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
    InboxTopicKind.BILLS: "request",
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
        raise InboxUIError("Choose the type of item.")
    from comms.inbox_receive import may_write_as

    # Prefilled only with a person the email is confirmed to be from (never
    # one linked by hand).
    people = [p for p in people_of(email) if may_write_as(email, p)]
    person = people[0] if len(people) == 1 else None
    lots = lots_of(person) if person is not None else []
    text = (email.text or "").strip()
    if not text and email.attachments_only:
        text = "(attachments only)"
    subject = " ".join((email.subject or "").split())[:200] or "Email to the association"
    billing = (InboxTopicKind.FINANCE, InboxTopicKind.BILLS)
    request_type = "billing" if email.topic_kind in billing else "general"
    lot_id = lots[0].pk if len(lots) == 1 else None
    person_id = person.pk if person is not None else None
    from comms import inbox_documents

    if inbox_documents.sent_on(email):
        # D-EMAIL-DOC: the board or the manager sent it on for an owner:
        # never the sender's own name or home.
        lot_id = person_id = None
    if kind == "arc":
        # 0.71.0: a blank paper application matched by its reference names the
        # home (and the owner) it was printed for. Only a prefill: the person
        # is still confirmed on Save (filed by staff unless the email is
        # confirmed to be theirs).
        from arc import services as arc_services

        paper = arc_services.paper_application_for_email(email)
        if paper is not None:
            lot_id = paper["lot_id"]
            person_id = person_id or paper["person_id"]
    values = {
        "kind": kind,
        "person": person_id,
        "lot": lot_id,
        "subject": subject,
        "title": subject,
        "description": text,
        "request_type": request_type,
        "project_type": "",
    }
    if kind == "arc":
        # D-EMAIL-DOC: what was read in the email and its files. The words
        # stay the sender's own; the home and person only where nothing surer
        # is known.
        read = inbox_documents.arc_values(email, actor, lot_id=lot_id)
        values["title"] = read.get("title") or subject
        values["project_type"] = read.get("project_type", "")
        values["lot"] = lot_id or read.get("lot")
        values["person"] = person_id or read.get("person")
        values["from_files"] = bool(read)
    return values


def _copy_attachments(email: InboundEmail, obj, actor, request) -> int:
    """The email's clean, released files come along to the new item (checked
    and scanned again on the way in). Quarantined files never do."""
    from django.core.files.base import File

    from comms import inbox_receive
    from documents import attachments as doc_attachments
    from documents.services import DocumentError

    copied = 0
    with system_access("inbox new item files"):
        files = list(email.attachments.filter(quarantined=False))
    for att in files:
        with system_access("inbox new item file scan"):
            released = inbox_receive.downloadable(att)
        if not released:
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
                    allowed={"pdf", "png", "jpg", "jpeg", "docx", "txt"},
                    request=request,
                )
            copied += 1
        except (DocumentError, OSError, ValueError):
            continue
    return copied


def trusted_people(email: InboundEmail) -> list:
    """The people an item from this email may be filed for in their own name."""
    from comms.inbox_receive import may_write_as

    return [p for p in people_of(email) if may_write_as(email, p)]


def make_new_item(email: InboundEmail, kind: str, actor, *, data: dict, request=None):
    """Save the new item the person filled in (the Save button). Returns the
    item. Records ``InboxAction(new_item)``: the email is part of the item
    from now on (a record, never deleted). Once per email: a second press of
    Save, or two people at once, never make two items."""
    from comms import inbox_staff_reply

    policy.require(actor, "inbox.act")
    if kind in NEW_KINDS:
        policy.require(actor, NEW_KINDS[kind][1])
        _refuse_own_household(actor, data.get("person") or 0, request)
    with transaction.atomic():
        inbox_staff_reply._lock(email.pk)
        return _make_new_item(email, kind, actor, data=data, request=request)


def _refuse_own_household(actor, person_id, request) -> None:
    """Said before the transaction the item is saved in: refused inside it, the
    audit's record of the refusal went with it (catch-up #499). The services
    check again."""
    from community.models import Person
    from core import conflicts
    from core.policy import roles_for

    person = Person.objects.for_user(actor).filter(pk=person_id).first()
    if person is None:
        return
    if roles_for(actor).person_id == person.pk or conflicts.shares_a_home(actor, person):
        conflicts.audit_refusal(actor, person, area="Inbox", action="new_item", request=request)
        raise InboxUIError(
            "This email is about your own home, so you can't make it into an item. "
            "Another board member will need to do it."
        )


ON_AN_ITEM = "This email is already part of an item."


def on_an_item(email: InboundEmail) -> bool:
    from comms.inbox import current_state

    return current_state(email) == InboxState.ON_THREAD


def _make_new_item(email: InboundEmail, kind: str, actor, *, data: dict, request=None):
    from comms.inbox import current_state
    from community.models import Lot, Person

    policy.require(actor, "inbox.act")
    if kind not in NEW_KINDS:
        raise InboxUIError("Choose the type of item.")
    policy.require(actor, NEW_KINDS[kind][1])
    state = current_state(email)
    if state == InboxState.JUNK_DELETED:
        raise InboxUIError("This email was deleted.")
    if state == InboxState.ON_THREAD:
        raise InboxUIError(ON_AN_ITEM)
    person = Person.objects.for_user(actor).filter(pk=data.get("person") or 0).first()
    if person is None:
        raise InboxUIError("Choose the person this is for.")
    from comms.inbox_receive import may_write_as

    # In the person's name only when the email is confirmed to be theirs (the
    # portal's own match, and checked by the mail server or from an address
    # already known for them). Otherwise only as an item filed by staff,
    # marked as such, after the same confirmation as "Confirm and add".
    staff_filed = not may_write_as(email, person)
    if staff_filed and str(data.get("confirmed") or "") != "1":
        raise InboxUIError(
            "This person is not confirmed as the sender. Check the box to file it as staff "
            "(marked as filed by staff, not as their own words), or link and save their "
            "address first."
        )
    if staff_filed:
        data = {**data, "description": STAFF_FILED + (data.get("description") or "")}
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
        metadata={
            "email_id": email.pk,
            "kind": subject_kind,
            "item_id": item.pk,
            "files": files,
            "staff_filed": staff_filed,
        },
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

    name = DETAIL_URLS.get(kind) or {
        "records_request": "records_request_detail",
        # D-EMAIL-DOC: what an email's file was filed as.
        "bill": "invoice_bill",
        "document": "document_detail",
        "contract": "contract_detail",
        "vendor": "renewal_vendor",
        "policy": "renewal_policy",
        "bank_import": "bank_import_review",
    }.get(kind)
    if kind == "task":  # a board task has no page of its own (#616)
        return f"{reverse('tasks')}#task-{pk}"
    if not name or pk is None:
        return ""
    try:
        return reverse(name, args=[pk])
    except NoReverseMatch:
        return ""


# --- History of one email --------------------------------------------------------------------


PRIVATE_NOTE_KINDS = (InboxActionKind.SNOOZE, InboxActionKind.FOLLOW_UP)


def history(email: InboundEmail, viewer=None) -> list[dict]:
    """Who did what with this email, oldest first. A snooze's or reminder's
    note shows to its writer only (owner 2026-12-04, review S2); a
    take-over's note is meant to be read by everyone who sees the email."""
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
            # 0.74.0: a snooze or reminder date, and a take-over's note.
            "until": r.until,
            "note": r.note
            if r.kind not in PRIVATE_NOTE_KINDS or (viewer is not None and r.actor_id == viewer.pk)
            else "",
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
        "ai_ready": _ai_ready(),
        "blocks": list(InboxBlockedSender.objects.filter(unblocked_at__isnull=True)),
        # Tags (0.73.0): active first, then archived.
        "tags": sorted(InboxTag.objects.all(), key=lambda t: (not t.active, t.name_key)),
        "may_configure": policy.can(user, "inbox.configure"),
        "may_purge": policy.can(user, "inbox.purge"),
        "purge_min": PURGE_MONTHS_MIN,
        "purge_max": PURGE_MONTHS_MAX,
        "purge_pending": _purge_pending(user),
        # Inbox speed (0.74.0): filing rules and saved replies (board-kept).
        "rules": list(InboxFilingRule.objects.select_related("tag")),
        "rule_matches": InboxRuleMatch.choices,
        "active_tags": [t for t in InboxTag.objects.all() if t.active],
        "item_kinds": _rule_item_kinds(),
        "replies": list(InboxSavedReply.objects.all()),
    }


def _ai_ready() -> bool:
    from documents.add_document import ai_ready

    return ai_ready()


def _rule_item_kinds() -> list[tuple[str, str]]:
    from comms import inbox_filing

    return [
        (k, spec.label) for k, spec in inbox_filing.KINDS.items() if k in inbox_filing.THREAD_KINDS
    ]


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


def set_topic_reading(topic: InboxTopicAddress, *, on: bool, actor, request=None):
    """D-EMAIL-DOC: whether mail sent to this address from now on is read by
    the AI service (comms.inbox_documents). Mail already here is not."""
    policy.require(actor, "inbox.configure")
    if bool(topic.read_since) == on:
        return topic
    if on and not _ai_ready():
        raise InboxUIError(
            "Reading needs a Gemini key on a paid Google plan: confirm it on Outside service "
            "costs first."
        )
    topic.read_since = timezone.now() if on else None
    topic.save(update_fields=["read_since"])
    _audit_topic(topic, actor, request)
    return topic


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
            "read_by_ai": bool(topic.read_since),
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
        for t in InboxTopicAddress.objects.filter(active=True).exclude(kind=InboxTopicKind.BILLS)
    ]


# --- Purge originals (part 1's services; the pages are here) ---------------------------------


def request_purge(months, actor, *, request=None):
    """ "Purge originals older than X months" (part 1's ``purge_originals``:
    a fresh second factor; at High it returns a proposal a second board
    member approves; alone in initial setup mode). Returns ("done", action)
    or ("waiting", proposal)."""
    from comms import inbox

    policy.require(actor, "inbox.purge")
    action = inbox.purge_originals(months, actor, request=request)
    if getattr(action, "kind", "") == InboxActionKind.PURGE_PROPOSE:
        return "waiting", action
    return "done", action


def decide_purge(proposal: InboxAction, actor, *, request=None):
    """A second board member approves a purge proposed at High (part 1's
    ``approve_purge``: never the proposer, fresh second factor, once)."""
    from comms import inbox_receive

    policy.require(actor, "inbox.purge_approve")
    return inbox_receive.approve_purge(proposal, actor, request=request)


def _purge_pending(user) -> list[dict]:
    """Purges waiting for a second board member (``core.delayed``, open and
    not lapsed)."""
    from comms.inbox_receive import PURGE_KIND
    from core import delayed

    out = []
    for pending in delayed.open_actions(PURGE_KIND):
        with system_access("inbox purge proposals"):
            r = (
                InboxAction.objects.filter(
                    pk=pending.payload.get("proposal_id"), kind=InboxActionKind.PURGE_PROPOSE
                )
                .select_related("actor")
                .first()
            )
        if r is None:
            continue
        out.append(
            {
                "action": r,
                "months": r.months,
                "by": delayed.name(r.actor),
                "lapses": delayed.expires_at(pending),
                "may_decide": policy.can(user, "inbox.purge_approve")
                and delayed.could_agree(pending, user),
            }
        )
    return out


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        SAVE_ADDRESS_KIND,
        delayed.Handler(
            apply=_apply_save_address,
            url=_url_email,
            area="Inbox",
            agree_needs_fresh=True,
            rule_key=SAVE_ADDRESS_RULE,
            agree_permission="inbox.save_address_approve",
        ),
    )
    from comms import inbox_receive

    inbox_receive.register_delayed()
