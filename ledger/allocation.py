"""Open-item accounting (decision D32-payments).

Every charge on a lot (dues, late fees, other charges, resale fees) has its
own open balance: payments and credits are *applied* to specific charges by
append-only ``PaymentApplication`` rows. The lot's balance is unchanged by
any of this (sum of open charges - unapplied credit == balance-forward
balance); it only answers "which charges are still open".

How money is applied (68 Pa.C.S. § 5315(i), D-LAW-ORDER):

* Interest first, then late fees, then collection costs, then everything else,
  oldest (by due date) first. Only when the Declaration sets its own order is the
  rule ``ledger.assessments_before_fees`` on: dues before late fees and other
  charges, oldest first within each.
* A payment may be directed to chosen charges; whatever is left follows the
  rule. The Act's order binds a directed payment too: what it owes in interest,
  late fees, costs and past-due dues is paid before the chosen charges that aren't
  past due (``LotBook._law_first``).
* Money with nothing to pay stays as credit and is applied automatically
  when the next charge posts (a prepayment draws down month by month, D30).
* Reversing an entry undoes its applications (negative rows) and matches
  the reversal to the entry, so a bounced payment reopens the charges it
  paid, and a reversed charge frees whatever paid it.
* Credit the board approved to refund online is kept for that refund until it is
  recorded or canceled (D-REFUND-HOLD): a later charge stays open for that much rather
  than paid by money on its way back, and the refund then takes it first. Only while
  the account owes something: a charge is never left open (reminders, late fees) when
  the balance says that nothing is due.
* Money is applied only to charges of the same ownership account
  (D33-acctfix-1, ledger/accounts.py): a seller's credit never pays the
  buyer's dues. Readers take ``account=`` (the whole lot by default).

The engine (``LotBook``) works on plain values so the data migration that
rebuilt applications for existing entries uses exactly the same steps as
live posting. Entries are replayed in posting (id) order.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime
from collections import defaultdict
from dataclasses import dataclass, field, replace

from django.db import connection, transaction
from django.db.models import Max
from django.utils import timezone

from core.scoping import internal, system_access
from ledger.accounts import ALL, account_q, resolve

ORDER_RULE = "ledger.assessments_before_fees"
AUTO, DIRECTED, REVERSAL, UNWIND, MIGRATION = "auto", "directed", "reversal", "unwind", "migration"
CHARGE_KIND_VALUES = (
    "assessment",
    "late_fee",
    "other_charge",
    "resale_fee",
    "refund",
    "interest",  # D80: interest on overdue balances
    "legal_cost",  # D82: collection costs charged under the Declaration
    "special_assess",  # special assessment installments (D75)
    "capital_contrib",  # the buyer's capital contribution on a sale (0.55.0)
    "wo_recovery",  # written-off charges reinstated when money arrives (0.55.0)
)
# The Act's order (§ 5315(i)): these before any assessment, in this order.
LAW_ORDER = {"interest": 0, "late_fee": 1, "legal_cost": 2}
LAW_DUES = frozenset({"assessment", "special_assess"})
# Paid by whoever closes a sale, for that sale: nothing of the account's debt.
SALE_KINDS = frozenset({"resale_fee", "capital_contrib"})
PAST_DUE_DAYS = 30  # when the board has set no grace days for late fees
_LOCK_NAMESPACE = 5_320_001  # pg advisory lock namespace for lot allocation
_NUMBER_LOCK = 5_320_002

_suspended: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "allocation_suspended", default=False
)


@contextlib.contextmanager
def suspended():
    """Tests only: post entries without applying them (to exercise the
    rebuild of history)."""
    token = _suspended.set(True)
    try:
        yield
    finally:
        _suspended.reset(token)


# --- The engine ------------------------------------------------------------------------


@dataclass
class _Entry:
    id: int
    kind: str
    amount: int
    posted_on: datetime.date
    reverses_id: int | None = None
    account: int | None = None

    @classmethod
    def of(cls, e) -> _Entry:
        # Historical models before migration 0015 have no account.
        account = getattr(e, "account_id", None)
        return cls(e.id, e.kind, e.amount_cents, e.posted_on, e.reverses_id, account)


@dataclass
class LotBook:
    """One lot's entries and applications in memory."""

    assessments_first: bool = False
    # The Act's order; off for history rebuilt from before it (``backfill``).
    law: bool = False
    grace: int = PAST_DUE_DAYS  # a charge is past due this many days after its due date
    entries: dict[int, _Entry] = field(default_factory=dict)
    pairs: dict[tuple[int, int], int] = field(default_factory=lambda: defaultdict(int))
    applied: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    held: dict[int, int] = field(default_factory=dict)  # account -> credit kept for refunds

    def load_entry(self, e) -> None:
        entry = e if isinstance(e, _Entry) else _Entry.of(e)
        self.entries[entry.id] = entry

    def load_application(self, source_id: int, charge_id: int, cents: int) -> None:
        self.pairs[(source_id, charge_id)] += cents
        self.applied[source_id] += cents
        self.applied[charge_id] += cents

    def remaining(self, entry_id: int) -> int:
        return abs(self.entries[entry_id].amount) - self.applied[entry_id]

    def _apply(self, source_id, charge_id, cents, kind, out) -> None:
        if cents:
            self.load_application(source_id, charge_id, cents)
            out.append((source_id, charge_id, cents, kind))

    def unapplied(self, account) -> int:
        return sum(
            self.remaining(e.id)
            for e in self.entries.values()
            if e.amount < 0 and (account == ALL or e.account == account)
        )

    def balance(self, account) -> int:
        return sum(e.amount for e in self.entries.values() if e.account == account)

    def free_credit(self, account) -> int:
        """The account's credit not applied yet, less what is kept for refunds."""
        held = sum(self.held.values()) if account == ALL else self.held.get(account, 0)
        return max(self.unapplied(account) - held, 0)

    def _charge_key(self, e: _Entry):
        if self.assessments_first:
            return (e.kind != "assessment", e.posted_on, e.id)
        if self.law:
            return (LAW_ORDER.get(e.kind, len(LAW_ORDER)), e.posted_on, e.id)
        return (e.posted_on, e.id)

    def _law_first(self, payment: _Entry, directed: list[int], kind: str, out: list) -> None:
        """What the Act has a payment pay before the charges the payer chose: interest, late
        fees and collection costs, then past-due dues (the chosen ones among them first)."""
        if not self.law or payment.kind != "payment":
            return
        chosen = [self.entries[c] for c in directed if c in self.entries]
        if chosen and all(e.kind in SALE_KINDS for e in chosen):
            return
        late = payment.posted_on - datetime.timedelta(days=self.grace)
        first = [
            e
            for e in self.entries.values()
            if self.can_direct(payment, e)
            and (e.kind in LAW_ORDER or (e.kind in LAW_DUES and e.posted_on < late))
        ]
        rank = len(LAW_ORDER)
        first.sort(
            key=lambda e: (
                LAW_ORDER.get(e.kind, rank),
                e.kind in LAW_DUES and e.id not in directed,
                e.posted_on,
                e.id,
            )
        )
        for charge in first:
            cents = min(self.remaining(payment.id), self.remaining(charge.id))
            if cents > 0:
                asked = kind == AUTO and charge.id in directed  # keeps the payer's choice
                self._apply(payment.id, charge.id, cents, DIRECTED if asked else kind, out)

    def settle(self, kind: str = AUTO, out=None) -> list:
        """Apply every unapplied credit to open charges, by the rule."""
        out = [] if out is None else out
        credits = sorted(
            (e for e in self.entries.values() if e.amount < 0 and self.remaining(e.id) > 0),
            key=lambda e: (e.posted_on, e.id),
        )
        charges = sorted(
            (e for e in self.entries.values() if e.amount > 0 and self.remaining(e.id) > 0),
            key=self._charge_key,
        )
        free = {
            account: self.free_credit(account) for account in self.held if self.balance(account) > 0
        }
        for credit in credits:
            for charge in charges:
                if charge.account != credit.account:
                    continue  # money stays with its own ownership account
                cents = min(self.remaining(credit.id), self.remaining(charge.id))
                if credit.account in free:
                    cents = min(cents, free[credit.account])
                    free[credit.account] -= cents
                self._apply(credit.id, charge.id, cents, kind, out)
                if not self.remaining(credit.id):
                    break
        return out

    def post(self, e, directed: list[int] | None = None, kind: str | None = None) -> list:
        """Add a newly posted entry; returns the applications to store as
        (source_id, charge_id, cents, kind)."""
        entry = e if isinstance(e, _Entry) else _Entry.of(e)
        self.entries[entry.id] = entry
        out: list = []
        if entry.reverses_id in self.entries:
            self.take_back(entry, kind, out)
        elif directed and entry.amount < 0:
            self._law_first(entry, directed, kind or AUTO, out)
            for charge_id in directed:
                charge = self.entries.get(charge_id)
                if not self.can_direct(entry, charge):
                    continue
                cents = min(self.remaining(entry.id), self.remaining(charge_id))
                if cents > 0:
                    self._apply(entry.id, charge_id, cents, kind or DIRECTED, out)
        elif entry.kind == "refund" and self.held.get(entry.account):
            self._pay_refund(entry, kind or AUTO, out)
        self.settle(kind or AUTO, out)
        return out

    def take_back(self, entry: _Entry, kind: str | None, out: list) -> None:
        """What a reversal undoes: the money of the entry it reverses comes free, and
        the two cancel out. Nothing is applied anew."""
        original = self.entries[entry.reverses_id]
        for (s, c), net in list(self.pairs.items()):
            if net and original.id in (s, c):
                self._apply(s, c, -net, kind or UNWIND, out)
        cents = min(abs(original.amount), abs(entry.amount))
        if original.amount > 0:
            self._apply(entry.id, original.id, cents, kind or REVERSAL, out)
        else:
            self._apply(original.id, entry.id, cents, kind or REVERSAL, out)

    def _pay_refund(self, entry: _Entry, kind: str, out: list) -> None:
        """The credit kept for a refund pays it, before any older charge."""
        for credit in sorted(self.entries.values(), key=lambda e: (e.posted_on, e.id)):
            if credit.amount < 0 and credit.account == entry.account:
                left = min(self.remaining(entry.id), self.held[entry.account])
                cents = min(self.remaining(credit.id), left)
                self._apply(credit.id, entry.id, cents, kind, out)
                self.held[entry.account] -= cents

    @staticmethod
    def can_direct(source: _Entry, charge: _Entry | None) -> bool:
        return (
            charge is not None
            and charge.amount > 0
            and not charge.reverses_id
            and charge.account == source.account
        )

    def separate_accounts(self, kind: str = MIGRATION) -> list:
        """Undo money applied across ownership accounts (history from before
        D33-acctfix-1), then apply it again within each account."""
        out: list = []
        for (s, c), net in list(self.pairs.items()):
            if net > 0 and self.entries[s].account != self.entries[c].account:
                self._apply(s, c, -net, kind, out)
        if out:
            self.settle(kind, out)
        return out

    def open_cents(self) -> int:
        return sum(self.remaining(e.id) for e in self.entries.values() if e.amount > 0) - sum(
            self.remaining(e.id) for e in self.entries.values() if e.amount < 0
        )


def follows_law() -> bool:
    """The Act's order, unless the Declaration sets its own (rule ``ORDER_RULE``)."""
    from community.rules import rule

    return not rule(ORDER_RULE)


def law_puts_first(charges) -> bool:
    """Whether some of ``charges`` (``ChargeView``) are paid before the ones a payer
    chooses: fees, or dues past due."""
    book = _new_book()
    late = timezone.localdate() - datetime.timedelta(days=book.grace)
    return book.law and any(
        c.entry.kind in LAW_ORDER or (c.entry.kind in LAW_DUES and c.entry.posted_on < late)
        for c in charges
    )


def _new_book() -> LotBook:
    """An empty book with the order money is applied in today."""
    from community.rules import rule

    law = follows_law()
    grace = rule("late_fee.grace_days")
    return LotBook(
        assessments_first=not law,
        law=law,
        grace=PAST_DUE_DAYS if grace is None else int(grace),
    )


# --- Database layer --------------------------------------------------------------------


def _lock(key: int, value: int) -> None:
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", [key, value])


def lock_lot(lot_id: int) -> None:
    """Hold the lot's allocation lock until the transaction ends (the lock
    every posting takes): what is open cannot change meanwhile."""
    _lock(_LOCK_NAMESPACE, lot_id)


@internal("allocation")
def load_book(lot_id: int, *, exclude: int | None = None, holding: bool = False) -> LotBook:
    """``holding``: also read what is kept for refunds, to apply money."""
    from ledger.models import LedgerEntry, PaymentApplication

    book = _new_book()
    if holding:
        book.held = _held_for_refunds(lot_id)
    entries = LedgerEntry.objects.filter(lot_id=lot_id).order_by("id")
    if exclude is not None:
        entries = entries.exclude(pk=exclude)
    for e in entries:
        book.load_entry(e)
    for s, c, cents in PaymentApplication.objects.filter(lot_id=lot_id).values_list(
        "source_id", "charge_id", "amount_cents"
    ):
        book.load_application(s, c, cents)
    return book


@internal("allocation")
def open_after(
    lot_id: int, on: datetime.date, payments: list, *, account=ALL, known: bool = False
) -> dict[int, int]:
    """What would have been open of each charge on ``on`` ({charge id: cents}) had
    ``payments`` (a list of (cents, the charge ids chosen)) arrived that day: posted one
    after another on the account as it stood then, so nothing paid later counts for or
    against them (#650). ``known``: only the entries on the books by then, not one posted
    since with an earlier date."""
    from ledger.models import LedgerEntry, PaymentApplication

    book = _new_book()
    entries = LedgerEntry.objects.filter(lot_id=lot_id, posted_on__lte=on)
    rows = PaymentApplication.objects.filter(lot_id=lot_id, effective_on__lte=on)
    if known:
        entries = entries.filter(created_at__date__lte=on)
        rows = rows.filter(created_at__date__lte=on)
    for e in entries.order_by("id"):
        book.load_entry(e)
    for s, c, cents in rows.values_list("source_id", "charge_id", "amount_cents"):
        if s in book.entries and c in book.entries:
            book.load_application(s, c, cents)
    charges = [pk for pk, e in book.entries.items() if e.amount > 0]
    kept = None if account == ALL else resolve(lot_id, account)
    # Credit kept for an approved refund, as far as it was there that day: it is on its way
    # back, so it pays nothing here either (#744).
    book.held = {
        owner: min(cents, book.unapplied(owner))
        for owner, cents in _held_for_refunds(lot_id).items()
    }
    for n, (cents, chosen) in enumerate(payments):
        if cents > 0:
            fake = _Entry(-(n + 1), "payment", -cents, on, None, kept)
            book.post(fake, [int(c) for c in (chosen or []) if int(c) in book.entries])
    return {pk: book.remaining(pk) for pk in charges}


def covered_by(
    charge, on: datetime.date, payments: list, *, account=ALL, known: bool = False
) -> bool:
    """Whether ``payments`` would have paid what was open of ``charge`` on ``on``."""
    left = open_after(charge.lot_id, on, payments, account=account, known=known)
    return left.get(charge.pk, 1) <= 0


def _held_for_refunds(lot_id: int) -> dict[int, int]:
    from payments.services import approved_refunds_by_account

    return approved_refunds_by_account(lot_id)


PAID_AHEAD_DAYS = 10  # a payment this long before the due day is for that month


@internal("allocation")
def month_paid(
    charge,
    *,
    before,
    on,
    in_time: set[int],
    coming: list,
    chosen: dict[int, list[int]],
    unposted=(),
) -> bool:
    """Whether the owners paid ``charge`` (a month's dues or an installment) in full before
    the day ``before``, wherever the law put the money: older fees and months come first
    (``_law_first``), and that alone never makes a month late (D-LAW-ORDER). True when either

    * what they paid for this month, from ``PAID_AHEAD_DAYS`` before it was due, pays it, or
    * all they ever paid pays it once fees are left out of the account (paid ahead), less what
      paid an opening balance, a fine or another charge they owed then (D-PAID-ONCE).

    A payment the payer sent for other charges counts for those, and money refunded since
    counts for nothing. ``in_time``: bank payments
    (entry ids) sent before that day, whenever they posted; ``coming``: those still on their
    way, (cents, the charge ids chosen); ``chosen``: what online payments were sent for;
    ``unposted``: charges not posted yet (unsaved entries with a made-up number), ``charge``
    among them, as a payoff page counts them."""
    from ledger.models import LedgerEntry, PaymentApplication

    found = list(
        LedgerEntry.objects.filter(
            lot_id=charge.lot_id, account_id=charge.account_id, posted_on__lte=on
        ).order_by("id")
    )
    rows = {e.pk: _Entry.of(e) for e in [*found, *unposted]}
    # The copy of a moved payment names what the original paid, not what the payer chose.
    moved = {e.pk for e in found if e.moved_from_id}
    applied, days = [], []
    for source, target, cents, kind, day in PaymentApplication.objects.filter(
        lot_id=charge.lot_id, effective_on__lte=on
    ).values_list("source_id", "charge_id", "amount_cents", "kind", "effective_on"):
        if source not in rows or target not in rows:
            continue
        applied.append((source, target, cents, kind))
        days.append((day, source, target, cents))
    chosen = defaultdict(list, {k: [int(c) for c in v] for k, v in chosen.items()})
    for source, target, cents, kind in applied:
        if kind == DIRECTED and cents > 0 and source not in moved and target not in chosen[source]:
            chosen[source].append(target)
    undone = {e.reverses_id for e in rows.values() if e.reverses_id}
    live = [e for e in rows.values() if e.id not in undone and not e.reverses_id]
    charges = [e for e in live if e.amount > 0 and e.kind != "refund"]
    fees = {e.id for e in charges if e.kind in LAW_ORDER}
    paid = _less_refunds(
        [e for e in live if e.amount < 0 and (e.posted_on < before or e.id in in_time)],
        [e for e in live if e.kind == "refund"],
        applied,
    )
    fakes = []
    for n, (cents, ids) in enumerate(coming):
        fake = _Entry(-(n + 1), "payment", -cents, before, None, charge.account_id)
        chosen[fake.id] = [int(c) for c in (ids or [])]
        fakes.append(fake)

    def pays(among, money, earlier=()) -> bool:
        book = LotBook(assessments_first=True)
        for e in among:
            book.load_entry(e)
        for source, target, cents, _kind in earlier:
            if target in book.entries:
                book.load_application(source, target, cents)
        # What was sent for a charge first; of the charges chosen together, fees last.
        for e in sorted(money, key=lambda e: not chosen[e.id]):
            wanted = [c for c in chosen[e.id] if c in book.entries]
            book.post(e, sorted(wanted, key=lambda c: c in fees))
        return book.remaining(charge.pk) <= 0

    # A charge due after this one is paid after it, unless the payer chose it.
    start = charge.posted_on - datetime.timedelta(days=PAID_AHEAD_DAYS)
    now = [e for e in paid if e.kind == "payment" and e.posted_on >= start] + fakes
    ids = {e.id for e in now}
    wanted = {c for e in now for c in chosen[e.id]}
    month = [
        e
        for e in charges
        if e.id in wanted or (e.kind in LAW_DUES and start <= e.posted_on <= charge.posted_on)
    ]
    before_now = {e.id for e in paid} - ids
    if pays(month, now, [r for r in applied if r[0] in before_now]):
        return True
    # Where nobody ticked anything, the amount can say what it was for: all there was to pay, or
    # an installment. Any other payment is for the dues first, wherever the law put it.
    for e in paid:
        if e.kind == "payment":
            chosen[e.id] = _meant_for(rows[e.id], charges, fees, days, chosen[e.id])
    money = [e for e in paid if not (e.kind != "payment" and fees & set(chosen[e.id]))] + fakes
    # An opening balance, fine or repair cost owed when the money came was paid by it, and that
    # part pays no later month a second time (D-PAID-ONCE). One charged afterward took money
    # paid ahead, which still counts for the months, and so does a payment of one or more
    # months' dues that was not all there was to pay.
    sent = {
        e.id: e.posted_on
        for e in money
        if e.id not in rows or not _of_months([rows[e.id]], charge, charges, days)
    }
    by_day = defaultdict(list)  # co-owners who split a month pay it together, each a part
    for pk in sent.keys() & rows.keys():
        if -rows[pk].amount < charge.amount_cents:
            by_day[sent[pk]].append(rows[pk])
    for together in by_day.values():
        if len(together) > 1 and _of_months(together, charge, charges, days):
            for e in together:
                del sent[e.id]
    # A special assessment installment is one of them for a month's dues: money that paid it
    # along with a fine is not dues paid ahead (#830).
    other = {
        e.id: e.posted_on
        for e in charges
        if e.id not in fees
        and (
            e.kind not in LAW_DUES
            or (e.kind == "special_assess" and charge.kind == "assessment" and e.id != charge.pk)
        )
    }
    settled = [r for r in applied if r[0] in sent and r[1] in other and other[r[1]] <= sent[r[0]]]
    wanted = {c for e in money for c in chosen[e.id]} | {r[1] for r in settled}
    return pays(
        [
            e
            for e in charges
            if e.id in wanted or (e.id not in fees and e.posted_on <= charge.posted_on)
        ],
        money,
        settled,
    )


def _of_months(payments: list[_Entry], month, charges: list[_Entry], days: list) -> bool:
    """Whether one day's ``payments`` make ``month``'s dues, once or for several months, and
    not what the other charges (with or without the dues) came to that day."""
    cents, dues = -sum(e.amount for e in payments), month.amount_cents
    if (
        any(e.kind != "payment" for e in payments)
        or month.kind != "assessment"
        or dues <= 0
        or cents % dues
    ):
        return False
    day, first = payments[0].posted_on, min(e.id for e in payments)
    left = {e.id: e.amount for e in charges if e.posted_on <= day}
    for on, source, target, paid in days:
        if target in left and (on < day or (on == day and source < first)):
            left[target] -= paid
    others = [max(left[e.id], 0) for e in charges if e.id in left and e.kind not in LAW_DUES]
    every = sum(max(c, 0) for c in left.values())
    return cents not in {sum(others), every, *others}


def _meant_for(
    payment: _Entry, charges: list[_Entry], fees: set[int], days: list, chosen: list[int]
) -> list[int]:
    """The installments and fees whose exact amount ``payment`` was, with or without the
    fees and dues open that day; none when it was another amount. Dues and installments due
    within ``PAID_AHEAD_DAYS`` count too. What the payer ticked stands, with the fees when the
    amount had them on top. ``days``: the applications, as (day, source, target, cents)."""
    day, cents = payment.posted_on, -payment.amount
    soon = day + datetime.timedelta(days=PAID_AHEAD_DAYS)
    left = {e.id: e.amount for e in charges if e.posted_on <= (soon if e.kind in LAW_DUES else day)}
    for on, source, target, paid in days:
        if target in left and (on < day or (on == day and source < payment.id)):
            left[target] -= paid
    parts = [e.id for e in charges if e.kind == "special_assess" and left.get(e.id, 0) > 0]
    late = [pk for pk in fees if left.get(pk, 0) > 0]
    fee = sum(left[pk] for pk in late)
    if chosen:
        exact = cents == sum(left.get(pk, 0) for pk in chosen if pk not in late) + fee
        return chosen + [pk for pk in late if exact and pk not in chosen]
    months = [e for e in charges if e.kind == "assessment" and left.get(e.id, 0) > 0]
    dues = {sum(left[e.id] for e in months if e.posted_on <= until) for until in (day, soon)}
    for some in (parts, *([pk] for pk in parts), []):
        rest = cents - sum(left[pk] for pk in some)
        if rest - fee in dues or (some and rest == fee):
            return some + late
        if some and (rest == 0 or rest in dues):
            return some
    return []


def _less_refunds(paid: list[_Entry], refunds: list[_Entry], applied: list) -> list[_Entry]:
    """The payments and credits without what was refunded: from those that paid the refund,
    and for the rest from the newest. Money that came after a refund was never refunded,
    though an open refund takes it."""
    left = {e.id: -e.amount for e in paid}
    newest = sorted(paid, key=lambda e: (e.posted_on, e.id), reverse=True)
    for refund in sorted(refunds, key=lambda e: (e.posted_on, e.id)):
        owed = refund.amount
        before = [e for e in newest if e.posted_on <= refund.posted_on]
        took: dict[int, int] = defaultdict(int)
        for source, target, cents, _kind in applied:
            if target == refund.id:
                took[source] += cents
        for most in (took, left):
            for e in before:
                cut = min(left[e.id], max(most.get(e.id, 0), 0), owed)
                left[e.id] -= cut
                owed -= cut
    return [replace(e, amount=-left[e.id]) for e in paid if left[e.id] > 0]


def law_took(rows) -> dict[int, int]:
    """Of these applications to fees, by payment: what the law's order took, less what was
    undone since. A fee the payer sent the money for is left out, its undoing too."""
    net: dict[tuple[int, int], int] = defaultdict(int)
    sent = set()
    for source, target, cents, kind in rows.values_list(
        "source_id", "charge_id", "amount_cents", "kind"
    ):
        net[source, target] += cents
        if kind == DIRECTED:
            sent.add((source, target))
    out: dict[int, int] = defaultdict(int)
    for pair, cents in net.items():
        if pair not in sent and cents > 0:
            out[pair[0]] += cents
    return dict(out)


@internal("charge number")
def _number(entry) -> None:
    from ledger.models import ChargeNumber

    if entry.amount_cents <= 0 or entry.kind not in CHARGE_KIND_VALUES:
        return
    if ChargeNumber.objects.filter(entry_id=entry.pk).exists():
        return
    _lock(_NUMBER_LOCK, 0)
    year = entry.posted_on.year
    top = ChargeNumber.objects.filter(year=year).aggregate(m=Max("seq"))["m"] or 0
    ChargeNumber.objects.create(entry_id=entry.pk, year=year, seq=top + 1)


@internal("allocation")
def after_post(entry, directed: list[int] | None = None) -> list:
    """Number a new charge and apply money for a newly posted entry."""
    from ledger.models import PaymentApplication

    if _suspended.get():
        return []
    with transaction.atomic():
        _lock(_LOCK_NAMESPACE, entry.lot_id)
        _number(entry)
        book = load_book(entry.lot_id, exclude=entry.pk, holding=True)
        rows = book.post(entry, directed)
        PaymentApplication.objects.bulk_create(
            [
                PaymentApplication(
                    lot_id=entry.lot_id,
                    source_id=s,
                    charge_id=c,
                    amount_cents=cents,
                    kind=kind,
                    effective_on=entry.posted_on,
                )
                for s, c, cents, kind in rows
            ]
        )
    return rows


@internal("allocation")
def post_moved(lot_id: int, items: list, reversals: list = ()) -> list:
    """Number and apply the copies ``move_entries`` posted (with
    ``_defer_allocation``), all at once: each payment copy first pays the
    copies of the charges its original paid (``items``: (copy, charge copy
    ids)), then everything left follows the rule (fixres BUG-002). ``reversals``:
    those of the originals, posted deferred too, when a payment that stays must
    go to the copy before any other charge can take it.

    Like ``after_post``, nothing is applied while allocation is suspended:
    otherwise a move made then would leave the lot with only the move's rows,
    and ``backfill`` (which skips lots that have applications) would never
    replay the rest of its history (D87)."""
    from ledger.models import PaymentApplication

    if _suspended.get():
        return []
    with transaction.atomic():
        _lock(_LOCK_NAMESPACE, lot_id)
        for copy, _directed in items:
            _number(copy)
        book = load_book(lot_id, holding=True)
        dates = {e.id: e.posted_on for e in book.entries.values()}
        undone: list = []  # each on its reversal's day: a closed month stays as it was
        for reversal in reversals:
            rows: list = []
            book.take_back(book.entries[reversal.pk], None, rows)
            undone += [(row, reversal.posted_on) for row in rows]
        # What came free by then can pay nothing on an earlier day.
        free_on = max((r.posted_on for r in reversals), default=datetime.date.min)
        out: list = []
        for copy, directed in items:
            if copy.amount_cents >= 0:
                continue
            for charge_id in directed:
                charge = book.entries.get(charge_id)
                if not book.can_direct(book.entries[copy.pk], charge):
                    continue
                cents = min(book.remaining(copy.pk), book.remaining(charge_id))
                if cents > 0:
                    book._apply(copy.pk, charge_id, cents, DIRECTED, out)
        book.settle(AUTO, out)
        dated = undone + [((s, c, *rest), max(dates[s], dates[c], free_on)) for s, c, *rest in out]
        PaymentApplication.objects.bulk_create(
            [
                PaymentApplication(
                    lot_id=lot_id,
                    source_id=s,
                    charge_id=c,
                    amount_cents=cents,
                    kind=kind,
                    effective_on=on,
                )
                for (s, c, cents, kind), on in dated
            ]
        )
    return [row for row, _on in dated]


def on_entry_saved(sender, instance, created, raw=False, **kwargs) -> None:
    if getattr(instance, "_defer_allocation", False):
        return  # move_entries applies its copies together (post_moved)
    if created and not raw:
        after_post(instance, getattr(instance, "_apply_to", None))


def apply(entry, charge_ids: list[int]) -> list:
    """Apply what is still unapplied of ``entry`` (a payment or credit) to
    the chosen charges, in that order, after what the Act puts first; the rest
    follows the rule."""
    from ledger.models import PaymentApplication

    with transaction.atomic(), system_access("allocation"):
        _lock(_LOCK_NAMESPACE, entry.lot_id)
        book = load_book(entry.lot_id, holding=True)
        out: list = []
        book._law_first(book.entries[entry.pk], charge_ids, AUTO, out)
        for charge_id in charge_ids:
            charge = book.entries.get(charge_id)
            if not book.can_direct(book.entries[entry.pk], charge):
                continue
            cents = min(book.remaining(entry.pk), book.remaining(charge_id))
            if cents > 0:
                book._apply(entry.pk, charge_id, cents, DIRECTED, out)
        book.settle(AUTO, out)
        today = timezone.localdate()
        PaymentApplication.objects.bulk_create(
            [
                PaymentApplication(
                    lot_id=entry.lot_id,
                    source_id=s,
                    charge_id=c,
                    amount_cents=cents,
                    kind=k,
                    effective_on=today,
                )
                for s, c, cents, k in out
            ]
        )
    return out


@internal("allocation")
def release_held(lot_id: int) -> None:
    """Credit no longer kept for a refund (it was canceled) pays open charges, by the
    rule."""
    from ledger.models import PaymentApplication

    with transaction.atomic():
        _lock(_LOCK_NAMESPACE, lot_id)
        rows = load_book(lot_id, holding=True).settle()
        today = timezone.localdate()
        PaymentApplication.objects.bulk_create(
            [
                PaymentApplication(
                    lot_id=lot_id,
                    source_id=s,
                    charge_id=c,
                    amount_cents=cents,
                    kind=kind,
                    effective_on=today,
                )
                for s, c, cents, kind in rows
            ]
        )


# --- Rebuilding history (data migration 0009) -------------------------------------------


def backfill(entry_model, application_model, number_model, *, qs=None) -> dict[str, int]:
    """Build applications and charge numbers for entries posted before
    open-item accounting, replaying each lot's history in posting order with
    the default rule. Idempotent: lots that already have applications and
    charges that already have numbers are left alone."""
    qs = qs or (lambda model: model.objects.all())
    done_lots = set(qs(application_model).values_list("lot_id", flat=True).distinct())
    lot_ids = sorted(set(qs(entry_model).values_list("lot_id", flat=True).distinct()))
    # The historical model of migration 0009 has no ``effective_on`` yet
    # (migration 0012 fills it in for those rows).
    dated = "effective_on" in {f.name for f in application_model._meta.get_fields()}
    created = 0
    for lot_id in lot_ids:
        if lot_id in done_lots:
            continue
        book = LotBook()
        rows = []
        for e in qs(entry_model).filter(lot_id=lot_id).order_by("id"):
            rows += [(*row, e.posted_on) for row in book.post(_Entry.of(e), kind=MIGRATION)]
        application_model.objects.bulk_create(
            [
                application_model(
                    lot_id=lot_id,
                    source_id=s,
                    charge_id=c,
                    amount_cents=cents,
                    kind=MIGRATION,
                    **({"effective_on": on} if dated else {}),
                )
                for s, c, cents, _k, on in rows
            ]
        )
        created += len(rows)
    numbered = set(qs(number_model).values_list("entry_id", flat=True))
    tops: dict[int, int] = defaultdict(int)
    for year, seq in qs(number_model).values_list("year", "seq"):
        tops[year] = max(tops[year], seq)
    new_numbers = []
    for e in (
        qs(entry_model)
        .filter(kind__in=CHARGE_KIND_VALUES, amount_cents__gt=0)
        .order_by("posted_on", "id")
    ):
        if e.pk in numbered:
            continue
        tops[e.posted_on.year] += 1
        new_numbers.append(
            number_model(entry_id=e.pk, year=e.posted_on.year, seq=tops[e.posted_on.year])
        )
    number_model.objects.bulk_create(new_numbers)
    return {"applications": created, "numbers": len(new_numbers)}


def redate_reversal_reapplications(entry_model, application_model, *, qs=None) -> int:
    """Correct the dates migration 0012 gave to money re-applied when a
    reversal freed it (BUG-005), by new append-only rows (migration 0017).

    When a reversal posted, the money it freed was applied again to other
    charges in the same step; 0012 dated those rows by the later of their two
    entries, which can be before the reversal, so a view as of a date
    between the two counted the payment twice. Each row's step is found
    again: rows rebuilt by migration 0009 by replaying the history as 0009
    did, any other row by the newest entry posted before it was made. A row
    made in a reversal's step, positive, not involving the reversal itself
    and dated before it, gets two new rows: one undoing it from its old date,
    one applying it again from the reversal's date. Totals never change.
    Returns the number of rows corrected."""
    qs = qs or (lambda model: model.objects.all())
    fixed = 0
    lot_ids = sorted(set(qs(application_model).values_list("lot_id", flat=True).distinct()))
    for lot_id in lot_ids:
        entries = {
            e.pk: e for e in qs(entry_model).filter(lot_id=lot_id).order_by("created_at", "id")
        }
        timeline = sorted(entries.values(), key=lambda e: (e.created_at, e.pk))
        rows = list(qs(application_model).filter(lot_id=lot_id).order_by("id"))
        rebuilt = [r for r in rows if r.kind == MIGRATION]
        trigger: dict[int, int] = {}
        if rebuilt:
            # Migration 0009's rows, in order: replay the entries that existed
            # then, as 0009 did (default rule, no accounts yet).
            first = min(r.created_at for r in rebuilt)
            book = LotBook()
            expected = []
            for e in sorted(entries.values(), key=lambda e: e.pk):
                if e.created_at > first:
                    continue
                step = _Entry(e.pk, e.kind, e.amount_cents, e.posted_on, e.reverses_id, None)
                expected += [
                    (s, c, cents, e.pk) for s, c, cents, _k in book.post(step, kind=MIGRATION)
                ]
            for row, (s, c, cents, made_by) in zip(rebuilt, expected, strict=False):
                if (row.source_id, row.charge_id, row.amount_cents) != (s, c, cents):
                    break
                trigger[row.pk] = made_by
        for row in rows:
            if row.kind == MIGRATION:
                continue
            made_by = None
            for e in timeline:
                if e.created_at > row.created_at:
                    break
                made_by = e.pk
            if made_by is not None:
                trigger[row.pk] = made_by
        new = []
        for row in rows:
            step = entries.get(trigger.get(row.pk))
            if (
                step is None
                or row.amount_cents <= 0
                or row.kind not in (AUTO, MIGRATION)
                or not step.reverses_id
                or step.pk in (row.source_id, row.charge_id)
                or step.posted_on <= row.effective_on
            ):
                continue
            for cents, on in (
                (-row.amount_cents, row.effective_on),
                (row.amount_cents, step.posted_on),
            ):
                new.append(
                    application_model(
                        lot_id=lot_id,
                        source_id=row.source_id,
                        charge_id=row.charge_id,
                        amount_cents=cents,
                        kind=MIGRATION,
                        effective_on=on,
                    )
                )
            fixed += 1
        application_model.objects.bulk_create(new)
    return fixed


# --- Reading ---------------------------------------------------------------------------

MONTHS = [datetime.date(2000, m, 1).strftime("%B") for m in range(1, 13)]
DASH = "\N{EN DASH}"


def charge_title(entry, *, official: bool = False) -> str:
    """What owners call a charge: "Assessment - March 2026" (the board's
    everyday name, D42, D-EVERYDAY-TERM), or its description. ``official``
    names it with the covenants' title, for text stored in the books."""
    period = entry.period or ""
    month = ""
    if len(period) == 7 and period[4] == "-" and period[5:].isdigit():
        month = f"{MONTHS[int(period[5:]) - 1]} {period[:4]}"
    if entry.kind == "assessment" and month:
        from community.terms import charge_term, official_term

        term = official_term() if official else charge_term()
        return f"{term.variants()['Term']} {DASH} {month}"
    if entry.kind == "late_fee" and month:
        return f"Late fee {DASH} {month}"
    if entry.kind == "resale_fee":
        return "Resale certificate fee"
    return entry.description


@dataclass
class AppliedPayment:
    entry_id: int
    posted_on: datetime.date
    description: str
    reference: str
    amount_cents: int


@dataclass
class ChargeView:
    entry: object
    number: str
    title: str
    due_on: datetime.date
    original_cents: int
    open_cents: int
    payments: list[AppliedPayment]
    reversed: bool = False
    # What a board-approved write-off closed on it (0.55.0).
    written_off_cents: int = 0
    # Owners' pages (0.67.0, WP-HOME-003): the posted words behind a plain
    # title (an interest or late fee charge's calculation and citation).
    why: str = ""

    @property
    def status(self) -> str:
        if self.reversed:
            return "reversed"
        if self.written_off_cents and self.open_cents <= 0:
            return "written_off"
        return _status(self.original_cents, self.open_cents)

    @property
    def status_label(self) -> str:
        return {
            "open": "Open",
            "partial": "Partly paid",
            "paid": "Paid",
            "reversed": "Reversed",
            "written_off": "Written off",
        }[self.status]

    @property
    def label(self) -> str:
        # Finance review U8: "invoice" means a vendor bill only; owners see "Charge".
        return f"Charge {self.number}" if self.number else f"Charge #{self.entry.pk}"


def _status(original: int, open_: int) -> str:
    if open_ <= 0:
        return "paid"
    return "open" if open_ >= original else "partial"


@internal("allocation")
def charge_status(entry) -> str:
    """ "open", "partial" or "paid" for a charge entry."""
    book = load_book(entry.lot_id)
    return _status(abs(entry.amount_cents), book.remaining(entry.pk))


@internal("allocation")
def charges(lot_id: int, *, open_only: bool = True, since=None, account=ALL) -> list[ChargeView]:
    """The lot's charges with their open amounts and the payments applied to
    each, oldest first. ``since``: leave out charges posted before (an
    owner's era); their open total is in ``open_before``. ``account``: one
    ownership account's charges only (ledger/accounts.py)."""
    from ledger.models import ChargeNumber, LedgerEntry, PaymentApplication

    book = load_book(lot_id)
    entries = {
        e.pk: e
        for e in LedgerEntry.objects.filter(lot_id=lot_id).filter(account_q(lot_id, account))
        if e.pk in book.entries  # one posted since the book was read waits for the next look
    }
    numbers = {n.entry_id: n.label for n in ChargeNumber.objects.filter(entry__lot_id=lot_id)}
    applied: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for s, c, cents in PaymentApplication.objects.filter(lot_id=lot_id).values_list(
        "source_id", "charge_id", "amount_cents"
    ):
        applied[c][s] += cents
    reversed_ids = {e.reverses_id for e in entries.values() if e.reverses_id}
    out = []
    for e in sorted(entries.values(), key=lambda e: (e.posted_on, e.pk)):
        if e.amount_cents <= 0 or e.kind not in CHARGE_KIND_VALUES:
            continue
        open_ = book.remaining(e.pk)
        if open_only and open_ <= 0:
            continue
        if since is not None and e.posted_on < since:
            continue
        pays = []
        written = 0
        for source_id, cents in sorted(applied[e.pk].items()):
            src = entries.get(source_id)
            if not cents or src is None or src.reverses_id:
                continue
            if src.kind == "write_off":
                written += cents
                continue  # not a payment: the charge reads "Written off"
            pays.append(
                AppliedPayment(source_id, src.posted_on, src.description, src.reference, cents)
            )
        out.append(
            ChargeView(
                e,
                numbers.get(e.pk, ""),
                charge_title(e),
                e.posted_on,
                e.amount_cents,
                open_,
                pays,
                e.pk in reversed_ids,
                written,
            )
        )
    return out


def open_charges(lot_id: int, *, since=None, account=ALL) -> list[ChargeView]:
    return charges(lot_id, open_only=True, since=since, account=account)


@internal("allocation")
def open_before(lot_id: int, since, *, account=ALL) -> int:
    """Open amount of charges posted before ``since`` (an owner sees it as
    one "from before your ownership" line, not the detail)."""
    from ledger.models import LedgerEntry

    book = load_book(lot_id)
    return sum(
        book.remaining(e.pk)
        for e in LedgerEntry.objects.filter(
            lot_id=lot_id, posted_on__lt=since, amount_cents__gt=0, kind__in=CHARGE_KIND_VALUES
        ).filter(account_q(lot_id, account))
        if e.pk in book.entries
    )


@internal("allocation")
def unapplied_credit(lot_id: int, *, account=ALL) -> int:
    return load_book(lot_id).unapplied(resolve(lot_id, account))


@internal("allocation")
def free_credit(lot_id: int, *, account=ALL) -> int:
    """``unapplied_credit`` less what is kept for refunds: what will pay later charges."""
    return load_book(lot_id, holding=True).free_credit(resolve(lot_id, account))


@internal("allocation")
def left_of_next(lot_id: int, account_id: int, cents: int) -> int:
    """What stays open of a charge of ``cents`` posted next, once credit paid its part."""
    book = load_book(lot_id, holding=True)
    if book.balance(account_id) + cents <= 0:
        return 0
    return max(cents - book.free_credit(account_id), 0)


@dataclass
class Share:
    """What a payment would pay of one charge."""

    title: str
    kind: str
    cents: int


@internal("allocation")
def preview(lot_id: int, cents: int, chosen, *, account, coming=()) -> tuple[list[Share], int]:
    """What a payment of ``cents`` made today would pay, charge by charge in the order it
    is applied, and what would stay as credit, once the payments still on their way
    (``coming``: (cents, the charge ids chosen)) have arrived. Nothing is recorded."""
    book = load_book(lot_id, holding=True)
    today, account = timezone.localdate(), resolve(lot_id, account)
    for n, (amount, ids) in enumerate(coming):
        sent = _Entry(-(n + 2), "payment", -amount, today, None, account)
        book.post(sent, [int(c) for c in (ids or [])])
    fake = _Entry(-1, "payment", -cents, today, None, account)
    paid: dict[int, int] = {}
    for source, charge, amount, _kind in book.post(fake, [int(c) for c in (chosen or [])]):
        if source == fake.id:
            paid[charge] = paid.get(charge, 0) + amount
    titles = {c.entry.pk: c.title for c in open_charges(lot_id, account=account)}
    shares = [Share(titles.get(pk, ""), book.entries[pk].kind, v) for pk, v in paid.items()]
    return shares, book.remaining(fake.id)


@internal("allocation")
def credit_pays(
    lot_id: int, unposted, arriving=()
) -> list[tuple[int, datetime.date, int, str, int]]:
    """What the credit there is today will pay of the monthly charges among ``unposted``
    (unsaved entries), posted one after another: (payment, its day, charge, period, cents).
    ``arriving``: bank payments on their way (``bank_status.all_on_the_way``), posted first."""
    from ledger.models import LedgerEntry

    book = load_book(lot_id, holding=True)
    months = {e.pk: e.period for e in unposted if e.kind == "assessment"}
    out = []
    if arriving and unposted:  # what they pay of the months already charged counts too
        months |= dict(
            LedgerEntry.objects.filter(lot_id=lot_id, kind="assessment").values_list("pk", "period")
        )
        for n, (cents, chosen) in enumerate(arriving):
            if cents <= 0:
                continue
            day = timezone.localdate()
            fake = _Entry(-(n + 1), "payment", -cents, day, None, unposted[0].account_id)
            for source, charge, paid, _kind in book.post(fake, [int(c) for c in (chosen or [])]):
                if charge in months:
                    # An older credit it lets go keeps its own day.
                    on = book.entries[source].posted_on
                    out.append((source, on, charge, months[charge], paid))
    for e in sorted(unposted, key=lambda e: (e.posted_on, e.kind != "assessment", -e.pk)):
        for source, charge, cents, _kind in book.post(e):
            if charge in months:
                out.append((source, book.entries[source].posted_on, charge, months[charge], cents))
    return out


@internal("allocation")
def on_the_way_to(lot_id: int, payments: list, targets, *, account=ALL) -> int:
    """How much of ``payments`` still on their way (a list of (cents, the
    charge ids chosen)) will pay the charges ``targets`` or stay as credit,
    posted as each would be (chosen charges first, then the rule): what
    autopay may leave out of this charge. Money a payment aims at a fine or
    an older month never counts (0.96.0 review BUG-001)."""
    book = load_book(lot_id, holding=True)
    account = resolve(lot_id, account)
    targets = set(targets or ())
    before = {t: book.remaining(t) for t in targets if t in book.entries}
    credit = book.unapplied(account)
    for n, (cents, chosen) in enumerate(payments):
        if cents <= 0:
            continue
        entry = _Entry(
            -(n + 1),
            "payment",
            -cents,
            timezone.localdate(),
            None,
            None if account == ALL else account,
        )
        book.post(entry, [int(c) for c in (chosen or [])])
    paid = sum(before[t] - book.remaining(t) for t in before)
    # The change in credit, not what is left of these payments: credit kept for a refund
    # may pay a charge in their place, and the payment then stays as that credit.
    return paid + book.unapplied(account) - credit


@dataclass
class AsOf:
    """A lot's open items as they stood on a date."""

    entries: dict  # id -> LedgerEntry posted by then
    open: dict[int, int]  # charge id -> open cents
    credit: int  # money not applied to any charge
    balance: int


@internal("allocation")
def state_as_of(lot_id: int, as_of: datetime.date, *, account=ALL) -> AsOf:
    """Open amounts on ``as_of``: only entries posted by then, and only the
    applications made by entries posted by then (``effective_on``), so a
    reversal posted later does not reach back (D33-acctfix-3).

    Backdated entries can make a past state slightly inconsistent (an
    application dated before an earlier one it followed); open amounts are
    kept between zero and the charge, and the credit is what keeps open
    charges - credit equal to the balance on that date."""
    from ledger.models import LedgerEntry, PaymentApplication

    entries = {
        e.pk: e
        for e in LedgerEntry.objects.filter(lot_id=lot_id, posted_on__lte=as_of).filter(
            account_q(lot_id, account)
        )
    }
    applied: dict[int, int] = defaultdict(int)
    for s, c, cents in PaymentApplication.objects.filter(
        lot_id=lot_id, effective_on__lte=as_of
    ).values_list("source_id", "charge_id", "amount_cents"):
        if s in entries and c in entries:
            applied[c] += cents
    open_ = {
        e.pk: min(max(e.amount_cents - applied[e.pk], 0), e.amount_cents)
        for e in entries.values()
        if e.amount_cents > 0
    }
    balance = sum(e.amount_cents for e in entries.values())
    credit = max(sum(open_.values()) - balance, 0)
    return AsOf(entries, open_, credit, balance)


def open_items_as_of(lot_id: int, as_of: datetime.date, *, account=ALL) -> tuple[list[list], int]:
    """[(due_on, open_cents)] of charges open on ``as_of`` and the unapplied
    credit, counting only entries and applications posted by then (aging)."""
    state = state_as_of(lot_id, as_of, account=account)
    charges_ = sorted(
        [state.entries[pk].posted_on, cents] for pk, cents in state.open.items() if cents > 0
    )
    return charges_, state.credit


@internal("allocation")
def applications_of(entry_id: int) -> list[tuple[int, int]]:
    """(charge entry id, cents) this payment or credit is applied to now."""
    from ledger.models import PaymentApplication

    net: dict[int, int] = defaultdict(int)
    for c, cents in PaymentApplication.objects.filter(source_id=entry_id).values_list(
        "charge_id", "amount_cents"
    ):
        net[c] += cents
    return [(c, v) for c, v in sorted(net.items()) if v]
