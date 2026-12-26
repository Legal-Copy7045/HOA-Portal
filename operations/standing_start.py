"""Automations that are on from the start (D-SIMPLER, owner 2026-12-25: "err more on
automation and simplicity"; "keep arcs with the human").

An entry marked ``start`` (``operations.standing_specs``) turns itself on as soon as it
can work, with its starting limits. A board member who turned one off, declined one or
set one is never overruled: one that ever had an approval of its own is left alone. The
board gets one email that lists what was turned on. At the High security level those that
spare a second approver (``standing.ONE_APPROVER_RULE``) don't start: High keeps the
approvals it had, and a board member can still propose them.
"""

from __future__ import annotations

from django.db import transaction
from django.utils.module_loading import import_string

from accounts.models import User
from core import policy, security_level
from core.scoping import system_access
from operations import standing
from operations.standing_models import StandingApproval, StandingHow


def _board() -> bool:
    """Somebody is there to hear of it and to turn it off."""
    return any(policy.roles_for(u).has(policy.BOARD) for u in User.objects.filter(is_active=True))


def _starts(spec: standing.Spec) -> bool:
    """On from the start at the current security level."""
    return spec.start and not (spec.rule == standing.ONE_APPROVER_RULE and security_level.is_high())


def _starting(spec: standing.Spec) -> dict | None:
    """Its starting limits, or None while it can't work with them yet."""
    if spec.not_ready and import_string(spec.not_ready)():
        return None
    try:
        return standing.checked(spec, {x.key: x.default for x in spec.limits})
    except standing.StandingError:
        return None  # the community's own settings don't go with them: a person sets it


def waits(spec: standing.Spec) -> bool:
    """For the page: it will turn itself on once it can work."""
    return _starts(spec) and not StandingApproval.objects.filter(kind=spec.kind).exists()


def run() -> list[str]:
    """Turn on what can work now and was never set by the board; which ones."""
    had = set(StandingApproval.objects.values_list("kind", flat=True))
    new = [s for s in standing.SPECS.values() if _starts(s) and s.kind not in had]
    if not new:
        return []
    done = []
    with system_access("automations on from the start"):
        if not _board():
            return []
        with transaction.atomic(), standing.telling_once(None):
            for spec in new:
                limits = _starting(spec)
                if limits is not None and _turn_on(spec, limits):
                    done.append(spec.kind)
    return done


def _turn_on(spec: standing.Spec, limits: dict) -> bool:
    standing.lock_kind(spec.kind)
    if StandingApproval.objects.filter(kind=spec.kind).exists():
        return False  # a board member set it meanwhile
    row = StandingApproval.objects.create(kind=spec.kind, limits=limits)
    standing.record_approval(row, None, None, how=StandingHow.START)
    return True
