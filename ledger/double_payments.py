"""Possible double payments after go-live (owner's go-live plan, 2026-12-01;
D169).

In the first weeks on the portal an owner may pay twice: their old bank bill
pay (or the old company's draft) and the portal, or the same amount twice.
During the first 60 days after the books start, an account is flagged for a
month when

- its payments in that month exceed the month's charges, plus anything
  still owed from before the month, by roughly one monthly charge (at least
  90% of the monthly amount in effect, D149), and
- it has both a payment from outside the portal (bank feed deposit, bill pay,
  check...) and a portal payment (Stripe), or two payments of the same amount.

Shown on the reconciliation page and the Finance overview as "Possible double
payments (n)", with one row per account and month: a link to refund the
credit (the existing refund proposal, Disbursements) or "Mark checked"
(append-only ``DoublePaymentCheck``, audited with ids only). A My item for
the treasurer (the whole board while nobody holds that office). Never refunds
anything by itself. Board only (``payments.double_check``); one's own home is
listed without the buttons (D65).
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import can, require
from core.scoping import system_access

WINDOW_DAYS = 60
SHARE_TENTHS = 9  # "roughly one monthly charge": nine tenths (integer cents, no floats)


class DoublePaymentError(ValueError):
    """A refusal the page shows."""


@dataclass
class Flag:
    account_id: int
    lot: object
    month: str  # YYYY-MM
    payments: list = field(default_factory=list)  # [(entry, "portal" | "outside")]
    charges_cents: int = 0
    paid_cents: int = 0
    monthly_cents: int = 0
    reasons: list = field(default_factory=list)
    credit_cents: int = 0
    owed_before_cents: int = 0  # still owed from before the month (never a credit)

    @property
    def excess_cents(self) -> int:
        return self.paid_cents - self.charges_cents - self.owed_before_cents

    @property
    def payment_rows(self) -> list[tuple[datetime.date, int, str]]:
        """(day, amount paid as a positive number, "portal" | "outside")."""
        return [(e.posted_on, -e.amount_cents, how) for e, how in self.payments]

    @property
    def paid_by(self) -> str:
        """ "portal" or "outside" when every payment came the same way, else ""."""
        kinds = {how for _e, how in self.payments}
        return kinds.pop() if len(kinds) == 1 else ""

    @property
    def month_label(self) -> str:
        y, m = (int(x) for x in self.month.split("-"))
        return datetime.date(y, m, 1).strftime("%B %Y")


def window() -> tuple[datetime.date, datetime.date] | None:
    """The first and last day checked: the 60 days after the books start."""
    from ledger.books.funds import books_start

    start = books_start()
    if start is None:
        return None
    first = start + datetime.timedelta(days=1)
    return first, start + datetime.timedelta(days=WINDOW_DAYS)


def _month_end(d: datetime.date) -> datetime.date:
    nxt = datetime.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return nxt - datetime.timedelta(days=1)


def _month_first(month: str) -> datetime.date:
    y, m = (int(x) for x in month.split("-"))
    return datetime.date(y, m, 1)


def _month_key(d: datetime.date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def flags() -> list[Flag]:
    """Every account and month flagged and not yet checked or refunded (a
    standing refund of at least the month's excess, posted after its
    payments)."""
    from ledger import dues
    from ledger.models import (
        CHARGE_KINDS,
        DoublePaymentCheck,
        EntryKind,
        LedgerEntry,
    )
    from payments.models import StripePayment

    w = window()
    if w is None:
        return []
    first, last = w
    with system_access("double payment check"):
        payments = list(
            LedgerEntry.objects.filter(
                kind=EntryKind.PAYMENT,
                posted_on__gte=first,
                posted_on__lte=last,
                account__isnull=False,
                reversed_by__isnull=True,
                moved_to__isnull=True,
            ).select_related("lot")
        )
        if len(payments) < 2:
            return []
        groups: dict[tuple[int, str], list] = defaultdict(list)
        for p in payments:
            groups[(p.account_id, _month_key(p.posted_on))].append(p)
        groups = {k: v for k, v in groups.items() if len(v) >= 2}
        if not groups:
            return []
        accounts = {a for a, _m in groups}
        portal = set(
            StripePayment.objects.filter(
                entry_id__in=[p.pk for v in groups.values() for p in v]
            ).values_list("entry_id", flat=True)
        )
        month_start = first.replace(day=1)
        charges: dict[tuple[int, str], int] = defaultdict(int)
        for account_id, posted_on, cents in LedgerEntry.objects.filter(
            account_id__in=accounts,
            kind__in=[k for k in CHARGE_KINDS if k != EntryKind.REFUND],
            posted_on__gte=month_start,
            posted_on__lte=_month_end(last),
            amount_cents__gt=0,
            reversed_by__isnull=True,
            moved_to__isnull=True,
        ).values_list("account_id", "posted_on", "amount_cents"):
            charges[(account_id, _month_key(posted_on))] += cents
        # Refunds that still stand (a reversed or moved refund resolves nothing).
        refunds = defaultdict(list)
        for refund_id, account_id, posted_on, cents in (
            LedgerEntry.objects.filter(
                account_id__in=accounts,
                kind=EntryKind.REFUND,
                posted_on__gte=month_start,
                reversed_by__isnull=True,
                moved_to__isnull=True,
            )
            .order_by("posted_on", "id")
            .values_list("id", "account_id", "posted_on", "amount_cents")
        ):
            refunds[account_id].append((refund_id, posted_on, abs(cents)))
        checked = set(
            DoublePaymentCheck.objects.filter(account_id__in=accounts).values_list(
                "account_id", "month"
            )
        )
        balances = {}
        from django.db.models import Q, Sum

        # What each account owed before each flagged month (owner report
        # 2026-12-12: paying off an old balance in the first month is not a double payment).
        months = sorted({m for _a, m in groups})
        before: dict[tuple[int, str], int] = {}
        for row in (
            LedgerEntry.objects.filter(
                account_id__in=accounts, posted_on__lt=_month_first(months[-1])
            )
            .order_by()
            .values("account_id")
            .annotate(
                **{
                    f"m{i}": Sum("amount_cents", filter=Q(posted_on__lt=_month_first(m)))
                    for i, m in enumerate(months)
                }
            )
        ):
            for i, m in enumerate(months):
                before[(row["account_id"], m)] = max(0, row[f"m{i}"] or 0)
        for account_id, total in (
            LedgerEntry.objects.filter(account_id__in=accounts)
            .values_list("account_id")
            .annotate(s=Sum("amount_cents"))
            .values_list("account_id", "s")
        ):
            balances[account_id] = total or 0
    out = []
    used: set[int] = set()  # each refund resolves one flagged month only
    for (account_id, month), entries in sorted(groups.items(), key=lambda kv: kv[0][1]):
        if (account_id, month) in checked:
            continue
        y, m = (int(x) for x in month.split("-"))
        paid = sum(-e.amount_cents for e in entries)
        owed = charges.get((account_id, month), 0)
        owed_before = before.get((account_id, month), 0)
        excess = paid - owed - owed_before
        monthly = dues.amount_for(y, m) or min(-e.amount_cents for e in entries)
        if 10 * excess < SHARE_TENTHS * monthly:
            continue
        refund = _refund_for(refunds.get(account_id, []), entries, excess, used)
        if refund is not None:
            used.add(refund)
            continue  # refunded: that month's excess went back to the owner
        kinds = ["portal" if e.pk in portal else "outside" for e in entries]
        reasons = []
        if "portal" in kinds and "outside" in kinds:
            reasons.append("Paid through the portal and from outside it")
        reasons.extend(_same_amount_reasons([-e.amount_cents for e in entries]))
        if not reasons:
            continue
        out.append(
            Flag(
                account_id=account_id,
                lot=entries[0].lot,
                month=month,
                payments=list(zip(entries, kinds, strict=True)),
                charges_cents=owed,
                paid_cents=paid,
                monthly_cents=monthly,
                reasons=reasons,
                credit_cents=max(0, -balances.get(account_id, 0)),
                owed_before_cents=owed_before,
            )
        )
    out.sort(key=lambda f: (f.lot.sort_key, f.month))
    return out


def _same_amount_reasons(amounts: list[int]) -> list[str]:
    """ "2 payments of $40.00" for each amount paid more than once in the month,
    the most frequent first."""
    from collections import Counter

    from core.money import format_cents

    repeated = [(n, a) for a, n in Counter(amounts).items() if n > 1]
    repeated.sort(key=lambda na: (-na[0], -na[1]))
    return [f"{n} payments of {format_cents(a)}" for n, a in repeated]


def _refund_for(refunds: list, entries: list, excess: int, used: set[int]) -> int | None:
    """The first standing refund, not already matched to another month,
    posted on or after the month's last flagged payment and covering at
    least the excess (BUG-005). A refund for something else, a smaller
    one or a reversed one leaves the flag up."""
    latest = max(e.posted_on for e in entries)
    for refund_id, posted_on, cents in refunds:
        if refund_id in used or posted_on < latest or cents < excess:
            continue
        return refund_id
    return None


def count_for(user) -> int:
    if not can(user, "payments.double_check"):
        return 0
    return len(flags())


def rows_for(user) -> list[dict]:
    """The page's rows: each flag with what this person may do on it."""
    from core import conflicts, features

    require(user, "payments.double_check")
    refunds_on = features.enabled("disbursements") and can(user, "disbursement.propose")
    out = []
    for f in flags():
        own = conflicts.own_matter(user, f.lot)
        out.append(
            {
                "flag": f,
                "own": own,
                "can_refund": refunds_on and not own and f.credit_cents > 0,
            }
        )
    return out


def mark_checked(account_id: int, month: str, *, note: str = "", actor, request=None):
    """A board member looked at it: never asked again for that month."""
    from community.models import Account
    from core import conflicts
    from ledger.models import DoublePaymentCheck

    require(actor, "payments.double_check")
    with system_access("double payment check"):
        account = Account.objects.select_related("lot").filter(pk=account_id).first()
    if account is None:
        raise DoublePaymentError("No such account.")
    conflicts.refuse(
        actor,
        account,
        area="payment",
        action="double_check",
        request=request,
        error=DoublePaymentError,
    )
    if not any(f.account_id == account.pk and f.month == month for f in flags()):
        raise DoublePaymentError("That account and month are not flagged (any more); reload.")
    try:
        with transaction.atomic():
            check = DoublePaymentCheck.objects.create(
                account=account,
                month=month,
                note=" ".join((note or "").split())[:300],
                checked_by=actor,
            )
    except IntegrityError as exc:
        raise DoublePaymentError("Already marked checked.") from exc
    record_event(
        "ledger.double_payment_checked",
        actor=actor,
        request=request,
        target=account,
        metadata={"account_id": account.pk, "month": month},
    )
    return check


def _treasurer_or_board(user, roles) -> bool:
    if "treasurer" in roles.offices:
        return True
    from community.models import OfficeHolding

    with system_access("treasurer exists"):
        return not OfficeHolding.objects.filter(office="treasurer").active().exists()


def my_items(user, roles) -> list:
    """The treasurer's My item (the whole board while nobody holds the office)."""
    from django.urls import reverse

    from core.my_items import Item

    if not can(user, "payments.double_check") or window() is None:
        return []
    found = flags()
    if not found or not _treasurer_or_board(user, roles):
        return []
    n = len(found)
    return [
        Item(
            "Finance overview",
            f"Possible double payments ({n})",
            f"{n} owner{'s' if n != 1 else ''} may have paid twice in the first "
            f"{WINDOW_DAYS} days on the portal: refund or mark checked",
            reverse("double_payments"),
            "warning",
            timezone.localdate(),
            nav="double_payments",
        )
    ]
