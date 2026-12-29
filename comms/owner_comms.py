"""Owner communications: one record, one approval, every delivery channel
(owner decisions 2026-12-07: "one notice, one approval, and consistent
information through both methods"; "methodology just a delivery
mechanism"; "the writer can't approve").

The content is written once (:func:`draft`): an ``OwnerCommunication`` holds
the subject, the body, the facts it states (dates, amounts) and the notice
date. Email and paper are only delivery channels of that record, rendered
from it by :func:`email_text` and the Paper mail letter (subject and body
unchanged), so both say exactly the same thing.

Who gets what is decided per person at release, from their own choice
(``community.services.owner_notice_plan``): email under electronic-notice
consent with an address on file, otherwise a paper letter
(``papermail.who_gets_paper``: one per home and postal address). An email
that bounces (D74) gets the same communication on paper for that home
(:func:`on_bounce`).

Steps:

* **Draft** (``owner_comms.draft``: the manager or a board member, through
  the source's own page and its own checks). One live draft per source.
* **Approve** (``owner_comms.approve``: board only, the manager never
  decides). The person who drafted it may (D-ASK), unless the Approval rules
  ask for a second person; never one's own home's matter (D65, ``conflict_of_interest``), two board
  members at the High security level and one at Medium and Low (D111); in
  initial setup mode one board member with a fresh second factor completes
  it alone, recorded as approved alone (D112). No fresh check otherwise
  (D168). **Withdraw** takes back partial approvals; **Cancel** drops the
  draft before it goes out. All append-only decision rows.
* **Release**, in the transaction of the approval that completes it: the
  per-person deliveries are recorded, the paper letters are queued as one
  mailing on Paper mail and the emails go from the background worker
  (``comms.owner_communication``), and the source records its own marker
  (``Source.on_release``). Routine communications (the monthly statements)
  need no approval: :func:`release_routine`.
* **Reminders**: paper letters not marked mailed 3 days after release: the
  board is emailed on day 3, then every 3 days, at most 3 times
  (:func:`send_reminders`, daily job ``comms.tasks.owner_comm_reminders``);
  the My item stays until the letters are marked mailed or not sent. A
  meeting notice also warns once when mailing later would miss
  ``meeting.owner_notice_days`` (``Source.mail_by``).

Audit carries ids and counts only.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms.models import (
    CommunicationDecision,
    CommunicationDecisionKind,
    CommunicationDelivery,
    CommunicationKind,
    CommunicationRelease,
    CommunicationReminder,
    DeliveryChannel,
    DeliveryReason,
    Mailing,
    MailingEvent,
    MailingEventKind,
    OwnerCommunication,
    ProviderPiece,
)
from core import policy
from core.policy import SYSTEM, require
from core.scoping import system_access

APPROVE = "owner_comms.approve"
DRAFT = "owner_comms.draft"
VIEW = "owner_comms.view"
RUN = "comms.owner_communication"
MAX_REMINDERS = 3
REMIND_EVERY_DAYS = 3
DEADLINE_WARNING = 0  # CommunicationReminder.number of a meeting's notice-rule warning
ABOUT = "owner_comm"

WAITING, CANCELLED, SENT = "waiting", "cancelled", "sent"
STATE_WORDS = {
    WAITING: "waiting for the board's approval",
    CANCELLED: "canceled before sending",
    SENT: "sent",
}
# The paper letters of a sent communication.
PAPER_NONE, PAPER_OPEN, PAPER_MAILED, PAPER_NOT_SENT, PAPER_SERVICE = (
    "none",
    "open",
    "mailed",
    "not_sent",
    "service",
)
PAPER_WORDS = {
    PAPER_NONE: "no paper letters (everyone gets email)",
    PAPER_OPEN: "queued for mailing, not marked mailed yet",
    PAPER_MAILED: "mailed",
    PAPER_NOT_SENT: "marked not sent",
    PAPER_SERVICE: "with the print-and-mail service",
}


class CommunicationError(ValueError):
    """A refusal whose words are safe to show."""


class SendsNow(CommunicationError):
    """The page said the notice still waits for somebody else; this approval would send it."""


# --- Sources ------------------------------------------------------------------------------


def _none(_comm):
    return None


@dataclass(frozen=True)
class Source:
    """What one kind of communication is about. Callables take the
    communication. ``on_release(comm, release, actor, request)`` records the
    source's own marker in the release's transaction; ``mailing_defaults``
    the Paper mail kind and source ids (default: a letter); ``emails``
    False when the source sends its own emails (announcements, statements);
    ``mail_by`` the last day the paper may be mailed (a meeting's notice
    rule); ``deadline_words`` what missing it means; ``email_link`` a
    portal address the email adds under the text (an announcement's page),
    or "" for none; ``over`` why nobody needs it any more (its meeting was
    canceled), a sentence without its period, or "" (D-NOTICE-OVER)."""

    label: str
    title: Callable[[OwnerCommunication], str]
    url: Callable[[OwnerCommunication], str]
    on_release: Callable | None = None
    mailing_defaults: Callable | None = None
    emails: bool = True
    mail_by: Callable = _none
    deadline_words: str = ""
    email_link: Callable | None = None
    over: Callable | None = None


_SOURCES: dict[str, Source] = {}


def register(kind: str, source: Source) -> None:
    _SOURCES[kind] = source


def source_of(comm: OwnerCommunication) -> Source | None:
    return _SOURCES.get(comm.kind)


def title(comm: OwnerCommunication) -> str:
    src = source_of(comm)
    if src is None:
        return comm.subject
    try:
        return src.title(comm)
    except Exception:  # the source record is gone or unreadable: the subject
        return comm.subject


def source_url(comm: OwnerCommunication) -> str:
    src = source_of(comm)
    if src is None:
        return ""
    try:
        return src.url(comm) or ""
    except Exception:
        return ""


# --- Wording: one source for both channels ------------------------------------------------


def clean(subject: str, body: str) -> tuple[str, str]:
    """The text as both channels carry it: the community's terms applied,
    one subject line, and a body that fits one Paper mail letter (the email
    says no more than the letter)."""
    from comms import papermail

    try:
        return papermail.as_kept(subject, body)
    except papermail.PaperMailError as exc:
        raise CommunicationError(str(exc)) from exc


def email_text(comm: OwnerCommunication) -> tuple[str, str]:
    """The email: the site's short name before the subject, the body
    unchanged (the letter's text), the source's portal link if it has one,
    the site's name as the signature."""
    from core.site_name import short_name

    body = comm.body
    if (attachment := attachment_of(comm)) is not None:
        from documents import mail_attachments

        body += f"\n\n{mail_attachments.line(attachment)}"
    src = source_of(comm)
    link = ""
    # A pre-launch send: owners can't sign in yet, so no portal link.
    if src is not None and src.email_link is not None and not is_prelaunch(comm):
        try:
            link = src.email_link(comm) or ""
        except Exception:  # the source record is unreadable: the text alone
            link = ""
    if link:
        body += f"\n\nRead it online (sign in first): {link}"
    return f"[{short_name()}] {comm.subject}", f"{body}\n\n-- \n{settings.SITE_NAME}"


def attachment_of(comm: OwnerCommunication):
    """The uploaded PDF that goes with it by email and on paper (D-MAIL-ATTACH), or None."""
    from documents import mail_attachments

    pk = (comm.options or {}).get("attachment")
    if not pk:
        return None
    found = mail_attachments.get(pk)
    if found is None:  # never a notice without what it says is attached
        raise CommunicationError("This notice's attachment can't be found.")
    return found


def letter_text(comm: OwnerCommunication) -> tuple[str, str]:
    """The paper letter's subject (after "RE:") and body: the same text."""
    return comm.subject, comm.body


def letter_pdf(comm: OwnerCommunication) -> bytes:
    """The letter's content as a PDF to download from the portal (an
    announcement's page, owner 2026-12-07): the letterhead, the date it went
    out, the same subject and text as the paper letter and the signature;
    no recipient, so no owner's name or address is on it."""
    from core import pdf

    subject, body = letter_text(comm)
    st = status(comm)
    on = st.released_on or timezone.localdate(comm.drafted_at)
    parts = pdf.letter_opening(recipient=None, date=on, subject=pdf.plain(subject))
    parts += pdf.paragraphs(pdf.plain(body))
    attachment = attachment_of(comm)
    if attachment is None:
        parts += [("space", ""), *pdf.letter_closing()]
        return pdf.render(parts, title=subject)
    from documents import mail_attachments

    parts += pdf.paragraphs(pdf.plain(mail_attachments.line(attachment)))
    parts += [("space", ""), *pdf.letter_closing()]
    return mail_attachments.behind(pdf.render(parts, title=subject), attachment)


# --- Drafting -----------------------------------------------------------------------------


def _live(kind: str, source_id, source_key: str) -> OwnerCommunication | None:
    """The latest communication of this source that is not cancelled."""
    for comm in _of_source(kind, source_id, source_key):
        if status(comm).state != CANCELLED:
            return comm
    return None


def _of_source(kind: str, source_id, source_key: str = "") -> list[OwnerCommunication]:
    with system_access("owner communications"):
        return list(
            OwnerCommunication.objects.filter(
                kind=kind, source_id=source_id, source_key=source_key
            ).order_by("-drafted_at", "-id")
        )


def latest(kind: str, source_id=None, source_key: str = "") -> OwnerCommunication | None:
    found = _of_source(kind, source_id, source_key)
    return found[0] if found else None


def draft(
    *,
    kind: str,
    subject: str,
    body: str,
    actor,
    source_id: int | None = None,
    source_key: str = "",
    facts: dict | None = None,
    options: dict | None = None,
    notice_date: datetime.date | None = None,
    matter_lot_ids=(),
    approval_required: bool = True,
    again: bool = False,
    request=None,
) -> OwnerCommunication:
    """Write the communication once, for the board's approval. The source
    checked its own rules first. One live communication per source: a
    second draft is refused while one waits, and after one was sent unless
    ``again`` (a source that may notify again, e.g. a revised proposed
    budget); a new draft names the one it replaces."""
    from core import locks

    if actor is not SYSTEM:
        require(actor, DRAFT)
    if kind not in _SOURCES:
        raise CommunicationError(f"Unknown type of communication: {kind}.")
    subject, body = clean(subject, body)
    with transaction.atomic():
        locks.lock(OwnerCommunication, f"{kind}:{source_id}:{source_key}")
        live = _live(kind, source_id, source_key)
        if live is not None:
            if status(live).state == WAITING:
                raise CommunicationError(
                    "This notice is already drafted and waiting for the board's approval."
                )
            if not again:
                raise CommunicationError("This notice was already sent.")
        before = latest(kind, source_id, source_key)
        comm = OwnerCommunication.objects.create(
            kind=kind,
            source_id=source_id,
            source_key=source_key,
            subject=subject,
            body=body,
            facts=facts or {},
            options=options or {},
            notice_date=notice_date or timezone.localdate(),
            approval_required=approval_required,
            matter_lot_ids=sorted({int(x) for x in matter_lot_ids or ()}),
            replaces=before,
            drafted_by=None if actor is SYSTEM else actor,
        )
        record_event(
            "owner_comm.drafted",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=comm,
            metadata={
                "communication_id": comm.pk,
                "kind": kind,
                "approval_required": approval_required,
                **({"replaces": before.pk} if before else {}),
            },
        )
    return comm


# --- Reading ------------------------------------------------------------------------------


@dataclass
class Status:
    comm: OwnerCommunication
    state: str
    need: int
    approvers: set[int]
    decision: CommunicationDecision | None  # the approval that completed it
    release: CommunicationRelease | None
    paper: str = PAPER_NONE
    reminders: int = 0  # numbered reminders sent (1-3)
    warned: bool = False  # a meeting's notice-rule warning sent

    @property
    def words(self) -> str:
        return STATE_WORDS[self.state]

    @property
    def paper_words(self) -> str:
        return PAPER_WORDS[self.paper]

    @property
    def released_on(self) -> datetime.date | None:
        return timezone.localdate(self.release.released_at) if self.release else None

    @property
    def paper_waiting(self) -> bool:
        return self.state == SENT and self.paper == PAPER_OPEN

    @cached_property
    def over(self) -> str:
        return over(self.comm)

    @property
    def mail_by(self) -> datetime.date | None:
        """Day 3 after release: the first reminder; earlier when the
        source's own deadline is earlier (a meeting's notice rule)."""
        on = self.released_on
        if on is None:
            return None
        due = on + datetime.timedelta(days=REMIND_EVERY_DAYS)
        deadline = deadline_of(self.comm)
        return min(due, deadline) if deadline else due

    @property
    def next_reminder_on(self) -> datetime.date | None:
        on = self.released_on
        if on is None or not self.paper_waiting or self.reminders >= MAX_REMINDERS:
            return None
        return on + datetime.timedelta(days=REMIND_EVERY_DAYS * (self.reminders + 1))


def deadline_of(comm: OwnerCommunication) -> datetime.date | None:
    src = source_of(comm)
    if src is None:
        return None
    try:
        return src.mail_by(comm)
    except Exception:
        return None


def release_of(comm: OwnerCommunication) -> CommunicationRelease | None:
    with system_access("owner communication release"):
        return CommunicationRelease.objects.filter(communication=comm).first()


def paper_state(mailing_id: int | None) -> str:
    if mailing_id is None:
        return PAPER_NONE
    from comms import print_mail, service_send

    with system_access("owner communication mailing"):
        closing = MailingEvent.objects.filter(mailing_id=mailing_id).first()
        mailing = Mailing.objects.get(pk=mailing_id)
    if closing is not None:
        return PAPER_MAILED if closing.kind == MailingEventKind.MAILED else PAPER_NOT_SENT
    if print_mail.provider_mailing(mailing) is not None or service_send.pending(mailing):
        return PAPER_SERVICE
    return PAPER_OPEN


RULE = "owner_comms.approve"  # a legal notice's approval rule (D181, core.approval_rules)
# D-SIMPLER (owner 2026-12-25): an announcement has its own, where one board
# member, its writer included, sends it by default.
ANNOUNCEMENT_RULE = "owner_comms.announcement"
# A pre-launch send (D-PRELAUNCH): its own row, always with a fresh check.
PRELAUNCH_RULE = "owner_comms.prelaunch"


# --- Pre-launch sends (D-PRELAUNCH) --------------------------------------------------------
# Owner 2026-12-18: "can we build a prelaunch mode that would allow the board
# to operate, send pre-launch comms by email, but hold everything else?";
# "it has to be a nuclear button though - 2 approvals before anything goes
# out ... so no one sends something by mistake". While the pre-launch message
# hold is on (D173), a board-approved announcement may be drafted as a
# pre-launch send. Owner 2026-12-25 (D-ASK): "Anything that is a communication
# doesn't need a second approval", so by default the board member who wrote it
# sends it, with a fresh passkey or authenticator check and the typed SEND
# (core.send_confirm) against a slip; the board can ask for one or two others on
# Approval rules. No setup-mode or sole-board-member shortcut applies.
# Released, only that communication passes the hold: its emails to the owners'
# addresses on file (owner's card 2026-12-18: "Everyone with an email on
# file"; paper only for owners with none) and its paper mailing through the
# print-and-mail service. Everything else stays held.


def is_prelaunch(comm: OwnerCommunication) -> bool:
    return bool((comm.options or {}).get("prelaunch"))


def rule_of(comm: OwnerCommunication) -> str:
    """The approval rule this send follows."""
    if is_prelaunch(comm):
        return PRELAUNCH_RULE
    return ANNOUNCEMENT_RULE if comm.kind == CommunicationKind.ANNOUNCEMENT else RULE


def sending_cost(comm: OwnerCommunication) -> dict:
    """What sending this notice now would mail and cost, shown before it
    goes out: people by email, letters, pages in each and, when the chosen
    mail service has a price, the estimated total in cents (else None)."""
    from comms import papermail, print_mail

    plan, _one_owner, _citation = _release_plan(is_prelaunch(comm))
    groups = _paper_groups(plan, is_prelaunch(comm))
    out = {
        "homes": len({lot for row in plan for lot in row["lot_ids"]}),
        "email": sum(1 for row in plan if row["channel"] == "email"),
        "letters": len(groups),
        "pages": 0,
        "cents": None,
        "service": "",
    }
    if not groups:
        return out
    subject, body = letter_text(comm)
    try:
        # Every letter has the same words, so one is laid out to count its pages.
        _data, out["pages"] = papermail.preview_pdf(
            actor=SYSTEM,
            defaults=_mailing_defaults(comm),
            subject=subject,
            body=body,
            everyone=False,
            lot_id=None,
            groups=groups[:1],
            attachment=attachment_of(comm),
        )
    except papermail.PaperMailError:
        return out  # an address to fix: said when it is sent
    if print_mail.service_ready()[0] and print_mail.provider() != print_mail.SELF:
        each = print_mail.price(
            out["pages"],
            ProviderPiece.REGULAR,
            receipt=False,
            address_page=print_mail.adds_page(),
        )
        out["cents"], out["service"] = each * len(groups), print_mail.provider_name()
    return out


def prelaunch_plan() -> list[dict]:
    """``owner_notice_plan`` with every owner who has an email address on
    file moved to email (reason ``on_file``); paper only for the rest."""
    from comms.bounces import Blocked
    from community.models import Person
    from community.services import notice_emails, owner_notice_plan

    plan = owner_notice_plan()
    waiting = [row["person_id"] for row in plan if row["channel"] == "paper"]
    blocked = Blocked()  # a letter stays a letter when none of their addresses accepts mail
    with system_access("pre-launch send recipients"):
        people = {p.pk: p for p in Person.objects.filter(pk__in=waiting).select_related("user")}
    out = []
    for row in plan:
        person = people.get(row["person_id"])
        if row["channel"] == "paper" and person is not None:
            first = (person.user.email if person.user_id else "") or person.email or ""
            emails = [
                e
                for e in dict.fromkeys([first, *notice_emails(person)])
                if e and not blocked(person.pk, e)
            ]
            if emails:
                row = {**row, "emails": emails, "channel": "email", "reason": "on_file"}
        out.append(row)
    return out


def _released_prelaunch(comm_id: int) -> OwnerCommunication | None:
    with system_access("pre-launch send"):
        comm = OwnerCommunication.objects.filter(pk=comm_id).first()
    if comm is None or not is_prelaunch(comm) or release_of(comm) is None:
        return None
    return comm


def prelaunch_addresses(about: str) -> set[str]:
    """The addresses a released pre-launch send's emails may reach past the
    hold (lower case): its email recipients' addresses, nothing else.
    ``about`` is the email's tag (``core.email.mail_about``)."""
    prefix = f"{ABOUT}:"
    if not about.startswith(prefix) or not about[len(prefix) :].isdigit():
        return set()
    from core import request_cache

    def read():
        comm = _released_prelaunch(int(about[len(prefix) :]))
        if comm is None:
            return set()
        people = set(email_people(comm))
        return {
            e.strip().lower()
            for row in prelaunch_plan()
            if row["person_id"] in people
            for e in row["emails"]
        }

    return request_cache.remember(f"owner_comms.prelaunch:{about}", read)


def prelaunch_mailing(mailing_id) -> bool:
    """The paper mailing of a released pre-launch send (it may go through
    the print-and-mail service while the hold is on)."""
    if not mailing_id:
        return False
    with system_access("pre-launch send"):
        release = CommunicationRelease.objects.filter(mailing_id=mailing_id).first()
        # Also the letter made afterwards for an owner whose email of that send
        # bounced or was refused (``_paper_copy``): the same approved send (C6).
        copies = set(
            CommunicationDelivery.objects.filter(
                mailing_id=mailing_id, channel=DeliveryChannel.PAPER
            ).values_list("communication_id", flat=True)
        )
    if release is not None:
        copies.add(release.communication_id)
    return any(_released_prelaunch(comm_id) is not None for comm_id in sorted(copies))


def prelaunch_preview() -> dict:
    """What a pre-launch send would do now, by count (shown before approving)."""
    plan = prelaunch_plan()
    email = sum(1 for row in plan if row["channel"] == "email")
    paper = sum(1 for row in plan if row["channel"] == "paper")
    return {"email": email, "paper": paper}


def status(comm: OwnerCommunication) -> Status:
    from core import approval_rules

    prelaunch = is_prelaunch(comm)
    need = approval_rules.approvals_needed(rule_of(comm))
    with system_access("owner communication"):
        decisions = list(
            CommunicationDecision.objects.filter(communication=comm).order_by("decided_at", "id")
        )
        reminders = list(
            CommunicationReminder.objects.filter(communication=comm).values_list(
                "number", flat=True
            )
        )
    release = release_of(comm)
    approvers: set[int] = set()
    completed = None
    cancelled = False
    for d in decisions:
        if d.kind == CommunicationDecisionKind.CANCEL:
            cancelled = True
        elif d.kind == CommunicationDecisionKind.WITHDRAW:
            approvers, completed = set(), None
        else:
            approvers.add(d.decided_by_id)
            # A pre-launch send has no setup-mode fallback (D-PRELAUNCH).
            if completed is None and ((d.alone and not prelaunch) or len(approvers) >= need):
                completed = d
    if release is not None:
        state = SENT
    elif cancelled:
        state = CANCELLED
    else:
        state = WAITING
    return Status(
        comm,
        state,
        need,
        approvers,
        completed,
        release,
        paper_state(release.mailing_id) if release else PAPER_NONE,
        sum(1 for n in reminders if n >= 1),
        DEADLINE_WARNING in reminders,
    )


def for_mailing(mailing) -> OwnerCommunication | None:
    """The communication whose paper letters ``mailing`` carries (its
    release, or a paper copy after a bounce)."""
    with system_access("owner communication"):
        release = CommunicationRelease.objects.filter(mailing=mailing).first()
        if release is not None:
            return OwnerCommunication.objects.get(pk=release.communication_id)
        row = CommunicationDelivery.objects.filter(mailing=mailing).first()
        return OwnerCommunication.objects.get(pk=row.communication_id) if row else None


# --- Approving ----------------------------------------------------------------------------


def _alone_needed(st: Status, actor) -> bool:
    """Whether this approval completes only through setup mode's one person:
    the actor drafted it, approved already, or the level needs more
    approvals than this one makes."""
    from core import approval_rules

    return (
        (st.comm.drafted_by_id == actor.pk and approval_rules.needs_second(rule_of(st.comm)))
        or (actor.pk in st.approvers and len(st.approvers) < st.need)
        or len(st.approvers | {actor.pk}) < st.need
    )


def this_one_sends(st: Status, actor) -> bool:
    """Whether ``actor``'s approval would send it at once, for the page's question: the last
    one needed, or one person finishing alone (setup mode, a sole board member, the wait)."""
    from core import approval_rules

    if len(st.approvers | {actor.pk}) >= st.need:
        return True
    return not is_prelaunch(st.comm) and approval_rules.could_fall_back(
        rule_of(st.comm), actor, started_at=st.comm.drafted_at
    )


def who_approves(rule: str = RULE) -> str:
    """Who has to approve an owner notice under today's approval rule, as the pages and messages
    say it: "another board member approves", "two other board members approve" (issue 698: they
    said one while the High level asks for two)."""
    from core import approval_rules

    need = approval_rules.approvals_needed(rule)
    if not approval_rules.needs_second(rule):
        return "a board member (the one who wrote it too) sends"
    if need < 2:
        return "another board member approves"
    count = {2: "two", 3: "three", 4: "four"}.get(need, str(need))
    return f"{count} other board members approve"


def approvers_line(rule: str = RULE) -> str:
    """As a sentence: "Two other board members approve it"."""
    words = who_approves(rule)
    return f"{words[0].upper()}{words[1:]} it"


def approval_refusal(
    comm: OwnerCommunication, actor, request=None, *, shown: bool = False
) -> str | None:
    """Why ``actor`` may not approve now, or None. ``shown``: for the page,
    where somebody who only lacks the fresh check still gets the button."""
    from core import approval_rules, conflicts

    if not policy.can(actor, APPROVE):
        return "Only board members approve owner notices; the manager drafts and prints them."
    st = status(comm)
    if st.state != WAITING:
        return f"This notice is {st.words}."
    if conflicts.own_matter(actor, comm):
        return conflicts.NOTE
    if is_prelaunch(comm):
        # D-PRELAUNCH: only while the hold is on, and no fallback.
        from comms import mailhold

        if not mailhold.active():
            # 0.139.0 review BUG-002: with mail open it would skip owners' notice choices.
            return (
                "The pre-launch message hold is off, so this pre-launch send can't go out; "
                "send it as a usual announcement."
            )
        if comm.drafted_by_id == actor.pk and approval_rules.needs_second(PRELAUNCH_RULE):
            return f"You drafted this pre-launch send; {who_approves(PRELAUNCH_RULE)} it."
        if actor.pk in st.approvers and len(st.approvers) < st.need:
            return (
                "You have approved this pre-launch send; a different board member approves it too."
            )
        return None
    rule = rule_of(comm)
    alone = (
        approval_rules.could_fall_back(rule, actor, started_at=comm.drafted_at)
        if shown
        else approval_rules.fallback(rule, actor, request, started_at=comm.drafted_at)
    )
    if comm.drafted_by_id == actor.pk and approval_rules.needs_second(rule) and not alone:
        return approval_rules.refusal(rule, f"You drafted this notice; {who_approves(rule)} it.")
    # Fewer approvals are needed than when they gave theirs: they may finish it.
    if actor.pk in st.approvers and len(st.approvers) < st.need and not alone:
        return approval_rules.refusal(
            rule,
            "You have approved this notice; a different board member gives the second approval.",
        )
    return None


def check_first(comm: OwnerCommunication, actor, request) -> bool:
    """Whether ``actor`` could send it alone (setup mode, the only board member) but for a
    recent passkey or authenticator check: asked for before anything is recorded."""
    from core import approval_rules

    st = status(comm)
    if st.state != WAITING or not policy.can(actor, APPROVE) or not _alone_needed(st, actor):
        return False
    rule = rule_of(comm)
    return approval_rules.could_fall_back(
        rule, actor, started_at=comm.drafted_at
    ) and not approval_rules.fallback(rule, actor, request, started_at=comm.drafted_at)


def approve(
    comm: OwnerCommunication, *, actor, note: str = "", waits: bool = False, request=None
) -> Status:
    """A board member approves. Once the security level's number of board
    members approved (or one alone in setup mode), it goes out at once:
    :func:`_release`, in the same transaction. ``waits``: the page said another
    approval is still needed, so nothing may go out on this one (D-ASK): when it
    would, nothing is recorded and ``SendsNow`` asks them to read the page again."""
    from core import approval_rules, conflicts, locks

    before = status(comm)
    require(
        actor, APPROVE, matter=comm, second=bool(before.approvers - {actor.pk}), request=request
    )
    conflicts.refuse(
        actor,
        comm,
        area="owner notices",
        action="approve",
        request=request,
        error=CommunicationError,
    )
    rule = rule_of(comm)
    prelaunch = is_prelaunch(comm)
    if prelaunch:
        # D-PRELAUNCH: every approval with a fresh passkey or authenticator
        # check, whatever the approval rules say.
        from core import fresh_mfa

        fresh_mfa.require(request, error=CommunicationError)
    else:
        # Its approval rule's fresh check (D181; off unless the board sets it).
        approval_rules.require_fresh(rule, request, error=CommunicationError)
    with transaction.atomic():
        locks.lock(OwnerCommunication, comm.pk)
        problem = approval_refusal(comm, actor, request)
        if problem:
            raise CommunicationError(problem)
        st = status(comm)
        alone = (
            not prelaunch  # no fallback (D-PRELAUNCH)
            and _alone_needed(st, actor)
            and approval_rules.fallback(rule, actor, request, started_at=comm.drafted_at)
        )
        # The row set to one board member: its drafter approves alone, with
        # a fresh check, recorded by name and emailed (B4).
        by_rule = approval_rules.starter_alone(
            rule,
            actor,
            request,
            is_starter=comm.drafted_by_id == actor.pk and not alone,
            started_at=comm.drafted_at,
            error=CommunicationError,
            words="You drafted this notice; another board member approves it.",
        )
        CommunicationDecision.objects.create(
            communication=comm,
            kind=CommunicationDecisionKind.APPROVE,
            note=(note or "").strip()[:500],
            alone=bool(alone),
            decided_by=actor,
        )
        after = status(comm)
        complete = after.decision is not None
        if waits and complete:  # decided under the lock: undoes the approval above
            raise SendsNow(
                "No other approval is needed since you opened this page, so yours sends it now. "
                "Read who gets it, then approve and send it."
            )
        record_event(
            "owner_comm.approved",
            actor=actor,
            request=request,
            target=comm,
            metadata={
                "communication_id": comm.pk,
                "kind": comm.kind,
                "have": len(after.approvers),
                "need": after.need,
                "complete": complete,
                "alone": bool(alone),
                "prelaunch": prelaunch,
            },
        )
        if alone:
            approval_rules.record_alone(rule, actor, request, APPROVE, comm, basis=alone)
        elif by_rule and complete:
            approval_rules.record_alone(rule, actor, request, APPROVE, comm, basis=by_rule)
        if complete:
            _release(comm, actor=actor, request=request)
    return status(comm)


def withdraw(comm: OwnerCommunication, *, actor, note: str, request=None) -> Status:
    """Take back the approvals so far (before it goes out): a new row."""
    from core import conflicts, locks

    require(actor, APPROVE, matter=comm, request=request)
    conflicts.refuse(
        actor,
        comm,
        area="owner notices",
        action="withdraw",
        request=request,
        error=CommunicationError,
    )
    note = (note or "").strip()
    if not note:
        raise CommunicationError("Say why the approval is withdrawn.")
    with transaction.atomic():
        locks.lock(OwnerCommunication, comm.pk)
        st = status(comm)
        if st.state != WAITING or not st.approvers:
            raise CommunicationError(
                f"This notice is {st.words}."
                if st.state != WAITING
                else "There is no approval to withdraw."
            )
        CommunicationDecision.objects.create(
            communication=comm,
            kind=CommunicationDecisionKind.WITHDRAW,
            note=note[:500],
            decided_by=actor,
        )
        record_event(
            "owner_comm.withdrawn",
            actor=actor,
            request=request,
            target=comm,
            metadata={"communication_id": comm.pk},
        )
    return status(comm)


def cancel(comm: OwnerCommunication, *, actor, note: str, request=None) -> Status:
    """Drop a draft before it goes out (the drafter or a board member; the
    source may then draft it again): a new row."""
    from core import locks

    require(actor, DRAFT)
    if comm.drafted_by_id != actor.pk and not policy.can(actor, APPROVE):
        raise CommunicationError(
            "The board member or manager who drafted it, or a board member, cancels it."
        )
    note = (note or "").strip()
    if not note:
        raise CommunicationError("Say why the notice is canceled.")
    with transaction.atomic():
        locks.lock(OwnerCommunication, comm.pk)
        st = status(comm)
        if st.state != WAITING:
            raise CommunicationError(f"This notice is {st.words}.")
        CommunicationDecision.objects.create(
            communication=comm,
            kind=CommunicationDecisionKind.CANCEL,
            note=note[:500],
            decided_by=actor,
        )
        record_event(
            "owner_comm.cancelled",
            actor=actor,
            request=request,
            target=comm,
            metadata={"communication_id": comm.pk},
        )
    return status(comm)


# --- Releasing ----------------------------------------------------------------------------


def _mailing_defaults(comm: OwnerCommunication) -> dict:
    from comms import papermail

    src = source_of(comm)
    if src is not None and src.mailing_defaults is not None:
        return src.mailing_defaults(comm)
    return papermail.source_defaults()


ONE_OWNER_RULE = "notices.one_owner_by_email_is_enough"


def one_owner_rule() -> tuple[bool, str]:
    """(on, citation) of the rule "a notice emailed to one owner of a home
    counts for every owner of that home" (owner 2026-12-07; off by default)."""
    from community.rules import rule_with_citation

    value, citation = rule_with_citation(ONE_OWNER_RULE)
    return bool(value), citation or ""


def emailed_homes(plan) -> set[int]:
    """The homes where at least one current owner gets it by email."""
    return {lot_id for row in plan if row["channel"] == "email" for lot_id in row["lot_ids"]}


def _covered(plan) -> list[dict]:
    """The plan with the rule applied: an owner who would get paper for a
    home that another owner gets by email gets no letter for that home
    (``channel`` "none", reason ONE_OWNER); their other homes are as before."""
    homes = emailed_homes(plan)
    out = []
    for row in plan:
        if row["channel"] != "paper":
            out.append(row)
            continue
        covered = [lot_id for lot_id in row["lot_ids"] if lot_id in homes]
        rest = [lot_id for lot_id in row["lot_ids"] if lot_id not in homes]
        if rest:
            out.append({**row, "lot_ids": rest})
        if covered:
            out.append(
                {**row, "lot_ids": covered, "channel": "none", "reason": DeliveryReason.ONE_OWNER}
            )
    return out


def _paper_only_for_plan(groups: list[dict], plan: list[dict]) -> list[dict]:
    """A pre-launch send's letters go only to the people its plan leaves on
    paper (no email address on file); the owners it moved to email get no
    letter as well (0.139.0 review BUG-001)."""
    from community.services import _names

    on_paper = {
        (lot_id, row["person_id"])
        for row in plan
        if row["channel"] == "paper"
        for lot_id in row["lot_ids"]
    }
    out = []
    for g in groups:
        keep = [
            (pid, name)
            for pid, name in zip(g["people"], g["names"], strict=True)
            if (g["lot"].pk, pid) in on_paper
        ]
        if not keep:
            continue
        names = [name for _pid, name in keep]
        out.append(
            {**g, "people": [pid for pid, _n in keep], "names": names, "owner_names": _names(names)}
        )
    return out


def _release_plan(prelaunch: bool) -> tuple[list[dict], bool, str]:
    """(who gets it how, whether the one-owner rule applied, its citation)
    for a notice released now."""
    from community.services import owner_notice_plan

    plan = prelaunch_plan() if prelaunch else owner_notice_plan()
    one_owner, citation = one_owner_rule()
    return (_covered(plan) if one_owner else plan), one_owner, citation


def _paper_groups(plan: list[dict], prelaunch: bool) -> list[dict]:
    """The paper letters of a release with this plan, one per group."""
    from comms import papermail

    covered = {lot_id for row in plan if row["channel"] == "none" for lot_id in row["lot_ids"]}
    groups = papermail.who_gets_paper()
    if covered:
        groups = [g for g in groups if g["lot"].pk not in covered]
    if prelaunch:
        groups = _paper_only_for_plan(groups, plan)
    return groups


def preview_letters(
    *,
    actor,
    subject: str,
    body: str,
    prelaunch: bool = False,
    defaults: dict | None = None,
    attachment=None,
) -> bytes:
    """The PDF of the paper letters a notice with this text would send if it
    were released now: the same homes, layout and words as the mailing the
    release makes. Nothing is recorded or sent. Board and manager."""
    from comms import papermail

    require(actor, "mail.print")
    plan, _one_owner, _citation = _release_plan(prelaunch)
    try:
        data, _pages = papermail.preview_pdf(
            actor=actor,
            defaults=defaults or papermail.source_defaults(),
            subject=subject,
            body=body,
            everyone=False,
            lot_id=None,
            groups=_paper_groups(plan, prelaunch),
            attachment=attachment,
        )
    except papermail.PaperMailError as exc:
        raise CommunicationError(str(exc)) from exc
    return data


def _release(
    comm, *, actor, request=None, mailing=None, paper: bool = True, plan=None, standing=None
) -> CommunicationRelease:
    """Record who gets it how, queue the paper letters as one mailing and the
    emails on the worker, and let the source record its marker. Inside the
    caller's transaction. ``mailing``: a paper batch the source made itself
    (the monthly statements); ``paper`` False: no letters here; ``plan``:
    who gets it how when the source decides that itself (rows as
    ``owner_notice_plan`` gives them; statements follow each owner's
    statement choice, not notice consent); ``standing``: the board's standing
    approval it goes out under when no person released it."""
    from comms import papermail

    if release_of(comm) is not None:
        raise CommunicationError("This notice was already sent.")
    # Owner 2026-12-07: a home another owner gets by email needs no letter
    # when the board's rule says one owner by email is enough.
    if plan is None:
        plan, one_owner, citation = _release_plan(is_prelaunch(comm))
    else:
        one_owner, citation = one_owner_rule()
        if one_owner:
            plan = _covered(plan)
    who = SYSTEM if actor is None or actor is SYSTEM else actor
    if mailing is None and paper:
        groups = _paper_groups(plan, is_prelaunch(comm))
        if groups:
            subject, body = letter_text(comm)
            try:
                mailing = papermail.create_mailing(
                    actor=who,
                    defaults=_mailing_defaults(comm),
                    subject=subject,
                    body=body,
                    groups=groups,
                    request=request,
                    attachment=attachment_of(comm),
                )
            except papermail.PaperMailError as exc:
                raise CommunicationError(f"The paper letters could not be prepared: {exc}") from exc
    in_mailing = set()
    if mailing is not None:
        for g in mailing.groups or []:
            for person_id in g.get("people", []):
                in_mailing.add((int(g["lot"]), int(person_id)))
    rows = []
    email_people = paper_people = addresses = 0
    paper_ids: set[int] = set()
    for row in plan:
        if row["channel"] == "email":
            email_people += 1
            addresses += len(row["emails"])
        elif row["channel"] == "paper":
            paper_ids.add(row["person_id"])
        for lot_id in row["lot_ids"]:
            paper_row = row["channel"] == "paper"
            channel = {
                "email": DeliveryChannel.EMAIL,
                "paper": DeliveryChannel.PAPER,
                "none": DeliveryChannel.NONE,
            }[row["channel"]]
            rows.append(
                CommunicationDelivery(
                    communication=comm,
                    lot_id=lot_id,
                    person_id=row["person_id"],
                    channel=channel,
                    reason=row["reason"],
                    mailing=mailing
                    if paper_row and (lot_id, row["person_id"]) in in_mailing
                    else None,
                )
            )
    paper_people = len(paper_ids)
    release = CommunicationRelease.objects.create(
        communication=comm,
        released_by=None if who is SYSTEM else who,
        standing=standing,
        email_people=email_people,
        email_addresses=addresses,
        paper_people=paper_people,
        paper_letters=mailing.letters_count if mailing is not None else 0,
        mailing=mailing,
        one_owner_rule=one_owner,
        one_owner_citation=citation[:300] if one_owner else "",
    )
    CommunicationDelivery.objects.bulk_create(rows)
    src = source_of(comm)
    if src is not None and src.emails and email_people and (who is not SYSTEM or standing):
        from core import background

        background.start(
            RUN,
            actor=None if who is SYSTEM else who,
            key=str(comm.pk),
            params={"communication_id": comm.pk},
            page=reverse("owner_communication", args=[comm.pk]),
        )
    if src is not None and src.on_release is not None:
        src.on_release(comm, release, who, request)
    record_event(
        "owner_comm.released",
        actor=None if who is SYSTEM else who,
        request=request,
        target=comm,
        metadata={
            "communication_id": comm.pk,
            "kind": comm.kind,
            "email_people": email_people,
            "email_addresses": addresses,
            "paper_people": paper_people,
            "paper_letters": release.paper_letters,
            "mailing_id": mailing.pk if mailing is not None else 0,
            "prelaunch": is_prelaunch(comm),
        },
    )
    if is_prelaunch(comm):
        from community.tasks import notify_board

        transaction.on_commit(lambda: notify_board.defer(kind="prelaunch_sent"))
    return release


def release_routine(
    comm: OwnerCommunication, *, mailing=None, paper: bool = True, plan=None, request=None
):
    """Send a communication that needs no approval (``approval_required``
    False: routine, its amounts from the books, e.g. the monthly
    statements), as the system. Once."""
    from core import locks

    if comm.approval_required:
        raise CommunicationError("This notice needs the board's approval.")
    with transaction.atomic():
        locks.lock(OwnerCommunication, comm.pk)
        return _release(
            comm, actor=SYSTEM, request=request, mailing=mailing, paper=paper, plan=plan
        )


def release_standing(comm: OwnerCommunication, *, standing) -> CommunicationRelease:
    """Send a standard notice the portal drafted itself, under the board's standing
    approval in force (``comms.notice_auto``, D-NOTICE-AUTO). Never one a person
    drafted: the board approves that."""
    from core import locks
    from operations import standing as approvals

    if comm.drafted_by_id is not None:
        raise CommunicationError("This notice needs the board's approval.")
    with transaction.atomic():
        locks.lock(OwnerCommunication, comm.pk)
        if not approvals.still(standing.pk) or status(comm).state != WAITING:
            raise CommunicationError("This notice is no longer the portal's to send.")
        return _release(comm, actor=SYSTEM, standing=standing)


def recorded_elsewhere(comm: OwnerCommunication, mailing_id: int) -> bool:
    """Whether another communication already names this mailing as its own."""
    with system_access("owner communication deliveries"):
        return (
            CommunicationDelivery.objects.filter(mailing_id=mailing_id)
            .exclude(communication=comm)
            .exists()
        )


def add_delivery(comm: OwnerCommunication, *, lot_id: int, person_ids, mailing_id, reason: str):
    """A further paper letter of a sent communication that its source made
    itself (a former owner's statement): recorded on its page, once."""
    from django.db import IntegrityError

    for person_id in person_ids:
        try:
            with transaction.atomic():
                CommunicationDelivery.objects.create(
                    communication=comm,
                    lot_id=lot_id,
                    person_id=person_id,
                    channel=DeliveryChannel.PAPER,
                    reason=reason,
                    mailing_id=mailing_id,
                )
        except IntegrityError:
            continue


# --- The emails (worker) ------------------------------------------------------------------


def email_people(comm: OwnerCommunication) -> list[int]:
    """The people who get it by email, in a fixed order (resumable)."""
    with system_access("owner communication deliveries"):
        return sorted(
            set(
                CommunicationDelivery.objects.filter(
                    communication=comm, channel=DeliveryChannel.EMAIL
                ).values_list("person_id", flat=True)
            )
        )


# Waits before an email nothing took is tried again (minutes); after the last
# one the owner gets the paper copy a bounced email gets (D74).
EMAIL_RETRY_MINUTES = (15, 60, 240)


def withdrawn(comm: OwnerCommunication) -> bool:
    """Whether nobody needs it any more (``over``): what still waits to be emailed is not
    sent (#785); a correction is sent as its own."""
    return bool(over(comm))


def over(comm: OwnerCommunication) -> str:
    """Why nobody needs it any more, a sentence without its period: the announcement it
    carries was taken down or corrected, or its meeting was canceled. Else ""."""
    from comms.models import Announcement

    src = source_of(comm)
    if src is not None and src.over is not None:
        return src.over(comm)
    mine = Announcement.objects.filter(communication=comm).first()
    if mine is not None and not Announcement.objects.current().filter(pk=mine.pk).exists():
        return "The announcement was taken down or corrected"
    return ""


def _email_file(comm: OwnerCommunication):
    from documents import mail_attachments

    attachment = attachment_of(comm)
    return mail_attachments.email_file(attachment) if attachment is not None else None


def send_text(subject: str, body: str, to: list[str], file=None, *, fail_silently=False) -> int:
    """One plain email, with ``file`` (``mail_attachments.email_file``) attached if there
    is one."""
    from django.core.mail import EmailMessage, send_mail

    if file is None:
        return send_mail(subject, body, None, to, fail_silently=fail_silently)
    return EmailMessage(subject, body, None, to, attachments=[file]).send(
        fail_silently=fail_silently
    )


def deliver_emails(
    comm: OwnerCommunication,
    *,
    progress=None,
    skip: int = 0,
    only=None,
    failed=None,
    passed=None,
    stopped=None,
) -> int:
    """One email per person to their notice addresses now, marked as an
    official notice (a hard bounce sends a paper copy, D74) and as about
    this communication (delivery shows on its page). ``skip`` passes over
    the people a stopped run already emailed; ``only`` names the people an
    earlier try did not reach; ``failed`` is told each person whose email
    the service did not take. An owner who withdrew consent or removed the
    address since the notice was released gets it on paper; ``passed`` is
    told each person it no longer emails (they or a seller), and ``stopped``
    the people left when the announcement was withdrawn. Returns how many
    people were emailed (held on purpose counts, D173)."""
    from comms import mailhold
    from community.services import owner_notice_plan
    from core.email import NOTICE, mail_about, mail_kind

    subject, body = email_text(comm)
    file = _email_file(comm)
    people = email_people(comm)
    if only is not None:
        people = [p for p in people if p in set(only)]
    plan = prelaunch_plan() if is_prelaunch(comm) else owner_notice_plan()
    rows = {row["person_id"]: row for row in plan}
    total = len(people)
    reached = min(skip, total)
    # One email per address, also for co-owners who share it (#689). Only what this run
    # sent counts: after a stop, today's addresses don't say where the earlier emails went,
    # and a second copy does less harm than a notice that never came.
    had: set[str] = set()
    if progress:
        progress(skip, total, f"Emailing {total} owner(s)…")
    for index, person_id in enumerate(people):
        if index < skip:
            continue
        if withdrawn(comm):  # before or while these go out
            if stopped is not None:
                stopped(people[index:])
            return reached
        if progress:
            progress(index, total, f"Emailing owner {index + 1} of {total}")
        row = rows.get(person_id)
        to = row["emails"] if row else []
        if not to:
            # A sold home's seller gets no letter; the owners their email covered do.
            why = row["reason"] if row is not None else DeliveryReason.NO_EMAIL
            paper_instead(comm, [person_id], reason=why)
            if passed is not None:
                passed(person_id)
            continue
        # A home of theirs sold since: its other owners were counting on this email.
        paper_instead(comm, [person_id], reason=DeliveryReason.NO_EMAIL, still=row["lot_ids"])
        to = [a for a in to if a.lower() not in had]
        if not to:  # someone they share every address with was just emailed
            reached += 1
            continue
        with mail_kind(NOTICE), mail_about(ABOUT, comm.pk):
            taken = send_text(subject, body, to, file, fail_silently=True)
        if taken or all(mailhold.held_on_purpose(a) for a in to):
            reached += 1
            had |= {a.lower() for a in to}
        elif failed is not None:
            failed(person_id)
    if progress:
        progress(total, total)
    return reached


def approve_with(comm: OwnerCommunication, approvers, *, request=None) -> Status:
    """Demo data and the simulation only: approve with each named board
    member in turn until it goes out (two at the High security level),
    every rule applied. Raises when it still waits."""
    st = status(comm)
    for approver in approvers if isinstance(approvers, list | tuple) else [approvers]:
        if st.state != WAITING:
            break
        if approval_refusal(comm, approver, request) is not None:
            continue  # the drafter, or one who approved already
        st = approve(comm, actor=approver, request=request)
    if st.state != SENT:
        raise CommunicationError("The notice needs another board member's approval.")
    return st


def deliver_now(comm: OwnerCommunication) -> int:
    """The worker's run, done at once (demo data and tests)."""
    return deliver_emails(comm)


# --- A bounced email gets the same communication on paper (D74) --------------------------


def _about_id(about: str) -> int | None:
    """The owner communication an email's ``about`` names, if it names one."""
    kind, _sep, number = (about or "").partition(":")
    return int(number) if kind == ABOUT and number.isdigit() else None


def emailed(about: str) -> set[int]:
    """The people emailed the owner communication ``about`` names."""
    comm_id = _about_id(about)
    if comm_id is None:
        return set()
    with system_access("owner communication bounce"):
        return set(
            CommunicationDelivery.objects.filter(
                communication_id=comm_id, channel=DeliveryChannel.EMAIL
            ).values_list("person_id", flat=True)
        )


def released_at(about: str):
    """When the owner communication ``about`` names went out (None: it has not)."""
    comm_id = _about_id(about)
    if comm_id is None:
        return None
    with system_access("owner communication bounce"):
        return (
            CommunicationRelease.objects.filter(communication_id=comm_id)
            .values_list("released_at", flat=True)
            .first()
        )


def on_bounce(person_id: int | None, about: str, *, skip=()) -> list[int]:
    """An official-notice email about one communication bounced: queue that
    communication's letter for the person's homes (one mailing per home,
    once), unless a letter to them already carries it. ``skip``: not for these
    homes. Returns the mailing ids made."""
    comm_id = _about_id(about)
    if not person_id or comm_id is None:
        return []
    with system_access("owner communication bounce"):
        comm = OwnerCommunication.objects.filter(pk=comm_id).first()
    if comm is None or release_of(comm) is None:
        return []
    src = source_of(comm)
    if src is not None and src.over is not None and src.over(comm):
        return []  # its meeting was canceled (an announcement taken down can be put back)
    return paper_instead(comm, [person_id], skip=skip)


def paper_instead(
    comm: OwnerCommunication,
    person_ids,
    *,
    reason: str = DeliveryReason.BOUNCED,
    still=None,
    skip=(),
) -> list[int]:
    """Each person's paper copy of a released communication their email did
    not carry: bounced, never taken by the email service, or no longer
    agreed to. Made by the portal on the board's approval of the notice (its
    release names who gave it), never as that board member, who may have
    left the board since. ``still``: the homes they own now, so only for the
    others. ``skip``: not for these homes. Returns the mailing ids made."""
    made = []
    for person_id in person_ids:
        with system_access("owner communication: paper copy"):
            lots = list(
                CommunicationDelivery.objects.filter(
                    communication=comm, person_id=person_id, channel=DeliveryChannel.EMAIL
                ).values_list("lot_id", flat=True)
            )
        for lot_id in lots:
            if (still is not None and lot_id in still) or lot_id in skip:
                continue
            mailing_id = _paper_copy(comm, person_id, lot_id, reason)
            if mailing_id is not None:
                made.append(mailing_id)
    return made


def reached_by_paper(comm: OwnerCommunication, person_ids) -> tuple[int, int]:
    """(how many of these people have a letter of it, how many have none)."""
    with system_access("owner communication: paper copy"):
        have = set(
            CommunicationDelivery.objects.filter(
                communication=comm,
                person_id__in=person_ids,
                channel=DeliveryChannel.PAPER,
                mailing_id__isnull=False,
            ).values_list("person_id", flat=True)
        )
    return len(have), len(set(person_ids) - have)


def _names(mailing, lot_id: int, person_id: int) -> bool:
    """One of ``mailing``'s letters is to this person at this home."""
    return any(
        int(g.get("lot") or 0) == lot_id and person_id in (g.get("people") or [])
        for g in mailing.groups or []
    )


def _no_letter(comm, person_id: int, lot_id: int, reason: str) -> None:
    """Kept with the notice: the email did not carry it and no letter could be
    made (no mailing address, or no longer an owner of the home), so its page
    never says they were emailed."""
    CommunicationDelivery.objects.create(
        communication=comm,
        lot_id=lot_id,
        person_id=person_id,
        channel=DeliveryChannel.PAPER,
        reason=reason,
    )


def _paper_copy(comm, person_id: int, lot_id: int, reason: str) -> int | None:
    """The letter for one person of one home, once: the id of the mailing
    made for it, or None (they have one, or nobody can be written to)."""
    from comms import papermail
    from comms.models import Mailing
    from core import locks

    with transaction.atomic(), system_access("owner communication: paper copy"):
        locks.lock(OwnerCommunication, f"bounce:{comm.pk}:{lot_id}")
        rows = list(CommunicationDelivery.objects.filter(communication=comm, lot_id=lot_id))
        paper = [r for r in rows if r.channel == DeliveryChannel.PAPER]
        if any(r.person_id == person_id for r in paper):
            return None
        # One owner's email was the home's notice (the rule): the owners it
        # covered get the letter too.
        covered = {r.person_id for r in rows if r.channel == DeliveryChannel.NONE}
        covered -= {r.person_id for r in paper} | {person_id}
        mailings = Mailing.objects.filter(pk__in={r.mailing_id for r in paper if r.mailing_id})
        # Only a letter that names this person: a co-owner's own letter, at
        # another address, never reaches them.
        mailing = next((m for m in mailings if _names(m, lot_id, person_id)), None)
        made = None
        if mailing is None:
            wanted = covered | {person_id}
            groups = [
                g
                for g in papermail.who_gets_paper(everyone=True, lot_id=lot_id)
                if wanted & set(g["people"])
            ]
            # A co-owner with nowhere to write to never stops the others' letter.
            blank = [g for g in groups if not (g.get("address") or "").strip()]
            groups = [g for g in groups if g not in blank]
            for who in sorted(covered & {p for g in blank for p in g["people"]}):
                _no_letter(comm, who, lot_id, reason)
            named_in = {p for g in groups for p in g["people"]}
            if person_id not in named_in:  # no longer an owner of this home, or no address
                _no_letter(comm, person_id, lot_id, reason)
                if not covered & named_in:
                    return None  # else the owners their email covered get the letter
            subject, body = letter_text(comm)
            try:
                mailing = papermail.create_mailing(
                    actor=SYSTEM,
                    defaults=_mailing_defaults(comm),
                    subject=subject,
                    body=body,
                    everyone=True,
                    lot_id=lot_id,
                    groups=groups,
                    attachment=attachment_of(comm),
                )
            except papermail.PaperMailError:
                if person_id in named_in:
                    _no_letter(comm, person_id, lot_id, reason)
                return None  # no postal address (after a bounce, the D74 item on My items stays)
            made = mailing.pk
        named = sorted(p for p in covered | {person_id} if _names(mailing, lot_id, p))
        for who in named:
            CommunicationDelivery.objects.create(
                communication=comm,
                lot_id=lot_id,
                person_id=who,
                channel=DeliveryChannel.PAPER,
                reason=reason,
                mailing_id=mailing.pk,
            )
        record_event(
            "owner_comm.paper_copy",
            actor=None,
            target=comm,
            metadata={"communication_id": comm.pk, "lot_id": lot_id, "mailing_id": mailing.pk},
        )
    return made


# --- Reminders ----------------------------------------------------------------------------


def _waiting_paper() -> list[OwnerCommunication]:
    with system_access("owner communications"):
        closed = MailingEvent.objects.values("mailing_id")
        ids = (
            CommunicationRelease.objects.filter(mailing__isnull=False)
            .exclude(mailing_id__in=closed)
            .values_list("communication_id", flat=True)
        )
        return list(
            OwnerCommunication.objects.filter(pk__in=list(ids)).order_by("drafted_at", "id")
        )


def _deadline_note(st: Status) -> str:
    deadline = deadline_of(st.comm)
    if deadline is None:
        return ""
    src = source_of(st.comm)
    words = src.deadline_words if src else ""
    from core.dates import short_date

    return f" Mail them by {short_date(deadline)}{': ' + words if words else ''}."


def _remind(st: Status, number: int) -> int:
    from comms.notify import mail_board
    from community.services import board_emails
    from core.dates import short_date
    from core.site_name import short_name

    comm = st.comm
    link = settings.PORTAL_BASE_URL + reverse("owner_communication", args=[comm.pk])
    if number == DEADLINE_WARNING:
        subject = f"[{short_name()}] Mail the paper notice now: {title(comm)}"
        lead = (
            f"The paper letters for {title(comm)} are not marked mailed yet. Please mail them "
            "today: owners must get the same notice on paper as by email, on time."
        )
    else:
        subject = f"[{short_name()}] Reminder: paper letters not mailed yet"
        lead = f"The board approved {title(comm)} on {short_date(st.released_on)}. " + (
            "The emails have gone out, but the paper letters are not marked mailed yet."
            if st.release.email_people
            else "The paper letters are not marked mailed yet."
        )
    body = (
        f"{lead}{_deadline_note(st)}\n\n"
        "Open Paper mail to print and mail them, or send them through the print-and-mail "
        "service, then mark them mailed. If they should not go out, mark them not sent.\n\n"
        f"{link}"
    )
    if number >= 1:
        body += f"\n\nReminder {number} of {MAX_REMINDERS}."
        if number == MAX_REMINDERS:
            body += (
                " No more reminders are emailed; the letters stay on My items until they are "
                "marked mailed or not sent."
            )
    emails = sorted({e for e in board_emails() if e})
    return mail_board(emails, subject=subject, body=body, urgent=True, area="Paper mail")


def _due_reminder(st: Status, today: datetime.date) -> int | None:
    if not st.paper_waiting or st.over:  # canceled or taken down: nothing left to mail
        return None
    deadline = deadline_of(st.comm)
    if deadline is not None and not st.warned and today >= deadline - datetime.timedelta(days=1):
        return DEADLINE_WARNING
    due = st.next_reminder_on
    if due is not None and today >= due:
        return st.reminders + 1
    return None


def send_reminders(now: datetime.datetime | None = None) -> int:
    """The daily job: paper letters not marked mailed 3 days after release
    remind the board on day 3, then every 3 days, at most
    :data:`MAX_REMINDERS` (one a run: a missed day never sends two); a
    meeting notice also warns once the day before mailing would miss its
    rule. Returns how many reminders went."""
    from core import locks

    today = timezone.localdate(now or timezone.now())
    sent = 0
    for comm in _waiting_paper():
        if _due_reminder(status(comm), today) is None:
            continue
        with transaction.atomic():
            locks.lock(OwnerCommunication, comm.pk)
            st = status(comm)
            number = _due_reminder(st, today)
            if number is None:
                continue
            CommunicationReminder.objects.create(communication=comm, number=number)
            recipients = _remind(st, number)
            record_event(
                "owner_comm.reminder_sent",
                actor=None,
                target=comm,
                metadata={"communication_id": comm.pk, "number": number, "recipients": recipients},
            )
        sent += 1
    return sent


# --- My items and pages -------------------------------------------------------------------


def _open_for_my_items() -> list[OwnerCommunication]:
    """In one query: communications not released yet (that need approval)
    and released ones whose paper letters are not marked mailed."""
    from django.db.models import Q

    with system_access("owner communications"):
        closed = MailingEvent.objects.values("mailing_id")
        released = CommunicationRelease.objects.values("communication_id")
        open_paper = (
            CommunicationRelease.objects.filter(mailing__isnull=False)
            .exclude(mailing_id__in=closed)
            .values("communication_id")
        )
        return list(
            OwnerCommunication.objects.filter(
                (Q(approval_required=True) & ~Q(pk__in=released)) | Q(pk__in=open_paper)
            ).order_by("drafted_at", "id")
        )


def my_items(user) -> list:
    """Board: notices waiting for their approval. Board and manager: paper
    letters of sent notices not marked mailed (overdue from day 3, or from
    a meeting's notice-rule date when earlier)."""
    from core import approval_rules, conflicts, setup_mode
    from core.dates import short_date
    from core.my_items import Item

    out = []
    today = timezone.localdate()
    may_approve = policy.can(user, APPROVE)
    may_print = policy.can(user, "mail.print")
    if not (may_approve or may_print):
        return out
    statuses = [status(c) for c in _open_for_my_items()]
    if may_approve:
        for st in statuses:
            comm = st.comm
            if not comm.approval_required or st.state != WAITING:
                continue
            if conflicts.own_matter(user, comm):
                continue
            wrote = comm.drafted_by_id == user.pk
            mine = wrote or user.pk in st.approvers
            # The writer may send it alone (D-SIMPLER); one who approved it when more
            # were needed may finish it.
            send = (
                approval_rules.starter_may_approve(rule_of(comm))
                if wrote
                else mine and len(st.approvers) >= st.need
            )
            if mine and not send and not setup_mode.on():
                continue
            out.append(
                Item(
                    "Paper mail",
                    f"Send {title(comm)}" if send else f"Approve {title(comm)}",
                    f"Drafted {short_date(timezone.localdate(comm.drafted_at))}; email and paper "
                    f"go out together once {'sent' if send else 'approved'}",
                    reverse("owner_communication", args=[comm.pk]),
                    "warning",
                    # The last day a meeting notice may still be mailed.
                    due=deadline_of(comm),
                    decision=("owner_notice", comm.pk),
                )
            )
    if may_print:
        from comms import statement_autosend

        # The portal's to mail (D-STATEMENT-AUTO).
        batches = any(s.paper_waiting and s.comm.kind == "statement" for s in statuses)
        spoken_for = statement_autosend.spoken_for() if batches else None
        for st in statuses:
            comm = st.comm
            if not st.paper_waiting or st.release.mailing_id == spoken_for:
                continue
            if st.over:
                out.append(
                    Item(
                        "Paper mail",
                        f"Stop the paper letters for {title(comm)}",
                        f"{st.over}: mark the letters not sent, or mail them if owners should "
                        "still get them",
                        reverse("paper_mail_detail", args=[st.release.mailing_id]),
                        "warning",
                    )
                )
                continue
            due = st.mail_by
            letters = st.release.paper_letters
            # #655: no email went out when every owner gets it on paper.
            emailed = (
                f"the emails went out {short_date(st.released_on)}; "
                if st.release.email_people
                else ""  # its emails, if any, went on their own; nobody approves it
                if comm.kind == "statement"
                else f"approved {short_date(st.released_on)}, no emails to send; "
            )
            out.append(
                Item(
                    "Paper mail",
                    f"Mail the paper letters for {title(comm)}",
                    f"{letters} letter{'s' if letters != 1 else ''}; {emailed}print and mail "
                    "them or send them through the print-and-mail service, then mark them mailed",
                    reverse("paper_mail_detail", args=[st.release.mailing_id]),
                    "danger" if due and today >= due else "warning",
                    due=due,
                )
            )
        out.extend(bounce_copy_items())
    return out


def _bounce_copies() -> list[tuple[OwnerCommunication, Mailing, bool]]:
    """Open paper copies queued for owners the email did not reach (it
    bounced, nothing took it, or they no longer agreed to email), and former
    owners' own statement letters: one per home."""
    with system_access("owner communications"):
        closed = MailingEvent.objects.values("mailing_id")
        rows = (
            CommunicationDelivery.objects.filter(
                reason__in=[
                    DeliveryReason.BOUNCED,
                    DeliveryReason.NO_CONSENT,
                    DeliveryReason.NO_EMAIL,
                    DeliveryReason.FORMER_OWNER,
                ],
                mailing__isnull=False,
            )
            .exclude(mailing_id__in=closed)
            # The notice's own mailing has its own item.
            .exclude(
                mailing_id__in=CommunicationRelease.objects.filter(mailing__isnull=False).values(
                    "mailing_id"
                )
            )
            .values_list("communication_id", "mailing_id", "reason")
            .distinct()
        )
        former = {r[1] for r in rows if r[2] == DeliveryReason.FORMER_OWNER}
        out = []
        for comm_id, mailing_id in sorted({r[:2] for r in rows}, key=lambda r: r[1]):
            out.append(
                (
                    OwnerCommunication.objects.get(pk=comm_id),
                    Mailing.objects.get(pk=mailing_id),
                    mailing_id in former,
                )
            )
    return out


def bounce_copy_items() -> list:
    """For My items (``mail.print``): each paper copy queued because an email
    did not reach an owner, and each former owner's statement, until it is
    marked mailed or not sent."""
    from core.dates import short_date
    from core.my_items import Item

    out = []
    for comm, mailing, former in _bounce_copies():
        ended = over(comm)
        if ended:
            out.append(
                Item(
                    "Paper mail",
                    f"Stop the paper copy of {title(comm)}",
                    f"{ended}: mark it not sent, or mail it if they should still get it",
                    reverse("paper_mail_detail", args=[mailing.pk]),
                    "warning",
                )
            )
            continue
        out.append(
            Item(
                "Paper mail",
                f"Mail a former owner's statement for {comm.facts.get('period', '')}"
                if former
                else f"Mail the paper copy of {title(comm)} (an email did not reach them)",
                f"{mailing.letters_count} letter{'s' if mailing.letters_count != 1 else ''} "
                f"queued {short_date(timezone.localdate(mailing.created_at))}; mark it mailed "
                "once it went",
                reverse("paper_mail_detail", args=[mailing.pk]),
                "warning",
            )
        )
    return out


def held_mailing_ids() -> set[int]:
    """Mailings My items already shows through :func:`my_items` (left out of
    the plain "not marked as mailed" list): one query."""
    with system_access("owner communications"):
        released = CommunicationRelease.objects.filter(mailing__isnull=False).values_list(
            "mailing_id", flat=True
        )
        copies = CommunicationDelivery.objects.filter(mailing__isnull=False).values_list(
            "mailing_id", flat=True
        )
        return set(released.union(copies))


def given(kind: str, source_id=None, source_key: str = "") -> list[dict]:
    """Every released communication of this source, oldest first, with its
    ``facts`` and when it had been given to everyone it goes to: ``given_at``
    is its release, or the day its letters were mailed if that is later; None
    while they are not recorded as mailed (or were closed as not sent:
    ``not_sent``). A
    letter that later replaces a bounced email moves nothing: the email was
    the notice."""
    found = []
    for comm in reversed(_of_source(kind, source_id, source_key)):
        release = release_of(comm)
        if release is None:
            continue
        given_at, not_sent = release.released_at, False
        if release.mailing_id is not None:
            with system_access("owner communication mailing"):
                event = MailingEvent.objects.filter(mailing_id=release.mailing_id).first()
            if event is None or event.kind != MailingEventKind.MAILED or event.mailed_on is None:
                given_at = None
                not_sent = event is not None and event.kind == MailingEventKind.DISCARDED
            else:
                mailed = datetime.datetime.combine(event.mailed_on, datetime.time.min)
                given_at = max(given_at, timezone.make_aware(mailed))
        found.append({"facts": comm.facts or {}, "given_at": given_at, "not_sent": not_sent})
    return found


def source_status(kind: str, source_id=None, source_key: str = "") -> dict | None:
    comm = latest(kind, source_id, source_key)
    if comm is None:
        return None
    st = status(comm)
    return {
        "communication": comm,
        "status": st,
        "state": st.state,
        "words": st.words,
        "url": reverse("owner_communication", args=[comm.pk]),
        "mailing_id": st.release.mailing_id if st.release else None,
        "paper_words": st.paper_words if st.release else "",
    }


def one_owner_words(release: CommunicationRelease) -> str:
    """What the page says for an owner who got no letter because another
    owner of the home got it by email (owner 2026-12-07)."""
    citation = release.one_owner_citation.strip()
    return f"Emailed to one owner (rule {citation})" if citation else "Emailed to one owner (rule)"


def emails_left(comm: OwnerCommunication) -> str:
    """For a mailed announcement put back: "waiting" while its emails are still being
    sent or tried again, "stopped" when some were stopped, else ""."""
    from core.models import BackgroundRun

    run = _email_run(comm)
    if run is None:
        return ""
    if run.params.get("stopped"):  # recorded a moment before the run ends (#810)
        return "stopped"
    waiting = run.state in (BackgroundRun.State.QUEUED, BackgroundRun.State.RUNNING)
    return "waiting" if waiting else ""


def _email_run(comm: OwnerCommunication):
    from core.models import BackgroundRun

    return BackgroundRun.objects.filter(key=f"{RUN}:{comm.pk}").order_by("-pk").first()


def _not_emailed_yet(comm: OwnerCommunication) -> set[int]:
    """The people the notice's unfinished run has not emailed: the ones the
    email service did not take are tried again for some hours."""
    from core.models import BackgroundRun

    run = _email_run(comm)
    if run is None or run.state == BackgroundRun.State.DONE:
        return set()
    people = email_people(comm)
    left = run.params.get("left")
    if left is not None:
        people = [p for p in people if p in set(left)]
    return set(people[run.done :]) | set(run.params.get("failed") or [])


def deliveries(comm: OwnerCommunication) -> list[dict]:
    """Per home: each owner's channel and why, and where it stands (emailed,
    bounced and sent on paper, letter queued, mailed). For the board and
    manager (names as on the register)."""
    from comms.models import EmailBounce
    from community.models import Lot, Person

    release = release_of(comm)
    if release is None:
        return []
    with system_access("owner communication deliveries"):
        rows = list(
            CommunicationDelivery.objects.filter(communication=comm).order_by(
                "lot_id", "person_id", "id"
            )
        )
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in={r.lot_id for r in rows})}
        people = {p.pk: p for p in Person.objects.filter(pk__in={r.person_id for r in rows})}
        bounced = set(
            EmailBounce.objects.filter(
                person_id__in=[r.person_id for r in rows if r.channel == DeliveryChannel.EMAIL],
                mail_kind="notice",
                received_at__gte=release.released_at,
            ).values_list("person_id", flat=True)
        )
    unsent = _not_emailed_yet(comm)
    run = _email_run(comm)
    stopped = set(run.params.get("stopped") or []) if run is not None else set()
    states: dict[int, str] = {}
    homes: dict[int, dict] = {}
    on_paper = {
        (r.lot_id, r.person_id): bool(r.mailing_id)
        for r in rows
        if r.channel == DeliveryChannel.PAPER
    }
    by_email = {(r.lot_id, r.person_id) for r in rows if r.channel == DeliveryChannel.EMAIL}
    for r in rows:
        if r.channel == DeliveryChannel.NONE and (r.lot_id, r.person_id) in on_paper:
            continue  # the email bounced: the letter's row says how it stands
        home = homes.setdefault(r.lot_id, {"lot": lots.get(r.lot_id), "people": []})
        if r.channel == DeliveryChannel.EMAIL:
            if r.person_id in bounced:
                words = "email bounced"
            elif (r.lot_id, r.person_id) in on_paper:
                words = "not reached by email"
                if on_paper[r.lot_id, r.person_id]:
                    words += ": on paper instead"
            elif r.person_id in stopped:
                words = f"not emailed: {(over(comm) or 'It was taken down').lower()} first"
            elif r.person_id in unsent:
                words = "not emailed yet"
            else:
                words = "emailed"
        elif r.channel == DeliveryChannel.NONE:
            words = one_owner_words(release)
        elif r.mailing_id:
            if r.mailing_id not in states:
                states[r.mailing_id] = paper_state(r.mailing_id)
            words = {
                PAPER_OPEN: "letter queued",
                PAPER_MAILED: "letter mailed",
                PAPER_NOT_SENT: "letter not sent",
                PAPER_SERVICE: "letter with the print-and-mail service",
            }.get(states[r.mailing_id], "letter queued")
        else:
            words = "no mailing address: no letter"
            if (r.lot_id, r.person_id) in by_email:
                words = "no letter: no mailing address, or no longer an owner"
        person = people.get(r.person_id)
        home["people"].append(
            {
                "name": str(person) if person else "",
                "channel": r.get_channel_display(),
                "reason": r.get_reason_display(),
                "state": words,
                "mailing_id": r.mailing_id,
            }
        )
    return list(homes.values())
