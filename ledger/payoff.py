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
    from ledger import capital_contribution, resale, services
    from payments import bank_status

    today = today or timezone.localdate()
    account = resale.pinned_account(obj)
    through = good_through(obj.expected_settlement, today)
    coming = _coming(obj.lot_id, today, through)
    balance = services.balance(obj.lot_id, account=account)
    contribution = 0
    if obj.for_sale:
        terms = capital_contribution.terms(
            capital_contribution.resale_date(obj.expected_settlement)
        )
        contribution = terms.amount_cents if terms is not None else 0
    return Payoff(
        as_of=today,
        good_through=through,
        balance_cents=balance,
        coming=[(c.description, c.due_on, c.amount_cents) for c in coming],
        added=_interest(obj.lot_id, account, today, through, coming, balance)
        + _late_fees(obj.lot_id, account, today, through, coming, balance),
        fee_cents=0 if correcting else (obj.fee_cents or 0),
        contribution_cents=contribution,
        surplus_cents=resale.surplus_credit_cents(obj.lot, account),
        processing_cents=bank_status.all_processing_cents(obj.lot_id),
    )


def _coming(lot_id: int, today, through) -> list:
    """Assessments and special assessment installments not posted yet and due
    by ``through``; today's own when the day's posting has not run."""
    from ledger import services

    rows = services.upcoming_charges(
        0,
        lot_id=lot_id,
        months=(through - today).days // 28 + 2,
        on=today - datetime.timedelta(days=1),
        installments=True,
        plans=False,
    )
    return [c for c in rows if today <= c.due_on <= through]


def _months(first: datetime.date, last: datetime.date):
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield year, month
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _interest(lot_id, account, today, through, coming, balance) -> list:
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
    out, earlier = [], 0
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
            principal += earlier
        if principal < max(policy.min_cents, 1):
            continue
        cents = interest.interest_cents(principal, policy.rate_bp)
        if cents:
            out.append(("Interest on overdue amounts", on, cents))
            if policy.grace_days == 0:
                earlier += cents
    return out


def _late_fees(lot_id, account, today, through, coming, balance) -> list:
    """The late fees the portal posts by itself by ``through`` while nothing is
    paid (none while the board posts them by hand)."""
    from ledger import allocation, go_live
    from ledger.models import EntryKind, LedgerEntry
    from ledger.payment_plans import late_fee_suspended

    fee, grace = rule("late_fee.cents"), rule("late_fee.grace_days")
    if (
        not fee
        or grace is None
        or not rule("late_fee.auto_apply")
        or not settings.LEDGER_LATE_FEES_ENABLED
    ):
        return []
    charged = set(
        LedgerEntry.objects.filter(lot_id=lot_id, kind=EntryKind.LATE_FEE).values_list(
            "period", flat=True
        )
    )
    months = [
        (c.entry.posted_on, c.entry.period)
        for c in allocation.open_charges(lot_id, account=account)
        if c.entry.kind == EntryKind.ASSESSMENT and c.open_cents > 0
    ]
    credit = max(-balance, 0)
    for c in coming:
        if credit >= c.amount_cents:
            credit -= c.amount_cents
        elif c.kind == "dues":
            credit = 0
            months.append((c.due_on, f"{c.due_on:%Y-%m}"))
    out = []
    for posted_on, period in months:
        late_from = posted_on + datetime.timedelta(days=int(grace) + 1)
        # The daily task looks at the current month's assessment only.
        if period in charged or late_from > through or f"{today:%Y-%m}" > period:
            continue
        if f"{late_from:%Y-%m}" != period:
            continue
        on = max(late_from, today)
        if (lot_id, account) in late_fee_suspended(on) or go_live.late_fee_waived(
            posted_on, late_from, on
        ):
            continue
        out.append(("Late fee", on, int(fee)))
    return out


def closing_windows(lot_id: int) -> dict[int, list[tuple[datetime.date, datetime.date]]]:
    """By account: from the day each payoff page was issued to 30 days after its
    good-through date, when the closing's check may arrive."""
    from ledger.models import ResaleCertificateRevision

    out: dict[int, list] = {}
    for account, issued_at, through in (
        ResaleCertificateRevision.objects.unscoped("payoff: a closing's check")
        .filter(resale__lot_id=lot_id, good_through__isnull=False)
        .values_list("resale__account_id", "issued_at", "good_through")
    ):
        first = timezone.localtime(issued_at).date()
        last = through + datetime.timedelta(days=GOOD_FOR_DAYS)
        out.setdefault(account, []).append((first, last))
    return out


def is_closing_payment(windows: dict, account_id, on: datetime.date) -> bool:
    """A payment dated ``on`` to an account whose payoff page is out: it pays that
    page. It carries no check fee (the page's total could not include one), and it
    stays on the seller's account when the sale is recorded for the same day or an
    earlier one."""
    return any(first <= on <= last for first, last in windows.get(account_id, ()))
