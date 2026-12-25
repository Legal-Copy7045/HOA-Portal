"""Money paid ahead that runs short because the monthly amount rose (#674 point 2).

An owner who paid a year at $40.00 a month is $3.00 short once the amount is $41.00
for the last three months. Nobody told them until the charge was past due. From the day
the new amount is adopted, My account and the statements (emailed and on paper) say how
much is short, in which month, and that no automatic payment collects it.

Words only: what is charged, and when a late fee applies, does not change here.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.utils import timezone

from community.terms import term_text
from core.money import format_cents
from core.scoping import internal

MONTHS_AHEAD = 24
MONTHS_BACK = 11  # a rise this long ago can still use up a year paid ahead


@dataclass(frozen=True)
class Gap:
    short_cents: int  # what the paid-ahead money leaves open
    covered_cents: int  # what it pays of that month
    due_on: datetime.date
    old_cents: int
    new_cents: int
    changes_on: datetime.date  # the first month at the new amount
    yearly_on: datetime.date | None  # the yearly automatic payment, which leaves it out

    def text(self, today: datetime.date | None = None) -> str:
        today = today or timezone.localdate()
        verb = "rises" if self.changes_on > today else "rose"
        out = (
            f"The monthly {{term}} {verb} from {format_cents(self.old_cents)} to "
            f"{format_cents(self.new_cents)} in {self.changes_on:%B %Y}. The money you paid ahead "
            f"covers only {format_cents(self.covered_cents)} of {self.due_on:%B %Y}, so "
            f"{format_cents(self.short_cents)} is left to pay by "
            f"{self.due_on:%B} {self.due_on.day}, {self.due_on.year}."
        )
        if self.yearly_on is not None:
            out += (
                f" Your yearly automatic payment on {self.yearly_on:%B} {self.yearly_on.day}, "
                f"{self.yearly_on.year} doesn't include it, so please pay it yourself."
            )
        return term_text(out)


def _rise(month: datetime.date) -> tuple[int, int, datetime.date] | None:
    """(old amount, new amount, its first month) of the newest rise within the year up to
    ``month``."""
    from ledger import dues

    for back in range(MONTHS_BACK + 1):
        at = dues.add_months(month, -back)
        before = dues.add_months(at, -1)
        new = dues.amount_for(at.year, at.month) or 0
        old = dues.amount_for(before.year, before.month) or 0
        if old and new > old:
            return old, new, at
    return None


@internal("prepaid credit runs short after a rise")
def gap_for(account, today: datetime.date | None = None) -> Gap | None:
    """The gap on this account, or None: no money paid ahead, no rise, an amount a monthly
    automatic payment collects, or a shortfall the rise did not cause."""
    from community.rules import rule
    from ledger import allocation, dues, go_live
    from ledger.models import EntryKind, LedgerEntry
    from payments import autopay, bank_status

    if account is None:
        return None
    today = today or timezone.localdate()
    closes = account.closed_on
    if closes is not None and closes <= today:
        return None
    credit = allocation.unapplied_credit(account.lot_id, account=account.pk)
    if credit <= 0:
        return None
    # A bank payment on its way is paid ahead too once it posts (#653).
    credit += max(bank_status.all_processing_cents(account.lot_id), 0)
    st = autopay.state(account.pk)
    yearly_on = None
    if st.status == autopay.ON:
        if st.schedule != autopay.ANNUAL:
            return None  # the monthly payment takes what the credit leaves
        yearly_on = autopay.next_annual_date(account, st)
    posted = set(
        LedgerEntry.objects.filter(
            account_id=account.pk, kind=EntryKind.ASSESSMENT, reverses__isnull=True
        ).values_list("period", flat=True)
    )
    day = min(rule("dues.due_day") or 1, 28)
    month = dues.this_month(today)
    if first := go_live.first_charge_on():
        month = max(month, first.replace(day=1))  # nothing is charged before it
    for _ in range(MONTHS_AHEAD):
        if closes is not None and month.replace(day=day) >= closes:
            return None  # a planned sale: the buyers' charges from that day on
        if f"{month:%Y-%m}" not in posted:
            if yearly_on is not None and month >= yearly_on.replace(day=1):
                return None  # the yearly payment pays from here
            amount = dues.amount_for(month.year, month.month) or 0
            if amount <= 0:
                return None
            if credit < amount:
                if yearly_on and not autopay.covered_by_annual(account.pk, f"{month:%Y-%m}", st):
                    return None  # charged monthly until the first yearly payment
                break
            credit -= amount
        month = dues.add_months(month, 1)
    else:
        return None
    rise = _rise(month)
    if credit <= 0 or rise is None:
        return None  # it ends with a whole month
    old, new, changes_on = rise
    short = amount - credit
    if short > (new - old) * 12:
        return None  # more than a year of the difference: not the rise's doing
    return Gap(short, credit, month.replace(day=day), old, new, changes_on, yearly_on)


def line(account, today: datetime.date | None = None) -> str:
    gap = gap_for(account, today)
    return gap.text(today) if gap else ""


@internal("prepaid credit runs short: the home's open account")
def line_for_home(lot_id: int) -> str:
    from community.models import Account
    from ledger.accounts import current_account_id

    return line(Account.objects.filter(pk=current_account_id(lot_id)).first())


@internal("prepaid credit runs short: a statement's account")
def line_for_account(account_id, today: datetime.date | None = None) -> str:
    from community.models import Account

    return line(Account.objects.filter(pk=account_id).first(), today)
