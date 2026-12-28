"""The payoff page (D-PAYOFF, owner 2026-12-25): the one figure a title company
or lender needs, the day it is good through and where to send the money.

It goes out with every resale certificate (the page after the certificate), or
by itself: an updated page when closing is later than the first one covers, or
for a refinance. By itself it is the association's statement of unpaid
assessments and surplus credits under 68 Pa.C.S. § 5315(h), due within ten
business days of the request.

The figure is the seller's account today, plus what comes due on it through the
good-through date if nothing is paid: each assessment and special assessment
installment, and the interest and late fees the portal posts by itself. A
certificate's own fee and, for a sale, the buyer's capital contribution are
added. Nothing here posts anything. The words are in ``ledger.letters``."""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.conf import settings
from django.utils import timezone

from community.rules import rule
from core.scoping import internal

# Good for 30 days; a closing date known to be a little later is covered too.
GOOD_FOR_DAYS = 30
LONGEST_DAYS = 60
STATUTORY_BUSINESS_DAYS = 10  # 68 Pa.C.S. § 5315(h)


@dataclass
class Payoff:
    as_of: datetime.date
    good_through: datetime.date
    balance_cents: int  # today, a credit is negative
    coming: list[tuple[str, datetime.date, int]] = field(default_factory=list)
    added: list[tuple[str, datetime.date, int]] = field(default_factory=list)  # interest, late fees
    fee_cents: int = 0
    contribution_cents: int = 0
    surplus_cents: int = 0
    processing_cents: int = 0

    @property
    def account_cents(self) -> int:
        """What the seller's account needs (negative: a credit is left)."""
        return (
            self.balance_cents
            + sum(c for _t, _d, c in self.coming)
            + sum(c for _t, _d, c in self.added)
            + self.fee_cents
        )

    @property
    def total_cents(self) -> int:
        return max(self.account_cents, 0) + self.contribution_cents

    @property
    def credit_left_cents(self) -> int:
        return max(-self.account_cents, 0)


def good_through(closing: datetime.date | None, as_of: datetime.date) -> datetime.date:
    usual = as_of + datetime.timedelta(days=GOOD_FOR_DAYS)
    longest = as_of + datetime.timedelta(days=LONGEST_DAYS)
    return closing if closing is not None and usual < closing <= longest else usual


@internal("payoff figures")
def figures(obj, today: datetime.date | None = None, *, correcting: bool = False) -> Payoff:
    """The payoff for ``obj`` (a resale request) as of ``today``.
    ``correcting``: its certificate was issued before, so its fee is on the
    account already."""
    from ledger import resale, services
    from payments import bank_status

    today = today or timezone.localdate()
    account = resale.pinned_account(obj)
    through = good_through(obj.expected_settlement, today)
    contribution = 0
    if obj.for_sale:
        contribution, through = _contribution(obj.expected_settlement, today, through)
    coming = _coming(obj.lot_id, today, through)
    balance = services.balance(obj.lot_id, account=account)
    late_fees = _late_fees(obj.lot_id, account, today, through, coming)
    return Payoff(
        as_of=today,
        good_through=through,
        balance_cents=balance,
        coming=[(c.description, c.due_on, c.amount_cents) for c in coming],
        added=_interest(obj.lot_id, account, today, through, coming, balance, late_fees)
        + late_fees,
        fee_cents=0 if correcting else (obj.fee_cents or 0),
        contribution_cents=contribution,
        surplus_cents=resale.surplus_credit_cents(obj.lot, account),
        processing_cents=bank_status.all_processing_cents(obj.lot_id),
    )


def _contribution(closing, today, through) -> tuple[int, datetime.date]:
    """The buyer's capital contribution and the last day it stays that amount:
    set in months of the monthly charge, it changes when the charge does."""
    from ledger import capital_contribution

    def cents(on) -> int:
        terms = capital_contribution.terms(on)
        return terms.amount_cents if terms is not None else 0

    first = closing if closing is not None and today <= closing <= through else today
    amount = cents(first)
    for year, month in _months(first, through):
        starts = datetime.date(year, month, 1)
        if starts > first and cents(starts) != amount:
            return amount, starts - datetime.timedelta(days=1)
    return amount, through


def _coming(lot_id: int, today, through) -> list:
    """Assessments and special assessment installments not posted yet and due
    by ``through``; also this month's when the board hasn't posted it yet."""
    from community import owned_homes
    from ledger import services
    from ledger.models import EntryKind, LedgerEntry

    first, since = today.replace(day=1), today
    began = services.charges_began()
    if began is not None and began <= today and owned_homes.has_owner(lot_id, first):
        since = first
    rows = services.upcoming_charges(
        0,
        lot_id=lot_id,
        months=(through - since).days // 28 + 2,
        on=since - datetime.timedelta(days=1),
        installments=True,
        plans=False,
    )
    # A month whose charge was taken back on purpose is never charged again.
    charged = LedgerEntry.objects.filter(
        lot_id=lot_id, kind=EntryKind.ASSESSMENT, period=f"{first:%Y-%m}"
    ).exists()
    return [
        c
        for c in rows
        if since <= c.due_on <= through
        and not (charged and c.kind == "dues" and c.due_on.replace(day=1) == first)
    ]


def _months(first: datetime.date, last: datetime.date):
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield year, month
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _interest(lot_id, account, today, through, coming, balance, late_fees) -> list:
    """Each month's interest the portal will post by ``through`` while nothing is paid."""
    from core import features
    from ledger import go_live, interest
    from ledger.models import EntryKind, LedgerEntry

    policy = interest.current_policy()
    if account is None or not features.enabled(interest.FEATURE) or policy.problem:
        return []
    posted = set(
        LedgerEntry.objects.filter(account_id=account, kind=EntryKind.INTEREST).values_list(
            "period", flat=True
        )
    )
    credit = max(-balance, 0)
    out = []
    for year, month in _months(today, through):
        on = interest.posting_date(year, month, policy)
        if on > through or f"{year:04d}-{month:02d}" in posted:
            continue
        if policy.suspend_on_plan and interest.on_payment_plan(lot_id, account, on):
            continue
        cutoff = on - datetime.timedelta(days=policy.grace_days)
        held = go_live.held_before(on)
        new = sum(
            c.amount_cents
            for c in coming
            if c.due_on < cutoff and (held is None or c.due_on >= held)
        )
        principal = interest.principal_for(lot_id, account, on, policy) + max(new - credit, 0)
        if policy.include_fees:
            principal += sum(c for _t, day, c in [*late_fees, *out] if day < cutoff)
        if principal < max(policy.min_cents, 1):
            continue
        cents = interest.interest_cents(principal, policy.rate_bp)
        if cents:
            out.append(("Interest on overdue amounts", on, cents))
    return out


def _late_fees(lot_id, account, today, through, coming) -> list:
    """The late fees the portal posts by itself by ``through`` while nothing is
    paid (``ledger.late_fee_auto``; none while the board posts them by hand)."""
    from ledger import allocation, collection_holds, go_live, late_fee_auto, prepaid_gap, services
    from ledger.books.close import waived_late_fee_lots
    from ledger.models import EntryKind, LedgerEntry
    from ledger.payment_plans import late_fee_suspended
    from operations import standing
    from operations.standing_specs import LATE_FEES
    from payments.bank_status import fell_through, paid_but_for_fees

    fee, grace = rule("late_fee.cents"), rule("late_fee.grace_days")
    if (
        not fee
        or grace is None
        or not settings.LEDGER_LATE_FEES_ENABLED
        or not services.late_fee_cited()
        or not late_fee_auto.on()
    ):
        return []
    state = standing.in_force(LATE_FEES)
    if state is None or int(fee) > state.limits["fee_cents"]:
        return []  # over what the board approved: the daily job posts none
    hold = collection_holds.in_force(lot_id)
    if hold is not None and hold.account_id in (None, account):
        return []
    since = late_fee_auto._since()
    firsts = late_fee_auto.first_months(today.replace(day=1))
    refused = late_fee_auto.refused_months(firsts[0], today.replace(day=1))
    refused_periods = {f"{m:%Y-%m}" for m in refused}
    news = late_fee_auto.refused_from(today.replace(day=1), since)
    typed = late_fee_auto._typed((refused + firsts)[0])
    past_holds = collection_holds.PastHolds()
    charged = set(
        LedgerEntry.objects.filter(lot_id=lot_id, kind=EntryKind.LATE_FEE).values_list(
            "period", flat=True
        )
    )
    months = [
        (c.entry.posted_on, c.entry.period, c.entry)
        for c in allocation.open_charges(lot_id, account=account)
        if c.entry.kind == EntryKind.ASSESSMENT and c.open_cents > 0
    ]
    # What isn't posted yet, numbered below any real entry, for the rule on months paid.
    unposted = [
        LedgerEntry(
            pk=-1000 - n,
            lot_id=lot_id,
            account_id=account,
            kind=EntryKind.ASSESSMENT if c.kind == "dues" else EntryKind.SPECIAL_ASSESSMENT,
            amount_cents=c.amount_cents,
            posted_on=c.due_on,
            period=f"{c.due_on:%Y-%m}" if c.kind == "dues" else "",
        )
        for n, c in enumerate(coming)
    ]
    months += [(e.posted_on, e.period, e) for e in unposted if e.kind == EntryKind.ASSESSMENT]
    out = []
    for posted_on, period, entry in sorted(months, key=lambda m: m[0]):
        fell_due = late_from = posted_on + datetime.timedelta(days=int(grace) + 1)
        if entry.pk > 0:  # posted after its due day: the grace days count from then
            late_from += late_fee_auto.posted_late(entry)
            if entry.moved_from_id:
                fell_due = late_from  # these owners had no earlier day (late_fee_candidates)
        else:  # due already but not posted: not before today
            late_from += max(today - posted_on, datetime.timedelta())
        if period in charged or late_from > through:
            continue
        if lot_id in waived_late_fee_lots(period):
            continue  # the board waived it on Month close
        if any(past_holds.cover(lot_id, account, day) for day in (fell_due, late_from)):
            continue  # it fell due while the home was on hold
        # The daily job looks at its own month's assessment and those before it that the
        # grace days reach, and at these only when they fell late since it was turned on; also
        # at a month whose bank payment was refused or came back lately.
        on = max(late_from, today)
        this = on.replace(day=1)
        oldest = f"{late_fee_auto.first_months(this)[0]:%Y-%m}"
        start = this if period == oldest else min(since, this)
        moved_here = entry.pk > 0 and entry.moved_from_id and late_from >= this
        if not moved_here and (period < oldest or (period < f"{this:%Y-%m}" and late_from < start)):
            looked_at = period >= oldest or period in refused_periods
            after = news if period in refused_periods else None
            if entry.pk < 0 or not looked_at or not fell_through(entry, late_from, since=after):
                continue
        if (lot_id, account) in late_fee_suspended(on):
            continue
        if any(go_live.late_fee_waived(posted_on, day, on) for day in (fell_due, late_from)):
            continue
        # As the daily job: none for a month paid ahead at the old amount, or paid in full
        # while the law put part of the money on an older fee or month (D-LAW-ORDER).
        if prepaid_gap.only_the_rise_is_open(entry, on, unposted):
            continue
        if paid_but_for_fees(entry, late_from, on, unposted):
            continue
        # Last: only a month still to be charged uses up a fee a person typed.
        first = posted_on.replace(day=1)
        if late_fee_auto.typed_for(typed, (lot_id, account), fell_due, late_from, first):
            continue
        out.append(("Late fee", on, int(fee)))
    return out


def closing_payment_ids(lot_id: int) -> set[int]:
    """The payments recorded from this home's payoff pages (Record the closing
    check). Each stays on the seller's account when the sale is recorded for
    the same day or an earlier one."""
    from ledger.models import ResaleRequest

    return set(
        ResaleRequest.objects.unscoped("payoff: the closings' checks")
        .filter(lot_id=lot_id, closing_payment__isnull=False)
        .values_list("closing_payment_id", flat=True)
    )


def pays(obj, lot_id: int, account_id) -> bool:
    """Is a payment to this account the one ``obj``'s issued payoff page asks for? One
    check pays a page: another only once the first was reversed."""
    from ledger.models import ResaleCertificateRevision

    return (
        obj is not None
        and obj.lot_id == lot_id
        and obj.account_id == account_id
        and not is_paid(obj)
        and ResaleCertificateRevision.objects.unscoped("payoff: was a page issued")
        .filter(resale_id=obj.pk, payoff_cents__isnull=False)
        .exists()
    )


def is_paid(obj) -> bool:
    """Whether the closing's check is recorded and stands (read again: under the home's lock)."""
    from ledger.models import ResaleRequest

    return (
        ResaleRequest.objects.unscoped("payoff: is its check recorded")
        .filter(pk=obj.pk, closing_payment__isnull=False)
        .filter(closing_payment__reversed_by__isnull=True)
        .exists()
    )


def keep_payment(obj, entry) -> None:
    """Remember the payment that paid this request's payoff page."""
    from ledger.models import ResaleRequest

    ResaleRequest.objects.unscoped("payoff: the closing's payment").filter(pk=obj.pk).update(
        closing_payment=entry
    )


def certificate_issued(lot_id: int, account_id) -> bool:
    """Has a resale certificate been issued for this seller's account?"""
    from ledger.models import ResaleRequest

    return (
        ResaleRequest.objects.unscoped("payoff: the sale's certificate")
        .filter(lot_id=lot_id, account_id=account_id, purpose=ResaleRequest.SALE, state="issued")
        .exists()
    )
