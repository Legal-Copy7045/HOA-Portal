"""Holding a home's account back from collection (D-COLLECT-AUTO, owner 2026-12-24:
homes on hardship plans, in dispute, in bankruptcy or with a payment in flight are
a person's).

While a hold is in force no reminder email, notice or late fee goes to the home,
from the portal or by hand; interest and the attorney's work are not touched. The
board or the manager places one; only the board lifts it. Never on one's own home
(D65). The reason is kept with the hold, never in the audit record.
"""

from __future__ import annotations

from django.db import transaction

from audit.services import record_event
from community.models import Account
from core import conflicts
from core.locks import lock
from core.policy import require
from core.scoping import system_access
from ledger.accounts import current_account_id
from ledger.models_auto import CollectionHold, HoldReason
from ledger.services import LedgerError

PLACE, LIFT = "collections.manage", "collections.refer"


class HoldError(LedgerError):
    """A refusal the page shows."""


def _standing(rows) -> dict[int, CollectionHold]:
    """The hold in force for each home, of ``rows`` newest first. Only a row of the
    account open today, or of none, counts: a hold ends with the ownership it was placed
    for, and lifting a former owner's (``bankrupt``) says nothing about today's owners."""
    by_lot: dict[int, list[CollectionHold]] = {}
    for row in rows:
        by_lot.setdefault(row.lot_id, []).append(row)
    out = {}
    for lot_id, mine in by_lot.items():
        if all(r.lifted for r in mine):
            continue
        current = current_account_id(lot_id)
        newest = next((r for r in mine if r.account_id in (None, current)), None)
        if newest is not None and not newest.lifted:
            out[lot_id] = newest
    return out


def _newest() -> list[CollectionHold]:
    """The newest row of each account of each home, newest first."""
    with system_access("collection holds"):
        rows = CollectionHold.objects.order_by("lot_id", "account_id", "-id")
        return sorted(rows.distinct("lot_id", "account_id"), key=lambda r: -r.pk)


def in_force_map() -> dict[int, CollectionHold]:
    """The hold in force for each held home."""
    return _standing(_newest())


def in_force(lot_id: int) -> CollectionHold | None:
    with system_access("collection hold"):
        rows = list(CollectionHold.objects.filter(lot_id=lot_id).order_by("-id"))
    return _standing(rows).get(lot_id)


def bankrupt(account_id: int) -> bool:
    """A former owner's account sold while on hold for a bankruptcy: the case goes on
    after the sale, so nobody writes about the old balance until the board lifts it."""
    with system_access("collection hold: former owner"):
        row = CollectionHold.objects.filter(account_id=account_id).order_by("-id").first()
    return row is not None and not row.lifted and row.reason == HoldReason.BANKRUPTCY


def words(row: CollectionHold) -> str:
    return f"On hold: {row.get_reason_display()}"


def refusal(lot_id: int) -> str:
    """Why no reminder, notice or late fee goes to this home, or ""."""
    if in_force(lot_id) is None:
        return ""
    return "Collection is on hold for this home. The board lifts the hold on the home's account."


def _own(actor, lot, action, request) -> None:
    conflicts.refuse(actor, lot, area="collection", action=action, request=request, error=HoldError)


def place(lot, *, reason: str, note: str = "", actor, request=None) -> CollectionHold:
    require(actor, PLACE)
    _own(actor, lot, "hold", request)
    note = " ".join((note or "").split())[:500]
    if reason not in HoldReason.values:
        raise HoldError("Choose the reason.")
    if reason == HoldReason.OTHER and not note:
        raise HoldError("Say why in the note.")
    with transaction.atomic():
        lock(CollectionHold, lot.pk)
        now = in_force(lot.pk)
        if now is not None and (now.reason, now.note) == (reason, note):
            return now
        if now is not None:  # another reason could end part of it, which is the board's
            raise HoldError("This home is on hold already. The board lifts that hold first.")
        return _add(lot, "placed", actor, request, reason=reason, note=note)


def lift(lot, *, note: str = "", actor, request=None, former=None) -> CollectionHold:
    """End the home's hold, or with ``former`` (the id of a former owner's account of
    this home) the one a bankruptcy left on that account."""
    require(actor, LIFT)
    _own(actor, lot, "lift_hold", request)
    with transaction.atomic():
        lock(CollectionHold, lot.pk)
        note = " ".join((note or "").split())[:500]
        fields = {"lifted": True, "note": note}
        if former is not None:
            account = Account.objects.for_user(actor).filter(pk=former, lot=lot).first()
            if account is None or not bankrupt(account.pk):
                raise HoldError("This account is not on hold.")
            conflicts.refuse(
                actor,
                account,
                area="collection",
                action="lift_hold",
                request=request,
                error=HoldError,
            )
            return _add(lot, "lifted", actor, request, account_id=account.pk, **fields)
        now = in_force(lot.pk)
        if now is None:
            raise HoldError("This home is not on hold.")
        # On the account of the hold it ends, so it stays lifted after the next sale.
        return _add(lot, "lifted", actor, request, account_id=now.account_id, **fields)


def _add(lot, step: str, actor, request, **fields) -> CollectionHold:
    fields.setdefault("account_id", current_account_id(lot.pk))
    row = CollectionHold.objects.create(lot=lot, recorded_by=actor, **fields)
    record_event(
        "collections.hold",
        actor=actor,
        request=request,
        target=lot,
        metadata={"lot_id": lot.pk, "step": step},
    )
    return row
