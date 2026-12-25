"""The association inbox (0.70.0): the services the three parts share.

The contract is ``docs/claude/inbox.md``; the approved design is
``docs/claude/inbox-spec.md``. In short: the worker reads the association's
one IMAP mailbox every 2 minutes (``comms/inbox_reader.py``, part 1); an email
lands on a thread only after the three-part match (a reply code or message ID
pointing to a thread, a sender address known for that code's person, and
SPF/DKIM/DMARC confirmed by the receiving server); everything else waits in
the Inbox for the board and the manager (part 3). An email only ever adds
words to a conversation: nothing here approves, votes, pays or changes
anyone's details.

Who builds what (functions another part fills in raise NotImplementedError
until their branch is merged):

* part 1 (receiving): reply codes, the matcher, ``add_to_thread``,
  ``file_email``, ``block_sender``, ``delete_junk``, ``purge_originals``,
  the retention job, states;
* part 2 (replies on threads): ``board_name`` callers, reply addresses on
  thread emails, "Confirm and add to the thread" (calls ``add_to_thread``
  with ``confirmed=True``);
* part 3 (Inbox and history): ``link_person``, ``save_address``
  (D-INBOX-ADDRESS; ``propose_save_address`` and ``decide_save_address``
  only for proposals made before it), ``new_item_prefill``, ``communication_for``.

Logs and audit never carry an address, a subject or a text: only ids,
counts and keyed hashes (``address_hash``).
"""

from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import OuterRef, Q, Subquery

from comms.models import (
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxReplyCode,
    InboxState,
)
from core.scoping import system_access

logger = logging.getLogger(__name__)

FEATURE = "inbox"
CODE_LENGTH = 12
CODE_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"  # lower case: local parts fold
CODE_RE = re.compile(rf"^[{CODE_ALPHABET}]{{{CODE_LENGTH}}}$")
RATE_PER_HOUR = 20  # emails one sender may put on threads in an hour
KEEP_MONTHS_MIN, KEEP_MONTHS_MAX, KEEP_MONTHS_DEFAULT = 6, 84, 24
# ``core.email.mail_about`` areas of thread emails (part 2 sends them inside
# ``mail_about(thread_about(kind), pk)``), and areas whose replies are held as
# "Replies cannot vote or answer".
THREAD_ABOUT_PREFIX = "thread."
VOTE_ABOUTS = frozenset(
    {"ballot", "vote_reminder", "vote_cast", "vote", "neighbor_ack", "acknowledgement"}
)


class InboxError(ValueError):
    """A refused Inbox step; the message is safe to show."""


# --- Small helpers ---------------------------------------------------------------------------


def address_hash(address: str) -> str:
    """The keyed hash logs and audit use for an address (as outgoing mail)."""
    from comms import bounces

    return bounces.address_hash(address)


def normalize_address(address: str) -> str:
    return (address or "").strip().lower()


def board_name() -> str:
    """The name homeowners see on board replies, in the portal and in email:
    the management company's name when one is set, otherwise "The board"."""
    from community.models import CommunityProfile

    name = (CommunityProfile.get().management_company_name or "").strip()
    return name or "The board"


def feature_on(request=None) -> bool:
    from core import features

    return features.enabled(FEATURE, request)


def thread_about(kind: str) -> str:
    """The ``mail_about`` area of an email about a thread of ``kind``."""
    return f"{THREAD_ABOUT_PREFIX}{kind}"


# --- Reply codes -----------------------------------------------------------------------------


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def issue_reply_code(person, kind: str, subject_id: int) -> str:
    """The reply code for ``person`` on the thread ``(kind, subject_id)``:
    the same code every time for that person and thread, never valid for
    anyone else. Part 2 puts it in the reply address of thread emails."""
    from comms.threads import KINDS

    if kind not in KINDS:
        raise InboxError("Not a thread.")
    with system_access("inbox reply code"):
        found = InboxReplyCode.objects.filter(
            person=person, subject_kind=kind, subject_id=subject_id
        ).first()
        if found is not None:
            return found.code
        for _ in range(5):
            try:
                with transaction.atomic():
                    return InboxReplyCode.objects.create(
                        code=new_code(), person=person, subject_kind=kind, subject_id=subject_id
                    ).code
            except IntegrityError:
                found = InboxReplyCode.objects.filter(
                    person=person, subject_kind=kind, subject_id=subject_id
                ).first()
                if found is not None:  # issued at the same moment elsewhere
                    return found.code
    raise InboxError("Could not issue a reply code.")


def reply_address(person, kind: str, subject_id: int) -> str:
    """``board+<code>@domain`` for ``person`` on that thread, or "" when the
    inbox is not set up (the email then has no reply address of its own)."""
    base = configured_reply_address()
    local, at, domain = base.partition("@")
    if not (local and at and domain):
        return ""
    return f"{local}+{issue_reply_code(person, kind, subject_id)}@{domain}"


def configured_reply_address() -> str:
    """The reply address on Keys and connections (``board@...``), lower case."""
    from core import credentials

    return normalize_address(credentials.get("INBOX_REPLY_ADDRESS") or "")


def code_in(address: str) -> str:
    """The reply code in ``board+<code>@domain`` when the address is the
    reply address with a well-formed code, else ""."""
    base = configured_reply_address()
    local, _, domain = base.partition("@")
    got_local, at, got_domain = normalize_address(address).partition("@")
    if not (local and at and got_domain == domain):
        return ""
    head, plus, code = got_local.partition("+")
    if head != local or not plus or not CODE_RE.match(code):
        return ""
    return code


def code_record(code: str) -> InboxReplyCode | None:
    if not code:
        return None
    with system_access("inbox reply code lookup"):
        return InboxReplyCode.objects.filter(code=code).select_related("person").first()


# --- Who an address belongs to -----------------------------------------------------------


def known_addresses(person) -> set[str]:
    """Every address the portal knows for ``person``: the email on their
    record, on their login and on their contact methods."""
    from community.models import ContactMethod, ContactMethodKind

    found = {normalize_address(person.email)}
    user = getattr(person, "user", None)
    if user is not None:
        found.add(normalize_address(user.email))
    with system_access("inbox known addresses"):
        found.update(
            normalize_address(v)
            for v in ContactMethod.objects.filter(
                person=person, kind=ContactMethodKind.EMAIL
            ).values_list("value", flat=True)
        )
    found.discard("")
    return found


def people_for_address(address: str) -> list:
    """People whose record, login or contact methods carry ``address``
    (co-owners often share one: every match is returned). Merged records
    are left out."""
    from community.models import ContactMethod, ContactMethodKind, Person

    addr = normalize_address(address)
    if not addr or "@" not in addr:
        return []
    with system_access("inbox sender match"):
        via_method = ContactMethod.objects.filter(
            kind=ContactMethodKind.EMAIL, value__iexact=addr
        ).values("person_id")
        return list(
            Person.objects.filter(
                Q(email__iexact=addr) | Q(user__email__iexact=addr) | Q(pk__in=via_method)
            )
            .filter(merged_into__isnull=True)
            .select_related("user")
            .order_by("pk")
        )


# --- States ----------------------------------------------------------------------------------


def current_state(email: InboundEmail) -> str:
    """The email's state now: the newest action that set one, else its state
    at import."""
    with system_access("inbox state"):
        latest = (
            InboxAction.objects.filter(email=email)
            .exclude(state="")
            .order_by("-at", "-id")
            .values_list("state", flat=True)
            .first()
        )
    return latest or email.state


def with_current_state(queryset):
    """``queryset`` of InboundEmail annotated with ``current`` (its state now)."""
    newest = (
        InboxAction.objects.unscoped("inbox state annotation")
        .filter(email=OuterRef("pk"))
        .exclude(state="")
        .order_by("-at", "-id")
        .values("state")[:1]
    )
    return queryset.annotate(_acted=Subquery(newest))


def in_state(queryset, state: str):
    """InboundEmail rows whose current state is ``state``."""
    qs = with_current_state(queryset)
    return qs.filter(Q(_acted=state) | Q(_acted__isnull=True, state=state))


# --- Thread lookup ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Thread:
    kind: str
    subject_id: int


def thread_of_about(about: str) -> Thread | None:
    """The thread an outgoing email's ``about`` names (``thread.<kind>:<id>``,
    an ARC decision's request or an appeal's), else None."""
    from comms.threads import KINDS

    area, _, pk = (about or "").partition(":")
    if not pk.isdigit():
        return None
    if area.startswith(THREAD_ABOUT_PREFIX):
        kind = area[len(THREAD_ABOUT_PREFIX) :]
        return Thread(kind, int(pk)) if kind in KINDS else None
    if area in ("arc_decision", "arc_appeal_reminder"):
        from arc.models import Decision

        with system_access("inbox arc decision thread"):
            request_id = (
                Decision.objects.filter(pk=int(pk)).values_list("request_id", flat=True).first()
            )
        return Thread("arc", request_id) if request_id else None
    if area == "arc_appeal":  # the appeal notice to the board names the request itself
        return Thread("arc", int(pk))
    return None


def is_vote_about(about: str) -> bool:
    return (about or "").partition(":")[0] in VOTE_ABOUTS


# --- Actions (part 1 builds these; parts 2 and 3 call them) ----------------------------------


def _record(email, kind, actor, **fields) -> InboxAction:
    from core import policy

    return InboxAction.objects.create(
        email=email,
        kind=kind,
        actor=None if actor is policy.SYSTEM else actor,
        **fields,
    )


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
):
    """Put ``email`` on a thread as a message "by email". Built in part 1
    (``comms/inbox_receive.py`` holds the body); see docs/claude/inbox.md."""
    from comms import inbox_receive

    return inbox_receive.add_to_thread(
        email,
        actor,
        kind=kind,
        subject_id=subject_id,
        person=person,
        confirmed=confirmed,
        request=request,
        staff_note=staff_note,
        staff_only=staff_only,
    )


def file_email(email: InboundEmail, actor, *, request=None, tags=()) -> InboxAction:
    """File an email: it stays searchable and on the person's history, never
    deleted. Part 1."""
    from comms import inbox_receive

    return inbox_receive.file_email(email, actor, request=request, tags=tags)


def block_sender(value: str, actor, *, request=None):
    """Block an address or a whole domain (``@spam.example``). Refused for an
    address that belongs to a known owner, contact or vendor. Part 1."""
    from comms import inbox_receive

    return inbox_receive.block_sender(value, actor, request=request)


def unblock_sender(block, actor, *, request=None):
    """Lift a block (Community settings). Part 1."""
    from comms import inbox_receive

    return inbox_receive.unblock_sender(block, actor, request=request)


def delete_junk(email: InboundEmail, actor, *, request=None) -> InboxAction:
    """Delete junk from "Other email": hidden from the portal, its stored
    original and files removed, and the message moved to the mailbox's
    Trash by the worker. Refused for anything that is a record. Part 1."""
    from comms import inbox_receive

    return inbox_receive.delete_junk(email, actor, request=request)


def purge_originals(months: int, actor, *, request=None):
    """Purge stored originals older than ``months``: a board member with a
    fresh second factor, a second board member at High. Part 1."""
    from comms import inbox_receive

    return inbox_receive.purge_originals(months, actor, request=request)


# --- Part 3 (Inbox and history): the bodies live in comms/inbox_ui.py ------------------------


def link_person(email: InboundEmail, person, actor, *, request=None) -> InboxAction:
    """Link an email to a person (an address the portal did not know)."""
    from comms import inbox_ui

    return inbox_ui.link_person(email, person, actor, request=request)


def save_address(email: InboundEmail, person, actor, *, request=None) -> InboxAction:
    """Save the sender's address for ``person`` at once: one board member or
    the manager with a fresh check, never their own household (D-INBOX-ADDRESS)."""
    from comms import inbox_ui

    return inbox_ui.save_address(email, person, actor, request=request)


def propose_save_address(email: InboundEmail, person, actor, *, request=None) -> InboxAction:
    """Propose saving the sender's address as ``person``'s address; a second
    board member approves (``inbox.save_address_approve``)."""
    from comms import inbox_ui

    return inbox_ui.propose_save_address(email, person, actor, request=request)


def decide_save_address(proposal: InboxAction, actor, *, approve: bool, request=None):
    """Approve or refuse a proposed address (never the proposer)."""
    from comms import inbox_ui

    return inbox_ui.decide_save_address(proposal, actor, approve=approve, request=request)


def new_item_prefill(email: InboundEmail, kind: str, actor) -> dict:
    """The form values to open "Make it a new item" with; nothing is saved
    until a person presses Save."""
    from comms import inbox_ui

    return inbox_ui.new_item_prefill(email, kind, actor)


def communication_for(person, user) -> list:
    """Everything to and from ``person``, newest first (the Communication tab)."""
    from comms import inbox_ui

    return inbox_ui.communication_for(person, user)


# --- Paper ARC forms (0.71.0 part D) ---------------------------------------------------------
# arc.paper matches an emailed paper form by its printed reference; these are
# the Inbox side of that: the address the form prints, the email's released
# files, and the two actions (filed on the request; returned to the Inbox).


def paper_forms_address() -> str:
    """The address a paper ARC form asks people to email it to: the active
    ARC topic address (``arc@<domain>``) when the board listed one, else the
    reply address (``board@<domain>``); "" while the inbox is off or not set
    up (the form then gives only the return-to instructions)."""
    from comms.models import InboxTopicAddress, InboxTopicKind

    if not feature_on():
        return ""
    base = configured_reply_address()
    local, _, domain = base.partition("@")
    if not (local and domain):
        return ""
    topic = (
        InboxTopicAddress.objects.filter(active=True, kind=InboxTopicKind.ARC)
        .order_by("pk")
        .first()
    )
    return f"{topic.local_part}@{domain}" if topic is not None else base


def released_files(email: InboundEmail) -> list:
    """The email's files that passed the type check and the safety scan and
    are not quarantined (the only ones a paper form is ever filed from)."""
    from comms import inbox_receive

    with system_access("inbox paper form files"):
        files = list(email.attachments.filter(quarantined=False).order_by("pk"))
        return [a for a in files if inbox_receive.downloadable(a)]


def lost_photo(email: InboundEmail) -> bool:
    """A file in the email is missing from ``released_files`` and nobody knows
    what was on it: a photo not kept because it could not be checked, read or
    converted (D-HEIC), or a file whose safety scan gave no answer."""
    from comms import inbox_receive
    from documents import heic

    with system_access("inbox photo not kept"):
        files = list(email.attachments.all())
        return any(
            a.quarantine_reason in (*heic.NOT_KEPT, inbox_receive.OVER_LIMIT)
            if a.quarantined
            else not inbox_receive.downloadable(a)
            for a in files
        )


def file_on_arc_request(email: InboundEmail, arc_request_id: int) -> InboxAction:
    """The worker filed the email on an ARC request as a paper form waiting
    for a reviewer's check (the email leaves the Inbox; it is a record)."""
    from core import policy

    with system_access("inbox paper form filed"):
        return _record(
            email,
            InboxActionKind.ARC_PAPER,
            policy.SYSTEM,
            state=InboxState.FILED,
            subject_kind="arc",
            subject_id=arc_request_id,
        )


def file_on_amendment_ballot(email: InboundEmail, ballot_id: int) -> InboxAction:
    """The worker filed the email on an amendment ballot as a signed paper
    ballot waiting for the independent teller (the email leaves the Inbox)."""
    from core import policy

    with system_access("inbox paper ballot filed"):
        return _record(
            email,
            InboxActionKind.AMENDMENT_PAPER,
            policy.SYSTEM,
            state=InboxState.FILED,
            subject_kind="amendment_ballot",
            subject_id=ballot_id,
        )


def return_amendment_paper(email: InboundEmail, actor, ballot_id: int) -> InboxAction:
    """The teller found the email is not a ballot: back to the Inbox."""
    with system_access("inbox paper ballot returned"):
        return _record(
            email,
            InboxActionKind.AMENDMENT_PAPER_RETURNED,
            actor,
            state=InboxState.INBOX,
            subject_kind="amendment_ballot",
            subject_id=ballot_id,
        )


def return_paper_form(email: InboundEmail, actor, arc_request_id: int) -> InboxAction:
    """A reviewer found the scan is not a form for that request: back to the
    Inbox for a person to sort, like any unmatched email."""
    with system_access("inbox paper form returned"):
        return _record(
            email,
            InboxActionKind.ARC_PAPER_RETURNED,
            actor,
            state=InboxState.INBOX,
            subject_kind="arc",
            subject_id=arc_request_id,
        )
