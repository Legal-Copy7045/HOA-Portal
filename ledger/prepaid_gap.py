"""Money paid ahead that runs short because the monthly amount rose (#674 point 2).

An owner who paid a year at $40.00 a month is $3.00 short once the amount is $41.00
for the last three months. Nobody told them until the charge was past due. From the day
the new amount is adopted, My account and the statements (emailed and on paper) say how
much is short, in which month, and who collects it: the yearly automatic payment takes it
with its own months (``left_by_a_rise``); without one the owner pays it.

That difference is still owed, but draws no late fee (``only_the_rise_is_open``, asked by
``ledger.services.late_fee_candidates``).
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
    yearly_on: datetime.date | None  # the yearly automatic payment, if one is on
    collected: bool = True  # whether that payment takes it (``left_to_come``)

    def text(self, today: datetime.date | None = None) -> str:
        today = today or timezone.localdate()
        verb = "rises" if self.changes_on > today else "rose"
        covers = (
            f"covers only {format_cents(self.covered_cents)} of {self.due_on:%B %Y}"
            if self.covered_cents
            else f"is used up before {self.due_on:%B %Y}"
        )
        out = (
            f"The monthly {{term}} {verb} from {format_cents(self.old_cents)} to "
            f"{format_cents(self.new_cents)} in {self.changes_on:%B %Y}. The money you paid ahead "
            f"{covers}, so "
            f"{format_cents(self.short_cents)} is left to pay"
        )
        if self.yearly_on is None:
            out += f" by {self.due_on:%B} {self.due_on.day}, {self.due_on.year}."
        elif not self.collected:
            out += (
                f" by {self.due_on:%B} {self.due_on.day}, {self.due_on.year}. Your yearly "
                f"automatic payment on {self.yearly_on:%B} {self.yearly_on.day}, "
                f"{self.yearly_on.year} doesn't include it, so please pay it yourself."
            )
        else:
            out += (
                f". You can pay it by {self.due_on:%B} {self.due_on.day}, {self.due_on.year}, or "
                f"leave it: your yearly automatic payment on {self.yearly_on:%B} "
                f"{self.yearly_on.day}, {self.yearly_on.year} includes whatever the change left "
                "open until then."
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


@internal("late fee: money paid ahead of a rise")
def only_the_rise_is_open(entry, on: datetime.date, unposted=(), arriving=()) -> bool:
    """Whether a payment made before this month's charge was posted would have paid it but
    for what the monthly amount rose by since. A payment covers as many months, from the
    first one it paid, as it holds of the amount in effect when it was made: $480.00 at
    $40.00 is twelve months, though a rise uses it up sooner. Whoever paid at the present
    amount, or never paid ahead, is as late as before. ``unposted``: charges still to come
    (``allocation.month_paid``), ``entry`` among them: the credit pays them in turn first,
    with the bank payments ``arriving``."""
    from ledger import allocation, dues
    from ledger.models import EntryKind, PaymentApplication

    paid: dict[int, dict[str, int]] = {}
    paid_on: dict[int, datetime.date] = {}
    open_cents = entry.amount_cents
    rows = list(
        PaymentApplication.objects.filter(
            lot_id=entry.lot_id,
            charge__account_id=entry.account_id,
            charge__kind=EntryKind.ASSESSMENT,
            effective_on__lte=on,
        ).values_list(
            "source_id", "source__posted_on", "charge_id", "charge__period", "amount_cents"
        )
    )
    if unposted:
        rows += allocation.credit_pays(
            entry.lot_id, [e for e in unposted if e.posted_on <= on], arriving
        )
    for source, day, charge, period, cents in rows:
        if charge == entry.pk:
            open_cents -= cents
        if day < entry.posted_on and period:
            months = paid.setdefault(source, {})
            months[period] = months.get(period, 0) + cents
            paid_on[source] = day
    # What the law had these payments pay of older fees first (D-LAW-ORDER) was paid ahead too.
    fees = allocation.law_took(
        PaymentApplication.objects.filter(
            source_id__in=paid, charge__kind__in=allocation.LAW_ORDER, effective_on__lte=on
        )
    )
    # Two payments made at the same amount (two owners, or one in parts) count as one.
    together: dict[int, dict[str, int]] = {}
    since: dict[int, str] = {}  # the month of the last of them
    joint_fees: dict[int, list[tuple[str, int]]] = {}  # (last month its payment paid, cents)
    for source, months in paid.items():
        months = {m: cents for m, cents in months.items() if cents > 0}
        then = _amount_then(months, paid_on[source], dues)
        # Only from a payment that reached beyond its own day: one that paid what was owed
        # paid the fees in it on purpose.
        ahead = any(f"{m}-01" > f"{paid_on[source]}" for m in months)
        fee = fees.get(source, 0) if ahead else 0
        own = f"{paid_on[source]:%Y-%m}"
        if _rise_since(entry.period, months, then, dues, fee, own=own) >= open_cents:
            return True
        if fee:
            joint_fees.setdefault(then, []).append((max(months), fee))
        joint = together.setdefault(then, {})
        since[then] = max(since.get(then, own), own)
        for m, cents in months.items():
            joint[m] = joint.get(m, 0) + cents
    # From each month on: one paid in part long ago takes nothing from the later ones.
    return any(
        _rise_since(
            entry.period,
            {m: c for m, c in months.items() if m >= first},
            then,
            dues,
            sum(cents for last, cents in joint_fees.get(then, []) if last >= first),
            own=since[then],
        )
        >= open_cents
        for then, months in together.items()
        for first in months
    )


@internal("autopay: what a rise left of earlier months")
def left_by_a_rise(account_id: int, views, first: str) -> list:
    """Of these charges (``allocation.charges``), the monthly ones from before the month
    ``first`` still open only for what the amount rose by: the yearly automatic payment
    collects them with its own months (owner 2026-12-26, #674)."""
    today = timezone.localdate()
    return [
        v
        for v in views
        if v.entry.kind == "assessment"
        and v.entry.account_id == account_id
        and not v.reversed
        and v.entry.reverses_id is None
        and v.open_cents > 0
        and (v.entry.period or first) < first
        and only_the_rise_is_open(v.entry, today)
    ]


@internal("autopay: what a rise will leave of the months still to come")
def left_to_come(account, first: str, st) -> dict[str, int]:
    """{month: cents} the rise will leave open of the months before ``first`` that aren't
    charged yet, with the credit there is today (or none left): once they are charged,
    ``left_by_a_rise`` finds them and the yearly automatic payment takes them."""
    from community.rules import rule
    from ledger import allocation, dues, go_live, services
    from ledger.models import EntryKind, LedgerEntry
    from payments import autopay, bank_status

    today = timezone.localdate()
    month = dues.this_month(today)
    if begins := go_live.first_charge_on():
        month = max(month, begins.replace(day=1))
    day = min(rule("dues.due_day") or 1, 28)
    posted = set(
        LedgerEntry.objects.filter(
            account_id=account.pk, kind=EntryKind.ASSESSMENT, reverses__isnull=True
        ).values_list("period", flat=True)
    )

    def coming(kind, cents, on, period=""):
        return LedgerEntry(
            pk=-1000 - len(unposted),
            lot_id=account.lot_id,
            account_id=account.pk,
            kind=kind,
            amount_cents=cents,
            posted_on=on,
            period=period,
        )

    unposted: list = []
    while (period := f"{month:%Y-%m}") < first:
        cents = dues.amount_for(month.year, month.month) or 0
        if period not in posted and cents > 0:
            on = max(month.replace(day=day), today)
            unposted.append(coming(EntryKind.ASSESSMENT, cents, on, period))
        month = dues.add_months(month, 1)
    months = list(unposted)
    if not months:
        return {}
    for c in services._upcoming_specials(account.lot_id, today):
        unposted.append(coming(EntryKind.SPECIAL_ASSESSMENT, c.amount_cents, c.due_on))
    # A bank payment on its way is credit too once it posts, as in ``gap_for``.
    arriving = bank_status.all_on_the_way(account.lot_id)
    paid: dict[int, int] = {}
    for _source, _day, charge, _period, cents in allocation.credit_pays(
        account.lot_id, unposted, arriving
    ):
        paid[charge] = paid.get(charge, 0) + cents
    out = {}
    for e in months:
        short = e.amount_cents - paid.get(e.pk, 0)
        if short <= 0 or not autopay.covered_by_annual(account.pk, e.period, st):
            continue
        if only_the_rise_is_open(e, e.posted_on, unposted, arriving):
            out[e.period] = short
    return out


def _amount_then(months: dict[str, int], day: datetime.date, dues) -> int:
    """The monthly amount on the day of the payment; for money from before the first
    scheduled amount, that of the first month it paid."""
    if not months:
        return 0
    first = datetime.date.fromisoformat(f"{min(months)}-01")
    return next((c for d in (day, first) if (c := dues.amount_for(d.year, d.month) or 0) > 0), 0)


def _rise_since(
    period: str, months: dict[str, int], then: int, dues, fees: int = 0, *, own: str = ""
) -> int:
    """What the monthly amount rose by from ``then``, over the months this money covers up
    to ``period``, and what of it went to older ``fees``; 0 when it doesn't reach that
    month, or nothing rose (``allocation.month_paid`` answers for the fees alone). ``own``:
    the month the money was paid in: what was dearer up to then is no rise, and holds no
    more than a month of the money (#760)."""
    if then <= 0 or not months or min(months) > period:
        return 0
    months = {m: min(cents, then) if m <= own else cents for m, cents in months.items()}
    first = datetime.date.fromisoformat(f"{min(months)}-01")
    last = dues.add_months(first, (sum(months.values()) + fees) // then - 1)
    if f"{last:%Y-%m}" < period:
        return 0
    risen, month = 0, first
    while f"{month:%Y-%m}" <= period:
        if f"{month:%Y-%m}" > own:
            risen += max((dues.amount_for(month.year, month.month) or 0) - then, 0)
        month = dues.add_months(month, 1)
    return risen + fees if risen else 0


@internal("prepaid credit runs short after a rise")
def gap_for(account, today: datetime.date | None = None) -> Gap | None:
    """The gap on this account, or None: no money paid ahead, no rise, an amount a monthly
    automatic payment collects, or a shortfall the rise did not cause."""
    from community.rules import rule
    from ledger import allocation, dues, go_live, services
    from ledger.models import EntryKind, LedgerEntry
    from payments import autopay, bank_status

    if account is None:
        return None
    today = today or timezone.localdate()
    closes = account.closed_on
    if closes is not None and closes <= today:
        return None
    # Less what is kept for an approved refund: only the rest pays the coming months.
    credit = allocation.free_credit(account.lot_id, account=account.pk)
    if credit <= 0:
        return None
    # A bank payment on its way is paid ahead too once it posts (#653).
    credit += max(bank_status.all_processing_cents(account.lot_id), 0)
    st = autopay.state(account.pk)
    yearly_on = None
    if st.status == autopay.ON and autopay.autopay_enabled():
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
    # Special assessment installments use the same credit, each on its day.
    specials = {}
    for c in services._upcoming_specials(account.lot_id, today):
        specials[c.due_on] = specials.get(c.due_on, 0) + c.amount_cents
    for _ in range(MONTHS_AHEAD):
        before = credit
        for due_on in [d for d in specials if d < month.replace(day=day)]:
            credit -= specials.pop(due_on)
        if credit < 0 or credit == 0 < before:
            return None  # the installments use it up, not the rise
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
    if rise is None:
        return None
    old, new, changes_on = rise
    short = amount - credit
    if credit <= 0:  # it ends with a whole month
        if not _rise_took_it(account.pk, month, old, new, changes_on):
            return None
    elif short > (new - old) * 12:
        return None  # more than a year of the difference: not the rise's doing
    collected = yearly_on is None or (
        not autopay.yearly_refused(account, yearly_on)
        and f"{month:%Y-%m}" in left_to_come(account, f"{yearly_on:%Y-%m}", st)
    )
    return Gap(short, credit, month.replace(day=day), old, new, changes_on, yearly_on, collected)


def _rise_took_it(account_id, month, old: int, new: int, changes_on) -> bool:
    """Whether ``month``, before which the money paid ahead ends exactly, was covered at the
    old amount: every payment is from before the rise, and the raise took at least a month
    of it since (#760)."""
    from ledger.models import EntryKind, LedgerEntry

    since = (month.year - changes_on.year) * 12 + month.month - changes_on.month
    payments = LedgerEntry.objects.filter(
        account_id=account_id, kind=EntryKind.PAYMENT, reversed_by__isnull=True
    )
    return (
        since * (new - old) >= old
        and payments.exists()
        and not payments.filter(posted_on__gte=changes_on).exists()
    )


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
