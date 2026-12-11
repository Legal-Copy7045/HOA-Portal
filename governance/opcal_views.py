"""The base operational calendar page (0.94.0): the board's timing, the
proposed year of meetings and publications, and confirming it. Board and
manager read it (meeting.manage); only the board confirms (calendar.plan);
everyone else gets 404."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from community.rules import REGISTRY, rule_origin, rule_with_citation, value_display
from core import policy
from governance import opcal
from governance.services import GovernanceError
from operations.services import OperationsError

TIMING_KEYS = (
    "opcal.board_meetings",
    "opcal.meeting_week",
    "opcal.meeting_weekday",
    "opcal.meeting_time",
    "opcal.annual_meeting_month",
    "opcal.budget_meeting_days",
    "opcal.proposed_budget_days",
    "opcal.adopted_budget_days",
    "meeting.owner_notice_days",
)


def _timing() -> list[dict]:
    rows = []
    for key in TIMING_KEYS:
        spec = REGISTRY[key]
        value, citation = rule_with_citation(key)
        origin = rule_origin(key)
        shown = value_display(spec, value) if value not in (None, "") else "Not set"
        if spec.kind == "days" and value not in (None, ""):
            shown = f"{value} days"
        rows.append(
            {
                "key": key,
                "label": spec.shown_label,
                "value": shown,
                "citation": citation if origin in ("recorded", "pa_law") else "",
                "confirm": spec.cited and not citation,
            }
        )
    return rows


def _year(raw, today) -> int:
    years = opcal.choosable_years(today)
    try:
        year = int(str(raw).removeprefix("FY"))
    except ValueError:
        return opcal.default_year(today)
    return year if year in years else opcal.default_year(today)


def _overrides(post, proposed: opcal.Plan) -> dict[str, datetime.datetime]:
    """Meetings whose date or time was changed on the form."""
    out = {}
    for ln in proposed.meetings:
        if not ln.selectable:
            continue
        raw_day = (post.get(f"date_{ln.key}") or "").strip()
        raw_time = (post.get(f"time_{ln.key}") or "").strip()
        try:
            day = datetime.date.fromisoformat(raw_day) if raw_day else ln.on
            at = datetime.time.fromisoformat(raw_time) if raw_time else ln.starts
        except ValueError as exc:
            raise opcal.PlanError(f"{ln.title}: enter a date and a time.") from exc
        if day != ln.on or at != ln.starts:
            out[ln.key] = datetime.datetime.combine(day, at or opcal.meeting_time())
    return out


def _last_place() -> tuple[str, str]:
    from governance.models import Meeting, MeetingKind

    last = (
        Meeting.objects.filter(kind=MeetingKind.BOARD)
        .exclude(location="", join_url="")
        .order_by("-starts_at")
        .first()
    )
    return (last.location, last.join_url) if last else ("", "")


@login_required
def base_calendar(request):
    from django.utils import timezone

    user = request.user
    if not (policy.can(user, "meeting.manage") and policy.can(user, "meeting.view")):
        raise Http404
    today = timezone.localdate()
    can_plan = policy.can(user, "calendar.plan")
    source = request.POST if request.method == "POST" else request.GET
    year = _year(source.get("year", ""), today)
    location, join_url = _last_place()
    error = ""
    proposed = opcal.plan(year, today=today)
    ticked = {ln.key for ln in proposed.lines if ln.selectable}
    if request.method == "POST":
        policy.require(user, "calendar.plan")
        location = request.POST.get("location", "")[:200]
        join_url = request.POST.get("join_url", "")[:500]
        ticked = set(request.POST.getlist("line"))
        try:
            overrides = _overrides(request.POST, proposed)
            proposed = opcal.plan(year, overrides=overrides, today=today)
            made = opcal.confirm(
                year,
                sorted(ticked),
                actor=user,
                overrides=overrides,
                location=location,
                join_url=join_url,
                request=request,
                today=today,
            )
        except (opcal.PlanError, GovernanceError, OperationsError) as exc:
            # A meeting the calendar refused (its place or link) undoes the lot.
            error = str(exc)
        else:
            parts = []
            if made["meetings"]:
                parts.append(f"{made['meetings']} meeting(s) scheduled")
            if made["deadlines"]:
                parts.append(f"{made['deadlines']} deadline(s) added to Tasks and deadlines")
            if made["linked"]:
                parts.append(f"{made['linked']} already there and linked")
            messages.success(
                request,
                f"FY{year} base calendar confirmed: {', '.join(parts)}. No notice was sent: "
                "send each meeting's notice from its Notice step.",
            )
            return redirect(f"{reverse('base_calendar')}?year={year}")
    return render(
        request,
        "governance/base_calendar.html",
        {
            "plan": proposed,
            "year": year,
            "years": opcal.choosable_years(today),
            "timing": _timing(),
            "can_plan": can_plan,
            "can_change_timing": policy.can(user, "community.manage_rules"),
            "ticked": ticked,
            "location": location,
            "join_url": join_url,
            "error": error,
        },
        status=400 if error else 200,
    )
