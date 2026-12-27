"""Appeals made plain (D-APPEAL-CLEAR, owner 2026-12-24).

- When an owner appeals, the board members who may decide it are emailed
  (``tell_board``; My items asks them too, core/my_items.py).
- One reminder a week before the appeal deadline of a denial, to the owners
  its decision email went to who still own the home (``run_reminders``).
"""

from __future__ import annotations

import datetime
import logging

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from core.scoping import system_access
from core.site_name import short_name

logger = logging.getLogger(__name__)

BOARD_ABOUT = "arc_appeal"
REMINDER_ABOUT = "arc_appeal_reminder"
REMIND_DAYS = 7  # before the appeal deadline
CHANNEL = "appeal"  # ApprovalReminder.channel of an appeal reminder


def appeal_link(req) -> str:
    return settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk]) + "#appeal"


def filed(req):
    """The step in which the owner appealed (its note is their reason), or None."""
    from core.models import WorkflowEvent

    return (
        WorkflowEvent.objects.filter(workflow="arc", object_id=str(req.pk), action="appeal")
        .select_related("actor")
        .order_by("-created_at", "-pk")
        .first()
    )


# --- The board is told -----------------------------------------------------------------------


def tell_board(req) -> None:
    """Called in the appeal's own transaction: the job is saved with it, so
    neither exists without the other."""
    from comms.tasks import send_arc_appeal_email

    send_arc_appeal_email.defer(request_id=req.pk)


def _told(area: str, pk: int) -> set[str]:
    """The addresses (hashes) the email about this record already went to."""
    from comms.models import OutgoingEmail

    return set(
        OutgoingEmail.objects.filter(about=f"{area}:{pk}").values_list("address_hash", flat=True)
    )


def send_board_email(request_id: int) -> int:
    """Email each board member who may decide the appeal and has not voted,
    once. One address's failure never stops the others; it raises at the end,
    so the job is tried again and skips those already told."""
    from django.contrib.auth import get_user_model

    from arc import services
    from arc.models import ArcRequest, ArcState, VoteStage
    from comms import bounces
    from comms.notify import mail_board
    from core.email import mail_about

    with system_access("ARC appeal: tell the board"):
        req = ArcRequest.objects.select_related("lot").filter(pk=request_id).first()
        if req is None or req.state != ArcState.APPEAL:
            return 0  # decided meanwhile
        voted = {v.voter_id for v in services.votes_now(req, VoteStage.APPEAL)}
        ids = services.eligible_ids(req, VoteStage.APPEAL) - voted
        emails = sorted(
            get_user_model()
            .objects.filter(pk__in=ids, is_active=True)
            .exclude(email="")
            .values_list("email", flat=True)
        )
        told = _told(BOARD_ABOUT, req.pk)
        where = req.lot.street_address
    at = f" for {where}" if where else ""
    meeting = req.referred_stage == VoteStage.APPEAL
    body = (
        f"An owner appealed the architectural committee's decision on ARC request #{req.pk}{at}. "
        "The board decides it.\n\n"
        + (
            "Too few board members may decide it on their own, so it is voted on at "
            "the next board meeting. Read the owner's reason before then:"
            if meeting
            else "Sign in, read the owner's reason and vote:"
        )
        + f"\n{appeal_link(req)}\n\n-- \n{settings.SITE_NAME}"
    )
    button = "Read the appeal" if meeting else "Read the appeal and vote"
    sent, failed = 0, None
    for email in emails:
        if bounces.address_hash(email) in told:
            continue
        try:
            with mail_about(BOARD_ABOUT, req.pk):
                sent += mail_board(
                    {email},
                    subject=f"Appeal to decide: ARC request #{req.pk}",
                    body=body,
                    fail_silently=False,
                    buttons={appeal_link(req): button},
                    area="Architectural review",
                    audience=emails,
                )
        except Exception as exc:
            failed = exc
    if failed is not None:
        raise failed
    return sent


# --- One reminder before the deadline ----------------------------------------------------------


def _reminder_email(req, today: datetime.date) -> tuple[str, str]:
    from arc.notify import _home
    from arc.services import long_date
    from core.text import single_line

    title = single_line(req.title)
    short_title = title if len(title) <= 60 else title[:59].rstrip() + "\u2026"
    home = _home(req)
    at = f" at {home}" if home else ""
    days = (req.appeal_due_on - today).days
    left = {0: "Last day", 1: "One day left", 7: "One week left"}.get(days, f"{days} days left")
    subject = f"[{short_name()}] {left} to appeal: \u201c{short_title}\u201d"
    body = (
        f"The architectural committee denied the request \u201c{title}\u201d{at}. If you "
        "disagree, you can still appeal to the board.\n\n"
        f"Appeal by: {long_date(req.appeal_due_on)}\n\n"
        "Sign in, say why you disagree and press Appeal to the board. You can appeal once: "
        "the board's decision is final. If you accept the committee's decision, there is "
        f"nothing to do.\n\n{appeal_link(req)}\n\n-- \n{settings.SITE_NAME}"
    )
    return subject[:200], body


def _due(today: datetime.date) -> list[tuple]:
    """[(request, its denial)] whose reminder is due today: denied, at most a
    week left, an appeal period longer than that week, not reminded yet."""
    from arc.approval_notice import latest_decision
    from arc.models import ApprovalReminder, ArcRequest, ArcState

    out = []
    for req in (
        ArcRequest.objects.filter(
            state=ArcState.DENIED,
            appeal_due_on__gte=today,
            appeal_due_on__lte=today + datetime.timedelta(days=REMIND_DAYS),
        )
        .select_related("lot", "applicant")
        .order_by("pk")
    ):
        decision = latest_decision(req)
        if decision is None or decision.outcome != ArcState.DENIED or decision.is_appeal:
            continue
        decided = timezone.localdate(decision.decided_at)
        if (req.appeal_due_on - decided).days <= REMIND_DAYS:
            continue  # the decision email itself is that recent
        if ApprovalReminder.objects.filter(decision=decision, channel=CHANNEL).exists():
            continue
        out.append((req, decision))
    return out


def _remind(req, decision, today: datetime.date) -> int:
    from django.core.mail import EmailMessage

    from arc.approval_notice import email_targets, owners_still
    from arc.models import ApprovalReminder
    from audit.services import record_event
    from comms import bounces
    from core.email import NOTICE, mail_about, mail_kind

    owners = owners_still(req, decision)  # only an owner may appeal
    # The applicant whatever their choice, as the decision email; never a login
    # switched off nor a bounced address.
    targets = email_targets([p for p in owners if p != req.applicant_id])
    if req.applicant_id in owners:
        targets |= email_targets([req.applicant_id], consent_needed=False)
    told = _told(REMINDER_ABOUT, decision.pk)
    reached, sent, failed = len(told), 0, 0
    seen: set[str] = set()
    subject, body = _reminder_email(req, today)
    for address in [a for pid in owners for a in targets.get(pid, [])]:
        if address.lower() in seen:
            continue
        seen.add(address.lower())
        if bounces.address_hash(address) in told:
            continue
        message = EmailMessage(subject, body, None, [address])
        message.portal_buttons = {appeal_link(req): "Open my appeal form"}
        try:
            with mail_kind(NOTICE), mail_about(REMINDER_ABOUT, decision.pk):
                sent += message.send()
        except Exception:  # one bad address never stops the rest
            failed += 1
            logger.warning("arc.appeal_reminder_email_failed", extra={"decision_id": decision.pk})
    if not seen or (failed and today < req.appeal_due_on):
        return sent  # nobody to email, or tried again tomorrow where it did not go
    try:
        with transaction.atomic():
            ApprovalReminder.objects.create(
                decision=decision, number=1, channel=CHANNEL, recipients=reached + sent
            )
            record_event(
                "arc.appeal_reminded",
                target=req,
                metadata={"decision_id": decision.pk, "emailed": reached + sent},
            )
    except IntegrityError:
        pass  # another run recorded it
    return sent


def reminder_needed(args, user=None) -> bool:
    """Whether this denial can still be appealed (``core.reminders``)."""
    from arc.approval_notice import latest_decision
    from arc.models import ArcRequest, ArcState

    with system_access("ARC appeal reminder still needed"):
        req = ArcRequest.objects.filter(decisions__pk=args[0], state=ArcState.DENIED).first()
        return bool(
            req
            and req.appeal_due_on
            and req.appeal_due_on >= timezone.localdate()
            and latest_decision(req).pk == int(args[0])
        )


def run_reminders(today: datetime.date | None = None) -> int:
    """Daily, with the approval reminders (paused on the test box). Returns the
    emails sent; one request's failure never stops the rest."""
    from core import reminders

    today = today or timezone.localdate()
    sent = failed = 0
    with system_access("ARC appeal reminders"):
        for req, decision in _due(today):
            try:
                # Appealed or withdrawn since the list was read: nothing to remind.
                if reminders.needed(reminders.ref("arc_appeal", decision.pk)):
                    sent += _remind(req, decision, today)
            except Exception:
                logger.exception("arc.appeal_reminder_failed", extra={"request_id": req.pk})
                failed += 1
    if failed:  # run again for these only (D-FAILED-WORK)
        raise RuntimeError(f"{failed} appeal reminder(s) failed")
    return sent
