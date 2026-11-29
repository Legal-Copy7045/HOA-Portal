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


def _render(request, *, resident_only: bool):
    role, area, query = _params(request)
    thresholds = role_map.current_thresholds()
    data = role_map.build(
        role=role, area=area, query=query, resident_only=resident_only, thresholds=thresholds
    )
    allowed = tuple(c.key for c in data["columns"])
    phone_role = role or _own_role(request.user, allowed)
    phone = (
        data
        if role
        else role_map.build(
            role=phone_role,
            area=area,
            query=query,
            resident_only=resident_only,
            thresholds=thresholds,
        )
    )
    return render(
        request,
        "core/role_map.html",
        {
            "map": data,
            "phone": phone,
            "phone_role": phone_role,
            "area_names": role_map.AREA_NAMES if not resident_only else [],
            "rules": None if resident_only else role_map.extra_rules(thresholds),
            "simple": resident_only,
            "heading": "Who can do what",
        },
    )


@login_required
def role_map_page(request):
    policy.require(request.user, "rolemap.view")
    return _render(request, resident_only=False)


@login_required
def who_can_do_what(request):
    policy.require(request.user, "rolemap.view_simple")
    return _render(request, resident_only=True)
