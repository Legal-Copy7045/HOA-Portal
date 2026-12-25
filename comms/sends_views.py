"""Sends and deliveries (0.109.0, D-SENDS): the page (comms/sends.py)."""

from __future__ import annotations

import datetime

from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from comms import sends
from core import policy

WINDOW_DAYS = 7
SEARCH_DAYS = 90  # a search, or one person's emails, looks this far back by itself


def _day(value):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _person(request):
    """The one person asked for (?person=), through scoping: 404 otherwise."""
    from community.models import Person

    pk = request.GET.get("person", "")
    if not pk:
        return None
    return get_object_or_404(
        Person.objects.for_user(request.user), pk=int(pk) if pk.isascii() and pk.isdigit() else 0
    )


def _same_person(user, person) -> set[int]:
    """This record and those merged into it (D-MERGE)."""
    from community.models import Person

    merged = Person.objects.for_user(user).filter(merged_into=person)
    return {person.pk, *merged.values_list("pk", flat=True)}


@login_required
def sends_page(request):
    """Every email and letter handed to an outside service in a window of
    days (the last week by default), newest first, with the service's
    reference and whether it confirmed it; each email's subject and who it
    went to (D-SENT-LIST); searched by words, one person, channel and state;
    an audited CSV export; and the Stripe reconciliation's last result."""
    policy.require(request.user, "comms.view_deliveries")
    today = timezone.localdate()
    end = min(_day(request.GET.get("to")) or today, today)
    words = " ".join(request.GET.get("q", "").split())[:100]
    person = _person(request)
    days = SEARCH_DAYS if words or person else WINDOW_DAYS
    start = _day(request.GET.get("from")) or end - datetime.timedelta(days=days - 1)
    if start > end:
        start, end = end, start
    # Before any search or filter, so they never find what the viewer may not see.
    rows = sends.withhold(request.user, sends.all_sends(start, end))
    if person is not None:
        ids = _same_person(request.user, person)
        rows = [r for r in rows if r.person_ids & ids]
    if words:
        rows = sends.matching(rows, words)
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
            [
                "When",
                "Channel",
                "Subject",
                "What",
                "About",
                "To",
                "Address",
                "Sent by",
                "Service",
                "Reference",
                "Status",
            ],
            (
                [
                    timezone.localtime(r.at).strftime("%Y-%m-%d %H:%M"),
                    "Email" if r.channel == "email" else "Letter",
                    r.subject or r.no_subject,
                    r.what,
                    r.about,
                    "; ".join(p["name"] for p in r.recipients if p["name"]) or r.to,
                    "; ".join(p["address"] for p in r.recipients),
                    r.by,
                    r.service,
                    r.reference,
                    r.label,
                ]
                for r in rows
            ),
            audit_kind="sends",
        )

    def window(new_end):
        query = request.GET.copy()
        query.pop("from", None)
        query.pop("export", None)
        query["to"] = new_end.isoformat()
        return "?" + query.urlencode()

    export = request.GET.copy()
    export["from"], export["to"], export["export"] = start.isoformat(), end.isoformat(), "csv"
    flagged = request.GET.copy()
    flagged.pop("export", None)
    flagged["show"] = "flagged"  # the same days: only chosen dates are in the address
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
            "flagged_url": "?" + flagged.urlencode(),
            # Only dates the viewer chose go along with a search.
            "chosen_from": start.isoformat() if _day(request.GET.get("from")) else "",
            "chosen_to": end.isoformat() if _day(request.GET.get("to")) else "",
            "q": words,
            "person": person,
            "filtered": bool(channel or show or words or person),
            "payments": sends.payments_summary(),
            "can_payments": policy.can(request.user, "finance.view"),
            "email_hours": sends.EMAIL_CONFIRM_HOURS,
            "mail_hours": sends.MAIL_CONFIRM_HOURS,
            "older_url": window(start - datetime.timedelta(days=1)),
            # The page it opens shows ``days`` days: a longer step would skip some (#523).
            "newer_url": window(min(end + datetime.timedelta(days=days), today))
            if end < today
            else "",
            "export_url": "?" + export.urlencode(),
            "can_activity": policy.can(request.user, "audit.view_activity"),
        },
    )
