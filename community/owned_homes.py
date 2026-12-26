"""Homes with a current owner (D175, owner 2026-12-07).

Two owner decisions rest on the same question, so it is answered here once:

* "without an owner, no dues until owner assigned": the monthly charge,
  special assessment shares and their late fees never post for a home with
  no current owner; charges begin with the first charge period that starts
  on or after the ownership's start date (``ledger``).
* "they don't count towards quorum": a home with no current owner is left
  out of every quorum and turnout denominator, counted at the moment the
  existing code fixes eligibility (``governance``).

A home "has an owner on" a date when an ownership is active that day
(``Ownership.objects.active(on)``: started on or before it, not ended by
it). Ids and counts only; nothing here names a person.
"""

from __future__ import annotations

import datetime

from core.scoping import system_access


def owned_lot_ids(on: datetime.date | None = None) -> set[int]:
    """The ids of the homes with a current owner on ``on`` (today)."""
    from community.models import Ownership

    with system_access("homes with an owner"):
        return set(Ownership.objects.active(on).values_list("lot_id", flat=True).distinct())


def owned_lot_ids_at(moment: datetime.datetime) -> set[int]:
    """The homes that had a current owner on record at ``moment``, as the
    register then stood: an owner recorded since, or a sale since, changes
    nothing (``Ownership.history``)."""
    from django.db.models import Q
    from django.utils import timezone

    from community.models import Ownership

    day = timezone.localdate(moment)
    with system_access("homes with an owner then"):
        rows = Ownership.history.as_of(moment).filter(start_date__lte=day)
        then = rows.filter(Q(end_date__isnull=True) | Q(end_date__gt=day))
        # Rows loaded without a history entry are read as they stand.
        loaded = Ownership.objects.active(day).filter(created_at__lte=moment)
        return set(then.values_list("lot_id", flat=True)) | set(
            loaded.values_list("lot_id", flat=True)
        )


def has_owner(lot, on: datetime.date | None = None) -> bool:
    from community.models import Ownership

    with system_access("home has an owner"):
        return Ownership.objects.active(on).filter(lot_id=getattr(lot, "pk", lot)).exists()


def split(lots, on: datetime.date | None = None) -> tuple[list, list]:
    """(homes with an owner on ``on``, homes without), each in the given order."""
    owned = owned_lot_ids(on)
    with_owner, without = [], []
    for lot in lots:
        (with_owner if lot.pk in owned else without).append(lot)
    return with_owner, without


def counted_homes(on: datetime.date | None = None) -> int:
    """Homes counted for quorum and turnout (D175): those with an owner on ``on``."""
    return len(owned_lot_ids(on))


def uncounted_homes(on: datetime.date | None = None) -> int:
    """Homes on the register with no owner on ``on`` (shown as a count only)."""
    from community.models import Lot

    with system_access("homes without an owner"):
        total = Lot.objects.count()
    return max(total - counted_homes(on), 0)


def no_charge_words(n: int) -> str:
    """The run summary's line (no personal data)."""
    return f"{n} home{'s' if n != 1 else ''} without owners: no charge"


def not_counted_words(n: int) -> str:
    return f"{n} home{'s' if n != 1 else ''} without owners {'are' if n != 1 else 'is'} not counted"
