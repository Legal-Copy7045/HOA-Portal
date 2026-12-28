"""My requests as one list (D-MENUS, owner 2026-12-02): a person's own
questions and requests to the board, ARC requests and violations, with filter
chips All / Requests / ARC / Violations and their counts. Each row links to
its existing detail page.

Read-only, and only through scoped querysets narrowed to the person's own
homes (``core.scoping.own_records``): another home's items never show, also
for a board member or the manager looking at their own side.
"""

from __future__ import annotations

import datetime

from django.urls import reverse
from django.utils import timezone

from arc import shown
from arc.models import OPEN_STATES as ARC_OPEN
from core import features, policy
from core.scoping import own_records

ALL, REQUESTS, ARC, VIOLATIONS = "all", "requests", "arc", "violations"
LABELS = {ALL: "All", REQUESTS: "Requests", ARC: "ARC", VIOLATIONS: "Violations"}
# Open states of each kind (the same as their own lists' "Open" tab).
VIOLATION_OPEN = ("open", "noticed", "responded", "hearing")
LIMIT = 200  # per kind; a home has a handful


def kinds(user, request=None) -> list[str]:
    """The kinds this person has on My requests, in chip order. ARC only for
    those who may submit an ARC request (owners); violations for those who
    see their home's records (owners and account contacts); never a kind
    whose optional feature is off."""
    out = [REQUESTS]
    if policy.can(user, "arc.submit") and features.url_name_enabled("arc_list", request):
        out.append(ARC)
    if policy.can(user, "lot.view_own") and features.url_name_enabled("violations", request):
        out.append(VIOLATIONS)
    return out


def _when(value) -> datetime.date | None:
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return timezone.localdate(value)
    return value


def _request_rows(qs) -> list[dict]:
    from operations.services import owner_statuses

    reqs = list(qs[:LIMIT])
    # WP-HOME-021: one plain status ("Answered Dec 5, waiting for you"), and
    # no due date once answered.
    statuses = owner_statuses(reqs)
    out = []
    for r in reqs:
        out.append(
            {
                "kind": REQUESTS,
                "kind_label": r.get_request_type_display(),
                "title": r.subject,
                "detail": "",
                "url": reverse("request_detail", args=[r.pk]),
                "home": r.lot.label,
                "date": _when(r.created_at),
                "due_label": "Respond by",
                "due": None if r.first_response_at or not r.is_open else r.respond_by,
                "overdue": bool(not r.first_response_at and r.is_overdue),
                "state": r.state,
                "state_label": statuses[r.pk],
            }
        )
    return out


def _arc_rows(user, show: str) -> list[dict]:
    from arc.models import ArcRequest

    qs = own_records(ArcRequest.objects.for_user(user), user).select_related("lot")
    if show == "open":
        qs = qs.filter(state__in=ARC_OPEN)
    elif show == "closed":
        qs = qs.exclude(state__in=ARC_OPEN)
    return [
        {
            "kind": ARC,
            "kind_label": "ARC request",
            "title": r.title,
            "detail": "",
            "url": reverse("arc_detail", args=[r.pk]),
            "home": r.lot.label,
            "date": _when(r.created_at),
            "due_label": "Decision due",
            "due": shown.decision_due(r),
            "overdue": False,
            "state": shown.badge_state(r),
            "state_label": shown.label(r),
        }
        for r in qs.order_by("-created_at")[:LIMIT]
    ]


def _violation_rows(user, show: str) -> list[dict]:
    from compliance.models import Violation
    from compliance.services import open_as_read, rows_as_read

    qs = own_records(Violation.objects.for_user(user), user).select_related("lot")
    if show == "open":
        qs = qs.filter(open_as_read(user, VIOLATION_OPEN))
    elif show == "closed":
        qs = qs.exclude(open_as_read(user, VIOLATION_OPEN))
    today = timezone.localdate()
    return [
        {
            "kind": VIOLATIONS,
            "kind_label": "Violation",
            "title": v.get_category_display(),
            "detail": v.description[:80],
            "url": reverse("violation_detail", args=[v.pk]),
            "home": v.lot.label,
            "date": v.observed_on,
            "due_label": "Fix by",
            "due": v.cure_by if v.state in VIOLATION_OPEN else None,
            "overdue": bool(v.cure_by and v.cure_by < today and v.state in VIOLATION_OPEN),
            "state": v.state,
            "state_label": v.get_state_display(),
        }
        for v in rows_as_read(user, qs.order_by("-observed_on", "-pk")[:LIMIT])
    ]


def combined(request, requests_qs, show: str) -> dict:
    """The rows of the chosen chip and every chip with its count (under the
    same Open / Closed / All tab). ``requests_qs`` is the view's own scoped
    list of the person's requests, already filtered by that tab."""
    user = request.user
    available = kinds(user, request)
    rows = {REQUESTS: _request_rows(requests_qs)}
    if ARC in available:
        rows[ARC] = _arc_rows(user, show)
    if VIOLATIONS in available:
        rows[VIOLATIONS] = _violation_rows(user, show)
    chosen = request.GET.get("kind", ALL)
    if chosen not in available:
        chosen = ALL
    every = [r for k in available for r in rows[k]]
    shown = every if chosen == ALL else rows[chosen]
    shown.sort(key=lambda r: r["date"] or datetime.date.min, reverse=True)
    chips = []
    if len(available) > 1:
        chips = [{"key": ALL, "label": LABELS[ALL], "count": len(every)}] + [
            {"key": k, "label": LABELS[k], "count": len(rows[k])} for k in available
        ]
    return {
        "rows": shown,
        "chips": chips,
        "kind": chosen,
        "kinds": available,
        # A Home column only for someone with more than one home.
        "homes": len({r["home"] for r in every}) > 1,
    }
