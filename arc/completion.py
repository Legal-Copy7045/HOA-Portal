"""Marking an approved ARC project complete (owner 2026-12-14, 0.108.0).

The owner of the home marks their own approved project complete (as the
committee could already). Until then the applicant is reminded: after the
planned completion date they gave, or three months after the approval when
they gave none, then every three months (:data:`REMIND_MONTHS`). Eighteen
months after the approval (:data:`AUTO_COMPLETE_MONTHS`) the portal marks it
complete on its own, with a note on the history. A denied project is never
completed. Emails carry a link only.
"""

from __future__ import annotations

import datetime
import logging

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import timezone

from arc.models import ArcRequest, ArcState, CompletionReminder
from audit.services import record_event
from core import reminders
from core.policy import SYSTEM
from core.scoping import system_access
from core.site_name import short_name
from core.workflow import WorkflowError

logger = logging.getLogger(__name__)

REMIND_MONTHS = 3
AUTO_COMPLETE_MONTHS = 18
# A reminder that reached only some of the applicant's addresses is tried again at the others
# on this many days after its first try; then it counts as sent (an address that never works must
# not put off the next reminder).
TRY_AGAIN_DAYS = 3
ABOUT = "arc_completion"  # the reminder emails' own tag: which address already has this one
OPEN_APPROVED = (ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS, ArcState.APPEAL_DECIDED)
AUTO_NOTE = "Marked complete automatically 18 months after the approval."


def approved_on(req: ArcRequest) -> datetime.date | None:
    """The day of the approval the work follows (the latest decision)."""
    with system_access("arc completion: decisions"):
        latest = req.decisions.order_by("-decided_at", "-id").first()
    if latest is None or latest.outcome == ArcState.DENIED:
        return None
    return timezone.localdate(latest.decided_at)


def first_reminder_on(req: ArcRequest) -> datetime.date | None:
    approved = approved_on(req)
    if approved is None:
        return None
    if req.planned_completion:
        return req.planned_completion + datetime.timedelta(days=1)
    return approved + relativedelta(months=REMIND_MONTHS)


def next_reminder_on(req: ArcRequest) -> datetime.date | None:
    """When the applicant is next reminded, or None (not an approved project)."""
    first = first_reminder_on(req)
    if first is None:
        return None
    with system_access("arc completion reminders"):
        last = CompletionReminder.objects.filter(request=req).order_by("-created_at", "-id").first()
    if last is None:
        return first
    return timezone.localdate(last.created_at) + relativedelta(months=REMIND_MONTHS)


def auto_complete_on(req: ArcRequest) -> datetime.date | None:
    approved = approved_on(req)
    return None if approved is None else approved + relativedelta(months=AUTO_COMPLETE_MONTHS)


def _addresses(req: ArcRequest) -> list[str]:
    """The applicant's, while they still own the home (a buyer is never
    reminded of the seller's project). Review 12-28 (S7): when the applicant
    left the deed and someone who owned the home with them still does, the
    request stays open and theirs to act on, so it goes to those owners (never
    to someone who bought in since, and never to a bounced address)."""
    from arc import approval_notice
    from arc.notify import _addresses as person_addresses
    from community.models import Ownership

    with system_access("arc completion reminder: applicant"):
        owns = (
            Ownership.objects.filter(person_id=req.applicant_id, lot_id=req.lot_id)
            .active()
            .exists()
        )
        if owns:
            return person_addresses(req.applicant)
    today = timezone.localdate()
    rows = approval_notice._ownerships([req.lot_id]).get(req.lot_id, [])
    stayed = [
        p
        for p in approval_notice._active_on(rows, today)
        if p != req.applicant_id and approval_notice._their_time(p, rows, req, today)
    ]
    # Their own home's request, which they can resubmit or withdraw: like the
    # applicant, whether or not they chose email for official notices.
    targets = approval_notice.email_targets(stayed, consent_needed=False)
    out: list[str] = []
    for person_id in stayed:
        for address in targets.get(person_id, []):
            if address.lower() not in [a.lower() for a in out]:
                out.append(address)
    return out


def _already_told(req: ArcRequest, due: datetime.date) -> dict[str, datetime.datetime]:
    """The addresses (hashes) this reminder, due on ``due``, already went to, and when."""
    from comms.models import OutgoingEmail

    since = timezone.make_aware(datetime.datetime.combine(due, datetime.time.min))
    with system_access("arc completion reminder: addresses already told"):
        return dict(
            OutgoingEmail.objects.filter(about=f"{ABOUT}:{req.pk}", sent_at__gte=since)
            .order_by("-sent_at")
            .values_list("address_hash", "sent_at")
        )


def _email(req: ArcRequest, addresses: list[str]) -> tuple[int, int]:
    from core.text import single_line

    link = settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk])
    title = single_line(req.title)
    short_title = title if len(title) <= 60 else title[:59].rstrip() + "…"
    subject = f"[{short_name()}] Is your project finished? “{short_title}”"[:200]
    body = (
        f"Your approved project “{title}” is not marked complete yet.\n\n"
        "What to do: once the work is finished, sign in and press Mark my project complete:\n"
        f"{link}\n\nNot finished yet? Nothing to do now: we'll remind you again in "
        f"{REMIND_MONTHS} months. A project not marked complete within "
        f"{AUTO_COMPLETE_MONTHS} months of its approval is marked complete automatically."
        f"\n\n-- \n{settings.SITE_NAME}"
    )
    from core.email import mail_about

    sent = failed = 0
    for address in addresses:
        try:
            with mail_about(ABOUT, req.pk):
                sent += send_mail(subject, body, None, [address])
        except Exception:  # one bad address never stops the rest
            failed += 1
            logger.warning("arc.completion_reminder_email_failed", extra={"request_id": req.pk})
    return sent, failed


def _open_approved() -> list[ArcRequest]:
    with system_access("arc completion sweep"):
        return list(ArcRequest.objects.filter(state__in=OPEN_APPROVED).select_related("lot"))


def reminder_needed(args, user=None) -> bool:
    """Whether the project is approved and still not marked complete (``core.reminders``)."""
    with system_access("arc completion reminder still needed"):
        return ArcRequest.objects.filter(pk=args[0], state__in=OPEN_APPROVED).exists()


def run_reminders(today: datetime.date | None = None) -> int:
    """Daily (with the approval reminders; paused on the test box): remind
    each applicant whose reminder is due. Returns the emails sent."""
    from comms import bounces

    today = today or timezone.localdate()
    sent = broken = 0
    for req in _open_approved():
        try:
            due = next_reminder_on(req)
            if due is None or due > today:
                continue
            # Marked complete or withdrawn since the list was read.
            if not reminders.still(reminders.ref("arc_completion", req.pk)):
                continue
            told = _already_told(req, due)
            addresses = [a for a in _addresses(req) if bounces.address_hash(a) not in told]
            emailed, failed = _email(req, addresses)
            sent += emailed
            reached = emailed + len(told)
            # From the first address it reached, not the due date: that can be long past.
            began = timezone.localdate(min(told.values())) if told else today
            # Only while the mail record names everyone it reached: without that the next
            # run would write to them again.
            known = not emailed or len(_already_told(req, due)) >= reached
            again = known and (today - began).days < TRY_AGAIN_DAYS
            if failed and (not reached or again):
                # Tried again on the next run, only where it did not go. One the message
                # hold kept did not fail: it waits there, and is not made again every day.
                continue
            with system_access("arc completion reminder"):
                CompletionReminder.objects.create(request=req, emailed=reached)
            record_event(
                "arc.completion_reminded", actor=None, target=req, metadata={"emailed": reached}
            )
        except Exception:  # one request's failure never stops the rest
            logger.exception("arc.completion_reminder_failed", extra={"request_id": req.pk})
            broken += 1
    if broken:  # run again for these only (D-FAILED-WORK)
        raise RuntimeError(f"{broken} completion reminder(s) failed")
    return sent


def auto_complete(today: datetime.date | None = None) -> int:
    """Daily: approved projects not marked complete 18 months after the
    approval are marked complete by the portal."""
    from arc.services import ARC

    today = today or timezone.localdate()
    done = 0
    for req in _open_approved():
        when = auto_complete_on(req)
        if when is None or when > today:
            continue
        try:
            ARC.apply(req, "auto_complete", actor=SYSTEM, note=AUTO_NOTE)
        except WorkflowError:
            continue
        done += 1
    return done
