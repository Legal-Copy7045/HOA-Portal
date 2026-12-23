"""Loans between funds (0.55): Finance → Accounting → Loans between funds.

When the operating fund runs short (a large repair before the insurer pays,
a late special assessment), the board may lend it money from the reserve
under a board resolution, with a repayment schedule. A board member proposes
the loan (funds, amount, purpose, the resolution, the schedule); a
**different** board member approves it (always two; alone in initial setup
mode with a fresh second factor, recorded as approved alone, D112). The
manager never decides; the person who proposed it may withdraw it.

The money moves by an ordinary transfer between the association's bank
accounts. Its two bank lines (one in each fund's account) are coded from the
loan's page, never by hand or by a rule elsewhere: the lending fund's line to
"1950 Loans to other funds" (a receivable) and the borrowing fund's line to
"2950 Loans from other funds" (a payable). Each fund balances by itself and
neither fund balance moves: the reserve still owns the money, the operating
fund owes it. (The books' "3950 Due to and from other funds" lines are for
one transaction whose two sides are in different funds and net to nothing;
a loan has to stay visible until it is repaid, so it has its own pair.)
Repayments are the reverse transfer, coded the same way. Undoing a coding in
the books takes that movement out of the loan's balance.

What is owed shows on the financial statements ("The reserve fund is owed
$X by the operating fund") and each repayment due is a My item 14 days
ahead and while overdue. Append-only throughout: a loan, its schedule, its
decision and its movements are never edited or deleted.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from audit import actions as audit_actions
from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.money import format_cents
from core.policy import can, require
from ledger.books import funds
from ledger.books.models import Fund
from ledger.models_finextras import (
    InterfundLoan,
    InterfundLoanDecision,
    InterfundLoanInstallment,
    InterfundLoanMovement,
)

ACTION = "interfund.approve"
MAX_INSTALLMENTS = 120
REMIND_DAYS = 14
LENDER_KEY = "interfund_loan_receivable"
BORROWER_KEY = "interfund_loan_payable"

for _name, _text, _fields in (
    (
        "interfund.proposed",
        "Loan between funds proposed",
        ("loan_id", "lender_fund", "borrower_fund", "principal_cents", "installments"),
    ),
    ("interfund.decided", "Loan between funds decided", ("loan_id", "outcome", "how")),
    (
        "interfund.moved",
        "Loan between funds: transfer recorded",
        ("loan_id", "kind", "amount_cents", "lender_line_id", "borrower_line_id"),
    ),
):
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))

RULE = "ledger.interfund"  # its approval rule (D181, core.approval_rules)


class LoanError(ValueError):
    """A refusal with a message safe to show."""


FUND_WORDS = {Fund.OPERATING: "operating fund", Fund.RESERVE: "reserve fund"}


# --- Reading -------------------------------------------------------------------------------------


def status(loan: InterfundLoan) -> str:
    decision = getattr(loan, "decision", None) if _has_decision(loan) else None
    if decision is None:
        return "waiting"
    if decision.outcome != InterfundLoanDecision.APPROVED:
        return decision.outcome
    b = balance(loan)
    if b.advanced and not b.outstanding and b.advanced >= loan.principal_cents:
        return "repaid"
    return "approved"


def _has_decision(loan) -> bool:
    try:
        loan.decision  # noqa: B018
    except InterfundLoanDecision.DoesNotExist:
        return False
    return True


def _decision(loan: InterfundLoan) -> InterfundLoanDecision | None:
    """The loan's one decision (OneToOne), or None: no query when the loan was
    read with its decision (``loans()``)."""
    try:
        return loan.decision
    except InterfundLoanDecision.DoesNotExist:
        return None


def is_approved(loan: InterfundLoan) -> bool:
    decision = _decision(loan)
    return decision is not None and decision.outcome == InterfundLoanDecision.APPROVED


def standing_movements(loan: InterfundLoan, as_of: datetime.date | None = None):
    """Movements whose two codings stand (neither undone; with ``as_of``, not
    undone by then, as the journal had them)."""
    from ledger.books.models import GLEntry

    reversals = GLEntry.objects.filter(
        reverses_id__in=[
            x for m in loan.movements.all() for x in (m.lender_entry_id, m.borrower_entry_id)
        ]
    )
    if as_of is not None:
        reversals = reversals.filter(posted_on__lte=as_of)
    undone = set(reversals.values_list("reverses_id", flat=True))
    out = [
        m
        for m in loan.movements.order_by("on", "id")
        if m.lender_entry_id not in undone and m.borrower_entry_id not in undone
    ]
    if as_of is not None:
        out = [m for m in out if m.on <= as_of]
    return out


@dataclass
class Balance:
    advanced: int
    repaid: int

    @property
    def outstanding(self) -> int:
        return self.advanced - self.repaid


def balance(loan: InterfundLoan, as_of: datetime.date | None = None) -> Balance:
    moves = standing_movements(loan, as_of)
    advanced = sum(m.amount_cents for m in moves if m.kind == InterfundLoanMovement.ADVANCE)
    repaid = sum(m.amount_cents for m in moves if m.kind == InterfundLoanMovement.REPAYMENT)
    return Balance(advanced, repaid)


def scheduled_through(loan: InterfundLoan, day: datetime.date) -> int:
    return sum(i.amount_cents for i in loan.installments.all() if i.due_on <= day)


def amount_due(loan: InterfundLoan, on: datetime.date | None = None) -> int:
    """Repayments scheduled up to ``on`` not yet made."""
    on = on or timezone.localdate()
    return max(scheduled_through(loan, on) - balance(loan).repaid, 0)


def next_due(loan: InterfundLoan) -> tuple[datetime.date, int] | None:
    """The first installment not yet fully covered by repayments: its date
    and what remains of it."""
    repaid = balance(loan).repaid
    running = 0
    for i in loan.installments.all():
        running += i.amount_cents
        if running > repaid:
            return i.due_on, min(i.amount_cents, running - repaid)
    return None


def loans():
    """Every loan with its decision, installments and movements, read once per
    page (0.56.0: My items and the Finance overview each asked)."""
    from core import request_cache

    return list(
        request_cache.remember(
            "interfund.loans",
            lambda: list(
                InterfundLoan.objects.select_related("proposed_by", "decision").prefetch_related(
                    "installments", "movements"
                )
            ),
        )
    )


def approved_loans():
    return [loan for loan in loans() if is_approved(loan)]


def disclosure(as_of: datetime.date) -> list[dict]:
    """For the financial statements: what each fund is owed by the other at
    ``as_of``, one line per loan with a balance."""
    out = []
    for loan in approved_loans():
        b = balance(loan, as_of)
        if b.outstanding <= 0:
            continue
        nd = next_due(loan)
        out.append(
            {
                "loan": loan,
                "outstanding_cents": b.outstanding,
                "text": (
                    f"The {FUND_WORDS[loan.lender_fund]} is owed {format_cents(b.outstanding)} "
                    f"by the {FUND_WORDS[loan.borrower_fund]} (loan {loan.number}, "
                    f"{loan.resolution}"
                    + (f"; next repayment {nd[0]:%B %-d, %Y}" if nd else "")
                    + ")."
                ),
            }
        )
    return out


# --- Proposing and deciding ----------------------------------------------------------------------


def even_schedule(principal_cents: int, first_due: datetime.date, count: int) -> list:
    """Equal monthly installments from ``first_due`` (the last takes the
    cents left over)."""
    from dateutil.relativedelta import relativedelta

    if count < 1 or count > MAX_INSTALLMENTS:
        raise LoanError(f"Choose between 1 and {MAX_INSTALLMENTS} repayments.")
    if principal_cents <= 0:
        raise LoanError("Enter the amount lent.")
    each = principal_cents // count
    if each <= 0:
        raise LoanError("Each repayment would be less than a cent: choose fewer repayments.")
    out = [(first_due + relativedelta(months=n), each) for n in range(count)]
    out[-1] = (out[-1][0], principal_cents - each * (count - 1))
    return out


def propose(
    *,
    lender_fund: str,
    borrower_fund: str,
    principal_cents: int,
    purpose: str,
    resolution: str,
    schedule: list[tuple[datetime.date, int]],
    actor,
    request=None,
) -> InterfundLoan:
    from core import approval_rules

    require(actor, "interfund.propose")
    if lender_fund not in funds.FUNDS or borrower_fund not in funds.FUNDS:
        raise LoanError("Choose the two funds.")
    if lender_fund == borrower_fund:
        raise LoanError("A loan is from one fund to the other.")
    if not principal_cents or principal_cents <= 0:
        raise LoanError("Enter the amount lent.")
    purpose = " ".join((purpose or "").split())[:300]
    resolution = " ".join((resolution or "").split())[:200]
    if len(purpose) < 3:
        raise LoanError("Say what the loan is for.")
    if len(resolution) < 3:
        raise LoanError("Name the board resolution that approves the loan (number or date).")
    if not schedule:
        raise LoanError("Set the repayment schedule.")
    if len(schedule) > MAX_INSTALLMENTS:
        raise LoanError(f"At most {MAX_INSTALLMENTS} repayments.")
    days = [d for d, _c in schedule]
    if len(set(days)) != len(days) or days != sorted(days):
        raise LoanError("Repayment dates must be different and in order.")
    if any(c <= 0 for _d, c in schedule):
        raise LoanError("Every repayment is more than zero.")
    if days[0] < timezone.localdate():
        raise LoanError("The first repayment cannot be in the past.")
    if sum(c for _d, c in schedule) != principal_cents:
        raise LoanError(
            f"The repayments add up to {format_cents(sum(c for _d, c in schedule))}, "
            f"not the {format_cents(principal_cents)} lent."
        )
    alone = can(actor, ACTION) and approval_rules.alone(RULE, actor, request)
    with transaction.atomic():
        loan = InterfundLoan.objects.create(
            lender_fund=lender_fund,
            borrower_fund=borrower_fund,
            principal_cents=principal_cents,
            purpose=purpose,
            resolution=resolution,
            proposed_by=actor,
        )
        InterfundLoanInstallment.objects.bulk_create(
            [InterfundLoanInstallment(loan=loan, due_on=d, amount_cents=c) for d, c in schedule]
        )
        record_event(
            "interfund.proposed",
            actor=actor,
            request=request,
            target=loan,
            metadata={
                "loan_id": loan.pk,
                "lender_fund": lender_fund,
                "borrower_fund": borrower_fund,
                "principal_cents": principal_cents,
                "installments": len(schedule),
            },
        )
        if alone:
            _decide(loan, InterfundLoanDecision.APPROVED, "", actor, request, alone=alone)
    if not alone:
        approval_rules.announce_notice(
            RULE,
            actor,
            what=f"lend {format_cents(principal_cents)} between funds",
            started_at=loan.proposed_at,
        )
    return loan


def _decide(loan, outcome, note, actor, request, *, alone="") -> InterfundLoanDecision:
    from core import approval_rules

    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(InterfundLoan, loan.pk)
        if InterfundLoanDecision.objects.filter(loan_id=loan.pk).exists():
            raise LoanError("This loan is already decided.")
        decision = InterfundLoanDecision.objects.create(
            loan=loan,
            outcome=outcome,
            note=(note or "").strip()[:500],
            alone=bool(alone),
            decided_by=actor,
        )
        if alone:
            approval_rules.record_alone(RULE, actor, request, ACTION, loan, basis=alone)
        record_event(
            "interfund.decided",
            actor=actor,
            request=request,
            target=loan,
            metadata={
                "loan_id": loan.pk,
                "outcome": outcome,
                "how": "alone"
                if alone
                else ("second" if outcome == InterfundLoanDecision.APPROVED else ""),
            },
        )
    return decision


def approve(loan: InterfundLoan, *, note: str = "", actor, request=None) -> InterfundLoanDecision:
    """A board member other than the one who proposed it approves."""
    from core import approval_rules

    require(actor, ACTION)
    alone = ""
    if loan.proposed_by_id == getattr(actor, "pk", None):
        # Its approval rule (D181): by default the proposer alone after a
        # 24-hour notice any board member may decline, with a fresh check.
        alone = approval_rules.alone(RULE, actor, request, started_at=loan.proposed_at)
        if not alone:
            raise LoanError(
                approval_rules.refusal(
                    RULE,
                    "A different board member must approve a loan you proposed.",
                    request=request,
                    started_at=loan.proposed_at,
                )
            )
    if not alone:  # a loan's only own matter is who proposed it, checked above
        conflicts.refuse(
            actor, loan, area="books", action="interfund_approve", request=request, error=LoanError
        )
    return _decide(loan, InterfundLoanDecision.APPROVED, note, actor, request, alone=alone)


def refuse(loan: InterfundLoan, *, note: str, actor, request=None) -> InterfundLoanDecision:
    """A board member refuses with a reason; the proposer withdraws it."""
    note = (note or "").strip()
    if loan.proposed_by_id == getattr(actor, "pk", None):
        require(actor, "interfund.propose")
        return _decide(loan, InterfundLoanDecision.WITHDRAWN, note, actor, request)
    require(actor, ACTION)
    if len(note) < 3:
        raise LoanError("Say why the loan is refused.")
    return _decide(loan, InterfundLoanDecision.REFUSED, note, actor, request)


# --- The transfers -------------------------------------------------------------------------------


def _fund_of(line) -> str | None:
    setup = funds.setup_for(line.connection_id)
    return setup.fund if setup else None


def line_choices(loan: InterfundLoan, kind: str) -> dict[str, list]:
    """Bank lines not yet in the books that can be each side of the next
    movement: the lending fund's money out and the borrowing fund's money in
    for the advance, the other way round for a repayment."""
    from ledger.books import coding

    out_sign = -1 if kind == InterfundLoanMovement.ADVANCE else 1
    lender, borrower = [], []
    for line in coding.unhandled_lines():
        fund = _fund_of(line)
        if fund == loan.lender_fund and line.amount_cents * out_sign > 0:
            lender.append(line)
        elif fund == loan.borrower_fund and line.amount_cents * out_sign < 0:
            borrower.append(line)
    newest = lambda xs: sorted(xs, key=lambda x: (x.posted_on, x.pk), reverse=True)[:60]  # noqa: E731
    return {"lender": newest(lender), "borrower": newest(borrower)}


# Both sides of one transfer between the funds' bank accounts post within
# this many days of each other (Aikido #38).
TRANSFER_DAYS = 5


def record_movement(
    loan: InterfundLoan,
    *,
    kind: str,
    lender_line_id: int,
    borrower_line_id: int,
    actor,
    request=None,
) -> InterfundLoanMovement:
    """Code the two bank lines of one transfer to the loan and record it."""
    from ledger.books import coding
    from ledger.books.funds import BooksError
    from ledger.books.models import GLCategory
    from ledger.models import BankTransaction

    require(actor, "interfund.record")
    if kind not in (InterfundLoanMovement.ADVANCE, InterfundLoanMovement.REPAYMENT):
        raise LoanError("Advance or repayment?")
    if not is_approved(loan):
        raise LoanError("Money moves under a loan only once a second board member approves it.")
    lender_line = BankTransaction.objects.filter(pk=lender_line_id).first()
    borrower_line = BankTransaction.objects.filter(pk=borrower_line_id).first()
    if lender_line is None or borrower_line is None:
        raise LoanError("Choose the bank line in each fund's account.")
    if _fund_of(lender_line) != loan.lender_fund:
        raise LoanError(f"The first line must be in a {FUND_WORDS[loan.lender_fund]} account.")
    if _fund_of(borrower_line) != loan.borrower_fund:
        raise LoanError(f"The second line must be in a {FUND_WORDS[loan.borrower_fund]} account.")
    advance = kind == InterfundLoanMovement.ADVANCE
    if (lender_line.amount_cents < 0) != advance or (borrower_line.amount_cents > 0) != advance:
        raise LoanError(
            "For the advance, money leaves the lending fund's account and arrives in the "
            "borrowing fund's; a repayment goes the other way."
        )
    amount = abs(lender_line.amount_cents)
    if abs(borrower_line.amount_cents) != amount:
        raise LoanError(
            "The two lines are different amounts: choose both sides of the same transfer."
        )
    if abs((lender_line.posted_on - borrower_line.posted_on).days) > TRANSFER_DAYS:
        # Aikido #38: two unrelated lines of the same amount are not one
        # transfer; both sides post within a few days of each other.
        raise LoanError(
            f"The two lines are more than {TRANSFER_DAYS} days apart: choose both sides of the "
            "same transfer."
        )
    lender_cat = GLCategory.objects.filter(key=LENDER_KEY).first()
    borrower_cat = GLCategory.objects.filter(key=BORROWER_KEY).first()
    if lender_cat is None or borrower_cat is None:
        raise LoanError("The loan accounts are missing from the books' categories.")
    with transaction.atomic():
        lock(InterfundLoan, loan.pk)
        b = balance(loan)
        if advance and b.advanced + amount > loan.principal_cents:
            raise LoanError(
                f"That is more than the loan: {format_cents(loan.principal_cents - b.advanced)} "
                "is left to advance."
            )
        if not advance and amount > b.outstanding:
            raise LoanError(
                f"That is more than is owed: {format_cents(b.outstanding)} is outstanding."
            )
        memo = f"Loan between funds {loan.number} ({kind})"
        try:
            lender_entry = coding.code_line(
                lender_line,
                lender_cat,
                actor=actor,
                memo=memo,
                fund=loan.lender_fund,
                reserved_ok=True,
                request=request,
            )
            borrower_entry = coding.code_line(
                borrower_line,
                borrower_cat,
                actor=actor,
                memo=memo,
                fund=loan.borrower_fund,
                reserved_ok=True,
                request=request,
            )
        except BooksError as exc:
            raise LoanError(str(exc)) from exc
        movement = InterfundLoanMovement.objects.create(
            loan=loan,
            kind=kind,
            amount_cents=amount,
            # When the journal has it: the codings of a closed month's lines post in
            # the open one. The bank's dates stay on the lines.
            on=max(lender_entry.posted_on, borrower_entry.posted_on),
            lender_entry=lender_entry,
            borrower_entry=borrower_entry,
            recorded_by=actor,
        )
    record_event(
        "interfund.moved",
        actor=actor,
        request=request,
        target=loan,
        metadata={
            "loan_id": loan.pk,
            "kind": kind,
            "amount_cents": amount,
            "lender_line_id": lender_line.pk,
            "borrower_line_id": borrower_line.pk,
        },
    )
    return movement


# --- My items ------------------------------------------------------------------------------------


def board_items(user) -> list:
    from django.urls import reverse as url

    from core.my_items import Item

    out = []
    today = timezone.localdate()
    if can(user, ACTION):
        undecided = [loan for loan in loans() if _decision(loan) is None]
        for loan in sorted(undecided, key=lambda loan: (loan.proposed_at, loan.pk)):
            if loan.proposed_by_id == user.pk:
                continue
            link = url("interfund_loan", args=[loan.pk])
            out.append(
                Item(
                    "Finance overview",
                    f"Approve loan {loan.number}: {format_cents(loan.principal_cents)} from the "
                    f"{FUND_WORDS[loan.lender_fund]} to the {FUND_WORDS[loan.borrower_fund]}",
                    "A loan between funds waits for a second board member.",
                    link,
                    "warning",
                    action_label="Review",
                    action_url=link,
                )
            )
    if can(user, "interfund.record"):
        for loan in approved_loans():
            nd = next_due(loan)
            if nd is None or balance(loan).advanced == 0:
                continue
            due_on, cents = nd
            if due_on > today + datetime.timedelta(days=REMIND_DAYS):
                continue
            link = url("interfund_loan", args=[loan.pk])
            out.append(
                Item(
                    "Finance overview",
                    f"Repay loan {loan.number}: {format_cents(cents)} to the "
                    f"{FUND_WORDS[loan.lender_fund]}",
                    f"Due {due_on:%B %-d, %Y}: transfer it between the bank accounts, then "
                    "record the transfer on the loan.",
                    link,
                    "danger" if due_on < today else "warning",
                    due=due_on,
                )
            )
    return out
