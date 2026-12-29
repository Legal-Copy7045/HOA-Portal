"""Reserve and operating investments (0.54.0, owner-approved).

The association's CDs, Treasury bills and notes, money market and brokerage
holdings, each in one fund (models in ``ledger/models_investments.py``, all
append-only).

* A board member records a purchase (``record_purchase``). Buying with
  reserve money is two people by default (its approval rule,
  ``core.approval_rules``, D181): a
  different board member approves it (``decide_purchase``); in initial setup
  mode (D112) the one who recorded it may, with a fresh second factor. An
  operating purchase needs a second board member at or above the
  second-approval amount for disbursements (``disbursement.second_approval_
  cents``, the security level's preset); below it the recorder's own entry is
  the decision. Nothing is posted until the purchase is approved.
* Interest (paid to the bank or reinvested), a partial or full redemption
  and a rollover (a new holding linked to the old one, its principal the old
  one's plus the interest rolled in) are events (``record_interest``,
  ``record_redemption``, ``record_rollover``). Each event with money moving
  links to the bank line where it moved (at once or later, ``link_line``);
  the link handles that line for the books, like a match or a coding. A
  mistake is a reversing event (``reverse_event``).
* The books: every event posts through the journal
  (``ledger.accounting.journal_lines`` reads ``journal_items``): the
  investment asset account of the fund (``1500 Reserve investments``,
  ``1510 Operating investments``, in the chart of accounts) against the bank
  account's cash account, interest to the books' interest income category
  (``4500 Interest income``) in the holding's fund. Cash moving through an
  account of another fund gets the usual due to / due from lines. The month
  reconciliation counts the cash side as a cash-book item (``cash_items``).
* Reading: ``totals`` (principal held per fund on a date) feeds the reserve
  plan, the reserve minimum and the owners' reserve figure (cash plus
  investments at principal, labelled); ``maturing`` feeds My items and the
  governance calendar (``govcal.investment_maturities_days``).

Only the last four digits of an account are kept; text fields refuse a run of
five or more digits so a full account number is never typed in by mistake.
"""

from __future__ import annotations

import datetime
import re
from collections import defaultdict
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import locks
from core.money import format_cents
from core.policy import SYSTEM, can, require
from ledger import investments_audit  # noqa: F401  (registers the audit actions)
from ledger.books import funds, periods
from ledger.books.models import Fund
from ledger.models_investments import (
    InterestPaid,
    Investment,
    InvestmentBankLink,
    InvestmentDecision,
    InvestmentEvent,
    InvestmentEventKind,
    InvestmentKind,
)

ASSET_ACCOUNTS = {
    Fund.RESERVE: "1500 Reserve investments",
    Fund.OPERATING: "1510 Operating investments",
}
INTEREST_FALLBACK = "4500 Interest income"
MAX_RATE_BP = 5000  # 50%: anything above is almost certainly a typing mistake
NEEDS_MATURITY = (InvestmentKind.CD, InvestmentKind.TREASURY)
_LONG_DIGITS = re.compile(r"[0-9][0-9 -]{3,}[0-9]")

AWAITING, DECLINED, ACTIVE, MATURED, REDEEMED, ROLLED, REVERSED = (
    "awaiting",
    "declined",
    "active",
    "matured",
    "redeemed",
    "rolled",
    "reversed",
)
STATUS_LABELS = {
    AWAITING: "Waiting for a second board member",
    DECLINED: "Declined",
    ACTIVE: "Held",
    MATURED: "Matured: record the redemption or rollover",
    REDEEMED: "Redeemed",
    ROLLED: "Rolled over",
    REVERSED: "Reversed",
}

RULE = "ledger.investment"  # its approval rule (D181, core.approval_rules)


class InvestmentError(ValueError):
    """A refusal with a message safe to show."""


def _user(actor):
    return None if actor is SYSTEM else actor


# --- Accounts -----------------------------------------------------------------------------


def asset_account(fund: str) -> str:
    """The fund's investment account, in the chart of accounts (added on
    first use; a renamed or renumbered one is found by its past label)."""
    from ledger import chart

    try:
        return chart.claim(ASSET_ACCOUNTS[fund], kind="asset", fund=fund).label
    except chart.ChartError as exc:
        raise InvestmentError(f"The investment account: {exc}") from exc


def asset_accounts() -> set[str]:
    """Every account an investment event has used as the holding's asset."""
    return set(InvestmentEvent.objects.values_list("asset_account", flat=True).distinct())


def income_account() -> str:
    """The books' interest income category's account."""
    from ledger.books.models import GLCategory

    found = GLCategory.objects.filter(key="interest_income").values_list("account", flat=True)
    return found.first() or INTEREST_FALLBACK


# --- Reading ------------------------------------------------------------------------------


def standing(qs=None):
    """Events that stand: not reversals, not reversed."""
    qs = InvestmentEvent.objects.all() if qs is None else qs
    return qs.filter(reverses__isnull=True, reversed_by__isnull=True)


def principal_now(inv: Investment, as_of: datetime.date | None = None) -> int:
    qs = InvestmentEvent.objects.filter(investment=inv)
    if as_of is not None:
        qs = qs.filter(posted_on__lte=as_of)
    return qs.aggregate(s=Sum("principal_cents"))["s"] or 0


def _refuse_more_than_held(inv: Investment, cents: int, on: datetime.date) -> None:
    """Principal taken out on ``on`` was held that day and every day since: an entry
    dated back never leaves the holding below zero in between."""
    later = InvestmentEvent.objects.filter(investment=inv, posted_on__gt=on)
    days = sorted({on, *later.values_list("posted_on", flat=True)})
    for day in days:
        held = principal_now(inv, day)
        if cents > held:
            raise InvestmentError(
                f"Only {format_cents(held)} was held on {day:%B %-d, %Y}: check the date and "
                "the amount, or reverse the later entries first."
            )


def interest_earned(inv: Investment) -> int:
    return (
        InvestmentEvent.objects.filter(investment=inv).aggregate(s=Sum("interest_cents"))["s"] or 0
    )


def needs_decision(inv: Investment) -> bool:
    """A rollover keeps the money in the investment: no decision."""
    return inv.rolled_from_id is None


def decision_of(inv: Investment) -> InvestmentDecision | None:
    return InvestmentDecision.objects.filter(investment=inv).first()


def status(inv: Investment, today: datetime.date | None = None) -> str:
    today = today or timezone.localdate()
    if needs_decision(inv):
        decision = decision_of(inv)
        if decision is None:
            return AWAITING
        if not decision.approved:
            return DECLINED
    if principal_now(inv) > 0:
        return MATURED if inv.matures_on and inv.matures_on <= today else ACTIVE
    kinds = set(standing(inv.events.all()).values_list("kind", flat=True))
    if InvestmentEventKind.ROLLOVER in kinds:
        return ROLLED
    if InvestmentEventKind.REDEMPTION in kinds:
        return REDEEMED
    return REVERSED


def is_open(inv: Investment) -> bool:
    return status(inv) in (ACTIVE, MATURED)


def needs_second(fund: str, cents: int) -> bool:
    """Its approval rule (D181). Reserve money: "Who approves" (by default
    always a second board member, the old D111 floor). Operating: at or above
    the disbursement second-approval amount, the setting beside the amount;
    below it the recorder's entry stands."""
    from core import approval_rules

    if fund == Fund.RESERVE:
        return approval_rules.needs_second(RULE)
    threshold = approval_rules.threshold(RULE)
    if threshold is not None and cents >= int(threshold):
        return approval_rules.value(RULE, approval_rules.APPROVERS_OVER) != approval_rules.ONE
    return False


def _by_rule_alone(fund: str, cents: int) -> bool:
    """Its rule's "one board member" is why a purchase needs no second person, not an
    amount below the one that asks for an approval."""
    from core import approval_rules

    threshold = approval_rules.threshold(RULE)
    return fund == Fund.RESERVE or (threshold is not None and cents >= int(threshold))


def totals(as_of: datetime.date | None = None) -> dict[str, int]:
    """Principal held per fund at the end of ``as_of`` (today by default):
    what the holdings were bought for plus interest reinvested and rolled
    in, less what was redeemed. Every fund is present (zero when none)."""
    qs = InvestmentEvent.objects.all()
    if as_of is not None:
        qs = qs.filter(posted_on__lte=as_of)
    out = dict.fromkeys(funds.FUNDS, 0)
    for row in qs.values("fund").annotate(s=Sum("principal_cents")):
        out[row["fund"]] = out.get(row["fund"], 0) + (row["s"] or 0)
    return out


def total(fund: str, as_of: datetime.date | None = None) -> int:
    return totals(as_of).get(fund, 0)


def holdings():
    """Every holding, read once per page (0.56.0: the Finance overview and My
    items each asked); a write in the page drops it."""
    from core import request_cache

    return list(
        request_cache.remember(
            "investments.holdings",
            lambda: list(
                Investment.objects.select_related(
                    "connection", "rolled_from", "recorded_by"
                ).order_by("fund", "matures_on", "purchased_on", "id")
            ),
        )
    )


@dataclass(frozen=True)
class Row:
    inv: Investment
    status: str
    principal: int
    interest: int
    days_left: int | None

    @property
    def status_label(self) -> str:
        return STATUS_LABELS[self.status]

    @property
    def open(self) -> bool:
        return self.status in (ACTIVE, MATURED)


def rows(today: datetime.date | None = None) -> list[Row]:
    today = today or timezone.localdate()
    out = []
    for inv in holdings():
        out.append(
            Row(
                inv,
                status(inv, today),
                principal_now(inv),
                interest_earned(inv),
                (inv.matures_on - today).days if inv.matures_on else None,
            )
        )
    return out


def lead_days() -> int:
    """How many days ahead a maturity is shown (My items and the board's
    agenda): the governing rule ``govcal.investment_maturities_days``."""
    from community.rules import rule

    try:
        return int(rule("govcal.investment_maturities_days") or 0)
    except Exception:  # no database yet
        return 30


def maturing(today: datetime.date | None = None, days: int | None = None) -> list[Row]:
    """Held holdings maturing within ``days`` (the rule) or already matured
    and not yet recorded, soonest first."""
    today = today or timezone.localdate()
    days = lead_days() if days is None else days
    if days <= 0:
        return []
    horizon = today + datetime.timedelta(days=days)
    found = [r for r in rows(today) if r.open and r.inv.matures_on and r.inv.matures_on <= horizon]
    return sorted(found, key=lambda r: (r.inv.matures_on, r.inv.pk))


def describe(inv: Investment) -> str:
    """ "CD at Example Bank ··1234": what the board reads in lists."""
    short = {
        InvestmentKind.CD: "CD",
        InvestmentKind.TREASURY: "Treasury",
        InvestmentKind.MONEY_MARKET: "Money market",
        InvestmentKind.BROKERAGE: "Brokerage account",
    }[inv.kind]
    text = f"{short} at {inv.institution}"
    return f"{text} ··{inv.last_four}" if inv.last_four else text


def maturity_words(row: Row) -> str:
    if row.days_left is None:
        return ""
    if row.days_left < 0:
        n = -row.days_left
        return f"matured {n} day{'s' if n != 1 else ''} ago"
    if row.days_left == 0:
        return "matures today"
    return f"matures in {row.days_left} day{'s' if row.days_left != 1 else ''}"


def pending() -> list[Investment]:
    """Purchases waiting for a second board member."""
    return list(
        Investment.objects.filter(decision__isnull=True, rolled_from__isnull=True).order_by(
            "recorded_at", "id"
        )
    )


# --- Checks -------------------------------------------------------------------------------


def _clean_text(value: str, what: str, *, required: bool, limit: int) -> str:
    value = " ".join((value or "").split())
    if required and len(value) < 2:
        raise InvestmentError(f"Give the {what}.")
    if len(value) > limit:
        raise InvestmentError(f"The {what} is at most {limit} characters.")
    if _LONG_DIGITS.search(value):
        raise InvestmentError(
            f"The {what} must not hold an account number: keep only the last four digits, in "
            "their own box."
        )
    return value


def _clean_last_four(value: str) -> str:
    value = (value or "").strip()
    if not re.fullmatch(r"[0-9]{0,4}", value):
        raise InvestmentError("Only the last four digits of the account (never the full number).")
    return value


def _cash_side(connection) -> tuple[str, str, int | None]:
    """(cash account, its fund, connection id) of a bank account in the books."""
    conn_id = connection.pk if connection is not None else None
    if conn_id is not None and funds.setup_for(conn_id) is None:
        raise InvestmentError("Choose one of the association's bank accounts in the books.")
    account, fund = funds.cash_account_of(conn_id)
    return account, fund, conn_id


def _check_line(line, *, cents: int, connection_id: int | None) -> None:
    """A bank line an event's money moved through: on that account, the same
    amount, not voided and not already matched, coded or linked."""
    from ledger.books.coding import handled_line_ids
    from ledger.models import BankLineVoid

    if line is None:
        return
    if connection_id is not None and line.connection_id != connection_id:
        raise InvestmentError("That bank line is on another account.")
    if line.amount_cents != cents:
        raise InvestmentError(
            f"That bank line is {format_cents(line.amount_cents)}, not {format_cents(cents)}."
        )
    if BankLineVoid.objects.filter(transaction=line).exists():
        raise InvestmentError("That bank line was taken out of the books.")
    if line.pk in handled_line_ids():
        raise InvestmentError("That bank line is already matched, coded or linked.")


def _refuse_closed(day: datetime.date) -> None:
    periods.refuse_closed(day, error=InvestmentError, what="The date")


# --- Posting ------------------------------------------------------------------------------


def _event(
    inv: Investment,
    kind: str,
    on: datetime.date,
    *,
    principal: int = 0,
    interest: int = 0,
    cash: int = 0,
    moved: int = 0,
    connection=None,
    memo: str = "",
    actor,
    reverses: InvestmentEvent | None = None,
) -> InvestmentEvent:
    if principal != interest - cash + moved:
        raise InvestmentError("The amounts do not add up.")  # pragma: no cover - a code bug
    periods.lock_books()  # before the chart's lock (asset_account), as every path takes them
    cash_account, cash_fund, conn_id = ("", "", None)
    if cash:
        cash_account, cash_fund, conn_id = _cash_side(connection)
    return InvestmentEvent.objects.create(
        investment=inv,
        kind=kind,
        posted_on=on,
        principal_cents=principal,
        interest_cents=interest,
        cash_cents=cash,
        moved_cents=moved,
        fund=inv.fund,
        asset_account=asset_account(inv.fund),
        income_account=income_account() if interest else "",
        cash_account=cash_account,
        cash_fund=cash_fund,
        connection_id=conn_id,
        reverses=reverses,
        memo=memo[:200],
        recorded_by=_user(actor),
    )


def _link(event: InvestmentEvent, line, actor, request=None) -> InvestmentBankLink:
    # Checked again under the books' lock, which every other use of a bank line takes:
    # a line has one standing link (a reversed entry's link stays on record).
    periods.lock_books()
    _check_line(line, cents=event.cash_cents, connection_id=event.connection_id)
    link = InvestmentBankLink.objects.create(event=event, transaction=line, linked_by=_user(actor))
    record_event(
        "investments.line_linked",
        actor=_user(actor),
        request=request,
        target=event.investment,
        metadata={
            "investment_id": event.investment_id,
            "event_id": event.pk,
            "transaction_id": line.pk,
        },
    )
    return link


def _audit_event(event: InvestmentEvent, actor, request) -> None:
    record_event(
        "investments.event_recorded",
        actor=_user(actor),
        request=request,
        target=event.investment,
        metadata={
            "investment_id": event.investment_id,
            "event_id": event.pk,
            "kind": event.kind,
            "amount_cents": event.principal_cents,
            "interest_cents": event.interest_cents,
        },
    )


# --- Purchase and its decision ------------------------------------------------------------


def record_purchase(
    *,
    kind: str,
    institution: str,
    last_four: str = "",
    fund: str,
    purchased_on: datetime.date,
    principal_cents: int,
    rate_bp: int,
    matures_on: datetime.date | None,
    interest_paid: str,
    connection=None,
    line=None,
    note: str = "",
    actor,
    request=None,
) -> Investment:
    """A board member records a holding bought. Reserve money (and operating
    money at or above the second-approval amount) waits for a different
    board member; otherwise the recorder's entry is the decision and the
    purchase posts at once."""
    require(actor, "investments.manage")
    if kind not in dict(InvestmentKind.choices):
        raise InvestmentError("Choose what type of investment it is.")
    if fund not in funds.FUND_LABELS:
        raise InvestmentError("Choose the fund the money belongs to.")
    if interest_paid not in dict(InterestPaid.choices):
        raise InvestmentError("Choose how the interest is paid.")
    institution = _clean_text(institution, "institution's name", required=True, limit=80)
    note = _clean_text(note, "note", required=False, limit=200)
    last_four = _clean_last_four(last_four)
    if not principal_cents or principal_cents <= 0:
        raise InvestmentError("Give the amount invested.")
    if rate_bp is None or not 0 <= rate_bp <= MAX_RATE_BP:
        raise InvestmentError("Give the interest rate (0 to 50%).")
    if purchased_on is None or purchased_on > timezone.localdate():
        raise InvestmentError("Give the purchase date (today or earlier).")
    if kind in NEEDS_MATURITY and matures_on is None:
        raise InvestmentError("A CD or Treasury has a maturity date.")
    if matures_on is not None and matures_on < purchased_on:
        raise InvestmentError("The maturity date is after the purchase date.")
    if line is not None and connection is None:
        connection = line.connection
    _cash_side(connection)
    _check_line(line, cents=-principal_cents, connection_id=connection.pk if connection else None)
    _refuse_closed(purchased_on)
    from core import approval_rules

    two, alone = needs_second(fund, principal_cents), ""
    if not two and _by_rule_alone(fund, principal_cents):
        # "One board member" is enough: with the check, and the board told; else it waits.
        amount = None if fund == Fund.RESERVE else principal_cents
        alone = can(actor, "investments.approve") and approval_rules.alone(
            RULE, actor, request, amount_cents=amount
        )
        two = not alone
    with transaction.atomic():
        inv = Investment.objects.create(
            kind=kind,
            institution=institution,
            last_four=last_four,
            fund=fund,
            purchased_on=purchased_on,
            principal_cents=principal_cents,
            rate_bp=rate_bp,
            matures_on=matures_on,
            interest_paid=interest_paid,
            connection=connection,
            transaction=line,
            note=note,
            recorded_by=_user(actor),
        )
        record_event(
            "investments.purchase_recorded",
            actor=_user(actor),
            request=request,
            target=inv,
            metadata={
                "investment_id": inv.pk,
                "kind": kind,
                "fund": fund,
                "amount_cents": principal_cents,
                "needs_second": two,
            },
        )
        if not two:
            _approve(inv, note="", actor=actor, request=request, alone=bool(alone))
            if alone:
                approval_rules.record_alone(
                    RULE, actor, request, "investments.approve", inv, basis=alone
                )
    return inv


def _approve(inv: Investment, *, note: str, actor, request, alone: bool) -> InvestmentDecision:
    decision = InvestmentDecision.objects.create(
        investment=inv, approved=True, note=note[:500], decided_by=_user(actor)
    )
    event = _event(
        inv,
        InvestmentEventKind.PURCHASE,
        inv.purchased_on,
        principal=inv.principal_cents,
        cash=-inv.principal_cents,
        connection=inv.connection,
        memo="Purchase",
        actor=actor,
    )
    if inv.transaction_id is not None:
        # Refuses (and posts nothing) when the line was used or taken out meanwhile.
        _link(event, inv.transaction, actor, request)
    record_event(
        "investments.purchase_approved",
        actor=_user(actor),
        request=request,
        target=inv,
        metadata={
            "investment_id": inv.pk,
            "fund": inv.fund,
            "amount_cents": inv.principal_cents,
            "alone": bool(alone),
        },
    )
    return decision


def _refuse_decided(inv: Investment) -> None:
    if not needs_decision(inv) or InvestmentDecision.objects.filter(investment=inv).exists():
        raise InvestmentError("This purchase is already decided.")


def decide_purchase(
    inv: Investment, *, approve: bool, note: str = "", actor, request=None
) -> InvestmentDecision:
    """A board member other than the one who recorded it approves or
    declines a purchase; the one who recorded it may withdraw
    it. Approving posts it. Reserve money is always two people at every
    security level (D111); in initial setup mode (D112) the recorder may
    approve alone with a fresh second factor."""
    from core import approval_rules

    require(actor, "investments.approve")
    _refuse_decided(inv)  # before any check that couldn't help (#556)
    alone = ""
    if approve and inv.recorded_by_id == getattr(actor, "pk", None):
        # Operating money goes by the setting beside the amount, as
        # needs_second does; reserve money by "Who approves" (CodeRabbit sweep).
        amount = None if inv.fund == Fund.RESERVE else inv.principal_cents
        alone = approval_rules.alone(
            RULE, actor, request, amount_cents=amount, started_at=inv.recorded_at
        )
        if not alone:
            raise InvestmentError(
                approval_rules.refusal(
                    RULE,
                    "Another board member must approve a purchase you recorded.",
                    request=request,
                    started_at=inv.recorded_at,
                    amount_cents=amount,
                )
            )
    note = _clean_text(note, "note", required=False, limit=500)
    if not approve and len(note) < 3:
        raise InvestmentError("Say why the purchase is declined.")
    if approve:
        _refuse_closed(inv.purchased_on)
    with transaction.atomic():
        locks.lock(Investment, inv.pk)
        inv = Investment.objects.get(pk=inv.pk)
        _refuse_decided(inv)
        if approve:
            decision = _approve(inv, note=note, actor=actor, request=request, alone=alone)
            if alone:
                approval_rules.record_alone(
                    RULE, actor, request, "investments.approve", inv, basis=alone
                )
        else:
            decision = InvestmentDecision.objects.create(
                investment=inv, approved=False, note=note[:500], decided_by=_user(actor)
            )
            record_event(
                "investments.purchase_declined",
                actor=_user(actor),
                request=request,
                target=inv,
                metadata={
                    "investment_id": inv.pk,
                    "fund": inv.fund,
                    "amount_cents": inv.principal_cents,
                },
            )
    return decision


# --- Interest, redemption, rollover -------------------------------------------------------


def _open_for_events(inv: Investment, on: datetime.date) -> None:
    if not is_open(inv):
        raise InvestmentError("This holding is not held any more.")
    if on is None or on > timezone.localdate():
        raise InvestmentError("Give the date (today or earlier).")
    if on < inv.purchased_on:
        raise InvestmentError("The date is before the purchase.")
    _refuse_closed(on)


def record_interest(
    inv: Investment,
    *,
    on: datetime.date,
    cents: int,
    reinvested: bool,
    connection=None,
    line=None,
    actor,
    request=None,
) -> InvestmentEvent:
    """Interest received: into the bank account, or added to the holding."""
    require(actor, "investments.manage")
    if not cents or cents <= 0:
        raise InvestmentError("Give the interest received.")
    _open_for_events(inv, on)
    if reinvested and line is not None:
        raise InvestmentError("Reinvested interest moves no money through the bank.")
    with transaction.atomic():
        locks.lock(Investment, inv.pk)
        if reinvested:
            event = _event(
                inv,
                InvestmentEventKind.INTEREST,
                on,
                principal=cents,
                interest=cents,
                memo="Interest reinvested",
                actor=actor,
            )
        else:
            connection = connection or (line.connection if line else None) or inv.connection
            _check_line(line, cents=cents, connection_id=connection.pk if connection else None)
            event = _event(
                inv,
                InvestmentEventKind.INTEREST,
                on,
                interest=cents,
                cash=cents,
                connection=connection,
                memo="Interest received",
                actor=actor,
            )
            if line is not None:
                _link(event, line, actor, request)
        _audit_event(event, actor, request)
    return event


def record_redemption(
    inv: Investment,
    *,
    on: datetime.date,
    principal_cents: int | None = None,
    interest_cents: int = 0,
    connection=None,
    line=None,
    actor,
    request=None,
) -> InvestmentEvent:
    """A partial or full redemption (at maturity or early): principal back to
    the bank account, with any interest paid with it. ``principal_cents``
    None is all of it."""
    require(actor, "investments.manage")
    _open_for_events(inv, on)
    interest_cents = interest_cents or 0
    if interest_cents < 0:
        raise InvestmentError("Interest is zero or more.")
    with transaction.atomic():
        locks.lock(Investment, inv.pk)
        held = principal_now(inv)
        amount = held if principal_cents is None else principal_cents
        if amount <= 0:
            raise InvestmentError("Give the principal redeemed.")
        if amount > held:
            raise InvestmentError(f"Only {format_cents(held)} is held.")
        _refuse_more_than_held(inv, amount, on)
        cash = amount + interest_cents
        connection = connection or (line.connection if line else None) or inv.connection
        _check_line(line, cents=cash, connection_id=connection.pk if connection else None)
        event = _event(
            inv,
            InvestmentEventKind.REDEMPTION,
            on,
            principal=-amount,
            interest=interest_cents,
            cash=cash,
            connection=connection,
            memo="Redeemed in full" if amount == held else "Partly redeemed",
            actor=actor,
        )
        if line is not None:
            _link(event, line, actor, request)
        _audit_event(event, actor, request)
    return event


def record_rollover(
    inv: Investment,
    *,
    on: datetime.date,
    interest_cents: int = 0,
    rate_bp: int,
    matures_on: datetime.date | None,
    last_four: str | None = None,
    actor,
    request=None,
) -> Investment:
    """At maturity the holding is renewed: a new holding (linked to the old)
    starts on ``on`` with the old principal plus the interest rolled in. No
    money leaves the investment, so no second approval; money paid out or
    added at the same time is a redemption or a new purchase."""
    require(actor, "investments.manage")
    _open_for_events(inv, on)
    interest_cents = interest_cents or 0
    if interest_cents < 0:
        raise InvestmentError("Interest is zero or more.")
    if rate_bp is None or not 0 <= rate_bp <= MAX_RATE_BP:
        raise InvestmentError("Give the new interest rate (0 to 50%).")
    if inv.kind in NEEDS_MATURITY and matures_on is None:
        raise InvestmentError("Give the new maturity date.")
    if matures_on is not None and matures_on <= on:
        raise InvestmentError("The new maturity date is after the rollover date.")
    last_four = inv.last_four if last_four in (None, "") else _clean_last_four(last_four)
    with transaction.atomic():
        locks.lock(Investment, inv.pk)
        # A reversed rollover leaves its new holding (append-only) but no
        # standing rollover event: the real rollover may then be recorded
        # (BUG-007, 0.55.0 full check).
        if standing(
            InvestmentEvent.objects.filter(investment=inv, kind=InvestmentEventKind.ROLLOVER)
        ).exists():
            raise InvestmentError("This holding was already rolled over.")
        held = principal_now(inv)
        _refuse_more_than_held(inv, held, on)
        new_principal = held + interest_cents
        new = Investment.objects.create(
            kind=inv.kind,
            institution=inv.institution,
            last_four=last_four,
            fund=inv.fund,
            purchased_on=on,
            principal_cents=new_principal,
            rate_bp=rate_bp,
            matures_on=matures_on,
            interest_paid=inv.interest_paid,
            connection=inv.connection,
            rolled_from=inv,
            note="",
            recorded_by=_user(actor),
        )
        out = _event(
            inv,
            InvestmentEventKind.ROLLOVER,
            on,
            principal=-held,
            interest=interest_cents,
            moved=-new_principal,
            memo="Rolled over",
            actor=actor,
        )
        _event(
            new,
            InvestmentEventKind.ROLLED_IN,
            on,
            principal=new_principal,
            moved=new_principal,
            memo="Rolled in",
            actor=actor,
        )
        _audit_event(out, actor, request)
    return new


# --- Links and reversals ------------------------------------------------------------------


def link_line(event: InvestmentEvent, line, *, actor, request=None) -> InvestmentBankLink:
    """The bank line where an event's money moved, when it shows up later."""
    require(actor, "investments.manage")
    with transaction.atomic():
        locks.lock(Investment, event.investment_id)
        event = InvestmentEvent.objects.get(pk=event.pk)
        if event.reverses_id or InvestmentEvent.objects.filter(reverses=event).exists():
            raise InvestmentError("A reversed entry is not linked to a bank line.")
        if not event.cash_cents:
            raise InvestmentError("No money moved through the bank for this entry.")
        if InvestmentBankLink.objects.filter(event=event).exists():
            raise InvestmentError("This entry is already linked to a bank line.")
        if event.connection_id is None and funds.setup_for(line.connection_id) is not None:
            raise InvestmentError("This entry is on no bank account in the books.")
        _check_line(line, cents=event.cash_cents, connection_id=event.connection_id)
        return _link(event, line, actor, request)


def reversible(event: InvestmentEvent) -> bool:
    """The last recorded standing entry of its holding, whatever its date (a
    purchase only when it is the only one; a rollover only while the new
    holding has nothing else)."""
    if event.reverses_id or event.kind == InvestmentEventKind.ROLLED_IN:
        return False
    if InvestmentEvent.objects.filter(reverses=event).exists():
        return False
    later = standing(InvestmentEvent.objects.filter(investment_id=event.investment_id)).exclude(
        pk=event.pk
    )
    if event.kind == InvestmentEventKind.PURCHASE:
        if later.exists():
            return False
    elif later.filter(pk__gt=event.pk).exists():
        return False
    if event.kind == InvestmentEventKind.ROLLOVER:
        new = Investment.objects.filter(rolled_from_id=event.investment_id).order_by("-id").first()
        if new is not None and (
            standing(new.events.all()).exclude(kind=InvestmentEventKind.ROLLED_IN).exists()
            or Investment.objects.filter(rolled_from=new).exists()
        ):
            return False
    return True


def _reversal(event: InvestmentEvent, on, reason: str, actor) -> InvestmentEvent:
    return InvestmentEvent.objects.create(
        investment_id=event.investment_id,
        kind=event.kind,
        posted_on=on,
        principal_cents=-event.principal_cents,
        interest_cents=-event.interest_cents,
        cash_cents=-event.cash_cents,
        moved_cents=-event.moved_cents,
        fund=event.fund,
        asset_account=event.asset_account,
        income_account=event.income_account,
        cash_account=event.cash_account,
        cash_fund=event.cash_fund,
        connection_id=event.connection_id,
        reverses=event,
        memo=f"Reversal: {reason}"[:200],
        recorded_by=_user(actor),
    )


def reverse_event(event: InvestmentEvent, *, reason: str, actor, request=None) -> InvestmentEvent:
    """A reversing entry for a mistake, dated the original's day when its
    month is open, else today. A bank line linked to it is free again."""
    require(actor, "investments.manage")
    reason = _clean_text(reason, "reason", required=True, limit=150)
    with transaction.atomic():
        locks.lock(Investment, event.investment_id)
        event = InvestmentEvent.objects.get(pk=event.pk)
        if not reversible(event):
            raise InvestmentError(
                "Only the latest entry of a holding can be reversed (a purchase only when nothing "
                "else was recorded on it)."
            )
        on = periods.open_date(event.posted_on)
        rev = _reversal(event, on, reason, actor)
        if event.kind == InvestmentEventKind.ROLLOVER:
            new = (
                Investment.objects.filter(rolled_from_id=event.investment_id)
                .order_by("-id")
                .first()
            )
            if new is not None:
                for e in standing(new.events.all()):
                    _reversal(e, on, reason, actor)
        record_event(
            "investments.event_reversed",
            actor=_user(actor),
            request=request,
            target=event.investment,
            metadata={
                "investment_id": event.investment_id,
                "event_id": event.pk,
                "reversal_id": rev.pk,
                "kind": event.kind,
            },
        )
    return rev


# --- The books ----------------------------------------------------------------------------


def linked_line_ids() -> set[int]:
    """Bank lines an investment entry handles (the entry stands)."""
    return set(
        InvestmentBankLink.objects.filter(
            event__reverses__isnull=True, event__reversed_by__isnull=True
        ).values_list("transaction_id", flat=True)
    )


def journal_items(start: datetime.date, end: datetime.date) -> list[tuple]:
    """(date, ref, debit account, debit fund, credit account, credit fund,
    cents, memo) for ``ledger.accounting.journal_lines``. A reversal has
    negative amounts (the journal swaps its sides)."""
    out: list[tuple] = []
    qs = InvestmentEvent.objects.filter(posted_on__range=(start, end)).order_by("posted_on", "id")
    for e in qs:
        ref = f"INV{e.investment_id}-{e.pk}" + ("R" if e.reverses_id else "")
        memo = f"Investment #{e.investment_id}: {e.get_kind_display().lower()}"
        asset, fund = e.asset_account, e.fund
        cash, cash_fund = e.cash_account, e.cash_fund or e.fund
        income = e.income_account or INTEREST_FALLBACK
        kind = e.kind
        if kind == InvestmentEventKind.PURCHASE:
            out.append((e.posted_on, ref, asset, fund, cash, cash_fund, e.principal_cents, memo))
        elif kind == InvestmentEventKind.INTEREST:
            if e.cash_cents:
                out.append((e.posted_on, ref, cash, cash_fund, income, fund, e.cash_cents, memo))
            else:
                out.append((e.posted_on, ref, asset, fund, income, fund, e.interest_cents, memo))
        elif kind == InvestmentEventKind.REDEMPTION:
            out.append((e.posted_on, ref, cash, cash_fund, asset, fund, -e.principal_cents, memo))
            if e.interest_cents:
                out.append(
                    (e.posted_on, ref, cash, cash_fund, income, fund, e.interest_cents, memo)
                )
        elif kind == InvestmentEventKind.ROLLOVER and e.interest_cents:
            # The principal stays in the same account and fund (the new
            # holding's rolled-in entry): only the interest rolled in posts.
            out.append((e.posted_on, ref, asset, fund, income, fund, e.interest_cents, memo))
    return [x for x in out if x[6]]


def cash_items(
    start: datetime.date, through: datetime.date, taken: set[int] | frozenset[int] = frozenset()
) -> list:
    """Cash-book items for the reconciliation: each entry's money in or out of
    its bank account, cleared on its linked bank line's date. ``taken``: the bank
    lines the other items through that day hold (matched or coded)."""
    from ledger.books.coding import handled_line_ids
    from ledger.books.journal import CashItem

    links = {
        event: (line, on)
        for event, line, on in InvestmentBankLink.objects.values_list(
            "event_id", "transaction_id", "transaction__posted_on"
        )
    }
    undone = dict(
        InvestmentEvent.objects.filter(reverses__isnull=False).values_list(
            "reverses_id", "posted_on"
        )
    )
    handled: set[int] = set()
    held = set(taken)
    if undone:
        handled = handled_line_ids()
        by_then = set(
            InvestmentEvent.objects.filter(posted_on__lte=through).values_list("pk", flat=True)
        )
        held |= {line for pk, (line, _on) in links.items() if pk in by_then and pk not in undone}

    def cleared(e):
        """The bank's date. A reversed entry keeps it for the months before its
        reversal, also when its bank line has gone to another entry since, as
        long as neither the reversal nor that entry is among these items (#527)."""
        line, on = links.get(e.pk, (None, None))
        if e.pk not in undone or on is None:
            return on
        if on > undone[e.pk] or line in held:
            return None
        if line in handled and undone[e.pk] <= through:
            return None
        return on

    out = []
    for e in InvestmentEvent.objects.filter(
        posted_on__gt=start, posted_on__lte=through, connection__isnull=False
    ).exclude(cash_cents=0):
        bank_on = None if e.reverses_id else cleared(e)
        pairs = f"investment:{e.reverses_id}" if e.reverses_id else ""
        out.append(
            CashItem("investment", e.pk, e.posted_on, e.cash_cents, e.connection_id, bank_on, pairs)
        )
    return out


def candidate_lines(event_or_cents, connection_id: int | None, *, limit: int = 20) -> list:
    """Bank lines that could be an entry's money: same account and amount,
    not yet handled, newest first."""
    from ledger.books.coding import unhandled_lines

    cents = event_or_cents if isinstance(event_or_cents, int) else event_or_cents.cash_cents
    ids = None if connection_id is None else {connection_id}
    return [ln for ln in unhandled_lines(connection_ids=ids) if ln.amount_cents == cents][-limit:][
        ::-1
    ]


# --- Board reminders and the governance calendar ------------------------------------------


def board_items(user) -> list:
    """My items: a purchase waiting for this board member, and each holding
    maturing within the rule's days (or matured and not yet recorded)."""
    from core import approval_rules
    from core.my_items import Item

    out = []
    if can(user, "investments.approve"):
        for inv in pending():
            own = inv.recorded_by_id == user.pk
            if own and not approval_rules.starter_could_finish(
                RULE,
                user,
                started_at=inv.recorded_at,
                amount_cents=None if inv.fund == Fund.RESERVE else inv.principal_cents,
            ):
                continue
            url = reverse("investment_detail", args=[inv.pk])
            out.append(
                Item(
                    "Finance overview",
                    f"Approve or decline buying {describe(inv)} for "
                    f"{format_cents(inv.principal_cents)}",
                    f"{funds.FUND_LABELS[inv.fund]} money: "
                    + (
                        "you recorded it and may finish it alone; nothing is posted until then."
                        if own
                        else "another board member recorded it; nothing is posted until a second "
                        "board member approves."
                    ),
                    url,
                    "warning",
                    nav="investments",
                    action_label="Decide",
                    action_url=url,
                )
            )
    if can(user, "investments.manage"):
        today = timezone.localdate()
        for row in maturing(today):
            out.append(
                Item(
                    "Finance overview",
                    f"{describe(row.inv)} {maturity_words(row)}",
                    f"{format_cents(row.principal)} in the "
                    f"{funds.FUND_LABELS[row.inv.fund].lower()}: record the redemption or "
                    "the rollover when it happens.",
                    reverse("investment_detail", args=[row.inv.pk]),
                    "danger" if row.days_left is not None and row.days_left < 0 else "info",
                    due=row.inv.matures_on,
                    nav="investments",
                )
            )
    return out


def govcal_due(today: datetime.date) -> list[tuple[int, datetime.date, str, str]]:
    """(cycle, due date, title, url) of each held holding's maturity, for
    the governance calendar (``governance.govcal``)."""
    out = []
    for row in rows(today):
        if not row.open or row.inv.matures_on is None or row.inv.matures_on < today:
            continue
        out.append(
            (
                row.inv.pk,
                row.inv.matures_on,
                f"Investment maturing: {describe(row.inv)}, "
                f"{format_cents(row.principal)} ({funds.FUND_LABELS[row.inv.fund].lower()})",
                reverse("investment_detail", args=[row.inv.pk]),
            )
        )
    return out


def fund_totals_rows(as_of: datetime.date | None = None) -> list[dict]:
    """[{fund, label, cents, count}] for funds holding investments."""
    t = totals(as_of)
    counts: dict[str, int] = defaultdict(int)
    for r in rows():
        if r.open:
            counts[r.inv.fund] += 1
    return [
        {"fund": f, "label": funds.FUND_LABELS[f], "cents": t[f], "count": counts[f]}
        for f in funds.FUNDS
        if t.get(f)
    ]
