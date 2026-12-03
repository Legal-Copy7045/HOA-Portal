"""Who can do what (D113): the role map (board, manager, auditor, sysadmin) and
the simplified page everyone signed in can read. Both are generated live from
``core.policy`` by ``core.role_map``; nothing here lists a permission."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from core import policy, role_map


def _params(request) -> tuple[str, str, str]:
    role = request.GET.get("role", "")[:40]
    area = request.GET.get("area", "")[:80]
    query = request.GET.get("q", "")[:80]
    if role not in role_map.ROLES:
        role = ""
    if area not in role_map.AREA_NAMES:
        area = ""
    return role, area, query


def _own_role(user, allowed: tuple[str, ...]) -> str:
    """The role a phone opens on: the viewer's own, else the first allowed."""
    groups = policy.roles_for(user).groups
    for key in allowed:
        if key in groups:
            return key
    return allowed[0]


def _default_role(user, resident_only: bool) -> str:
    """WD-BOARD-018 (0.68.0): with no role asked for, the page opens on the
    viewer's own role (the widest one they hold: a board member who owns a
    home opens on Board member); "" (every role) when they hold none of the
    page's columns. Presentation only."""
    groups = policy.roles_for(user).groups
    columns = [c.key for c in role_map.ROLE_COLUMNS if c.resident or not resident_only]
    for key in reversed(columns):
        if key in groups:
            return key
    return ""


def _render(request, *, resident_only: bool):
    role, area, query = _params(request)
    if "role" not in request.GET:
        role = _default_role(request.user, resident_only)
    thresholds = role_map.current_thresholds()
    data = role_map.build(
        role=role, area=area, query=query, resident_only=resident_only, thresholds=thresholds
    )
    allowed = tuple(c.key for c in data["columns"])
    phone_role = role or _own_role(request.user, allowed)
    # WT-024 (0.54.0): on a phone, one folded section per role (the chosen
    # role, else the viewer's own, starts open), each listing what it can do
    # by area; a role filter keeps just that role.
    per_role = []
    for column in data["columns"]:
        if role and column.key != role:
            continue
        built = (
            data
            if role
            else role_map.build(
                role=column.key,
                area=area,
                query=query,
                resident_only=resident_only,
                thresholds=thresholds,
            )
        )
        per_role.append(
            {
                "key": column.key,
                "label": column.label,
                "blurb": column.blurb,
                "areas": built["areas"],
                "count": built["row_count"],
                "open": column.key == phone_role,
            }
        )
    return render(
        request,
        "core/role_map.html",
        {
            "map": data,
            "per_role": per_role,
            "phone_role": phone_role,
            "area_names": role_map.AREA_NAMES if not resident_only else [],
            "rules": None if resident_only else role_map.extra_rules(thresholds),
            "simple": resident_only,
            "heading": "Who can do what",
            # Areas start folded unless the person narrowed the map to an area or a word.
            "fold_open": bool(area or query),
            # Every viewer, owners too, reads what each office does (D158).
            "offices": role_map.office_duties(),
        },
    )


@login_required
def role_map_page(request):
    """The old address of the full role map: one page, one address since the
    0.55.0 walkthrough (WT-009, WT-032: both reviewers found two pages answering
    the same question). Keeps the filters."""
    from django.http import HttpResponseRedirect
    from django.urls import reverse

    query = request.META.get("QUERY_STRING", "")
    return HttpResponseRedirect(reverse("who_can_do_what") + (f"?{query}" if query else ""))


@login_required
def who_can_do_what(request):
    """Who can do what: the full role map for those who may read it (board,
    manager, auditor, sysadmin), the simplified page for everyone else;
    ``?view=simple`` shows staff what residents see."""
    policy.require(request.user, "rolemap.view_simple")
    full = policy.can(request.user, "rolemap.view") and request.GET.get("view") != "simple"
    return _render(request, resident_only=not full)
