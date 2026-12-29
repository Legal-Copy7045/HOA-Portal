"""The budget's reserve contribution held in operating until the sweep
(D-RESERVE-DUE, 0.111.0, owner 2026-12-15).

The owner: the contribution that balances the budget to zero "needs to hold
the amount in suspense, until the sweep, and only move or attribute it to
the reserve when the money moves, in case of unexpected operating expenses."
Asked how to book it, the owner chose "due to reserve, cash held": standard
fund accounting.

* **Accrued**: each budget month, once it has ended, its budgeted reserve
  contribution (the adopted budget's reserve contribution line for that
  month) is recorded as owed by the operating fund to the reserve fund. In
  the journal it is a transfer between the funds against "2960 Due to the
  reserve fund" (operating) and "1960 Due from the operating fund"
  (reserve). No cash moves: the money stays in the operating account and
  operating can still pay an unexpected bill with it; the reserve's cash,
  and the reserve target's room, count only money in the reserve account.
* **Settled**: a transfer from operating to the reserve account, coded in
  the books (the November sweep's expected transfer, or one the board made
  itself), pays it off, up to what is owed. What is left of a transfer the
  board made itself pays the months recorded after it, a row for each part
  (#656); what a sweep moves beyond what is owed is surplus and pays nothing
  later. Undoing the coding undoes every part in the journal too.
* **Released**: at the November sweep the reserve target caps everything
  (owner 2026-12-15, "No, the target caps it all"): the part of what is owed
  that the reserve has no room for goes back to operating under the board's
  sweep resolution and is credited to owners with the rest.

The other way round (D-RESERVE-REPAID): bills are paid from the operating
account, so a reserve bill leaves the reserve owing operating (2970 / 1970 on
the accrual basis). A transfer from the reserve account to operating pays that
back first (**repaid**); only the rest of it moves between the funds' balances.

When the operating account's own money (less prepayments owed to owners)
is less than what it owes the reserve, operating is using the reserve's
money: the Reserve page and the month close say so, to be repaid by the
sweep or recorded by the board as a loan between funds.

Rows are append-only (``ReserveDue``); every new row is audited (ids,
amounts and months only).
"""

from __future__ import annotations

import datetime

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from audit import actions as audit_actions
from audit.services import record_event
from core.scoping import system_access
from ledger.books.funds import DUE_FROM_OPERATING_ACCOUNT as DUE_FROM_ACCOUNT
from ledger.books.funds import DUE_TO_RESERVE_ACCOUNT as DUE_TO_ACCOUNT

JOURNAL = "Reserve due"
REPAID_JOURNAL = "Reserve repaid"

audit_actions.register(
    audit_actions.ActionSpec(
        "reserve_due.recorded",
        "Amount due between the reserve and operating funds recorded",
        frozenset({"due_id", "kind", "fiscal_year", "month", "amount_cents", "gl_entry_id"}),
    )
)


def _record(row, actor=None, request=None) -> None:
    record_event(
        "reserve_due.recorded",
        actor=actor,
        request=request,
        target=row,
        metadata={
            "due_id": row.pk,
            "kind": row.kind,
            "fiscal_year": row.fiscal_year,
            "month": row.month.isoformat() if row.month else None,
            "amount_cents": row.amount_cents,
            "gl_entry_id": row.gl_entry_id,
        },
    )


def _month_end(year: int, month: int) -> datetime.date:
    nxt = datetime.date(year + (month == 12), month % 12 + 1, 1)
    return nxt - datetime.timedelta(days=1)


def budget_months(fiscal_year: int) -> list[tuple[datetime.date, int, object]]:
    """[(first day, budgeted reserve contribution, budget)] for each month of
    ``fiscal_year`` from its adopted budget; without one, the monthly
    reserve contribution of the books' rule or the reserve plan."""
    from ledger import budget_versions
    from ledger.models import Budget, BudgetStatus
    from ledger.services import fiscal_months

    budget = Budget.objects.filter(fiscal_year=fiscal_year, status=BudgetStatus.ADOPTED).first()
    if budget is None:
        # No adopted budget: the board's monthly reserve contribution rule,
        # else the reserve plan's yearly contribution over twelve.
        from ledger.books.close import monthly_reserve_cents

        monthly = monthly_reserve_cents()
        if not monthly:
            return []
        return [(datetime.date(y, m, 1), monthly, None) for y, m in fiscal_months(fiscal_year)]
    reserve = budget_versions.summary(budget)["reserve"]
    return [
        (datetime.date(y, m, 1), int(reserve[i]), budget)
        for i, (y, m) in enumerate(fiscal_months(fiscal_year))
    ]


def accrue(today: datetime.date | None = None) -> int:
    """Record each ended budget month's reserve contribution as due to the
    reserve, once, from the books' start (dated the month's last day, or
    the first open day when that month is closed)."""
    from ledger.books import close, funds, periods

    if not close.books_in_use():
        return 0
    start = funds.books_start()
    if start is None:
        return 0
    from ledger.models import ReserveDue, ReserveDueKind

    today = today or timezone.localdate()
    current = periods.fiscal_year_of(today)
    done = set(
        ReserveDue.objects.filter(kind=ReserveDueKind.ACCRUED).values_list("month", flat=True)
    )
    made = 0
    for fy in (current - 1, current):
        for first, cents, budget in budget_months(fy):
            end = _month_end(first.year, first.month)
            if cents <= 0 or first in done or end >= today or end <= start:
                continue
            try:
                with transaction.atomic():
                    row = ReserveDue.objects.create(
                        kind=ReserveDueKind.ACCRUED,
                        fiscal_year=fy,
                        month=first,
                        posted_on=periods.open_date(end),
                        amount_cents=cents,
                        budget=budget,
                    )
            except IntegrityError:
                continue
            _record(row)
            made += 1
    return made


def _settlements_reversed() -> dict[int, datetime.date]:
    """{gl entry id: the date its coding was undone} for settled and repaid rows."""
    from ledger.books.models import GLEntry
    from ledger.models import ReserveDue, ReserveDueKind

    ids = ReserveDue.objects.filter(
        kind__in=[ReserveDueKind.SETTLED, ReserveDueKind.REPAID]
    ).values_list("gl_entry_id", flat=True)
    return dict(
        GLEntry.objects.filter(reverses_id__in=list(ids)).values_list("reverses_id", "posted_on")
    )


def owed(on: datetime.date | None = None) -> int:
    """What the operating fund owes the reserve on ``on`` (today): accrued
    less settled (a settlement whose transfer was uncoded no longer counts)
    less released."""
    from ledger.models import ReserveDue, ReserveDueKind

    on = on or timezone.localdate()
    rows = ReserveDue.objects.filter(posted_on__lte=on).exclude(kind=ReserveDueKind.REPAID)
    undone = {k: d for k, d in _settlements_reversed().items() if d <= on}
    total = 0
    for kind, amount, entry_id in rows.values_list("kind", "amount_cents", "gl_entry_id"):
        if kind == ReserveDueKind.ACCRUED:
            total += amount
        elif kind == ReserveDueKind.SETTLED and entry_id in undone:
            continue
        else:
            total -= amount
    return max(0, total)


def contribution_by_month(months: list[datetime.date]) -> list[int] | None:
    """The budget's reserve contribution set aside in each month of
    ``months`` (first days): accrued for that budget month, less what the
    sweep released that month. None when no contribution was ever recorded
    (books from before 0.111.0, or no adopted budget): the readers then fall
    back to the transfers (finance review F4, owner 2026-12-16: the line's
    actual is the contribution, not every transfer into the reserve)."""
    from ledger.models import ReserveDue, ReserveDueKind

    if not months:
        return []
    keys = {(m.year, m.month): i for i, m in enumerate(months)}
    rows = ReserveDue.objects.filter(
        kind__in=[ReserveDueKind.ACCRUED, ReserveDueKind.RELEASED]
    ).values_list("kind", "month", "posted_on", "amount_cents")
    out = [0] * len(months)
    found = False
    for kind, month, posted_on, cents in rows:
        when = month if kind == ReserveDueKind.ACCRUED else posted_on
        i = keys.get((when.year, when.month))
        if i is None:
            continue
        found = True
        out[i] += cents if kind == ReserveDueKind.ACCRUED else -cents
    if not found and not ReserveDue.objects.filter(kind=ReserveDueKind.ACCRUED).exists():
        return None
    return out


def owed_in_all(on: datetime.date | None = None) -> int:
    """Everything the operating fund owes the reserve fund on ``on`` (today),
    from the books: the budget contribution held (``owed``) plus reserve
    money operating holds for other reasons, a reserve special assessment or
    capital contribution owed by or paid in by a home (finance review F1,
    owner 2026-12-16), less what the reserve owes operating. A transfer from
    operating to the reserve pays this down."""
    from ledger.books import close, funds, journal

    on = on or timezone.localdate()
    if not close.books_in_use() or funds.books_start() is None:
        return owed(on)
    b = journal.balances_as_of(on)
    owes = -b.net.get((funds.Fund.OPERATING, funds.DUE_TO_RESERVE_ACCOUNT), 0)
    owed_back = b.net.get((funds.Fund.OPERATING, funds.DUE_FROM_RESERVE_ACCOUNT), 0)
    return max(0, owes - owed_back)


def unpaid_by_homes(on: datetime.date | None = None) -> int:
    """The part of ``owed_in_all`` homes have not paid in yet: open reserve
    special assessment installments and capital contributions. The books owe it
    to the reserve from the day it is charged; there is no money to move until
    it is paid (#825)."""
    from ledger import allocation, capital_contribution
    from ledger.books import funds
    from ledger.models import LedgerEntry, SpecialAssessmentCharge

    on = on or timezone.localdate()
    # What was charged by the books' start is in their opening balance, not in what they owe.
    start = funds.books_start()
    since = {"entry__posted_on__gt": start} if start else {}
    with system_access("reserve due: reserve charges not paid yet"):
        ids = set(
            SpecialAssessmentCharge.objects.filter(
                entry__posted_on__lte=on, installment__assessment__fund="reserve", **since
            ).values_list("entry_id", flat=True)
        )
        ids |= {
            pk for pk, fund in capital_contribution.fund_of_entries(on).items() if fund == "reserve"
        }
        if not ids:
            return 0
        lots = LedgerEntry.objects.filter(pk__in=ids).values_list("lot_id", flat=True).distinct()
        return sum(
            view.open_cents
            for lot_id in list(lots)
            for view in allocation.open_charges(lot_id)
            if view.entry.pk in ids
            and not view.reversed
            and (start is None or view.entry.posted_on > start)
        )


AHEAD_DAYS = 45  # a transfer to operating may come this long before the bill it is for
PAIR_DAYS = 5  # the operating side of a transfer may post a few days apart


def _lock() -> None:
    """The books' one lock for matching, coding and closing (0.111.0 review
    BUG-004: two runs never pay or release more than is owed)."""
    from ledger.models import AccountingSetup

    AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)


def _from_operating(g) -> list[int] | None:
    """The operating sides the reserve side ``g`` of a transfer may have left
    by: an operating-account transfer out of the same amount a few days either
    side (0.111.0 review BUG-001: a move between two reserve accounts pays
    nothing). None for a sweep's matched expected line, which needs none."""
    from ledger.books.models import CategoryKind, Fund, GLEntry
    from ledger.models import ExpectedTransferMatch

    if ExpectedTransferMatch.objects.filter(gl_entry=g).exists():
        return None
    window = (
        g.posted_on - datetime.timedelta(days=PAIR_DAYS),
        g.posted_on + datetime.timedelta(days=PAIR_DAYS),
    )
    return list(
        GLEntry.objects.filter(
            category__kind=CategoryKind.TRANSFER,
            cash_fund=Fund.OPERATING,
            amount_cents=-g.amount_cents,
            posted_on__range=window,
            reverses__isnull=True,
            reversed_by__isnull=True,
        )
        # An approved sweep's own operating side belongs to that sweep, while
        # its reserve side stands (uncoded, it is coded again and paired anew).
        .exclude(
            pk__in=ExpectedTransferMatch.objects.filter(
                expected__sweep__in=ExpectedTransferMatch.objects.filter(
                    gl_entry__amount_cents__gt=0, gl_entry__reversed_by__isnull=True
                ).values("expected__sweep")
            ).values("gl_entry_id")
        )
        .order_by("posted_on", "id")
        .values_list("pk", flat=True)
    )


def _pair(key: int, sides: dict[int, list[int]], taken: dict[int, int], tried: set[int]) -> bool:
    """Give the transfer ``key`` an operating side of its own, moving another
    transfer to one it may have as well when that frees it (#527: which side a
    settled transfer had is not recorded, only that it had one)."""
    for side in sides[key]:
        if side in tried:
            continue
        tried.add(side)
        if side not in taken or _pair(taken[side], sides, taken, tried):
            taken[side] = key
            return True
    return False


def _paid_with(entry_ids, kind: str = "settled") -> dict[int, int]:
    """{transfer: how much of it has already paid what was owed}."""
    from ledger.models import ReserveDue

    return dict(
        ReserveDue.objects.filter(kind=kind, gl_entry_id__in=list(entry_ids))
        .order_by()
        .values_list("gl_entry_id")
        .annotate(cents=Sum("amount_cents"))
    )


def _carry(g, today: datetime.date) -> list:
    """The unused part of the transfer ``g`` pays what was recorded as due
    after it, each part dated the day that was (#656). Nothing recorded since:
    nothing to pay. Called with the books' lock held."""
    from ledger.books import periods
    from ledger.models import ReserveDue, ReserveDueKind

    days = sorted(
        set(
            ReserveDue.objects.filter(
                kind=ReserveDueKind.ACCRUED, posted_on__gte=g.posted_on, posted_on__lte=today
            ).values_list("posted_on", flat=True)
        )
        # Reserve money operating came to hold for another reason (F1).
        | {today}
    )
    if owed_in_all(today) <= 0:
        return []
    # Every day the balance changed: a later transfer may have paid that month already, and
    # an earlier date must not take the balance below zero in between.
    changed = set(
        ReserveDue.objects.filter(posted_on__gte=g.posted_on, posted_on__lte=today).values_list(
            "posted_on", flat=True
        )
    ) | {today}
    made = []
    for day in days:
        left = g.amount_cents - _paid_with([g.pk]).get(g.pk, 0)
        cents = min(left, owed_in_all(day), *(owed_in_all(d) for d in changed if d > day))
        if cents <= 0:
            continue
        posted_on = periods.open_date(day)
        made.append(
            ReserveDue.objects.create(
                kind=ReserveDueKind.SETTLED,
                fiscal_year=periods.fiscal_year_of(posted_on),
                posted_on=posted_on,
                amount_cents=cents,
                gl_entry=g,
            )
        )
    return made


def settle(today: datetime.date | None = None) -> int:
    """Each transfer from the operating account into the reserve account
    coded in the books, this fiscal year or the last, pays what operating
    owes, up to that amount (oldest first). A transfer made before the month
    it pays for was recorded (the way contributions were moved before
    0.111.0) still pays it once it is, and so does the part of a transfer
    that was more than what was owed on its day (#656). That also puts right
    books where such a part was left out before: the next run counts it, in
    new rows dated the month it pays for, or the first open day when that
    month is closed."""
    from ledger.books import periods
    from ledger.books.models import CategoryKind, Fund, GLEntry
    from ledger.models import ExpectedTransferMatch, ReserveDue, ReserveDueKind

    today = today or timezone.localdate()
    since, _end = periods.year_bounds(periods.fiscal_year_of(today) - 1)
    linked = set(
        ReserveDue.objects.filter(kind=ReserveDueKind.SETTLED).values_list("gl_entry_id", flat=True)
    )
    entries = (
        GLEntry.objects.filter(
            category__kind=CategoryKind.TRANSFER,
            cash_fund=Fund.RESERVE,
            fund=Fund.RESERVE,
            amount_cents__gt=0,
            posted_on__gte=since,
            reverses__isnull=True,
            reversed_by__isnull=True,
        )
        # What a sweep moved beyond what was owed is the board's surplus.
        .exclude(
            pk__in=ExpectedTransferMatch.objects.filter(gl_entry__in=linked).values("gl_entry")
        )
        .order_by("posted_on", "id")
    )
    # What a sweep moved pays what was owed on its day, never a month recorded
    # later: with nothing owed then, all of it was surplus.
    swept = set(
        ExpectedTransferMatch.objects.filter(gl_entry__in=[g.pk for g in entries]).values_list(
            "gl_entry_id", flat=True
        )
    )
    paid = _paid_with(linked)
    entries = [g for g in entries if paid.get(g.pk, 0) < g.amount_cents]
    made = 0
    sides: dict[int, list[int]] = {}
    taken: dict[int, int] = {}

    def left_operating(g) -> bool:
        found = _from_operating(g)
        if found is None:
            return True
        sides[g.pk] = found
        return _pair(g.pk, sides, taken, set())

    # What earlier runs settled used up an operating side too.
    paired: set[int] = set()
    for g in GLEntry.objects.filter(
        pk__in=linked,
        reversed_by__isnull=True,  # an undone one pays nothing, so its other side is free
        posted_on__gte=since - datetime.timedelta(days=2 * PAIR_DAYS),
    ).order_by("posted_on", "id"):
        if left_operating(g):
            paired.add(g.pk)
    for g in entries:
        if g.pk in linked:
            if g.pk not in paired:
                continue  # its operating side is gone: nothing more is paid
            with transaction.atomic():
                _lock()
                rows = _carry(g, today)
            for row in rows:
                _record(row)
            made += len(rows)
            continue
        if not left_operating(g):
            continue
        try:
            with transaction.atomic():
                _lock()
                if _paid_with([g.pk]):
                    continue  # another run counted it meanwhile
                # The contribution held and any other reserve money held in
                # operating (F1): the transfer pays the reserve, never fund
                # balance twice.
                due = owed_in_all(today)
                if due <= 0:
                    break
                if g.pk in swept:
                    due = min(due, owed_in_all(g.posted_on))
                    if due <= 0:
                        continue
                row = ReserveDue.objects.create(
                    kind=ReserveDueKind.SETTLED,
                    fiscal_year=periods.fiscal_year_of(g.posted_on),
                    posted_on=periods.open_date(g.posted_on),
                    amount_cents=min(due, g.amount_cents),
                    gl_entry=g,
                )
        except IntegrityError:
            continue
        _record(row)
        made += 1
    return made


def _paid_at_bank(today: datetime.date) -> set[int]:
    """The invoice payments the bank shows: matched, reconciled, or a check marked
    cleared, and not taken back since."""
    from ledger.bankfeeds import matching, settle
    from ledger.models import ReconciledItem
    from operations import vendor_checks

    matched = matching.active_matches().filter(kind="payment").values_list("object_id", flat=True)
    reconciled = ReconciledItem.objects.filter(kind="payment").values_list("object_id", flat=True)
    seen = set(matched) | set(reconciled) | vendor_checks.cleared_by_hand(today)
    return seen - settle.undone_payment_ids()


def _reserve_owes(since: datetime.date, today: datetime.date) -> dict[datetime.date, int]:
    """{day: what the reserve owes operating at its end} for ``since``, ``today`` and
    every day between on which it changed: bills of the reserve that operating paid, as
    the bank shows (one typed by mistake and undone, or not at the bank yet, owes
    nothing), less what was paid back. The contribution operating owes the reserve is
    settled on its own."""
    from ledger.books import funds, journal

    paid = {f"P{pk}" for pk in _paid_at_bank(today)}
    accounts = (funds.DUE_TO_OPERATING_ACCOUNT, DUE_FROM_ACCOUNT)
    first = funds.books_start() + datetime.timedelta(days=1)
    changes = {since: 0, today: 0}
    total = 0
    for x in journal.with_interfund(journal.journal(first, today, "accrual")):
        if x.fund != funds.Fund.RESERVE or x.account not in accounts:
            continue
        if x.journal == REPAID_JOURNAL or (x.journal == "Vendor payments" and x.ref in paid):
            day = max(x.date, since)
            changes[day] = changes.get(day, 0) + x.credit - x.debit
    out = {}
    for day in sorted(changes):
        total += changes[day]
        out[day] = total
    return out


def _to_operating(g) -> list[int]:
    """The operating sides the reserve side ``g`` of a transfer may have arrived as."""
    from ledger.books.models import CategoryKind, Fund, GLEntry

    near = datetime.timedelta(days=PAIR_DAYS)
    return list(
        GLEntry.objects.filter(
            category__kind=CategoryKind.TRANSFER,
            cash_fund=Fund.OPERATING,
            amount_cents=-g.amount_cents,
            posted_on__range=(g.posted_on - near, g.posted_on + near),
            reverses__isnull=True,
            reversed_by__isnull=True,
        )
        .order_by("posted_on", "id")
        .values_list("pk", flat=True)
    )


def repay(today: datetime.date | None = None) -> int:
    """Each transfer from the reserve account to operating pays back what the reserve
    owes operating for its bills, up to that amount (oldest first). One made shortly
    before operating paid the bill (``AHEAD_DAYS``) counts once the bill is paid."""
    from ledger.books import close, funds, periods
    from ledger.books.models import CategoryKind, Fund, GLEntry
    from ledger.models import ReserveDue, ReserveDueKind

    today = today or timezone.localdate()
    start = funds.books_start()
    if start is None or not close.books_in_use():
        return 0
    since = max(
        periods.year_bounds(periods.fiscal_year_of(today) - 1)[0],
        start + datetime.timedelta(days=1),
    )
    made = []
    with transaction.atomic():
        _lock()
        transfers = list(
            GLEntry.objects.filter(
                category__kind=CategoryKind.TRANSFER,
                cash_fund=Fund.RESERVE,
                fund=Fund.RESERVE,
                amount_cents__lt=0,
                posted_on__range=(since, today),
                reverses__isnull=True,
                reversed_by__isnull=True,
            ).order_by("posted_on", "id")
        )
        paid = _paid_with([g.pk for g in transfers], ReserveDueKind.REPAID)
        if all(paid.get(g.pk, 0) >= -g.amount_cents for g in transfers):
            return 0
        owes = _reserve_owes(since, today)
        sides: dict[int, list[int]] = {}
        taken: dict[int, int] = {}
        # The transfers that paid already keep an operating side of their own.
        for g in sorted(transfers, key=lambda g: (g.pk not in paid, g.posted_on, g.pk)):
            sides[g.pk] = _to_operating(g)
            _pair(g.pk, sides, taken, set())
        paired = set(taken.values())
        for g in transfers:
            left = -g.amount_cents - paid.get(g.pk, 0)
            if left <= 0 or g.pk not in paired:
                continue  # a move between two reserve accounts pays nothing back
            until = g.posted_on + datetime.timedelta(days=AHEAD_DAYS)
            for day in sorted({g.posted_on} | {d for d in owes if g.posted_on < d <= until}):
                on = periods.open_date(day)
                # Never more than is owed that day or, with what was paid since, later.
                then = [d for d in owes if d <= on]
                cents = min([left, owes[max(then)]] + [c for d, c in owes.items() if d > on])
                if cents <= 0:
                    continue
                made.append(
                    ReserveDue.objects.create(
                        kind=ReserveDueKind.REPAID,
                        fiscal_year=periods.fiscal_year_of(on),
                        posted_on=on,
                        amount_cents=cents,
                        gl_entry=g,
                    )
                )
                left -= cents
                owes[on] = owes[max(then)]
                owes = {d: c - cents if d >= on else c for d, c in owes.items()}
                if not left:
                    break
        for row in made:
            _record(row)
    return len(made)


def release(proposal, cents: int, *, on: datetime.date | None = None, actor=None, request=None):
    """At the sweep: the part of what is owed that the reserve target has no
    room for goes back to operating under the board's resolution."""
    from ledger.books import periods
    from ledger.models import ReserveDue, ReserveDueKind

    with transaction.atomic():
        _lock()
        cents = min(int(cents), owed(on))
        if cents <= 0:
            return None
        day = periods.open_date(on or timezone.localdate())
        row = ReserveDue.objects.create(
            kind=ReserveDueKind.RELEASED,
            fiscal_year=proposal.fiscal_year,
            posted_on=day,
            amount_cents=cents,
            proposal=proposal,
        )
    user = None if actor is None or getattr(actor, "pk", None) is None else actor
    _record(row, user, request)
    return row


def sync(today: datetime.date | None = None) -> dict:
    """Daily, with the year-end run: accruals for ended months, then
    settlements for transfers coded since."""
    with system_access("reserve due: daily"):
        return {"accrued": accrue(today), "settled": settle(today), "repaid": repay(today)}


def year_to_date(fiscal_year: int, on: datetime.date | None = None) -> dict:
    """For the Reserve page: what was due at the start of the year, this
    year's budgeted contribution recorded so far, what was paid to the
    reserve or released this year, and what is owed now (start + recorded -
    paid - released = owed; 0.111.0 review BUG-003)."""
    from ledger.books import periods
    from ledger.models import ReserveDue, ReserveDueKind

    on = on or timezone.localdate()
    start, _end = periods.year_bounds(fiscal_year)
    rows = ReserveDue.objects.filter(posted_on__gte=start, posted_on__lte=on)
    undone = [k for k, d in _settlements_reversed().items() if d <= on]

    def total(kind):
        qs = rows.filter(kind=kind)
        if kind == ReserveDueKind.SETTLED:
            qs = qs.exclude(gl_entry_id__in=undone)
        return qs.aggregate(s=Sum("amount_cents"))["s"] or 0

    budgeted = sum(c for _f, c, _b in budget_months(fiscal_year))
    return {
        "fiscal_year": fiscal_year,
        "budgeted": budgeted,
        "earlier": owed(start - datetime.timedelta(days=1)),
        "accrued": total(ReserveDueKind.ACCRUED),
        "settled": total(ReserveDueKind.SETTLED),
        "released": total(ReserveDueKind.RELEASED),
        "owed": owed(on),
    }


def operating_short(on: datetime.date | None = None) -> tuple[int, int]:
    """(owed, how much of it operating has spent): operating's own money
    (the operating account counting uncleared items and transfers on their
    way, less prepayments and credits held for owners) below what it owes
    the reserve means it is using the reserve's money."""
    from ledger import year_end
    from ledger.books import statements

    due = owed_in_all(on)
    if not due:
        return 0, 0
    available, _rows = year_end.operating_available()
    if available is None:
        return due, 0
    with system_access("reserve due: owner credits held"):
        held = statements.owner_credit_held(on or timezone.localdate())
    due_net = max(0, due - year_end.in_transit_to_reserve() - unpaid_by_homes(on))
    return due, max(0, due_net - max(0, available - held))


def journal_items(start: datetime.date, end: datetime.date, basis: str = "modified_cash"):
    """Balanced pairs for the journal (``ledger.accounting.journal_lines``):
    (day, journal, ref, debit, credit, cents, memo, dfund, cfund, dkind,
    ckind). Accrued: operating owes, reserve is owed, each fund's side a
    transfer between the funds. Settled and released take it back; an
    uncoded settling transfer puts it back on the day it was uncoded. Repaid
    only on the accrual basis: on the cash basis a reserve bill operating paid
    is operating's expense and nothing is owed, so the transfer moves the balance."""
    from ledger.books.funds import (
        DUE_FROM_RESERVE_ACCOUNT,
        DUE_TO_OPERATING_ACCOUNT,
        TRANSFER_ACCOUNT,
    )
    from ledger.models import ReserveDue, ReserveDueKind

    OP, RES = "operating", "reserve"
    undone = _settlements_reversed()
    out = []

    def accrual(day, ref, cents, memo):
        out.append(
            (
                day,
                JOURNAL,
                ref,
                TRANSFER_ACCOUNT,
                DUE_TO_ACCOUNT,
                cents,
                memo,
                OP,
                OP,
                "transfer",
                "liability",
            )
        )
        out.append(
            (
                day,
                JOURNAL,
                ref,
                DUE_FROM_ACCOUNT,
                TRANSFER_ACCOUNT,
                cents,
                memo,
                RES,
                RES,
                "asset",
                "transfer",
            )
        )

    def repaid(day, ref, cents, memo):
        due, owed_back = DUE_TO_OPERATING_ACCOUNT, DUE_FROM_RESERVE_ACCOUNT
        line = (day, REPAID_JOURNAL, ref)
        out.append((*line, due, TRANSFER_ACCOUNT, cents, memo, RES, RES, "liability", "transfer"))
        out.append((*line, TRANSFER_ACCOUNT, owed_back, cents, memo, OP, OP, "transfer", "asset"))

    rows = ReserveDue.objects.filter(posted_on__lte=end).order_by("posted_on", "id")
    for r in rows:
        ref = f"RD{r.pk}"
        if r.kind == ReserveDueKind.REPAID:
            if basis != "accrual":
                continue
            if r.posted_on >= start:
                repaid(r.posted_on, ref, r.amount_cents, "Reserve bills paid back to operating")
            back = undone.get(r.gl_entry_id)
            back = max(back, r.posted_on) if back else None
            if back is not None and start <= back <= end:
                repaid(
                    back, ref + "R", -r.amount_cents, "Transfer to operating uncoded: owed again"
                )
            continue
        if r.kind == ReserveDueKind.ACCRUED:
            if r.posted_on >= start:
                accrual(
                    r.posted_on,
                    ref,
                    r.amount_cents,
                    f"Reserve contribution for {r.month:%B %Y} due to the reserve",
                )
            continue
        memo = (
            "Reserve contribution paid to the reserve by transfer"
            if r.kind == ReserveDueKind.SETTLED
            else "Reserve contribution released to operating at the sweep (reserve at its target)"
        )
        if r.posted_on >= start:
            accrual(r.posted_on, ref, -r.amount_cents, memo)
        back = undone.get(r.gl_entry_id) if r.kind == ReserveDueKind.SETTLED else None
        if back is not None:
            back = max(back, r.posted_on)  # a part that paid a later month: not before it (#744)
        if back is not None and start <= back <= end:
            accrual(back, ref + "R", r.amount_cents, "Transfer to the reserve uncoded: due again")
    return out
