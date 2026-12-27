"""The safety net for automatic monthly posting (rule ``dues.auto_post``, D48).

When automatic posting is on and this month's charge is not on every home
after the 1st's run, the board is told: once a month by email (sent at once,
never in the weekly digest, with a link to the signed-in page only), as a
My items entry until the month is posted, and as a health check so the
sysadmins get the usual health email and System status shows it. Everything
clears itself once the month is posted. Nothing here holds personal data.

With automatic posting off, a community that recorded its first charge date
(``golive.first_charge_on``) is told the same way when a month is on no home from
the ``MANUAL_FROM_DAY`` on: nothing else would say that nobody was charged
(D-GOLIVE-FIXES).
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community.rules import rule
from community.terms import charge_term, term_text

POST_ANCHOR = "#post-monthly"
# A board that posts by hand gets the 1st to do it before it is reminded.
MANUAL_FROM_DAY = 2


def daily_check(on: datetime.date | None = None) -> datetime.time:
    """When ledger.tasks.monthly_assessments_check runs (community time, core.job_times)."""
    from core import job_times

    return job_times.time_of("monthly_assessments_check", on)


def _now(now=None) -> datetime.datetime:
    return timezone.localtime(now or timezone.now())


def record_failure(period: str, reason: str, now=None) -> None:
    """The monthly task could not post: remember why (a reason code only)."""
    from ledger.models import AssessmentPostingCheck

    AssessmentPostingCheck.objects.update_or_create(
        period=period, defaults={"reason": reason, "failed_at": now or timezone.now()}
    )


def missed(now=None) -> dict | None:
    """This month's posting, if it looks missed; else None."""
    from ledger import go_live, services
    from ledger.models import AssessmentPostingCheck, PostingFailure

    if not rule("dues.auto_post"):
        return _missed_by_hand(now)
    status = services.auto_post_status(now)
    if go_live.period_before_first_charge(status["month"].year, status["month"].month):
        return None  # G3: nothing is posted before the portal's first charge
    if go_live.awaiting_first_charge_date(status["month"]):
        return None  # My items asks for the first charge date instead
    row = AssessmentPostingCheck.objects.filter(period=status["period"]).first()
    late = go_live.late_first_day(status["month"])
    if late and _now(now).date() <= late:
        # Nobody is charged yet: a date saved after the 1st posts on its own day. A
        # try on that day that failed is told at once.
        tried = bool(row and row.failed_at and timezone.localdate(row.failed_at) >= late)
        if _now(now).date() < late or not tried:
            return None
    # A recorded failure counts at once; otherwise only after the 1st's run.
    failed = bool(row and row.failed_at and not status["complete"])
    if not (status["missed"] or failed):
        return None
    reason = row.reason if row else PostingFailure.NOT_RUN
    from ledger.dues import amount_for

    month = status["month"]
    if reason == PostingFailure.NOT_RUN and not amount_for(month.year, month.month):
        reason = PostingFailure.NO_AMOUNT
    term = charge_term()
    return {
        **status,
        "reason": reason,
        "reason_text": PostingFailure(reason).label,
        "title": term_text(f"{status['month']:%B} {{term}} wasn't posted automatically", term),
    }


def _missed_by_hand(now=None) -> dict | None:
    """Automatic posting is off and this month is on no home, once the first charge
    date the board recorded has come."""
    from ledger import go_live, services

    first = go_live.first_charge_on()
    today = _now(now).date()
    if first is None or today <= first or today.day < MANUAL_FROM_DAY:
        return None
    if go_live.period_before_first_charge(today.year, today.month):
        return None
    status = services.auto_post_status(now)
    if status["homes"] or not status["missed"]:
        return None
    from ledger.dues import amount_for

    if not amount_for(today.year, today.month):
        return None  # no monthly charge to post: the Setup guide asks for the amount
    return {
        **status,
        "reason": "",
        "reason_text": "Automatic posting is off",
        "by_hand": True,
        "title": term_text(f"{status['month']:%B} {{term}} isn't posted yet", charge_term()),
    }


def next_run(status: dict) -> datetime.date:
    """The day the next automatic posting is due: the next 1st, or this month still when
    the first charge date was saved after the 1st and nobody is charged yet."""
    from ledger import go_live

    late = None if status["homes"] else go_live.late_first_day(status["month"])
    if late is None:
        return status["next"]
    now = _now()
    today = now.date()
    # The next daily check from the day on posts it.
    check = today if now.time() < daily_check(today) else today + datetime.timedelta(days=1)
    return max(late, check)


def health():
    """core.health check "Monthly assessment posting": only when it is on."""
    if not rule("dues.auto_post"):
        return None
    m = missed()
    if m:
        return False, f"{m['title']}: {m['reason_text'].lower()}"
    from ledger import services

    status = services.auto_post_status()
    if status["homes"]:
        return True, f"{status['month']:%B} posted to {status['homes']} homes"
    from ledger import go_live

    if go_live.awaiting_first_charge_date(status["month"]):
        return True, "Waiting for the first portal charge date"
    return True, f"Next run {next_run(status):%b %-d}"


def board_emails() -> list[str]:
    """Board members who can post the charge. The code has no narrower
    finance group than the board (officers are offices, not permissions)."""
    from accounts.models import User
    from core import policy

    out = []
    for user in User.objects.filter(is_active=True):
        groups = policy.roles_for(user).groups
        if policy.BOARD in groups and policy.can(user, "ledger.manage"):
            out.append(user.email)
    return out


def catch_up(now=None) -> int:
    """The daily check posts the month by itself when automatic posting is on
    and no home has this month's charge yet: the 1st's run was lost (the
    scheduler only makes up a run missed by a few minutes), or it failed and
    the cause is gone (the amount is set now). A month already on some homes
    is left to the board's Post button, as before. Returns the homes charged."""
    if not rule("dues.auto_post"):
        return 0
    from community.rules import rule_at
    from core.policy import SYSTEM
    from ledger import go_live, services
    from ledger.models import PostingFailure

    status = services.auto_post_status(now)
    month = status["month"]
    if status["homes"] or not status["missed"]:
        return 0
    # Switched on after the 1st's run (ledger.tasks.monthly_assessments):
    # nothing was lost, and this month is the board's to post. It starts by
    # itself with the next 1st. Not so for the very first charge, when its date
    # was saved after that run: it posts on its day.
    late = go_live.late_first_day(month)
    if late and _now(now).date() < late:
        return 0
    if not late and not rule_at("dues.auto_post", go_live.monthly_run(month)):
        return 0
    if go_live.period_before_first_charge(month.year, month.month):
        return 0
    if go_live.awaiting_first_charge_date(month):
        return 0
    try:
        return services.post_monthly_assessments(year=month.year, month=month.month, actor=SYSTEM)
    except services.LedgerError:
        from ledger.dues import amount_for

        amount = amount_for(month.year, month.month)
        reason = PostingFailure.ERROR if amount else PostingFailure.NO_AMOUNT
        record_failure(status["period"], reason, now)
        return 0
    except Exception:
        record_failure(status["period"], PostingFailure.ERROR, now)
        raise


def check_and_alert(now=None) -> bool:
    """Run daily and after the 1st's posting: email the board once a month
    while the month is missed. Returns True when an email went out."""
    from comms.notify import send_now
    from core import locks
    from core.email import mail_tried
    from ledger.models import AssessmentPostingCheck

    m = missed(now)
    if m is None:
        return False
    row, _ = AssessmentPostingCheck.objects.get_or_create(period=m["period"])
    if row.emailed_at is not None:
        return False
    link = settings.PORTAL_BASE_URL + reverse("ledger_home") + POST_ANCHOR
    term = charge_term()
    if m.get("by_hand"):
        settings_link = settings.PORTAL_BASE_URL + reverse("community_settings")
        why = (
            f"The monthly {{term}} for {m['month']:%B %Y} isn't on any home yet, so nobody has "
            "been charged. Automatic posting is off. To have it post itself on the 1st, "
            f"change that here:\n{settings_link}#rule-dues.auto_post\n\n"
        )
    else:
        from ledger import go_live

        late = go_live.late_first_day(m["month"])
        day = f"on {late:%B} {late.day}" if late else "on the 1st"
        why = (
            f"The monthly {{term}} for {m['month']:%B %Y} should have been posted automatically "
            f"{day}, but it isn't on every home yet. Reason: "
            f"{m['reason_text'].lower()}.\n\n"
        )
    body = term_text(
        f"{why}"
        f"Please post it now on Finance, Owner accounts:\n{link}\n\n"
        "Homes already charged for the month are skipped, so posting is safe to repeat. "
        "This email is sent once a month; the item stays in My items until the month is posted.",
        term,
    )
    # Held while it is sent, so the daily check and the monthly run at the same moment send
    # one. Noted only once it went: when the mail service failed, or the worker stopped in
    # between (#619), the next day's check tries again.
    waiting = AssessmentPostingCheck.objects.filter(pk=row.pk, emailed_at__isnull=True)
    with locks.held_alone(AssessmentPostingCheck, row.pk) as mine:
        if not mine or not waiting.exists():
            return False
        with mail_tried() as counts:
            send_now(
                board_emails(),
                subject=m["title"],
                body=body,
                board=True,
                area="Finance",
                urgent=True,
            )
        if counts.lost:
            return False
        waiting.update(emailed_at=now or timezone.now())
    return True
