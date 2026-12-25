"""Start the books where the history ends (owner's decision, 2026-11-29).

The historic page compares the last historic month's closing balances with
the books' opening balances ("Opening balances at go-live", D129). When they
differ, or the books do not start right after that month, one board action
does both together:

* the books' start moves to the end of the last historic month (balances as
  at the end of that day, the convention of Accounting setup's "as of" date:
  history to October 31, books from November 1);
* every bank account in the books gets that month's imported closing balance
  of its fund as a new ``OpeningBalance`` (append-only, D123). The history is
  per fund: in a fund with several accounts the primary (else the first)
  takes the fund total and the others 0, and the board may move the split
  before confirming, as long as each fund still adds up to its closing.

The evidence is the historic batch (``BooksStartFromHistory``: its id, the
last month, the per-fund closings, the old start and every old and new
figure). Two board members (owner, 2026-11-29): one asks
(``BooksStartRequest``) and a different one confirms
(``BooksStartDecision``), at every security
level (an always-two floor, D111); in initial setup mode the asker completes
it alone, recorded as approved alone (D112). Every refusal is checked again
at confirmation. Refused once any month is closed (reopening
needs two board members, D70), while an opening correction is on record, and
when a later start would leave money already posted before it. It is the one
way past the bank-line lock on opening balances (D123): the bank lines after
the new start stay in the books and November's activity comes from the bank
feed or a statement import.
"""

from __future__ import annotations

import datetime
import hashlib
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import locks
from core.policy import require
from core.scoping import system_access
from ledger.books import funds, periods
from ledger.books.funds import BooksError
from ledger.books.models import (
    BankAccountSetup,
    BooksStartDecision,
    BooksStartFromHistory,
    BooksStartRequest,
    OpeningBalance,
)

ACTION = "books.start_from_history"
FUND_ORDER = (funds.Fund.OPERATING, funds.Fund.RESERVE)


@dataclass
class AccountRow:
    setup: BankAccountSetup
    current: int | None
    new: int

    @property
    def difference(self) -> int:
        return self.new - (self.current or 0)


@dataclass
class FundRow:
    fund: str
    closing: int | None
    accounts: list[AccountRow] = field(default_factory=list)

    @property
    def label(self) -> str:
        return funds.FUND_LABELS.get(self.fund, self.fund)

    @property
    def current(self) -> int:
        return sum(a.current or 0 for a in self.accounts)

    @property
    def new(self) -> int:
        return sum(a.new for a in self.accounts)

    @property
    def difference(self) -> int:
        return self.new - self.current

    @property
    def split(self) -> bool:
        return len(self.accounts) > 1


@dataclass
class Plan:
    batch: object | None = None
    last_month: datetime.date | None = None
    closings: dict[str, int | None] = field(default_factory=dict)
    old_start: datetime.date | None = None
    new_start: datetime.date | None = None
    funds: list[FundRow] = field(default_factory=list)
    refusal: str = ""
    missing: str = ""

    @property
    def first_day(self) -> datetime.date | None:
        """The first day the books cover after the move."""
        return self.new_start + datetime.timedelta(days=1) if self.new_start else None

    @property
    def old_first_day(self) -> datetime.date | None:
        return self.old_start + datetime.timedelta(days=1) if self.old_start else None

    @property
    def accounts(self) -> list[AccountRow]:
        return [a for f in self.funds for a in f.accounts]

    @property
    def start_moves(self) -> bool:
        return self.new_start is not None and self.old_start != self.new_start

    @property
    def differs(self) -> bool:
        """The go-live comparison does not match yet."""
        if self.missing:
            return False
        return self.start_moves or any(
            a.current is None or a.current != a.new for a in self.accounts
        )

    @property
    def offered(self) -> bool:
        """The button is shown: a committed history, and the books do not
        start where it ends (refused or not; the page says why)."""
        return not self.missing and self.differs

    @property
    def can_confirm(self) -> bool:
        return self.offered and not self.refusal

    def key(self) -> str:
        """What the board saw: a change since stops the confirmation."""
        closings = ",".join(f"{f}={self.closings.get(f)}" for f in FUND_ORDER)
        # What each account opens with now, never the division proposed: that
        # may still be edited when asking. Digested: the key is kept short.
        now = ",".join(
            f"{a.setup.connection_id}:{a.setup.fund}:{a.current}"
            for a in sorted(self.accounts, key=lambda a: a.setup.connection_id)
        )
        held = hashlib.sha256(now.encode()).hexdigest()[:16]
        return (
            f"{getattr(self.batch, 'pk', '')}|{self.last_month}|{closings}|{self.old_start}|{held}"
        )


RULE = "books.start_history"  # its approval rule (D181, core.approval_rules)


def _last_history() -> tuple[datetime.date | None, dict[str, int | None], object | None]:
    """The last historic month with bank balances, each fund's closing then
    (the current versions of the committed rows) and the batch holding them."""
    from ledger.historic import package as pk
    from ledger.historic import services as historic

    by_month: dict[datetime.date, list] = {}
    for record in historic.current_records("balances").values():
        v = record.values
        if (
            record.month is None
            or v.get("account") not in pk.FUNDS
            or v.get("bank_balance") is None
        ):
            continue
        by_month.setdefault(record.month, []).append(record)
    if not by_month:
        return None, {}, None
    last = max(by_month)
    closings: dict[str, int | None] = dict.fromkeys(FUND_ORDER)
    for record in by_month[last]:
        fund = record.values["account"]
        closings[fund] = (closings[fund] or 0) + int(record.values["bank_balance"])
    batch = max((r.batch for r in by_month[last]), key=lambda b: b.pk)
    return last, closings, batch


def _month_end(first: datetime.date) -> datetime.date:
    return periods.next_month(first) - datetime.timedelta(days=1)


def _ordered(setups: list[BankAccountSetup]) -> list[BankAccountSetup]:
    return sorted(
        setups, key=lambda s: (not s.is_primary, (s.connection.display_name or "").lower(), s.pk)
    )


def _posted_between(after: datetime.date, through: datetime.date) -> int:
    """Money already in the books dated after ``after`` through ``through``
    (what a later start would leave before it)."""
    from ledger.books.models import GLEntry, InvoiceAccrual, OpeningCorrection
    from ledger.models import BankTransaction, DepositBatch, DisbursementCheck, LedgerEntry
    from ledger.models_adjustments import JournalDecision, Outcome
    from operations.models import InvoicePayment

    with system_access("books: start from history"):
        return sum(
            qs.count()
            for qs in (
                LedgerEntry.objects.filter(posted_on__gt=after, posted_on__lte=through),
                GLEntry.objects.filter(posted_on__gt=after, posted_on__lte=through),
                DepositBatch.objects.filter(deposited_on__gt=after, deposited_on__lte=through),
                DisbursementCheck.objects.filter(issued_on__gt=after, issued_on__lte=through),
                InvoicePayment.objects.filter(paid_on__gt=after, paid_on__lte=through),
                BankTransaction.objects.filter(posted_on__gt=after, posted_on__lte=through),
                OpeningCorrection.objects.filter(posted_on__gt=after, posted_on__lte=through),
                InvoiceAccrual.objects.filter(posted_on__gt=after, posted_on__lte=through),
                JournalDecision.objects.filter(
                    outcome=Outcome.APPROVED, posted_on__gt=after, posted_on__lte=through
                ),
            )
        )


def _corrections_on_record() -> bool:
    """An opening correction not yet agreed, or agreed ones that do not net
    to zero for an account: they correct the old figure, not the new one."""
    from django.db.models import Sum

    from ledger.books.models import OpeningCorrection

    if OpeningCorrection.objects.filter(agreement__isnull=True).exists():
        return True
    totals = (
        OpeningCorrection.objects.filter(agreement__isnull=False)
        .values("connection_id")
        .annotate(total=Sum("amount_cents"))
    )
    return any(row["total"] for row in totals)


def _refusal(plan: Plan) -> str:
    if periods.standing_closes():
        return (
            "A month of the books is closed, so the start and the opening balances cannot move. "
            "Reopening a month needs two board members (Month and year close)."
        )
    if _corrections_on_record():
        return (
            "An opening balance correction is on record (Bank accounts and funds). It corrects "
            "the old opening balance: reverse it, or let it be declined, first."
        )
    if plan.old_start is not None and plan.new_start > plan.old_start:
        count = _posted_between(plan.old_start, plan.new_start)
        if count:
            return (
                f"{count} item{'s are' if count != 1 else ' is'} already in the books between "
                f"{plan.old_first_day:%B %-d, %Y} and {plan.new_start:%B %-d, %Y} (bank lines, "
                "payments, deposits, checks, charges or codings). Starting the books on "
                f"{plan.first_day:%B %-d, %Y} would leave them before the start, so it is "
                "refused."
            )
    return ""


def plan(split: dict[int, int] | None = None) -> Plan:
    """What the action would do now. ``split`` (connection id -> cents)
    overrides the default division of a fund among its accounts."""
    out = Plan(old_start=funds.books_start())
    last, closings, batch = _last_history()
    if last is None:
        out.missing = (
            "No historic import with bank balances is committed yet: import the history on "
            "Historic data first."
        )
        return out
    out.batch, out.last_month, out.closings = batch, last, closings
    out.new_start = _month_end(last)
    setups = funds.accounts()
    if not setups:
        out.missing = (
            "No bank account is in the books yet: put the association's accounts in the books "
            "(Bank accounts and funds) first."
        )
        return out
    by_fund: dict[str, list[BankAccountSetup]] = {}
    for s in setups:
        by_fund.setdefault(s.fund, []).append(s)
    problems = []
    for fund in FUND_ORDER:
        closing = closings.get(fund)
        mine = _ordered(by_fund.get(fund, []))
        if not mine:
            if closing:
                problems.append(
                    f"The history has a {funds.FUND_LABELS[fund].lower()} balance but no "
                    f"{funds.FUND_LABELS[fund].lower()} account is in the books: put it in the "
                    "books (Bank accounts and funds) first."
                )
            continue
        if closing is None:
            problems.append(
                f"The last historic month ({last:%B %Y}) has no {funds.FUND_LABELS[fund].lower()} "
                "balance, so its accounts' opening balances cannot come from it."
            )
            closing = 0
        row = FundRow(fund, closings.get(fund))
        # A division the board already made that adds up to the closing is kept.
        held = [s.opening_balance_cents for s in mine]
        kept = not out.start_moves and None not in held and sum(held) == closing
        for i, s in enumerate(mine):
            new = held[i] if kept else closing if i == 0 else 0
            if split is not None and s.connection_id in split:
                new = int(split[s.connection_id])
            row.accounts.append(AccountRow(s, s.opening_balance_cents, new))
        out.funds.append(row)
    if problems:
        out.missing = " ".join(problems)
        return out
    out.refusal = _refusal(out)
    return out


def offered() -> bool:
    """For the historic page and Bank accounts and funds: show the button."""
    try:
        return plan().offered
    except Exception:  # a link is a courtesy; the page itself says what is wrong
        return False


URL_NAME = "books_start_from_history"


def pending() -> BooksStartRequest | None:
    return (
        BooksStartRequest.objects.filter(decision__isnull=True)
        .select_related("requested_by", "batch")
        .first()
    )


def _check(view: Plan, *, expect: str, changed_words: str) -> None:
    """Every refusal, at asking and again at confirming."""
    from core.money import format_cents

    if view.missing:
        raise BooksError(view.missing)
    if view.refusal:
        raise BooksError(view.refusal)
    if view.key() != expect:
        raise BooksError(changed_words)
    if not view.differs:
        raise BooksError("The books already start where the history ends, at its balances.")
    for row in view.funds:
        if any(a.new is None for a in row.accounts):
            raise BooksError("Enter an opening balance for every account.")
        if row.new != (row.closing or 0):
            raise BooksError(
                f"{row.label}: the accounts add up to {format_cents(row.new)}, but the last "
                f"historic month closed at {format_cents(row.closing or 0)}. Make the split "
                "add up to the fund's closing balance."
            )


def _lock_books():
    from ledger.models import AccountingSetup

    return AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)


def ask(
    *, expect: str, split: dict[int, int] | None = None, actor, request=None
) -> BooksStartRequest:
    """A board member asks. It needs a different board
    member's confirmation at every security level (an always-two floor, like
    reopening a closed month: it moves figures the lock had fixed); in
    initial setup mode the asker completes it alone, recorded as approved
    alone (D112)."""
    from core import approval_rules
    from core.delayed import name, tell_board

    require(actor, ACTION)
    # D181 (the inventory's finding): the fresh check its comment promised,
    # now its approval rule's setting.
    approval_rules.require_fresh(RULE, request, error=BooksError)
    alone = approval_rules.alone(RULE, actor, request)
    with transaction.atomic():
        _lock_books()
        if pending() is not None:
            raise BooksError("A request is already waiting for a second board member.")
        view = plan(split)
        _check(
            view,
            expect=expect,
            changed_words="The history or the books changed since this page was shown. Check "
            "the new figures and ask again.",
        )
        req = BooksStartRequest.objects.create(
            batch=view.batch,
            last_month=view.last_month,
            old_start=view.old_start,
            new_start=view.new_start,
            closings={f: view.closings.get(f) for f in FUND_ORDER},
            accounts=[
                {
                    "connection_id": a.setup.connection_id,
                    "fund": a.setup.fund,
                    "old_cents": a.current,
                    "new_cents": a.new,
                }
                for a in view.accounts
            ],
            plan_key=view.key()[:300],
            requested_by=actor,
        )
        record_event(
            "books.start_from_history_requested",
            actor=actor,
            request=request,
            target=req,
            metadata={
                "request_id": req.pk,
                "batch_id": view.batch.pk,
                "last_month": f"{view.last_month:%Y-%m}",
                "accounts": len(view.accounts),
                "alone": bool(alone),
            },
        )
        if alone:
            _apply(req, view, actor=actor, request=request, how="alone")
            approval_rules.record_alone(RULE, actor, request, ACTION, req, basis=alone)
        else:
            from django.urls import reverse

            tell_board(
                "Books start from history: a second board member is needed",
                f"{name(actor)} asked to start the books on {view.first_day:%B %-d, %Y} at the "
                f"{view.last_month:%B %Y} closing balances of historic import {view.batch.pk}. "
                "Another board member confirms it or declines it.",
                reverse(URL_NAME),
            )
    return req


def confirm(req: BooksStartRequest, *, actor, request=None) -> BooksStartFromHistory:
    """A board member who did not ask confirms; every refusal is checked
    again now. In setup mode the asker may complete their own request
    alone."""
    from core import approval_rules

    require(actor, ACTION)
    approval_rules.require_fresh(RULE, request, error=BooksError)
    alone = ""
    if req.requested_by_id == getattr(actor, "pk", None):
        alone = approval_rules.alone(RULE, actor, request, started_at=req.requested_at)
        if not alone:
            raise BooksError(
                approval_rules.refusal(
                    RULE, "Another board member must confirm a request you made."
                )
            )
    with transaction.atomic():
        _lock_books()
        # An advisory lock, not a row lock: the request is append-only (0.51.0 bug).
        locks.lock(BooksStartRequest, req.pk)
        req = BooksStartRequest.objects.get(pk=req.pk)
        if BooksStartDecision.objects.filter(request=req).exists():
            raise BooksError("This request is already decided.")
        view = plan(req.split())
        _check(
            view,
            expect=req.plan_key,
            changed_words="The history or the books changed since this was asked. Decline it, "
            "and ask again with the new figures.",
        )
        record = _apply(req, view, actor=actor, request=request, how="alone" if alone else "agreed")
        if alone:
            approval_rules.record_alone(RULE, actor, request, ACTION, req, basis=alone)
    return record


def decline(req: BooksStartRequest, *, note: str = "", actor, request=None) -> BooksStartDecision:
    """Any board member declines (with a reason); the asker withdraws."""
    require(actor, ACTION)
    note = " ".join((note or "").split())[:500]
    asker = req.requested_by_id == getattr(actor, "pk", None)
    if not asker and len(note) < 3:
        raise BooksError("Say why the request is declined.")
    with transaction.atomic():
        # An advisory lock, not a row lock: the request is append-only (0.51.0 bug).
        locks.lock(BooksStartRequest, req.pk)
        req = BooksStartRequest.objects.get(pk=req.pk)
        if BooksStartDecision.objects.filter(request=req).exists():
            raise BooksError("This request is already decided.")
        decision = BooksStartDecision.objects.create(
            request=req, approved=False, note=note, decided_by=actor
        )
        record_event(
            "books.start_from_history_declined",
            actor=actor,
            request=request,
            target=req,
            metadata={"request_id": req.pk, "how": "withdrawn" if asker else "declined"},
        )
    return decision


def _apply(req: BooksStartRequest, view: Plan, *, actor, request, how: str):
    """The change itself, inside the caller's transaction: new openings, the
    record, Accounting setup's start, the audit event and the board mail."""
    from django.urls import reverse

    from core.delayed import name, tell_board
    from core.money import format_cents
    from ledger.models import AccountingSetup

    accounting = AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
    old_cash = accounting.opening_cash_cents
    note = (
        f"From the historic import (batch {view.batch.pk}): the {view.last_month:%B %Y} "
        f"closing balance (request {req.pk})"
    )
    made = []
    now = timezone.now()
    for a in view.accounts:
        opening = OpeningBalance.objects.create(
            connection=a.setup.connection,
            as_of=view.new_start,
            balance_cents=a.new,
            note=note[:300],
            recorded_by=actor,
        )
        setup = BankAccountSetup.objects.select_for_update().get(pk=a.setup.pk)
        setup.opening_balance_cents = a.new
        setup.updated_by = actor
        setup.updated_at = now
        setup.save()
        made.append(
            {
                "connection_id": a.setup.connection_id,
                "fund": a.setup.fund,
                "old_cents": a.current,
                "new_cents": a.new,
                "opening_id": opening.pk,
            }
        )
    record = BooksStartFromHistory.objects.create(
        request=req,
        batch=view.batch,
        last_month=view.last_month,
        old_start=view.old_start,
        new_start=view.new_start,
        old_cash_cents=old_cash,
        closings={f: view.closings.get(f) for f in FUND_ORDER},
        accounts=made,
        recorded_by=actor,
    )
    BooksStartDecision.objects.create(request=req, approved=True, decided_by=actor)
    primary = next((a for a in view.accounts if a.setup.is_primary), None)
    accounting.opening_cash_on = view.new_start
    if primary is not None:
        accounting.opening_cash_cents = primary.new
    accounting.updated_by = actor
    accounting.updated_at = now
    accounting.save()
    record_event(
        "books.started_from_history",
        actor=actor,
        request=request,
        target=record,
        metadata={
            "record_id": record.pk,
            "request_id": req.pk,
            "batch_id": view.batch.pk,
            "last_month": f"{view.last_month:%Y-%m}",
            "old_start": view.old_start.isoformat() if view.old_start else None,
            "new_start": view.new_start.isoformat(),
            "accounts": len(made),
            "changed": sum(1 for m in made if m["old_cents"] != m["new_cents"]),
            "how": how,
        },
    )
    asked = (
        "alone, in initial setup mode"
        if how == "alone"
        else f"asked by {name(req.requested_by)}, confirmed by {name(actor)}"
    )
    lines = [
        f"The books now start where the historic import ends ({asked}).",
        "",
        f"Books start: {view.first_day:%B %-d, %Y} (opening balances as at the end of "
        f"{view.new_start:%B %-d, %Y}); before: "
        + (f"{view.old_first_day:%B %-d, %Y}." if view.old_start else "no start date."),
        "",
    ]
    for row in view.funds:
        lines.append(
            f"{row.label}: {format_cents(row.current)} -> {format_cents(row.new)} "
            f"({view.last_month:%B %Y} closing from historic import {view.batch.pk})."
        )
    lines += [
        "",
        f"{view.first_day:%B %Y}'s bank activity now comes from the bank feed or a statement "
        "import; the old figures stay on record.",
    ]
    tell_board("Books started where the history ends", "\n".join(lines), reverse(URL_NAME))
    return record


def completed(req: BooksStartRequest) -> bool:
    return BooksStartFromHistory.objects.filter(request=req).exists()


def history() -> list[BooksStartFromHistory]:
    return list(BooksStartFromHistory.objects.select_related("recorded_by", "request"))


def board_items(user) -> list:
    """A waiting request for every other board member (core.my_items)."""
    from django.urls import reverse

    from core.my_items import Item as MyItem
    from core.policy import can

    req = pending()
    if req is None or not can(user, ACTION) or req.requested_by_id == user.pk:
        return []
    url = reverse(URL_NAME)
    return [
        MyItem(
            "Finance overview",
            "Confirm or decline starting the books where the history ends",
            f"Another board member asked to start the books on "
            f"{req.new_start + datetime.timedelta(days=1):%B %-d, %Y}.",
            url,
            "warning",
            action_label="Decide",
            action_url=url,
        )
    ]
