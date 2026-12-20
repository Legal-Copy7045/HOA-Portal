"""The email usage counter (owner 2026-12-08, 0.87.0), for every provider.

Counts the portal's accepted outgoing email from the append-only
``OutgoingEmail`` records (counts only: no address, subject or text), per
calendar day and per calendar month in the community's time zone
(``community.site_time``). Each recipient counts, as providers count their
quotas; an email the pre-launch message hold kept back (D173) is not counted.

The limits are two operational rules (Server warnings, no citation):
``email.daily_limit`` and ``email.monthly_limit``. ``0`` uses the provider's
own figure: SMTP2Go 200 a day and 1,000 a month (its free plan, as the owner
noted), Amazon SES the 24-hour quota GetAccount last reported (no monthly
figure), plain SMTP none. The board sets them on the setup wizard's Server
warnings step; a board member or a sysadmin also sets them on System status
(``set_limits``: audited, not an elevated action).

When a day or a month reaches 80% of its limit, and again at 100%, the board
is emailed once for that period and threshold (``EmailUsageNotice``, unique);
sysadmins see the health check "Email usage" failing on their dashboard and
System status while it lasts (a sysadmin has no My items). The warning never stops or
delays any email: sending does not read this module; the check runs in the
worker every five minutes (comms.tasks.poll_email_activity).
"""

from __future__ import annotations

import datetime
import logging

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from core.scoping import system_access

logger = logging.getLogger(__name__)

DAILY_RULE = "email.daily_limit"
MONTHLY_RULE = "email.monthly_limit"
THRESHOLDS = (80, 100)
PERMISSION = "email.usage_limits"
# The provider's own figures when the rule is 0: (daily, monthly). SES's daily
# figure is its reported quota (EmailProviderState.ses_daily_quota).
PROVIDER_DEFAULTS = {"smtp2go": (200, 1000), "ses": (None, None), "smtp": (None, None)}


class UsageError(Exception):
    """A limit could not be saved; the message is safe to show."""


def _zone():
    from community import site_time

    return site_time.zone()


def periods(now=None) -> dict:
    """The current day's and month's start and end (aware datetimes) and
    their first dates, in the community's time zone."""
    zone = _zone()
    local = (now or timezone.now()).astimezone(zone)
    day = local.date()
    first = day.replace(day=1)
    next_month = (first + datetime.timedelta(days=32)).replace(day=1)

    def at(d):
        return datetime.datetime.combine(d, datetime.time.min, tzinfo=zone)

    return {
        "day": (day, at(day), at(day + datetime.timedelta(days=1))),
        "month": (first, at(first), at(next_month)),
    }


def _count(start, end) -> int:
    from comms.models import OutgoingEmail

    with system_access("email usage counts"):
        total = (
            OutgoingEmail.objects.filter(sent_at__gte=start, sent_at__lt=end)
            .exclude(provider="held")
            .aggregate(n=Sum("recipients"))["n"]
        )
    return int(total or 0)


def counts(now=None) -> dict:
    """{"today": n, "month": n}: recipients of accepted email."""
    p = periods(now)
    return {"today": _count(*p["day"][1:]), "month": _count(*p["month"][1:])}


def _provider() -> str:
    from comms import email_api

    api = email_api.selected()
    return api.PROVIDER if api is not None else "smtp"


def limits() -> dict:
    """{"daily": int | None, "monthly": int | None, "daily_from": "rule" |
    "provider" | "", "monthly_from": ...}."""
    from comms.models import EmailProviderState
    from community.rules import rule

    provider = _provider()
    daily, monthly = PROVIDER_DEFAULTS.get(provider, (None, None))
    if provider == "ses":
        state = EmailProviderState.objects.filter(pk=1).first()
        daily = state.ses_daily_quota if state and state.ses_daily_quota else None
    out = {}
    for name, key, default in (("daily", DAILY_RULE, daily), ("monthly", MONTHLY_RULE, monthly)):
        value = int(rule(key) or 0)
        if value > 0:
            out[name], out[f"{name}_from"] = value, "rule"
        elif default:
            out[name], out[f"{name}_from"] = int(default), "provider"
        else:
            out[name], out[f"{name}_from"] = None, ""
    return out


def _percent(count: int, limit) -> int | None:
    return None if not limit else (count * 100) // limit


def overview(now=None) -> dict:
    """System status's Email card: today and this month against the limits."""
    c, lim = counts(now), limits()
    return {
        "today": c["today"],
        "month": c["month"],
        "daily_limit": lim["daily"],
        "monthly_limit": lim["monthly"],
        "daily_from": lim["daily_from"],
        "monthly_from": lim["monthly_from"],
        "daily_percent": _percent(c["today"], lim["daily"]),
        "monthly_percent": _percent(c["month"], lim["monthly"]),
    }


def check(now=None) -> list:
    """Tell the board once per period and threshold that use reached 80% or
    100% of a limit. Returns the notices made now. Sending is unchanged."""
    from comms.models import EmailUsageNotice

    now = now or timezone.now()
    p, c, lim = periods(now), counts(now), limits()
    made = []
    for period, count, limit in (
        ("day", c["today"], lim["daily"]),
        ("month", c["month"], lim["monthly"]),
    ):
        pct = _percent(count, limit)
        if pct is None:
            continue
        reached = [t for t in THRESHOLDS if pct >= t]
        if not reached:
            continue
        top = max(reached)
        new = []
        for threshold in reached:  # a jump straight to 100% also settles 80%
            try:
                with transaction.atomic():
                    row = EmailUsageNotice.objects.create(
                        period=period,
                        period_start=p[period][0],
                        percent=threshold,
                        count=count,
                        limit=limit,
                        provider=_provider(),
                        told_at=now,
                    )
            except IntegrityError:  # told already for this period and threshold
                continue
            new.append(row)
        if any(r.percent == top for r in new):
            notice = next(r for r in new if r.percent == top)
            _tell_board(notice)
            made.append(notice)
    return made


def _words(notice) -> tuple[str, str]:
    period = "today" if notice.period == "day" else "this month"
    limit_name = "daily" if notice.period == "day" else "monthly"
    subject = f"Email use reached {notice.percent}% of the {limit_name} limit"
    body = (
        f"The portal has sent {notice.count:,} emails {period}; the {limit_name} limit is "
        f"{notice.limit:,} ({notice.percent}%).\n\n"
        "Nothing has been stopped or delayed: the portal keeps sending. If the email "
        "provider's own limit is reached, the provider may refuse or hold messages until the "
        "period ends. A sysadmin can check the provider's plan, and the limit the portal "
        "warns at is on System administration (Email) and in Community setup, Server warnings."
    )
    return subject, body


def _tell_board(notice) -> None:
    from django.urls import reverse

    from core import delayed

    subject, body = _words(notice)
    delayed.tell_board(subject, body, reverse("sysadmin_area", args=["usage"]) + "#email")
    from audit.models import Channel
    from audit.services import record_event

    record_event(
        "comms.email_usage_warned",
        actor=None,
        channel=Channel.WORKER,
        metadata={
            "period": notice.period,
            "percent": notice.percent,
            "count": notice.count,
            "limit": notice.limit,
            "provider": notice.provider,
        },
    )


def health(now=None):
    """core.health "Email usage" (sysadmins' dashboard and System status):
    hidden when there is no limit; failing while today's or this month's use
    is at 80% or more of its limit (a warning: nothing is stopped)."""
    view = overview(now)
    parts, near = [], []
    for name, count, limit, pct in (
        ("today", view["today"], view["daily_limit"], view["daily_percent"]),
        ("this month", view["month"], view["monthly_limit"], view["monthly_percent"]),
    ):
        if not limit:
            continue
        parts.append(f"{name} {count:,} of {limit:,} ({pct}%)")
        if pct >= THRESHOLDS[0]:
            near.append(name)
    if not parts:
        return None
    if near:
        return False, (
            f"Email use is near or over its limit {' and '.join(near)}: "
            + "; ".join(parts)
            + ". Nothing is stopped; the board was told. Check the email provider's plan or "
            "the limits on System administration (Email)"
        )
    return True, "Sent " + "; ".join(parts)


def set_limits(*, daily, monthly, actor, request=None) -> None:
    """A board member or a sysadmin sets the two limits (0 = the provider's
    figure). Audited through the rules (community.rule_changed)."""
    from community import services

    values = {}
    for key, raw in ((DAILY_RULE, daily), (MONTHLY_RULE, monthly)):
        text = str(raw if raw is not None else "").strip() or "0"
        if not text.isdigit() or len(text) > 9:
            raise UsageError("Enter each limit as a whole number (0 uses the provider's own).")
        values[key] = text
    try:
        services.set_email_limits(values=values, actor=actor, request=request)
    except services.CommunityError as exc:
        raise UsageError(str(exc)) from exc
