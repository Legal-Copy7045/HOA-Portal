"""The reserve target (D115; the "reserve minimum" until 0.109.0).

0.109.0 (owner 2026-12-14, D-NOVEMBER): the amount the board adopts is the
reserve target the November sweep fills the reserve up to
(``ledger.year_end``), with the operating minimum kept back in operating
before any owner credit. Nothing is ever credited to owners out of the
reserve: the year-end figure below is no longer recorded and the credit of
the reserve above the minimum is retired. What follows is the 0.48.0 text.

The owner's words: "A reserve plan shouldn't need a component. The reserve
should be able to set a minimum reserve amount to be held, and disbursements
as account credits to be scheduled at the end of the year for amounts above
the board adopted reserve."

* The board adopts a minimum reserve balance under a resolution
  (append-only ``ReserveMinimum``; the latest is in force).
* The reserve balance is the books' reserve fund cash plus its investments
  at principal when the books are set up (D69; investments 0.54.0), else
  the reserve plan's typed balance.
* After each fiscal year ends, the daily task records the year's balance,
  the minimum and the amount above it (``ReserveExcess``, once per year) and
  puts "Propose crediting $X" on the board's My items. Proposing uses the
  surplus distribution (D52, D67: split by the community's rules, statement
  credits, the resolution, the approvals); the credits post only when the
  board approves the batch. Nothing is credited by the task itself.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM, require
from ledger.models import ReserveExcess, ReserveExcessProposal, ReserveMinimum


class ReserveMinimumError(ValueError):
    pass


def _user(actor):
    return None if actor is SYSTEM else actor


def current() -> ReserveMinimum | None:
    row = ReserveMinimum.objects.order_by("-adopted_at", "-id").first()
    return row if row and row.amount_cents > 0 else None


def adopt(
    *,
    amount_cents: int,
    operating_minimum_cents: int | None = None,
    resolution=None,
    resolution_ref: str = "",
    effective_on: datetime.date | None = None,
    actor,
    request=None,
) -> ReserveMinimum:
    """Record the minimum the board decided (zero ends it)."""
    require(actor, "reserves.manage")
    if actor is SYSTEM:
        raise ReserveMinimumError("A board member adopts the reserve target.")
    if amount_cents is None or amount_cents < 0:
        raise ReserveMinimumError("Enter the reserve target (0 to end it).")
    if operating_minimum_cents is not None and operating_minimum_cents < 0:
        raise ReserveMinimumError("The operating minimum cannot be negative.")
    ref = (resolution_ref or "").strip()[:120]
    if resolution is None and not ref:
        raise ReserveMinimumError("Choose the board resolution or type its reference.")
    row = ReserveMinimum.objects.create(
        amount_cents=amount_cents,
        operating_minimum_cents=operating_minimum_cents,
        resolution=resolution,
        resolution_ref=ref,
        effective_on=effective_on or timezone.localdate(),
        adopted_by=actor,
    )
    record_event(
        "reserves.minimum_adopted",
        actor=actor,
        request=request,
        target=row,
        metadata={
            "amount_cents": amount_cents,
            "operating_minimum_cents": operating_minimum_cents,
        },
    )
    return row


def balance(as_of: datetime.date | None = None) -> tuple[int, str, datetime.date | None]:
    """(reserve balance, where it comes from, as of): the one money source
    (``ledger.money.position``, D147), "books" or "typed"."""
    from ledger import money

    pos = money.position(as_of)
    return pos.reserve, pos.source, pos.reserve_as_of


def status() -> dict | None:
    """The minimum, the balance and the difference, for the Reserve page and
    the Finance overview; None without a minimum."""
    minimum = in_force(timezone.localdate())
    if minimum is None:
        return None
    from ledger import money

    pos = money.position()
    cents, source, as_of = pos.reserve, pos.source, pos.reserve_as_of
    return {
        "minimum": minimum,
        "balance_cents": cents,
        "source": source,
        "as_of": as_of,
        "label": pos.label,
        "above_cents": cents - minimum.amount_cents,
        "below": cents < minimum.amount_cents,
        "under_cents": max(0, minimum.amount_cents - cents),
    }


def in_force_row(on: datetime.date | None) -> ReserveMinimum | None:
    """The latest row in force on ``on``, a zero target included (its
    operating minimum still holds)."""
    if on is None:
        return None
    return (
        ReserveMinimum.objects.filter(effective_on__lte=on)
        .order_by("-effective_on", "-adopted_at", "-id")
        .first()
    )


def in_force(on: datetime.date) -> ReserveMinimum | None:
    """The minimum in force on ``on``: the latest adopted with an effective
    date on or before it (0.48.0, BUG-006); None for none or a zero one."""
    row = (
        ReserveMinimum.objects.filter(effective_on__lte=on)
        .order_by("-effective_on", "-adopted_at", "-id")
        .first()
    )
    return row if row and row.amount_cents > 0 else None


def find_year_end(today: datetime.date | None = None) -> ReserveExcess | None:
    """Retired in 0.109.0 (D-NOVEMBER): the year's reserve above the minimum
    is no longer recorded, because nothing is credited to owners out of the
    reserve. Rows recorded before stay as they are."""
    return None


def waiting() -> list[ReserveExcess]:
    """Year-end figures with an excess no credit was proposed for, and that
    the year-end resolution (0.48.0, on the board agenda) does not handle."""
    from ledger.models import YearEndProposal

    # One query (0.56.0): the agenda's credit proposals as a subquery.
    on_agenda = YearEndProposal.objects.filter(step="credit", excess__isnull=False).values(
        "excess_id"
    )
    return list(
        ReserveExcess.objects.filter(excess_cents__gt=0, proposal__isnull=True).exclude(
            pk__in=on_agenda
        )
    )


RETIRED = (
    "Owners are no longer credited out of the reserve (owner 2026-12-14): the November sweep "
    "credits what is left in operating instead."
)


def propose(excess: ReserveExcess, *, actor, request=None, **_old) -> ReserveExcessProposal:
    """Retired in 0.109.0 (D-NOVEMBER): refuses."""
    require(actor, "disbursement.propose")
    raise ReserveMinimumError(RETIRED)


def board_items(user) -> list:
    """Nothing since 0.109.0 (D-NOVEMBER): owner credits come from operating
    with the November sweep, on the board agenda."""
    return []
