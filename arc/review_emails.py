"""Emails to the people who decide a request (D-PRACTICE-YEAR, #655 point 1).

A request can approve itself: when the review period runs out, the Declaration's
deemed approval applies. So the reviewers hear of it while they can still vote:

- when a review starts, and again when a changed request comes back;
- ``DAYS_BEFORE`` days before the review deadline, only who has not voted;
- after an approval by the deadline, the reviewers and the board.

Each goes once to each person and round (``OutgoingEmail.about`` is the record),
never to anyone recused. The subject names the request by number only.
"""

from __future__ import annotations

import datetime
import logging

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core import reminders
from core.scoping import system_access

logger = logging.getLogger(__name__)

STARTED_ABOUT = "arc_review_started"
DEADLINE_ABOUT = "arc_review_due"
DEEMED_ABOUT = "arc_deemed"
DAYS_BEFORE = (10, 3)
QUIET_DAYS = 2  # no reminder this soon after the email that the review started


def link(req) -> str:
    return settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk]) + "#vote"


def _key(req) -> str:
    return f"{req.pk}.{req.review_round or 1}"


def tell_started(req) -> None:
    """Called in the transaction that starts the review: the job is saved with it."""
    from comms.tasks import send_arc_review_email

    send_arc_review_email.defer(request_id=req.pk)


def tell_deemed(decision) -> None:
    from comms.tasks import send_arc_deemed_email

    send_arc_deemed_email.defer(decision_id=decision.pk)


def _emails(ids) -> list[str]:
    from django.contrib.auth import get_user_model

    return sorted(
        get_user_model()
        .objects.filter(pk__in=ids, is_active=True)
        .exclude(email="")
        .values_list("email", flat=True)
    )


def _in_review(request_id: int):
    from arc.models import ArcRequest, ArcState

    return (
        ArcRequest.objects.select_related("lot")
        .filter(pk=request_id, state=ArcState.IN_REVIEW)
        .first()
    )


def _to_vote(req) -> list[str]:
    """Who may vote on the review now and has not."""
    from arc import services
    from arc.models import VoteStage

    voted = {v.voter_id for v in services.votes_now(req, VoteStage.REVIEW)}
    return _emails(services.eligible_ids(req, VoteStage.REVIEW) - voted)


def _where(req) -> str:
    from core.text import single_line

    street = single_line(req.lot.street_address or "")
    return f" for {street}" if street else ""


def _how(req) -> tuple[str, str]:
    """(what to do, the button): a review referred to a board meeting is voted on there."""
    from arc.models import VoteStage

    if req.referred_stage == VoteStage.REVIEW:
        return (
            "Too few people may decide it on their own, so it is voted on at a board meeting, "
            "which has to be held by then. Read the request before it",
            "Read the request",
        )
    return "Sign in, read the request and vote", "Read the request and vote"


def _deadline_words(req) -> str:
    """What happens at the deadline, or "" when the rules set none."""
    from arc.services import long_date
    from community.rules import rule

    if not req.review_due_on:
        return ""
    day = long_date(req.review_due_on)
    if rule("arc.deemed_approval"):
        return (
            f"Decide by {day}. If the committee has not decided by then, the request is "
            "approved without a vote. A township permit it needs still has to be checked."
        )
    return f"Decide by {day}."


def _send(
    req,
    about: str,
    key,
    emails,
    *,
    subject: str,
    body: str,
    button: str,
    urgent: bool = False,
    reminder: str = "",
) -> int:
    """One message for each address that has not had this one, or a line in the digest of
    who chose one (unless ``urgent``). A refused address never stops the others; it raises
    at the end, so the job is tried again."""
    from arc.appeals import _told
    from comms import bounces
    from comms.notify import mail_board
    from core.email import mail_about

    with system_access("ARC review emails: who had this one"):
        told = _told(about, key)
    sent, failed = 0, None
    for address in emails:
        if bounces.address_hash(address) in told:
            continue
        try:
            with mail_about(about, key):
                sent += mail_board(
                    {address},
                    subject=subject,
                    body=f"{body}\n\n-- \n{settings.SITE_NAME}",
                    fail_silently=False,
                    urgent=urgent,
                    area="Architectural review",
                    audience=emails,
                    buttons={link(req): button},
                    reminder=reminder,
                )
        except Exception as exc:
            failed = exc
    if failed is not None:
        raise failed
    return sent


def send_started(request_id: int) -> int:
    with system_access("ARC review started: tell the reviewers"):
        req = _in_review(request_id)
        if req is None:
            return 0  # decided or withdrawn meanwhile
        emails = _to_vote(req)
        where = _where(req)
        words = _deadline_words(req)
    how, button = _how(req)
    again = (req.review_round or 1) > 1
    body = (
        f"ARC request #{req.pk}{where} "
        + ("is back in review with changes" if again else "is ready for your review")
        + f" and waits for your vote.{' ' + words if words else ''}\n\n"
        f"{how}:\n{link(req)}"
    )
    return _send(
        req,
        STARTED_ABOUT,
        _key(req),
        emails,
        subject=f"Your vote is needed: ARC request #{req.pk}",
        body=body,
        button=button,
        reminder=reminders.ref("arc_review", _key(req)),
    )


def reminder_needed(args, user=None) -> bool:
    """Whether the review still waits for votes (``core.reminders``): this round of it is
    open, and ``user`` may vote and has not."""
    pk, _, rest = args[0].partition(".")
    with system_access("ARC review reminder still needed"):
        req = _in_review(int(pk))
        if req is None or str(req.review_round or 1) != rest.partition(".")[0]:
            return False
        return user is None or user.email in _to_vote(req)


def _due_step(req, today: datetime.date) -> int | None:
    """The reminder that is due: the smallest of ``DAYS_BEFORE`` the deadline is within."""
    left = (req.review_due_on - today).days
    if left < 0:
        return None
    started = timezone.localdate(req.complete_at) if req.complete_at else None
    if started is not None and (today - started).days < QUIET_DAYS:
        return None
    return min((d for d in DAYS_BEFORE if left <= d), default=None)


def _remind(req, today: datetime.date) -> int:
    if not reminders.needed(reminders.ref("arc_review", _key(req))):
        return 0  # decided or withdrawn since the list was read
    step = _due_step(req, today)
    if step is None:
        return 0
    from comms.notify import board_digest_modes

    left = (req.review_due_on - today).days
    urgent = step == min(DAYS_BEFORE)
    emails = _to_vote(req)
    if not urgent:
        # Their digest had the start of the review; the last reminder goes to them at once.
        emails = [e for e in emails if e not in board_digest_modes(emails)]
    how, button = _how(req)
    when = {0: "today", 1: "tomorrow"}.get(left, f"in {left} days")
    return _send(
        req,
        DEADLINE_ABOUT,
        f"{_key(req)}.{step}",
        emails,
        subject=f"ARC request #{req.pk}: the review ends {when}",
        body=(
            f"ARC request #{req.pk}{_where(req)} still waits for your vote. "
            f"{_deadline_words(req)}\n\n{how}:\n{link(req)}"
        ),
        button=button,
        urgent=urgent,
        reminder=reminders.ref("arc_review", _key(req)),
    )


def run_reminders(today: datetime.date | None = None) -> int:
    """Daily, with the approval reminders (paused on the test box). One request's failure
    never stops the rest."""
    from arc.models import ArcRequest, ArcState

    today = today or timezone.localdate()
    sent = failed = 0
    with system_access("ARC review deadline reminders"):
        for req in (
            ArcRequest.objects.filter(
                state=ArcState.IN_REVIEW,
                review_due_on__gte=today,
                review_due_on__lte=today + datetime.timedelta(days=max(DAYS_BEFORE)),
            )
            .select_related("lot")
            .order_by("pk")
        ):
            try:
                sent += _remind(req, today)
            except Exception:
                logger.exception("arc.review_reminder_failed", extra={"request_id": req.pk})
                failed += 1
    if failed:  # run again for these only (D-FAILED-WORK)
        raise RuntimeError(f"{failed} review reminder(s) failed")
    return sent


def send_deemed(decision_id: int) -> int:
    """The reviewers and the board, less anyone recused: the request was approved by the
    deadline, without a vote."""
    from arc import services
    from arc.models import ArcState, Decision
    from core import policy

    with system_access("ARC deemed approval: tell the board"):
        decision = (
            Decision.objects.select_related("request__lot")
            .filter(pk=decision_id, deemed=True)
            .first()
        )
        if decision is None:
            return 0
        req = decision.request
        ids = services._user_ids_with(policy.ARC_REVIEWER) | services._user_ids_with(policy.BOARD)
        emails = _emails(services._not_recused_ids(req, ids))
        where = _where(req)
    if services.permit_to_check(decision):  # one is on file, and nobody looked at it yet
        then = ", once a committee member has checked the uploaded township permit"
    elif decision.outcome == ArcState.APPROVED_PENDING_PERMIT:
        then = ", once the owner uploads the township permit"
    else:
        then = ""
    return _send(
        req,
        DEEMED_ABOUT,
        decision.pk,
        emails,
        subject=f"ARC request #{req.pk} was approved by the deadline",
        body=(
            f"The review period of ARC request #{req.pk}{where} ran out before the committee "
            f"decided, so the request is approved without a vote{then}.\n\n"
            f"See the request:\n{link(req)}"
        ),
        button="See the request",
    )
