"""Automations that are on from the start (D-SIMPLER, owner 2026-12-25: "err more on
automation and simplicity"; "keep arcs with the human").

An entry marked ``start`` (``operations.standing_specs``) turns itself on as soon as it
can work, with its starting limits. A board member who turned one off, declined one or
set one is never overruled: one that ever had an approval of its own is left alone. The
board gets one email that lists what was turned on. Those that spare a second approver
(``standing.ONE_APPROVER_RULE``) don't start, and end again, where the board wants two
people (``held``); a board member can still propose them.
"""

from __future__ import annotations

from django.db import transaction
from django.utils.module_loading import import_string

from accounts.models import User
from core import approval_rules, policy, security_level
from core.scoping import system_access
from operations import standing
from operations.standing_models import StandingApproval, StandingHow


def _board() -> bool:
    """Somebody is there to hear of it and to turn it off."""
    return any(policy.roles_for(u).has(policy.BOARD) for u in User.objects.filter(is_active=True))


def held(spec: standing.Spec) -> bool:
    """One that spares a second approver never does so unasked where the board wants two:
    at the High security level, or with a rule of its own for that step."""
    from operations import one_approver

    if spec.rule != standing.ONE_APPROVER_RULE:
        return False
    keys = (spec.rule, one_approver.STEP_RULES[spec.kind])
    return security_level.is_high() or any(
        approval_rules.recorded(key, approval_rules.APPROVERS)
        and approval_rules.approvers(key) != approval_rules.ONE
        for key in keys
    )


def _starts(spec: standing.Spec) -> bool:
    return spec.start and not held(spec)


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
    _end_held()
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


def _end_held() -> None:
    """The board raised the level or recorded its own rule since they started: one email."""
    ended = []
    with transaction.atomic():
        for spec in standing.SPECS.values():
            if not spec.start or not held(spec):
                continue
            standing.lock_kind(spec.kind)
            st = standing.in_force(spec.kind)
            if st is not None and st.from_start:
                ended.append(st.approval)
        standing.end_by_themselves(ended)
