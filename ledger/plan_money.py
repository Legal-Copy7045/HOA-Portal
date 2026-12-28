"""What an owner's money has paid of a payment plan (D-PLAN-KEPT).

The books put a payment on the oldest charge, which is the plan's, so they can't say whether
this month's charge or the next installment was paid. Read here in the order things happened
since the plan was prepared: money pays the installments due by then, the other charges posted
by then, and only what is left the installments still to come. What the payer sent for one
charge pays that one. A late fee, interest or collection cost added during the plan comes last:
the law takes it out of the next payment, and the owner who paid the installment in full has
not missed one, so it waits for the plan's end (D-LAW-ORDER). Nothing is recorded: the books,
receipts and the total owed stay as they are.

A payment from before the plan that comes back opens again what it had paid. Credit that was
kept for a refund when the plan was prepared counts from the day the books use it. Money sent a
few days before a month is charged pays that month, not a later installment, and a refund takes
back first what had gone to installments not due yet.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass, field

from core.scoping import internal


@dataclass
class Standing:
    on: datetime.date
    due: list[datetime.date]  # each installment's day, in order
    open: list[int]  # what is still to pay of each
    others: dict[int, int] = field(default_factory=dict)  # entry id -> to pay now
    waits: dict[int, int] = field(default_factory=dict)  # fees that wait for the plan's end
    days: dict[int, datetime.date] = field(default_factory=dict)  # when each was posted
    _fees: set[int] = field(default_factory=set)
    _early: list = field(default_factory=list)  # [day, installment, cents] paid before its day
    _early_fees: list = field(default_factory=list)  # [day, fee, cents] paid with what was left

    def add(self, entry, cents: int, *, fee: bool) -> None:
        self.others[entry.pk] = self.others.get(entry.pk, 0) + cents
        self.days[entry.pk] = entry.posted_on
        if fee:
            self._fees.add(entry.pk)

    @property
    def later_cents(self) -> int:
        """What no installment asks for yet, with the fees that wait."""
        ahead = sum(o for d, o in zip(self.due, self.open, strict=True) if d > self.on)
        return ahead + sum(self.waits.values())

    def _installments(self, cents: int, until: datetime.date | None = None) -> int:
        for n, due in enumerate(self.due):
            if until is None or due <= until:
                part = min(cents, self.open[n])
                self.open[n] -= part
                cents -= part
        return cents

    def _charge(self, pk: int, cents: int) -> int:
        """Pay charge ``pk``; returns what is left of ``cents``."""
        for among in (self.others, self.waits):
            part = min(cents, among.get(pk, 0))
            if part:
                among[pk] -= part
                cents -= part
                if not among[pk]:
                    del among[pk]
        return cents

    def _back(self, cents: int, day: datetime.date, since: datetime.date | None = None) -> int:
        """Take up to ``cents`` back from installments not due by ``day``, the newest money
        first (sent on or after ``since``); returns what was taken."""
        taken = 0
        for row in reversed(self._early):
            sent, n, part = row
            if self.due[n] > day and (since is None or sent >= since):
                part = min(part, cents - taken)
                row[2] -= part
                self.open[n] += part
                taken += part
        return taken

    def _back_from_fees(self, cents: int, since: datetime.date) -> int:
        """The same from fees such money paid: they wait for the plan's end again."""
        taken = 0
        for row in reversed(self._early_fees):
            sent, pk, part = row
            part = min(part, cents - taken) if sent >= since else 0
            if part:
                row[2] -= part
                self.waits[pk] = self.waits.get(pk, 0) + part
                taken += part
        return taken

    def _spend(self, cents: int, day: datetime.date) -> int:
        cents = self._installments(cents, day)
        by_age = sorted(self.others, key=lambda pk: (self.days[pk], pk))
        for pk in [pk for pk in by_age if pk not in self._fees]:
            cents = self._charge(pk, cents)
        for n in range(len(self.due)):
            part = min(cents, self.open[n])
            if part:
                self.open[n] -= part
                cents -= part
                self._early.append([day, n, part])
        for pk in [*self.waits, *(pk for pk in by_age if pk in self._fees)]:
            left = self._charge(pk, cents)
            if left < cents:
                self._early_fees.append([day, pk, cents - left])
            cents = left
        return cents


@internal("payment plan progress")
def standing(
    plan, on: datetime.date, *, coming: int = 0, coming_for=(), installments=None
) -> Standing:
    """How the plan stands on ``on``. ``coming``: money on its way, as if it came that day;
    ``coming_for``: of it, (cents, the charges chosen) of each payment that chose any.
    ``installments``: (due day, cents) of each, read from the plan by default."""
    from ledger import allocation
    from ledger.models import EntryKind, LedgerEntry, PaymentApplication, PaymentPlanInstallment

    if installments is None:
        installments = list(
            PaymentPlanInstallment.objects.filter(plan=plan)
            .order_by("number")
            .values_list("due_on", "amount_cents")
        )
    covered = {int(pk) for pk in plan.charge_ids}
    # The plan's total is what was open when it was prepared: only what came after counts.
    rows = {
        e.pk: e
        for e in LedgerEntry.objects.filter(
            account_id=plan.account_id,
            pk__gt=max(covered, default=0),
            created_at__gte=plan.created_at,
            posted_on__lte=on,
        )
    }
    # Charges dated later ask for nothing yet, but money sent for one is no installment's.
    to_come = set(
        LedgerEntry.objects.filter(
            account_id=plan.account_id, posted_on__gt=on, amount_cents__gt=0
        ).values_list("pk", flat=True)
    )
    for e in list(rows.values()):  # an entry and its reversal change nothing
        if e.reverses_id in rows:
            del rows[e.reverses_id], rows[e.pk]
    sent: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    chosen = set()
    for source, target, cents, kind in PaymentApplication.objects.filter(
        source_id__in=[e.pk for e in rows.values() if e.amount_cents < 0], effective_on__lte=on
    ).values_list("source_id", "charge_id", "amount_cents", "kind"):
        sent[source][target] += cents
        if kind == allocation.DIRECTED:
            chosen.add((source, target))
    older = _older_payments(plan, rows.values(), on)
    out = Standing(on, [d for d, _c in installments], [c for _d, c in installments])
    spare = 0
    kept = sorted(older.used)
    meant: dict[int, int] = defaultdict(int)  # charge to come -> money already sent for it
    for e in sorted(rows.values(), key=lambda e: (e.posted_on, e.amount_cents < 0, e.pk)):
        while kept and kept[0][0] <= e.posted_on:
            day, cents = kept.pop(0)
            spare = out._spend(spare + cents, day)
        if e.amount_cents > 0:
            left = e.amount_cents
            if e.reverses_id in older.reopened:  # what it had paid, not credit it had left
                left = min(left, sum(cents for _c, cents in older.reopened[e.reverses_id]))
                for charge, cents in older.reopened[e.reverses_id]:
                    part = 0 if charge.pk in covered else min(cents, left)
                    if part:
                        out.add(charge, part, fee=charge.kind in allocation.LAW_ORDER)
                        left -= part
            left -= older.refunded.get(e.pk, 0)  # by credit kept for it before the plan
            if e.kind == EntryKind.REFUND:
                left -= out._back(max(left, 0), e.posted_on)
            fee = e.kind in allocation.LAW_ORDER
            if left > 0:
                out.add(e, left, fee=fee)
            spare += out._charge(e.pk, meant.pop(e.pk, 0))
            spare = out._spend(spare, e.posted_on)
            if not fee:
                soon = e.posted_on - datetime.timedelta(days=allocation.PAID_AHEAD_DAYS)
                out._charge(e.pk, out._back_from_fees(out.others.get(e.pk, 0), soon))
                out._charge(e.pk, out._back(out.others.get(e.pk, 0), e.posted_on, soon))
            continue
        cents, payment = -e.amount_cents, e.kind == EntryKind.PAYMENT
        for target, part in sent[e.pk].items():
            part = min(max(part, 0), cents)
            if target in covered:
                if not payment:  # a credit on the plan's own charges is the plan's
                    cents -= part - out._installments(part)
            elif target in to_come:
                if not payment or (e.pk, target) in chosen:
                    cents -= part
            elif target in rows and rows[target].posted_on > e.posted_on:
                if not payment or (e.pk, target) in chosen:  # sent for a month to come
                    meant[target] += part
                    cents -= part
            elif not payment or (e.pk, target) in chosen:
                cents -= part - out._charge(target, part)
        spare = out._spend(spare + cents, e.posted_on)
        if payment:
            _wait(out)
    for day, cents in kept:
        spare = out._spend(spare + cents, day)
    if coming > 0:
        for cents, wanted in coming_for:
            left = cents = min(cents, coming)
            for pk in wanted or []:
                left = 0 if int(pk) in to_come else out._charge(int(pk), left)
            coming -= cents - left
        out._spend(spare + coming, on)
        _wait(out)
    return out


def _wait(out: Standing) -> None:
    """The law took the fees still open out of this payment: they wait for the plan's end."""
    for pk in out._fees & out.others.keys():
        out.waits[pk] = out.others.pop(pk)


@dataclass
class _Older:
    """What payments and credits from before the plan did since it was prepared."""

    reopened: dict[int, list] = field(default_factory=dict)  # returned one -> (charge, cents)
    used: list[tuple[datetime.date, int]] = field(default_factory=list)  # credit used, by day
    refunded: dict[int, int] = field(default_factory=dict)  # refund entry -> paid by such credit


def _older_payments(plan, rows, on: datetime.date) -> _Older:
    from ledger.models import EntryKind, PaymentApplication

    new = {e.pk: e for e in rows}
    returned = {e.reverses_id for e in rows if e.reverses_id and e.amount_cents > 0}
    out = _Older()
    before: dict[tuple[int, int], int] = defaultdict(int)
    charges = {}
    for row in PaymentApplication.objects.filter(
        source_id__in=returned, created_at__lt=plan.created_at
    ).select_related("charge"):
        before[row.source_id, row.charge_id] += row.amount_cents
        charges[row.charge_id] = row.charge
    out.reopened = {source: [] for source in returned if source not in new}
    for (source, target), cents in before.items():
        if cents > 0:
            out.reopened[source].append((charges[target], cents))
    since: dict[int, int] = defaultdict(int)
    last = {}
    for row in PaymentApplication.objects.filter(
        source__account_id=plan.account_id,
        source__created_at__lt=plan.created_at,
        created_at__gte=plan.created_at,
        effective_on__lte=on,
    ).exclude(source_id__in=returned):
        entry = new.get(row.charge_id)
        if entry is not None and entry.kind == EntryKind.REFUND:
            out.refunded[entry.pk] = out.refunded.get(entry.pk, 0) + row.amount_cents
            continue
        since[row.source_id] += row.amount_cents
        last[row.source_id] = max(row.effective_on, last.get(row.source_id, row.effective_on))
    out.used = [(last[pk], cents) for pk, cents in since.items() if cents > 0]
    return out
