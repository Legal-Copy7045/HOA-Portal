"""Sends and deliveries (0.109.0, D-SENDS): the page (comms/sends.py)."""

from __future__ import annotations

import datetime

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone

from comms import sends
from core import policy

WINDOW_DAYS = 7


def _day(value):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


@login_required
def sends_page(request):
    """Every email and letter handed to an outside service in a window of
    days (the last week by default), newest first, with the service's
    reference and whether it confirmed it; filtered by channel and state;
    an audited CSV export; and the Stripe reconciliation's last result."""
    policy.require(request.user, "comms.view_deliveries")
    today = timezone.localdate()
    end = min(_day(request.GET.get("to")) or today, today)
    start = _day(request.GET.get("from")) or end - datetime.timedelta(days=WINDOW_DAYS - 1)
    if start > end:
        start, end = end, start
    rows = sends.withhold_recused(request.user, sends.all_sends(start, end))
    channel = request.GET.get("channel", "")
    if channel in ("email", "mail"):
        rows = [r for r in rows if r.channel == channel]
    else:
        channel = ""
    show = request.GET.get("show", "")
    if show == "flagged":
        rows = [r for r in rows if r.flagged]
    else:
        show = ""
    from core.lists import csv_response, wants_csv

    if wants_csv(request):
        return csv_response(
            request,
            "sends",
            ["When", "Channel", "What", "About", "To", "Sent by", "Service", "Reference", "Status"],
            (
                [
                    timezone.localtime(r.at).strftime("%Y-%m-%d %H:%M"),
                    "Email" if r.channel == "email" else "Letter",
                    r.what,
                    r.about,
                    r.to,
                    r.by,
                    r.service,
                    r.reference,
                    r.label,
                ]
                for r in rows
            ),
            audit_kind="sends",
        )
    span = (end - start).days + 1

    def window(new_end):
        query = request.GET.copy()
        query.pop("from", None)
        query.pop("export", None)
        query["to"] = new_end.isoformat()
        return "?" + query.urlencode()

    export = request.GET.copy()
    export["from"], export["to"], export["export"] = start.isoformat(), end.isoformat(), "csv"
    return render(
        request,
        "comms/sends.html",
        {
            "rows": rows,
            "flagged": sum(1 for r in rows if r.flagged),
            "emails": sum(1 for r in rows if r.channel == "email"),
            "letters": sum(1 for r in rows if r.channel == "mail"),
            "start": start,
            "end": end,
            "channel": channel,
            "show": show,
            "payments": sends.payments_summary(),
            "can_payments": policy.can(request.user, "finance.view"),
            "email_hours": sends.EMAIL_CONFIRM_HOURS,
            "mail_hours": sends.MAIL_CONFIRM_HOURS,
            "older_url": window(start - datetime.timedelta(days=1)),
            "newer_url": window(min(end + datetime.timedelta(days=span), today))
            if end < today
            else "",
            "export_url": "?" + export.urlencode(),
            "can_activity": policy.can(request.user, "audit.view_activity"),
        },
    )
