"""Drafted paper letters approved by the board before they are mailed
(owner 2026-12-07: "Board approves the letters, then queue them for mailing -
a reminder should be sent if the board doesn't send them within 3 days of
approval").

A reusable step between preparing a mailing and mailing it. A source (today
only the special assessment notice; meeting and budget notices may adopt it
later) registers itself with :func:`register` and calls :func:`start` in the
same transaction that prepares its mailing. Then:

* **Waiting.** The letters are on Paper mail and may be printed (the manager
  prepares and prints), but they cannot be marked mailed or sent through
  the print-and-mail service (:func:`hold_reason`, checked by
  ``papermail.record_mailed`` and ``print_mail.check_send`` / ``send``).
  Board members see "Approve the paper letters" on My items.
* **Approved.** ``mail.approve_letters`` (board only; the manager never
  decides). Never by the person who prepared them, nor by anyone whose own
  home's matter it is (D65, ``core.conflicts``); two board members at the
  High security level, one at Medium and Low (D111,
  ``security_level.letter_approvals_needed``); in initial setup mode one
  board member with a fresh second factor completes it alone, recorded as
  approved alone (D112). No fresh second factor otherwise (D168: approvals
  ask for nothing more than the signed-in session). Approval queues the
  letters: they show on My items as "Send the approved letters" for the
  board and manager, and Paper mail's Mark as mailed and Send through the
  service open.
* **Reminders.** Not sent within 3 days of the approval: the board is
  emailed on day 3, then every 3 days, at most :data:`MAX_REMINDERS`; the My
  item turns overdue on day 3 and stays until the letters are marked
  mailed, sent through the service, or marked not sent
  (:func:`send_reminders`, the worker's daily job
  ``comms.tasks.letter_approval_reminders``).
* **Corrections.** Everything is append-only: withdrawing approval is a new
  decision row (the letters wait again); letters marked not sent are
  cancelled, and preparing them again (:func:`redraft`) makes a new mailing
  and a new approval that names the one it replaces.

Audit carries ids and counts only.
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass, field

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms.models import (
    LetterApproval,
    LetterApprovalDecision,
    LetterDecisionKind,
    LetterReminder,
    Mailing,
    MailingEvent,
    MailingEventKind,
)
from core import policy
from core.policy import require
from core.scoping import system_access

MAX_REMINDERS = 3
REMIND_EVERY_DAYS = 3
ACTION = "mail.approve_letters"

WAITING, APPROVED, SENT, CANCELLED = "waiting", "approved", "sent", "cancelled"
STATE_WORDS = {
    WAITING: "waiting for the board's approval",
    APPROVED: "approved, not sent yet",
    SENT: "sent",
    CANCELLED: "not sent (cancelled)",
}


class LetterApprovalError(ValueError):
    """A refusal whose words are safe to show."""


# --- Sources ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Source:
    """What a kind of letters was drafted for. Each callable takes the
    source's id. ``wording`` returns (subject, body) for preparing the
    letters again; ``matter_lots`` the homes whose own matter they are
    (empty for a notice to the whole community)."""

    label: str
    title: Callable[[int], str]
    url: Callable[[int], str]
    wording: Callable[[int], tuple[str, str]]
    matter_lots: Callable[[int], list[int]] = field(default=lambda _id: [])


_SOURCES: dict[str, Source] = {}


def register(kind: str, source: Source) -> None:
    _SOURCES[kind] = source


def source_of(approval: LetterApproval) -> Source | None:
    return _SOURCES.get(approval.source)


def _title(approval: LetterApproval) -> str:
    src = source_of(approval)
    if src is None:
        return approval.mailing.subject
    try:
        return f"the {src.label} “{src.title(approval.source_id)}”"
    except Exception:  # the source record is gone or unreadable: the mailing's subject
        return f"“{approval.mailing.subject}”"


# --- Starting -----------------------------------------------------------------------------


def start(
    mailing: Mailing,
    *,
    source: str,
    source_id: int,
    actor,
    request=None,
    replaces: LetterApproval | None = None,
) -> LetterApproval:
    """Hold ``mailing``'s letters for the board's approval. Called in the
    transaction that prepared the mailing (preparing is ``mail.print``)."""
    require(actor, "mail.print")
    src = _SOURCES.get(source)
    if src is None:
        raise LetterApprovalError(f"Unknown kind of letters: {source}.")
    lots = sorted({int(x) for x in (src.matter_lots(source_id) or [])})
    with transaction.atomic():
        row = LetterApproval.objects.create(
            mailing=mailing,
            source=source,
            source_id=source_id,
            matter_lot_ids=lots,
            replaces=replaces,
            prepared_by=actor,
        )
        record_event(
            "letters.approval_requested",
            actor=actor,
            request=request,
            target=mailing,
            metadata={
                "approval_id": row.pk,
                "source": source,
                "letters": mailing.letters_count,
                "homes": mailing.homes_count,
                **({"replaces": replaces.pk} if replaces else {}),
            },
        )
    return row


# --- Reading ------------------------------------------------------------------------------


def for_mailing(mailing: Mailing) -> LetterApproval | None:
    with system_access("letter approval"):
        return LetterApproval.objects.filter(mailing=mailing).first()


def latest(source: str, source_id: int) -> LetterApproval | None:
    with system_access("letter approval"):
        return (
            LetterApproval.objects.filter(source=source, source_id=source_id)
            .select_related("mailing")
            .order_by("-prepared_at", "-id")
            .first()
        )


@dataclass
class Status:
    approval: LetterApproval
    state: str
    need: int
    approvers: set[int]
    decision: LetterApprovalDecision | None  # the approval that completed it
    reminders: int = 0

    @property
    def words(self) -> str:
        return STATE_WORDS[self.state]

    @property
    def approved_on(self) -> datetime.date | None:
        return timezone.localdate(self.decision.decided_at) if self.decision else None

    @property
    def send_by(self) -> datetime.date | None:
        """Day 3 after the approval: the first reminder."""
        on = self.approved_on
        return on + datetime.timedelta(days=REMIND_EVERY_DAYS) if on else None

    @property
    def next_reminder_on(self) -> datetime.date | None:
        on = self.approved_on
        if on is None or self.state != APPROVED or self.reminders >= MAX_REMINDERS:
            return None
        return on + datetime.timedelta(days=REMIND_EVERY_DAYS * (self.reminders + 1))


def _sent(mailing: Mailing) -> bool:
    """In the print-and-mail service's hands (sent, or being sent)."""
    from comms import print_mail, service_send

    return print_mail.provider_mailing(mailing) is not None or (
        service_send.pending(mailing) is not None
    )


def status(approval: LetterApproval) -> Status:
    from core import security_level

    need = security_level.letter_approvals_needed()
    with system_access("letter approval"):
        decisions = list(
            LetterApprovalDecision.objects.filter(approval=approval).order_by("decided_at", "id")
        )
        closing = MailingEvent.objects.filter(mailing_id=approval.mailing_id).first()
    approvers: set[int] = set()
    completed: LetterApprovalDecision | None = None
    for d in decisions:
        if d.kind == LetterDecisionKind.WITHDRAW:
            approvers, completed = set(), None
            continue
        approvers.add(d.decided_by_id)
        if completed is None and (d.alone or len(approvers) >= need):
            completed = d
    if closing is not None:
        state = SENT if closing.kind == MailingEventKind.MAILED else CANCELLED
    elif _sent(approval.mailing):
        state = SENT
    else:
        state = APPROVED if completed else WAITING
    reminders = 0
    if completed is not None:
        with system_access("letter reminders"):
            reminders = LetterReminder.objects.filter(decision=completed).count()
    return Status(approval, state, need, approvers, completed, reminders)


def hold_reason(mailing: Mailing) -> str:
    """Why ``mailing`` may not be mailed or sent yet ("" when it may): its
    letters wait for the board's approval."""
    approval = for_mailing(mailing)
    if approval is None:
        return ""
    if status(approval).state == WAITING:
        return (
            "These letters wait for the board's approval before they are mailed or sent "
            "through the print-and-mail service."
        )
    return ""


# --- Approving ----------------------------------------------------------------------------


def _alone_needed(st: Status, actor) -> bool:
    """Whether this approval completes only through setup mode's one person:
    the actor prepared the letters, or approved already, or the level needs
    more approvals than this one would make."""
    return (
        st.approval.prepared_by_id == actor.pk
        or actor.pk in st.approvers
        or len(st.approvers | {actor.pk}) < st.need
    )


def approval_refusal(approval: LetterApproval, actor, request=None) -> str | None:
    """Why ``actor`` may not approve these letters now (shown before any
    button), or None."""
    from core import conflicts, setup_mode

    if not policy.can(actor, ACTION):
        return "Only board members approve letters; the manager prepares and prints them."
    st = status(approval)
    if st.state != WAITING:
        return f"These letters are {st.words}."
    if conflicts.own_matter(actor, approval):
        return conflicts.NOTE
    alone = setup_mode.may_act_alone(actor, request)
    if approval.prepared_by_id == actor.pk and not alone:
        who = "two other board members approve" if st.need > 1 else "another board member approves"
        return setup_mode.refusal(f"You prepared these letters; {who} them.")
    if actor.pk in st.approvers and not alone:
        return setup_mode.refusal(
            "You have approved these letters; a different board member gives the second approval."
        )
    return None


def approve(approval: LetterApproval, *, actor, note: str = "", request=None) -> Status:
    """A board member approves the letters. Complete (the letters may be
    mailed) once the security level's number of board members approved, or
    at once in setup mode (approved alone)."""
    from core import conflicts, locks, setup_mode

    before = status(approval)
    require(
        actor,
        ACTION,
        matter=approval,
        second=bool(before.approvers - {actor.pk}),
        request=request,
    )
    conflicts.refuse(
        actor,
        approval,
        area="paper letters",
        action="approve",
        request=request,
        error=LetterApprovalError,
    )
    with transaction.atomic():
        locks.lock(LetterApproval, approval.pk)
        problem = approval_refusal(approval, actor, request)
        if problem:
            raise LetterApprovalError(problem)
        st = status(approval)
        alone = _alone_needed(st, actor) and setup_mode.may_act_alone(actor, request)
        LetterApprovalDecision.objects.create(
            approval=approval,
            kind=LetterDecisionKind.APPROVE,
            note=(note or "").strip()[:500],
            alone=alone,
            decided_by=actor,
        )
        after = status(approval)
        complete = after.state == APPROVED
        record_event(
            "letters.approved",
            actor=actor,
            request=request,
            target=approval.mailing,
            metadata={
                "approval_id": approval.pk,
                "source": approval.source,
                "have": len(after.approvers),
                "need": after.need,
                "complete": complete,
                "alone": alone,
            },
        )
        if alone:
            setup_mode.record_alone(actor, request, ACTION, approval)
    return after


def withdraw(approval: LetterApproval, *, actor, note: str, request=None) -> Status:
    """Withdraw the approvals so far (before the letters are sent): a new
    decision row; the letters wait for approval again."""
    from core import conflicts, locks

    require(actor, ACTION, matter=approval, request=request)
    conflicts.refuse(
        actor,
        approval,
        area="paper letters",
        action="withdraw",
        request=request,
        error=LetterApprovalError,
    )
    note = (note or "").strip()
    if not note:
        raise LetterApprovalError("Say why the approval is withdrawn.")
    with transaction.atomic():
        locks.lock(LetterApproval, approval.pk)
        st = status(approval)
        if st.state not in (WAITING, APPROVED) or not st.approvers:
            raise LetterApprovalError(
                "There is no approval to withdraw."
                if st.state == WAITING
                else f"These letters are {st.words}."
            )
        LetterApprovalDecision.objects.create(
            approval=approval,
            kind=LetterDecisionKind.WITHDRAW,
            note=note[:500],
            decided_by=actor,
        )
        record_event(
            "letters.approval_withdrawn",
            actor=actor,
            request=request,
            target=approval.mailing,
            metadata={"approval_id": approval.pk, "source": approval.source},
        )
    return status(approval)


def redraft(approval: LetterApproval, *, actor, request=None) -> LetterApproval:
    """Prepare cancelled letters again (``mail.print``: the manager may): a
    new mailing from the source's wording, to whoever gets paper today, held
    for approval again and naming the approval it replaces."""
    from comms import papermail
    from core import locks

    require(actor, "mail.print")
    src = source_of(approval)
    if src is None:
        raise LetterApprovalError("These letters cannot be prepared again here.")
    with transaction.atomic():
        locks.lock(LetterApproval, approval.pk)
        if status(approval).state != CANCELLED:
            raise LetterApprovalError(
                "Only letters marked not sent can be prepared again; mark them not sent first."
            )
        with system_access("letter approval"):
            if LetterApproval.objects.filter(replaces=approval).exists():
                raise LetterApprovalError("These letters were already prepared again.")
        subject, body = src.wording(approval.source_id)
        try:
            mailing = papermail.create_mailing(
                actor=actor,
                defaults=papermail.source_defaults(),
                subject=subject,
                body=body,
                request=request,
            )
        except papermail.PaperMailError as exc:
            raise LetterApprovalError(str(exc)) from exc
        return start(
            mailing,
            source=approval.source,
            source_id=approval.source_id,
            actor=actor,
            request=request,
            replaces=approval,
        )


def replacement(approval: LetterApproval) -> LetterApproval | None:
    with system_access("letter approval"):
        return LetterApproval.objects.filter(replaces=approval).first()


# --- Reminders ----------------------------------------------------------------------------


def _open_approvals() -> list[LetterApproval]:
    with system_access("letter approvals"):
        closed = MailingEvent.objects.values("mailing_id")
        return list(
            LetterApproval.objects.exclude(mailing_id__in=closed)
            .select_related("mailing")
            .order_by("prepared_at", "id")
        )


def _remind(st: Status, number: int) -> int:
    from comms.notify import mail_board
    from community.services import board_emails
    from core.dates import short_date
    from core.site_name import short_name

    emails = sorted({e for e in board_emails() if e})
    approval = st.approval
    link = settings_base() + reverse("paper_mail_detail", args=[approval.mailing_id])
    subject = f"[{short_name()}] Reminder: approved paper letters not sent yet"
    body = (
        f"The board approved the paper letters for {_title(approval)} on "
        f"{short_date(st.approved_on)}, and they are not marked as mailed or sent through the "
        "print-and-mail service yet.\n\n"
        "Print and mail them, or send them through the service, from Paper mail, then mark "
        "them mailed. If they should not go, mark them not sent.\n\n"
        f"{link}\n\n"
        f"Reminder {number} of {MAX_REMINDERS}."
        + (
            " No more reminders are emailed; the letters stay on My items until they are "
            "marked mailed or not sent."
            if number == MAX_REMINDERS
            else ""
        )
    )
    return mail_board(emails, subject=subject, body=body, urgent=True, area="Paper mail")


def settings_base() -> str:
    from django.conf import settings

    return getattr(settings, "PORTAL_BASE_URL", "")


def send_reminders(now: datetime.datetime | None = None) -> int:
    """The daily job: for each approved letters not sent, email the board
    on day 3 after the approval and every 3 days after, at most
    :data:`MAX_REMINDERS` (one per run: a missed day never sends two at
    once). Returns how many reminders were sent."""
    from core import locks

    today = timezone.localdate(now or timezone.now())
    sent = 0
    for approval in _open_approvals():
        st = status(approval)
        due = st.next_reminder_on
        if due is None or today < due:
            continue
        number = st.reminders + 1
        with transaction.atomic():
            locks.lock(LetterApproval, approval.pk)
            again = status(approval)
            if again.state != APPROVED or again.reminders + 1 != number:
                continue
            LetterReminder.objects.create(decision=again.decision, number=number)
            recipients = _remind(again, number)
            record_event(
                "letters.reminder_sent",
                actor=None,
                target=approval.mailing,
                metadata={"approval_id": approval.pk, "number": number, "recipients": recipients},
            )
        sent += 1
    return sent


# --- My items and pages -------------------------------------------------------------------


def my_items(user) -> list:
    """Board: letters waiting for their approval. Board and manager: approved
    letters not sent yet (overdue from day 3 after the approval)."""
    from core import conflicts, setup_mode
    from core.dates import short_date
    from core.my_items import Item

    out = []
    can_approve = policy.can(user, ACTION)
    can_send = policy.can(user, "mail.print")
    today = timezone.localdate()
    for approval in _open_approvals():
        st = status(approval)
        m = approval.mailing
        letters = f"{m.letters_count} letter{'s' if m.letters_count != 1 else ''}"
        url = reverse("paper_mail_detail", args=[m.pk])
        if st.state == WAITING and can_approve:
            if conflicts.own_matter(user, approval):
                continue
            mine = approval.prepared_by_id == user.pk or user.pk in st.approvers
            if mine and not setup_mode.on():
                continue
            out.append(
                Item(
                    "Paper mail",
                    f"Approve the paper letters for {_title(approval)}",
                    f"{letters} prepared {short_date(timezone.localdate(approval.prepared_at))}; "
                    "they are mailed only after the board approves them",
                    url,
                    "warning",
                )
            )
        elif st.state == APPROVED and can_send:
            due = st.send_by
            out.append(
                Item(
                    "Paper mail",
                    f"Send the approved letters for {_title(approval)}",
                    f"{letters} approved {short_date(st.approved_on)}; print and mail them or "
                    "send them through the print-and-mail service, then mark them mailed",
                    url,
                    "danger" if due and today >= due else "warning",
                    due=due,
                )
            )
    return out


def held_mailing_ids() -> set[int]:
    """Mailings whose letters wait for approval or are approved and not sent
    (My items shows them through :func:`my_items`, not as plain open
    mailings)."""
    out = set()
    for approval in _open_approvals():
        if status(approval).state in (WAITING, APPROVED):
            out.add(approval.mailing_id)
    return out


def page_context(mailing: Mailing, user, request=None) -> dict | None:
    """For the Paper mail page: the letters' approval state and what this
    person may do. None when the mailing needs no approval."""
    approval = for_mailing(mailing)
    if approval is None:
        return None
    st = status(approval)
    with system_access("letter approval"):
        decisions = list(
            LetterApprovalDecision.objects.filter(approval=approval)
            .select_related("decided_by")
            .order_by("decided_at", "id")
        )
    src = source_of(approval)
    source_url = ""
    if src is not None:
        try:
            source_url = src.url(approval.source_id)
        except Exception:
            source_url = ""
    refusal = approval_refusal(approval, user, request) if policy.can(user, ACTION) else None
    return {
        "approval": approval,
        "status": st,
        "title": _title(approval),
        "source_url": source_url,
        "decisions": decisions,
        "can_approve": st.state == WAITING and policy.can(user, ACTION) and refusal is None,
        "refusal": refusal if st.state == WAITING else None,
        "can_withdraw": st.state in (WAITING, APPROVED)
        and bool(st.approvers)
        and policy.can(user, ACTION),
        "can_redraft": st.state == CANCELLED
        and policy.can(user, "mail.print")
        and src is not None
        and replacement(approval) is None,
        "replacement": replacement(approval),
        "replaces": approval.replaces,
        "max_reminders": MAX_REMINDERS,
    }


def source_status(source: str, source_id: int) -> dict | None:
    """For the source's own page: the latest letters, their state in words."""
    approval = latest(source, source_id)
    if approval is None:
        return None
    st = status(approval)
    return {"mailing_id": approval.mailing_id, "state": st.state, "words": st.words}
