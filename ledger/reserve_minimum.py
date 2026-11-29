"""The reserve minimum and the year-end credit of the reserve above it (D115).

The owner's words: "A reserve plan shouldn't need a component. The reserve
should be able to set a minimum reserve amount to be held, and disbursements
as account credits to be scheduled at the end of the year for amounts above
the board adopted reserve."

* The board adopts a minimum reserve balance under a resolution
  (append-only ``ReserveMinimum``; the latest is in force).
* The reserve balance is the books' reserve fund cash when the books are set
  up (D69), else the reserve plan's typed balance.
* After each fiscal year ends, the daily task records the year's balance,
  the minimum and the amount above it (``ReserveExcess``, once per year) and
  puts "Propose crediting $X" on the board's My items. Proposing uses the
  surplus distribution (D52, D67: split by the community's rules, statement
  credits, the resolution, the approvals); the credits post only when the
  board approves the batch. Nothing is credited by the task itself.
"""

from __future__ import annotations

import datetime

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from core import features
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import system_access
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
    resolution=None,
    resolution_ref: str = "",
    effective_on: datetime.date | None = None,
    actor,
    request=None,
) -> ReserveMinimum:
    """Record the minimum the board decided (zero ends it)."""
    require(actor, "reserves.manage")
    if actor is SYSTEM:
        raise ReserveMinimumError("A board member adopts the reserve minimum.")
    if amount_cents is None or amount_cents < 0:
        raise ReserveMinimumError("Enter the minimum reserve balance (0 to end it).")
    ref = (resolution_ref or "").strip()[:120]
    if resolution is None and not ref:
        raise ReserveMinimumError("Choose the board resolution or type its reference.")
    row = ReserveMinimum.objects.create(
        amount_cents=amount_cents,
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
        metadata={"amount_cents": amount_cents},
    )
    return row


def balance(as_of: datetime.date | None = None) -> tuple[int, str, datetime.date | None]:
    """(reserve balance, where it comes from, as of)."""
    from ledger.books import close
    from ledger.reserve_plan import starting_balance

    as_of = as_of or timezone.localdate()
    if close.books_in_use():
        with system_access("reserve balance"):
            pos = close.fund_positions(as_of).get("reserve")
        if pos is not None:
            return pos["cash"], "books", as_of
    b = starting_balance()
    return b.cents, "typed", b.as_of


def status() -> dict | None:
    """The minimum, the balance and the difference, for the Reserve page and
    the Finance overview; None without a minimum."""
    minimum = current()
    if minimum is None:
        return None
    cents, source, as_of = balance()
    return {
        "minimum": minimum,
        "balance_cents": cents,
        "source": source,
        "as_of": as_of,
        "above_cents": cents - minimum.amount_cents,
        "below": cents < minimum.amount_cents,
    }


def find_year_end(today: datetime.date | None = None) -> ReserveExcess | None:
    """Once the last fiscal year has ended: record its excess (once)."""
    from ledger.books.periods import fiscal_year_of, year_bounds

    if not features.enabled("reserves") or not rule("reserves.year_end_credit"):
        return None
    minimum = current()
    if minimum is None:
        return None
    today = today or timezone.localdate()
    fy = fiscal_year_of(today) - 1
    _start, end = year_bounds(fy)
    if minimum.effective_on > end or ReserveExcess.objects.filter(fiscal_year=fy).exists():
        return None
    cents, source, _as_of = balance(end)
    try:
        with transaction.atomic():
            row = ReserveExcess.objects.create(
                fiscal_year=fy,
                year_end=end,
                balance_cents=cents,
                minimum_cents=minimum.amount_cents,
                excess_cents=max(0, cents - minimum.amount_cents),
                minimum=minimum,
                source=source,
            )
    except IntegrityError:
        return None
    record_event(
        "reserves.year_end_found",
        target=row,
        metadata={
            "fiscal_year": fy,
            "balance_cents": cents,
            "minimum_cents": minimum.amount_cents,
            "excess_cents": row.excess_cents,
        },
    )
    return row


def waiting() -> list[ReserveExcess]:
    return [
        r
        for r in ReserveExcess.objects.filter(excess_cents__gt=0, proposal__isnull=True)
        if r.excess_cents > 0
    ]


def propose(excess: ReserveExcess, *, actor, request=None) -> ReserveExcessProposal:
    """Propose the year's excess as statement credits through the surplus
    distribution (its split, resolution and approvals)."""
    from ledger import disbursements

    require(actor, "disbursement.propose")
    if actor is SYSTEM:
        raise ReserveMinimumError("A person proposes the credit; the board approves it.")
    if excess.excess_cents <= 0:
        raise ReserveMinimumError("Nothing is above the minimum for that year.")
    if ReserveExcessProposal.objects.filter(excess=excess).exists():
        raise ReserveMinimumError("That year's credit is already proposed.")
    m = excess.minimum
    ref = m.resolution_ref or (f"Resolution {m.resolution.number}" if m.resolution else "")
    with transaction.atomic():
        batch = disbursements.propose_surplus(
            total_cents=excess.excess_cents,
            year=excess.fiscal_year,
            resolution=m.resolution,
            resolution_ref=ref,
            note=(
                f"Reserve above the board's minimum of {format_cents(m.amount_cents)} at the "
                f"end of fiscal year {excess.fiscal_year} (D115)."
            ),
            title=f"Reserve above the minimum \u2013 FY{excess.fiscal_year}",
            actor=actor,
            request=request,
        )
        row = ReserveExcessProposal.objects.create(excess=excess, batch=batch, proposed_by=actor)
    record_event(
        "reserves.excess_proposed",
        actor=actor,
        request=request,
        target=row,
        metadata={"fiscal_year": excess.fiscal_year, "batch_id": batch.pk},
    )
    return row


def board_items(user) -> list:
    from core.my_items import Item

    if not features.enabled("reserves") or not can(user, "disbursement.propose"):
        return []
    url = reverse("reserve_plan") + "#minimum"
    return [
        Item(
            "Finance overview",
            f"Propose crediting {format_cents(r.excess_cents)} of reserve above the minimum "
            f"(FY{r.fiscal_year})",
            "The reserve ended the year above the board's minimum; the credits post only "
            "after the board approves them.",
            url,
            "info",
            nav="reserve_plan",
        )
        for r in waiting()
    ]
