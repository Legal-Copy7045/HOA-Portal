"""What an automation did, once each (D-AUTOMATIONS): kept so that it never does
again what a person undid, and shown on the page "Automations"."""

from __future__ import annotations

from operations import standing
from operations.standing_models import StandingAct


def record(state, key: str, **detail) -> bool:
    """Note that the automation of ``state`` did ``key``; False when it was done
    before, or the board turned it off or changed its limits meanwhile
    (``standing.hold``). Call it in the same transaction as the work, and do or keep
    the work only when it is True."""
    if not standing.hold(state):
        return False
    _row, new = StandingAct.objects.get_or_create(
        kind=state.approval.kind,
        key=key,
        defaults={"approval": state.approval, "detail": detail},
    )
    return new


def done(kind: str, key: str) -> bool:
    return StandingAct.objects.filter(kind=kind, key=key).exists()


def get(kind: str, key: str) -> StandingAct | None:
    return StandingAct.objects.filter(kind=kind, key=key).first()


def keys(kind: str, prefix: str) -> set[str]:
    return set(
        StandingAct.objects.filter(kind=kind, key__startswith=prefix).values_list("key", flat=True)
    )


def latest(kind: str, prefix: str) -> StandingAct | None:
    return StandingAct.objects.filter(kind=kind, key__startswith=prefix).first()


def rows(kind: str, count: int = 6) -> list[StandingAct]:
    """Newest first."""
    return list(StandingAct.objects.filter(kind=kind)[:count])
