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


def in_force(on: datetime.date) -> ReserveMinimum | None:
    """The minimum in force on ``on``: the latest adopted with an effective
    date on or before it (0.48.0, BUG-006); None for none or a zero one."""
    row = (
        ReserveMinimum.objects.filter(effective_on__lte=on)
        .order_by("-effective_on", "-adopted_at", "-id")
        .first()
    )
    return row if row and row.amount_cents > 0 else None


YEARS_BACK = 3  # ended years examined for a missing year-end figure


def find_year_end(today: datetime.date | None = None) -> ReserveExcess | None:
    """Record an ended fiscal year's reserve above the minimum in force at
    its end, once, and only after the year is closed in the books (so a late
    December correction counts; 0.48.0, BUG-006). Every recent ended year
    without a figure is examined, the oldest first."""
    from ledger import year_end
    from ledger.books.periods import fiscal_year_of, year_bounds

    if not features.enabled("reserves") or not rule("reserves.year_end_credit"):
        return None
    today = today or timezone.localdate()
    last = fiscal_year_of(today) - 1
    for fy in range(last - YEARS_BACK + 1, last + 1):
        if ReserveExcess.objects.filter(fiscal_year=fy).exists():
            continue
        _start, end = year_bounds(fy)
        minimum = in_force(end)
        if minimum is None or not year_end.year_closed(fy):
            continue
        row = _record_year(fy, end, minimum)
        if row is not None:
            return row
    return None


def _record_year(fy, end, minimum) -> ReserveExcess | None:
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
    """Year-end figures with an excess no credit was proposed for, and that
    the year-end resolution (0.48.0, on the board agenda) does not handle."""
    from ledger.models import YearEndProposal

    on_agenda = set(
        YearEndProposal.objects.filter(step="credit", excess__isnull=False).values_list(
            "excess_id", flat=True
        )
    )
    return [
        r
        for r in ReserveExcess.objects.filter(excess_cents__gt=0, proposal__isnull=True)
        if r.excess_cents > 0 and r.pk not in on_agenda
    ]


def propose(
    excess: ReserveExcess,
    *,
    actor,
    request=None,
    resolution=None,
    amount_cents: int | None = None,
) -> ReserveExcessProposal:
    """Propose the year's excess as statement credits through the surplus
    distribution (its split, resolution and approvals). From the year-end
    resolution (0.48.0): that resolution and the amount it adopted."""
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
    if resolution is not None:
        ref = ""
    total = excess.excess_cents if amount_cents is None else int(amount_cents)
    if not 0 < total <= excess.excess_cents:
        raise ReserveMinimumError("The credit must be more than zero and at most the excess.")
    with transaction.atomic():
        batch = disbursements.propose_surplus(
            total_cents=total,
            year=excess.fiscal_year,
            resolution=resolution or m.resolution,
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
