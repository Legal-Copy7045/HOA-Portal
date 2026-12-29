"""The reserve target and the November sweep: board resolutions (0.48.0;
D115, D124; reworked in 0.109.0, D-NOVEMBER, owner 2026-12-14).

The owner's model: "The board sets a target Reserve Fund each year and a
minimum operating cash level before a credit to homeowners ... In November
in each year, the amount in the Operating Account is first used to credit
the reserve (sweep) up to the Reserve target, as long as it doesn't drop the
operating fund below the baseline ... then the remainder is dispersed as a
credit to the homeowners. ... there is never a dispersement to the HO from
Reserve, it's locked to the community." The sweep and the credit need the
board's approval, because the transfer may be a manual bank transfer.

Two resolutions on the board agenda (``governance.agenda.propose``), each
decided asynchronously by written consent by default (the board may put
either on a meeting instead):

1. **The reserve target and the operating minimum for the coming year**: a
   board member enters both (``propose_minimum``, Reserve page). Adopted,
   they are recorded as the ``ReserveMinimum`` in force from the coming
   year's first day, under the resolution (the model keeps its old name; its
   amount is the target).
2. **The November sweep and owner credit**: proposed by the portal from the
   first day of the sweep month (rule ``reserves.sweep_month``, November),
   once the month before is closed in the books, with its working
   (``sweep_working``):

   * operating has what the operating account holds now counting uncleared
     items and transfers already on their way, less the prepayments and
     credits held for homes (already owed back to owners);
   * above the operating minimum (the target resolution's, else rule
     ``finance.operating_cash_floor_cents``, else next month's budgeted
     operating expenses) is what may move;
   * the transfer to reserve is that, at most the room left under the
     reserve target (the reserve counting transfers on their way to it);
   * the rest is credited to the owners when rule ``reserves.year_end_credit``
     is on (else it stays in operating).

   Adopted, the transfer is recorded as approved and waiting for the bank
   (``ReserveSweep`` with two expected bank lines, in transit until the
   real lines arrive; ``match_expected_transfers`` codes them as a transfer
   between the association's accounts), and the credit becomes a surplus
   distribution (D52, D67) split in proportion to what each owner paid
   (Declaration § 8.10) and applied to their next assessments; it posts
   only once the disbursement approvals are given.

Nothing is ever paid to owners out of the reserve: the old third resolution
("owner credit of the reserve above the minimum") is retired and refuses to
apply. Every step is audited (ids, amounts and codes only).
"""

from __future__ import annotations

import datetime

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from community.rules import rule
from core import features
from core.money import format_cents
from core.policy import SYSTEM, require
from core.scoping import system_access
from ledger.models import (
    ExpectedTransferClose,
    ExpectedTransferLine,
    ExpectedTransferMatch,
    ReserveSweep,
    YearEndOutcome,
    YearEndProposal,
    YearEndStep,
)

SOURCE = {
    YearEndStep.MINIMUM: "year_end_minimum",
    YearEndStep.SWEEP: "year_end_sweep",
    YearEndStep.CREDIT: "year_end_credit",
}
MATCH_DAYS_BEFORE = 3  # a real transfer line may be dated a little before
MATCH_DAYS_AFTER = 30


class YearEndError(ValueError):
    pass


def _user(actor):
    return None if actor is SYSTEM else actor


def _bounds(fy: int):
    from ledger.books.periods import year_bounds

    return year_bounds(fy)


def ended_year(today: datetime.date | None = None) -> int:
    from ledger.books.periods import fiscal_year_of

    return fiscal_year_of(today or timezone.localdate()) - 1


def current_year(today: datetime.date | None = None) -> int:
    from ledger.books.periods import fiscal_year_of

    return fiscal_year_of(today or timezone.localdate())


def sweep_month() -> int:
    value = rule("reserves.sweep_month")
    return int(value) if value else 11


def sweep_date(fy: int) -> datetime.date:
    """The first day of the sweep month inside fiscal year ``fy``."""
    start, _end = _bounds(fy)
    month = sweep_month()
    year = start.year if month >= start.month else start.year + 1
    return datetime.date(year, month, 1)


def target_year(today: datetime.date | None = None) -> int:
    """The fiscal year whose reserve target the board sets now: the coming
    year from the sweep month on (with the budget), else the current year."""
    today = today or timezone.localdate()
    fy = current_year(today)
    return fy + 1 if today >= sweep_date(fy) else fy


def year_closed(fy: int) -> bool:
    """The books' last month of the year is closed (or, without books, the
    reserve's typed balance was updated after the year end)."""
    from ledger.books import close, periods
    from ledger.reserve_plan import starting_balance

    _start, end = _bounds(fy)
    if close.books_in_use():
        return periods.is_closed(end)
    b = starting_balance()
    return b.as_of is not None and b.as_of >= end


def sweep_ready(fy: int, today: datetime.date | None = None) -> bool:
    """The sweep month has come and, with the books in use, the month before
    it is closed (so October's last payments and bills count)."""
    from ledger.books import close, periods

    today = today or timezone.localdate()
    when = sweep_date(fy)
    if today < when:
        return False
    if close.books_in_use():
        return periods.is_closed(when - datetime.timedelta(days=1))
    return True


def not_yet_words(step: str, fy: int) -> str:
    """For a step with no proposal yet: when it will be proposed, in words, so
    "not proposed yet" never reads as "you can do it now" (owner, 0.52.0)."""
    from ledger.models import YearEndStep

    if step == YearEndStep.MINIMUM:
        return "proposed when a board member enters the reserve target below"
    if step == YearEndStep.SWEEP:
        when = sweep_date(fy)
        if timezone.localdate() < when:
            return f"proposed automatically in {when:%B %Y}"
        if not sweep_ready(fy):
            before = when - datetime.timedelta(days=1)
            return f"proposed automatically once {before:%B %Y} is closed in the books"
        problem = sweep_working(fy).get("problem") or ""
        if problem:
            return "nothing to propose: " + problem[0].lower() + problem[1:].rstrip(".")
        return "ready: the portal proposes it at its next daily check"
    if step == YearEndStep.CREDIT:
        return "retired: owners are credited from operating with the November sweep"
    return ""


# --- Proposals ------------------------------------------------------------------------------


def latest(step: str, fy: int) -> YearEndProposal | None:
    return YearEndProposal.objects.filter(step=step, fiscal_year=fy).order_by("-id").first()


def waiting() -> list[YearEndProposal]:
    """The latest proposal of each step and year that the board has not
    yet applied (the agenda sources' pending records)."""
    seen, out = set(), []
    for p in YearEndProposal.objects.filter(outcome__isnull=True).order_by("-id"):
        key = (p.step, p.fiscal_year)
        if key in seen:
            continue
        seen.add(key)
        newer = YearEndProposal.objects.filter(
            step=p.step, fiscal_year=p.fiscal_year, pk__gt=p.pk
        ).exists()
        if not newer:
            out.append(p)
    return out


def _create(
    step,
    fy,
    amount,
    working,
    *,
    actor,
    request=None,
    excess=None,
    credit=0,
    operating_minimum_cents=None,
    from_today=False,
    restates=None,
    due=0,
    release=0,
) -> YearEndProposal:
    from governance import agenda

    with transaction.atomic():
        prop = YearEndProposal.objects.create(
            step=step,
            fiscal_year=fy,
            amount_cents=max(0, int(amount)),
            credit_cents=max(0, int(credit or 0)),
            operating_minimum_cents=operating_minimum_cents,
            effective_on=timezone.localdate() if from_today else None,
            restates=restates,
            due_cents=max(0, int(due or 0)),
            release_cents=max(0, int(release or 0)),
            working=working,
            excess=excess,
            proposed_by=_user(actor),
        )
        record_event(
            "year_end.proposed",
            actor=_user(actor),
            request=request,
            target=prop,
            metadata={
                "proposal_id": prop.pk,
                "step": step,
                "fiscal_year": fy,
                "amount_cents": prop.amount_cents,
                "credit_cents": prop.credit_cents,
                "release_cents": prop.release_cents,
                "restates_id": prop.restates_id,
            },
        )
        agenda.propose(SOURCE[step], prop, actor=actor, request=request)
    return prop


def propose_minimum(
    *,
    fiscal_year: int,
    amount_cents: int,
    operating_minimum_cents: int | None = None,
    from_today: bool = False,
    actor,
    request=None,
):
    """The board sets the reserve target and the operating minimum for the
    year after ``fiscal_year`` (resolution 1); it goes on the board agenda.
    A blank operating minimum keeps the board's operating cash floor rule.
    ``from_today`` (0.111.0, owner 2026-12-15: the board revises them
    whenever it needs to): in force from the day it is adopted, for the
    current fiscal year, instead of from the coming year's first day."""
    require(actor, "reserves.manage")
    if actor is SYSTEM:
        raise YearEndError("A board member sets the reserve target.")
    if amount_cents is None or int(amount_cents) < 0:
        raise YearEndError("Enter the reserve target for the coming year (0 to end it).")
    if operating_minimum_cents is not None and int(operating_minimum_cents) < 0:
        raise YearEndError("The operating minimum cannot be negative.")
    if from_today:
        fiscal_year = current_year() - 1
    start, _end = _bounds(fiscal_year + 1)
    working = [[f"Reserve target for FY{fiscal_year + 1}", int(amount_cents)]]
    if operating_minimum_cents is not None:
        working.append([f"Operating minimum for FY{fiscal_year + 1}", int(operating_minimum_cents)])
    else:
        floor, how = _floor_without_target(fiscal_year + 1)
        working.append([f"Operating minimum: not set here ({how})", floor])
    working.append(
        ["In force from", "the day the board adopts it" if from_today else start.isoformat()]
    )
    from ledger import reserve_minimum

    now = reserve_minimum.current()
    if now is not None:
        working.insert(0, ["Reserve target in force now", now.amount_cents])
    prop = _create(
        YearEndStep.MINIMUM,
        fiscal_year,
        amount_cents,
        working,
        actor=actor,
        request=request,
        operating_minimum_cents=operating_minimum_cents,
        from_today=from_today,
    )
    return prop


# --- The operating cash floor and the sweep ---------------------------------------------------


def _floor_without_target(fy: int) -> tuple[int, str]:
    """The operating minimum when no target resolution sets one: the board's
    operating cash floor rule, else a month of budgeted operating expenses."""
    from ledger import budget_versions
    from ledger.models import Budget, BudgetStatus

    value = rule("finance.operating_cash_floor_cents")
    if value is not None:
        return int(value), "the board's operating cash floor"
    start, _end = _bounds(fy)
    (month,) = budget_versions.monthly_operating_expense([start])
    if month:
        return month, f"{start:%B %Y}'s budgeted operating expenses"
    for year in (fy, fy - 1):
        budget = Budget.objects.filter(fiscal_year=year, status=BudgetStatus.ADOPTED).first()
        if budget is not None:
            annual = budget_versions.summary(budget)["expense_total"]
            return annual // 12, f"a twelfth of FY{year}'s budgeted operating expenses"
    return 0, "no adopted budget (no floor)"


def target_in_force(on: datetime.date):
    from ledger import reserve_minimum

    return reserve_minimum.in_force(on)


def operating_floor(fy: int, on: datetime.date | None = None) -> tuple[int, str]:
    """(operating minimum, how it was set) for the sweep: the reserve target
    resolution's operating minimum in force on ``on``, else the board's
    operating cash floor, else next month's budgeted operating expenses
    (``fy`` is the year that ended, as before 0.109.0, when ``on`` is
    not given)."""
    from ledger import reserve_minimum

    row = reserve_minimum.in_force_row(on) if on is not None else None
    if row is not None and row.operating_minimum_cents is not None:
        return row.operating_minimum_cents, "the board's operating minimum"
    if on is not None:
        nxt = (on.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        value = rule("finance.operating_cash_floor_cents")
        if value is not None:
            return int(value), "the board's operating cash floor"
        from ledger import budget_versions

        (month,) = budget_versions.monthly_operating_expense([nxt])
        if month:
            return month, f"{nxt:%B %Y}'s budgeted operating expenses"
        return _floor_without_target(current_year(on))
    return _floor_without_target(fy + 1)


def _account(fund: str):
    from ledger.books.models import BankAccountSetup

    rows = list(
        BankAccountSetup.objects.filter(fund=fund)
        .select_related("connection")
        .order_by("-is_primary", "id")
    )
    return rows[0] if rows else None


def _in_transit_out(connection_id: int) -> int:
    return -sum(x.left_cents for x in open_expected(connection_id) if x.amount_cents < 0)


def _in_transit_in(connection_id: int) -> int:
    return sum(x.left_cents for x in open_expected(connection_id) if x.amount_cents > 0)


def in_transit_to_reserve() -> int:
    """Sweeps approved and waiting for the bank: what is on its way into the
    reserve account."""
    return sum(x.left_cents for x in open_expected() if x.amount_cents > 0)


def credits_awaiting() -> int:
    """Owner credits adopted with a sweep that still wait for their
    disbursement approvals (0.111.0: a restated sweep never counts that
    money again; a declined credit stays in operating and counts)."""
    from ledger import disbursements

    total = 0
    for o in YearEndOutcome.objects.filter(credit_batch__isnull=False).select_related(
        "credit_batch"
    ):
        if disbursements.batch_state(o.credit_batch).status == "awaiting":
            total += o.credit_batch.total_cents
    return total


def operating_available() -> tuple[int | None, list]:
    """What the operating account holds now counting uncleared items and
    sweeps in transit: (cents or None without the account, working rows)."""
    from ledger.books import journal
    from ledger.books.models import Fund

    setup = _account(Fund.OPERATING)
    if setup is None:
        return None, []
    today = timezone.localdate()
    with system_access("year end: operating account"):
        rec = journal.reconcile_account(setup, today)
    transit = _in_transit_out(setup.connection_id)
    if rec.bank_cents is None:
        base, rows = rec.book_cents, [["Operating account in the books today", rec.book_cents]]
    else:
        base = rec.bank_cents + rec.outstanding_in + rec.outstanding_out
        rows = [
            ["Operating bank balance", rec.bank_cents],
            ["Deposits not yet in the bank", rec.outstanding_in],
            ["Payments not yet cleared", rec.outstanding_out],
        ]
    if transit:
        rows.append(["Transfers to reserve still in transit", -transit])
    return base - transit, rows


def unpaid_operating_bills() -> int:
    """Operating bills the board approved and has not paid yet (accounts
    payable in the operating fund): money already owed to vendors (finance
    review F2, 68 Pa.C.S. § 5313 "after payment of or provision for common
    expenses")."""
    from django.db.models import F, Sum, Value
    from django.db.models.functions import Coalesce

    from operations.models import Invoice

    rows = (
        Invoice.objects.filter(state="approved", fund="operating")
        .annotate(paid=Coalesce(Sum("payments__amount_cents"), Value(0)))
        .annotate(left=F("amount_cents") - F("paid"))
        .filter(left__gt=0)
        .values_list("left", flat=True)
    )
    return sum(rows)


def owner_receivables(on: datetime.date) -> int:
    """What homes owe the association on ``on`` and is expected to be paid
    (operating receivables less the allowance for uncollectible assessments
    the board booked, #830)."""
    from ledger.books import allowance, statements

    with system_access("year end: owner receivables"):
        return max(0, statements.owner_receivables(on) - max(0, allowance.held(on)))


def borrowed_from_reserve(on: datetime.date) -> int:
    """What operating still owes the reserve on loans between the funds."""
    from ledger import interfund
    from ledger.books.models import Fund

    return sum(
        max(0, interfund.balance(loan, on).outstanding)
        for loan in interfund.approved_loans()
        if loan.borrower_fund == Fund.OPERATING
    )


def reserve_now() -> tuple[int, list]:
    """The reserve now (the books' reserve fund, cash and investments at
    principal) plus transfers already on their way to it."""
    from ledger import money
    from ledger.books.models import Fund

    # The reserve's own accounts: what operating holds for it is moved by
    # this sweep (section 4), so it is not counted here too (F3).
    # The books today, not the last closed month: a transfer matched since then is in
    # neither that month nor the ones on their way.
    cents = money.open_position(timezone.localdate()).reserve_cash
    rows = [["Reserve now", cents]]
    setup = _account(Fund.RESERVE)
    transit = _in_transit_in(setup.connection_id) if setup is not None else 0
    if transit:
        rows.append(["Transfers on their way to the reserve", transit])
    return cents + transit, rows


SECTION = "## "  # a working row that heads a section (its value is "")


def sweep_working(fy: int, today: datetime.date | None = None) -> dict:
    """The November sweep the portal proposes for fiscal year ``fy`` with its
    working: {"amount" (to reserve), "credit" (to owners), "due", "release",
    "working", "problem"}. Figures are today's (owner 2026-12-14).

    The working reads in sections (owner 2026-12-15: "3 things controlled by
    2 decisions ... what money is moving where and why"): the operating
    account, the reserve account, the board's two decisions (operating
    minimum, reserve target), what moves where, and both accounts after."""
    from ledger.books import close, statements

    today = today or timezone.localdate()
    if not close.books_in_use():
        return {"amount": 0, "credit": 0, "working": [], "problem": "The books are not set up."}
    available, rows = operating_available()
    if available is None:
        return {
            "amount": 0,
            "credit": 0,
            "working": [],
            "problem": "No operating bank account is in the books.",
        }
    with system_access("year end: owner credits held"):
        held = statements.owner_credit_held(today)
    awaiting = credits_awaiting()
    floor, how = operating_floor(fy, on=today)
    target_row = target_in_force(today)
    # The surplus is the operating fund balance (finance review F2, owner
    # chose 2026-12-16): cash plus what homes owe, less bills approved but not
    # yet paid and prepayments and credits owed to owners. Cash alone could
    # move or credit money already owed to vendors (§ 5313).
    unpaid = unpaid_operating_bills()
    receivable = owner_receivables(today)
    cash_usable = available - held - awaiting - unpaid
    usable = cash_usable + receivable
    from ledger import reserve_due

    with system_access("year end: reserve due"):
        contribution = max(0, reserve_due.owed(today) - in_transit_to_reserve())
        held_for_reserve = max(
            0, reserve_due.owed_in_all(today) - in_transit_to_reserve() - contribution
        )
        # What homes still owe of it (an unpaid reserve special assessment) is no cash to
        # move, and fills no reserve, until they pay it (#825).
        unpaid_reserve = min(held_for_reserve, reserve_due.unpaid_by_homes(today))
    received = held_for_reserve - unpaid_reserve
    due = contribution
    borrowed = borrowed_from_reserve(today)
    # The cash there is to move what is the reserve's already: a loan is owed
    # to the reserve too, so it never keeps that money back.
    cash_here = cash_usable

    # 1. The operating fund.
    working = [[SECTION + "1. The operating fund", ""], *rows]
    if receivable:
        working.append(["Plus what homes owe (owner receivables)", receivable])
    if unpaid:
        working.append(["Less bills approved but not yet paid", -unpaid])
    if held:
        working.append(["Less prepayments and credits already owed to owners", -held])
    if awaiting:
        working.append(["Less owner credits adopted earlier, waiting for approval", -awaiting])
    if held_for_reserve:
        # Reserve money operating holds (a reserve special assessment, F1):
        # the reserve's, never operating surplus.
        working.append(
            ["Less reserve money held in operating (owed to the reserve)", -held_for_reserve]
        )
        usable -= held_for_reserve
        cash_usable -= received
    if borrowed:
        # Owed back to the reserve: never operating surplus (#715).
        working.append(["Less money borrowed from the reserve, not repaid yet", -borrowed])
        usable -= borrowed
        cash_usable -= borrowed
    working.append(["Operating fund balance", usable])
    if due:
        working.append(
            ["Of which the budget's reserve contribution, due to the reserve (held here)", due]
        )
    if target_row is None:
        from ledger import reserve_minimum

        own = max(0, usable - due)
        working.append([f"Less the operating minimum ({how})", -floor])
        working.append(["Above the operating minimum", max(0, own - floor)])
        ended = reserve_minimum.in_force_row(today) is not None
        return {
            "amount": 0,
            "credit": 0,
            "working": working,
            # 0.109.0 review BUG-006: a target set to 0 ends the sweep and the credit too.
            "problem": "The board ended the reserve target (set to 0), so there is no November "
            "sweep or owner credit: set a target to start it again (Reserve plan)."
            if ended
            else "No reserve target is set: the board sets one first (Reserve plan).",
        }
    reserve, reserve_rows = reserve_now()
    # Reserve money operating holds (a reserve special assessment, F1) is the
    # reserve's already: it moves whatever the target (cash permitting) and
    # counts toward the target before anything else does.
    held_move = min(received, max(0, cash_here))
    held_left = received - held_move
    # What operating borrowed is the reserve's too: its repayment fills the target.
    room = max(0, target_row.amount_cents - reserve - received - borrowed)
    # What is due moves first, up to the room under the target (0.111.0
    # review BUG-002: never kept back to hold operating's minimum); what the
    # reserve has no room for is released (owner 2026-12-15: "the target caps
    # it all") and becomes operating money, credited with the rest.
    due_move = min(due, room, max(0, cash_here - received))
    release = max(0, due - room)
    still_due = max(0, due - due_move - release)
    own = usable - due + release
    above = max(0, own - floor)
    # Only cash moves: what homes still owe is credited, never transferred.
    cash_above = max(0, cash_usable - due + release - floor)
    extra = min(above, room - due_move, cash_above)
    amount = held_move + due_move + extra
    rest = above - extra
    credit = rest if rule("reserves.year_end_credit") else 0
    if due:
        working.append(
            ["Operating's own fund balance (less what is due to the reserve)", usable - due]
        )

    # 2. The reserve account.
    working.append([SECTION + "2. The reserve account", ""])
    working += reserve_rows
    if received:
        working.append(["Plus reserve money held in operating (owed to the reserve)", received])
    if borrowed:
        working.append(["Plus money lent to operating, not repaid yet", borrowed])

    # 3. The board's two decisions.
    working.append([SECTION + "3. The board's decisions", ""])
    working.append([f"Operating minimum: kept in operating ({how})", floor])
    working.append(["Reserve target: the reserve is filled up to it", target_row.amount_cents])
    working.append(["Room under the reserve target", room])

    # 4. What moves where, and why.
    working.append([SECTION + "4. What moves where", ""])
    if held_move:
        working.append(["Operating → reserve: the reserve money held in operating", held_move])
    if held_left:
        working.append(
            [
                "Reserve money still held in operating (not enough cash): moved by a later "
                "transfer, or recorded as a loan between funds",
                held_left,
            ]
        )
    if unpaid_reserve:
        working.append(
            [
                "Reserve charges homes have not paid yet: moved by a later transfer, once paid",
                unpaid_reserve,
            ]
        )
    if due_move:
        working.append(
            ["Operating → reserve: the budget's reserve contribution owed to it", due_move]
        )
    if release:
        working.append(
            [
                "Reserve contribution the reserve has no room for (at its target): released to "
                "operating, re-designated by this resolution",
                release,
            ]
        )
    if due:
        working.append(["Operating's own money after that", own])
    working.append([f"Less the operating minimum ({how})", -floor])
    working.append(["Above the operating minimum", above])
    working.append(["Operating → reserve: cash above the minimum, up to the target", extra])
    working.append(["Transfer to reserve", amount])
    if still_due:
        working.append(
            [
                "Reserve contribution still due to the reserve (operating spent it): repaid by "
                "a later sweep, or recorded as a loan between funds",
                still_due,
            ]
        )
    if rest and not credit:
        working.append(["Left in operating (owner credits are switched off)", rest])
    working.append(
        ["Credit to owners (Declaration § 8.10: in proportion to what each paid)", credit]
    )

    # 5. Both accounts after.
    working.append([SECTION + "5. After the sweep", ""])
    working.append(["Operating fund balance, after", usable - (amount - held_move) - credit])
    working.append(["Reserve, after the transfer", reserve + amount])
    if held_left:
        working.append(["Plus reserve money still held in operating", held_left])

    if amount and _account("reserve") is None:
        return {
            "amount": 0,
            "credit": 0,
            "working": working,
            "problem": "No reserve bank account is in the books.",
        }
    problem = ""
    if amount <= 0 and credit <= 0 and release <= 0:
        problem = "Nothing is above the operating minimum to move or credit."
    return {
        "amount": amount,
        "credit": credit,
        "due": due,
        "release": release,
        "held": held_move,
        "working": working,
        "problem": problem,
    }


def sweep_adopted(fy: int) -> bool:
    """Whether the board adopted a sweep for fiscal year ``fy``."""
    return YearEndProposal.objects.filter(
        step=YearEndStep.SWEEP, fiscal_year=fy, outcome__isnull=False
    ).exists()


def last_adopted_sweep(fy: int) -> YearEndProposal | None:
    return (
        YearEndProposal.objects.filter(
            step=YearEndStep.SWEEP, fiscal_year=fy, outcome__isnull=False
        )
        .order_by("-id")
        .first()
    )


SUPERSEDED = "A later restatement of the sweep replaced this one: decide that one instead."


def propose_sweep(fy: int, *, actor=SYSTEM, request=None) -> YearEndProposal | None:
    """The sweep resolution with today's working. The board may restate it
    at any time of year (0.111.0, owner 2026-12-15): a restatement works only
    on what is left once the earlier sweep's transfer (in transit) and credit
    (awaiting approval) are counted, so nothing is swept or credited twice;
    it names the sweep it restates."""
    if actor is not SYSTEM:
        require(actor, "reserves.manage")
    w = sweep_working(fy)
    if w["problem"]:
        if actor is not SYSTEM:
            raise YearEndError(w["problem"])
        return None
    return _create(
        YearEndStep.SWEEP,
        fy,
        w["amount"],
        w["working"],
        actor=actor,
        request=request,
        credit=w["credit"],
        restates=last_adopted_sweep(fy),
        due=w.get("due", 0),
        release=w.get("release", 0),
    )


def _newer_open_sweep(prop: YearEndProposal) -> bool:
    """A later sweep of the same fiscal year still before the board or
    adopted (0.111.0 review EXP-002: one not adopted, withdrawn or lapsed
    does not supersede)."""
    from governance.models import AgendaItem
    from governance.models_agenda import AgendaState

    newer = list(
        YearEndProposal.objects.filter(
            step=YearEndStep.SWEEP, fiscal_year=prop.fiscal_year, pk__gt=prop.pk
        ).values_list("pk", flat=True)
    )
    if not newer:
        return False
    closed = (AgendaState.FAILED, AgendaState.LAPSED, AgendaState.WITHDRAWN, AgendaState.NOTED)
    items = AgendaItem.objects.unscoped("year end: later sweep items").filter(
        source_key=SOURCE[YearEndStep.SWEEP], source_id__in=newer
    )
    live = {i.source_id for i in items if i.state not in closed}
    no_item = set(newer) - {i.source_id for i in items}
    return bool(live or no_item)


def sweep_blocked(prop: YearEndProposal) -> str:
    """At adoption the sweep is worked out again on today's money (0.109.0
    review BUG-002: a consent can take days and bills clear meanwhile;
    0.111.0 review BUG-006: the release too): the transfer, the credit and
    the release may not be more than today's working gives."""
    if not prop.amount_cents and not prop.credit_cents and not prop.release_cents:
        return ""
    if _newer_open_sweep(prop):
        return SUPERSEDED
    restated = last_adopted_sweep(prop.fiscal_year)
    if restated is not None and restated.pk != (prop.restates_id or 0):
        return "Another sweep was adopted since this one was worked out: propose it again."
    now = sweep_working(prop.fiscal_year)
    if now["problem"] and "Nothing is above" not in now["problem"]:
        return now["problem"]
    if (
        prop.amount_cents > now["amount"]
        or prop.credit_cents > now["credit"]
        or prop.release_cents > now.get("release", 0)
    ):
        return (
            f"Today's money gives {format_cents(now['amount'])} to the reserve and "
            f"{format_cents(now['credit'])} to owners, less than the "
            f"{format_cents(prop.amount_cents)} and {format_cents(prop.credit_cents)} proposed: "
            "propose the sweep again."
        )
    return ""


# --- The retired owner credit of the reserve (0.48.0 to 0.108) -------------------------------


RETIRED_CREDIT = (
    "Retired: nothing is paid to owners out of the reserve (owner 2026-12-14). Owners are "
    "credited from operating with the November sweep."
)


def credit_blocked(prop: YearEndProposal) -> str:
    return RETIRED_CREDIT


# --- Adoption: each resolution's own adoption point ------------------------------------------


def _outcome(prop, resolution, actor, request, **links) -> YearEndOutcome:
    try:
        row = YearEndOutcome.objects.create(proposal=prop, resolution=resolution, **links)
    except IntegrityError as exc:
        raise YearEndError("This proposal was already applied.") from exc
    record_event(
        "year_end.applied",
        actor=_user(actor),
        request=request,
        target=row,
        metadata={
            "proposal_id": prop.pk,
            "step": prop.step,
            "resolution_id": resolution.pk if resolution else None,
            "amount_cents": prop.amount_cents,
            "credit_cents": prop.credit_cents,
            "batch_id": row.credit_batch_id,
        },
    )
    return row


def _ref(resolution) -> str:
    return f"Resolution {resolution.number}" if resolution else "Board decision (agenda)"


def apply_minimum(prop, resolution, actor, request) -> str:
    from ledger import reserve_minimum

    start, _end = _bounds(prop.fiscal_year + 1)
    if prop.effective_on is not None:
        start = max(prop.effective_on, timezone.localdate())
    row = reserve_minimum.adopt(
        amount_cents=prop.amount_cents,
        operating_minimum_cents=prop.operating_minimum_cents,
        resolution=resolution,
        resolution_ref="" if resolution else _ref(None),
        effective_on=start,
        actor=actor,
        request=request,
    )
    _outcome(prop, resolution, actor, request, minimum=row)
    words = f"Reserve target of {format_cents(prop.amount_cents)}"
    if prop.operating_minimum_cents is not None:
        words += f" and operating minimum of {format_cents(prop.operating_minimum_cents)}"
    return words + f" from {start:%B %-d, %Y}"


def apply_sweep(prop, resolution, actor, request) -> str:
    from ledger import disbursements
    from ledger.books.models import Fund

    reason = sweep_blocked(prop)
    if reason:
        raise YearEndError(reason)
    today = timezone.localdate()
    sweep = None
    words = []
    if prop.amount_cents > 0:
        operating, reserve = _account(Fund.OPERATING), _account(Fund.RESERVE)
        sweep = ReserveSweep.objects.create(
            proposal=prop,
            resolution=resolution,
            amount_cents=prop.amount_cents,
            transfer_on=today,
            recorded_by=_user(actor),
        )
        for setup, sign in ((operating, -1), (reserve, 1)):
            ExpectedTransferLine.objects.create(
                sweep=sweep,
                connection=setup.connection,
                amount_cents=sign * prop.amount_cents,
                expected_on=today,
            )
        record_event(
            "year_end.sweep_recorded",
            actor=_user(actor),
            request=request,
            target=sweep,
            metadata={
                "sweep_id": sweep.pk,
                "amount_cents": sweep.amount_cents,
                "resolution_id": resolution.pk if resolution else None,
            },
        )
        words.append(
            f"Transfer of {format_cents(prop.amount_cents)} to reserve approved: make the bank "
            "transfer; it shows as in transit until the bank lines arrive"
        )
    batch = None
    if prop.credit_cents > 0:
        batch = disbursements.propose_surplus(
            total_cents=prop.credit_cents,
            year=prop.fiscal_year,
            resolution=resolution,
            resolution_ref="" if resolution else _ref(None),
            note=(
                f"What was left in the operating account above the operating minimum once the "
                f"reserve reached its target, November FY{prop.fiscal_year} (Declaration § 8.10: "
                "credited in proportion to what each owner paid, against the next assessments)."
            ),
            title=f"November owner credit \u2013 FY{prop.fiscal_year}",
            actor=actor,
            request=request,
        )
        words.append(
            f"credit of {format_cents(prop.credit_cents)} proposed as disbursement {batch.pk}: "
            "it posts once its approvals are given"
        )
    if prop.release_cents > 0:
        from ledger import reserve_due

        released = reserve_due.release(prop, prop.release_cents, actor=actor, request=request)
        if released is not None:
            words.append(
                f"{format_cents(released.amount_cents)} of the budget's reserve contribution "
                "released to operating (the reserve is at its target)"
            )
    _outcome(prop, resolution, actor, request, sweep=sweep, credit_batch=batch)
    if not words:
        words.append("nothing moved")
    text = "; ".join(words)
    return text[:1].upper() + text[1:]


def apply_credit(prop, resolution, actor, request) -> str:
    raise YearEndError(RETIRED_CREDIT)


# --- Expected transfer lines ----------------------------------------------------------------


def open_expected(connection_id: int | None = None) -> list[ExpectedTransferLine]:
    """The expected lines still waiting, each with ``left_cents``: its amount
    less the bank lines that arrived for it (D-YEAR-END-TRANSFER). A line whose
    booking was undone did not arrive. One the board closed waits no more."""
    from django.db.models import Q, Sum
    from django.db.models.functions import Coalesce

    standing = Q(matches__gl_entry__reversed_by__isnull=True)

    qs = ExpectedTransferLine.objects.filter(closed__isnull=True).select_related(
        "sweep", "connection"
    )
    if connection_id is not None:
        qs = qs.filter(connection_id=connection_id)
    out = []
    arrived = Coalesce(Sum("matches__gl_entry__amount_cents", filter=standing), 0)
    for x in qs.annotate(arrived=arrived).order_by("expected_on", "id"):
        x.left_cents = x.amount_cents - x.arrived
        if x.left_cents * x.amount_cents > 0:  # more than was approved arrived: nothing is left
            out.append(x)
    return out


def booked_transfers(x: ExpectedTransferLine) -> list:
    """The bank lines of its account already booked as a transfer the same
    way since the board decided, that no other approved transfer took."""
    from ledger.books.models import CategoryKind, GLEntry

    way = {"amount_cents__lt": 0} if x.amount_cents < 0 else {"amount_cents__gt": 0}
    return list(
        GLEntry.objects.filter(
            category__kind=CategoryKind.TRANSFER,
            transaction__connection_id=x.connection_id,
            posted_on__gte=x.expected_on - datetime.timedelta(days=MATCH_DAYS_BEFORE),
            reverses__isnull=True,
            reversed_by__isnull=True,
            **way,
        )
        .exclude(pk__in=ExpectedTransferMatch.objects.values("gl_entry"))
        .select_related("transaction")
        .order_by("posted_on", "id")
    )


def _match(x: ExpectedTransferLine, entry, *, actor=SYSTEM, request=None) -> ExpectedTransferMatch:
    match = ExpectedTransferMatch.objects.create(
        expected=x, transaction=entry.transaction, gl_entry=entry, matched_by=_user(actor)
    )
    record_event(
        "year_end.transfer_matched",
        actor=_user(actor),
        request=request,
        target=match,
        metadata={
            "sweep_id": x.sweep_id,
            "line_id": entry.transaction_id,
            "expected_id": x.pk,
        },
    )
    return match


def match_expected_transfers() -> int:
    """Match each expected transfer line with the bank line of exactly what it
    still waits for on its account: one somebody already booked as a transfer,
    whenever it was made, else one nobody handled, dated from a few days before
    to a month after, which is coded as a transfer between the association's
    accounts. The closest date first; nothing else is touched."""
    from ledger.books import coding
    from ledger.books.models import GLCategory

    expected = open_expected()
    if not expected:
        return 0
    category = GLCategory.objects.filter(key="transfer", active=True).first()
    done = 0
    for x in expected:

        def near(day, x=x):
            return abs((day - x.expected_on).days)

        taken_back = set(x.matches.values_list("transaction_id", flat=True))
        booked = [g for g in booked_transfers(x) if g.amount_cents == x.left_cents]
        lines = []
        if not booked and category is not None:
            lines = [
                line
                for line in coding.unhandled_lines(
                    since=x.expected_on - datetime.timedelta(days=MATCH_DAYS_BEFORE),
                    through=x.expected_on + datetime.timedelta(days=MATCH_DAYS_AFTER),
                    connection_ids={x.connection_id},
                )
                # A line somebody took back from this transfer waits for a person.
                if line.amount_cents == x.left_cents and line.pk not in taken_back
            ]
        if not booked and not lines:
            continue
        try:
            with transaction.atomic():
                (now,) = _waiting(x.pk)  # the board may have settled it meanwhile
                if now.left_cents != x.left_cents:
                    continue
                if booked:
                    entry = min(booked, key=lambda g: (near(g.posted_on), g.pk))
                else:
                    entry = coding.code_line(
                        min(lines, key=lambda t: (near(t.posted_on), t.pk)),
                        category,
                        actor=SYSTEM,
                        automatic=f"year-end sweep {x.sweep_id}",
                        memo=f"Transfer to reserve under {_ref(x.sweep.resolution)}",
                    )
                _match(x, entry)
        except (ValueError, IntegrityError):
            continue
        done += 1
    return done


ALREADY_SETTLED = "That transfer isn't waiting anymore."


def _waiting(expected_id, sweep_id=None) -> list[ExpectedTransferLine]:
    """The open expected line, or the open ones of a sweep, under the books' lock."""
    from ledger import reserve_due

    reserve_due._lock()
    found = [x for x in open_expected() if expected_id == x.pk or sweep_id == x.sweep_id]
    if not found:
        raise YearEndError(ALREADY_SETTLED)
    return found


def choose_lines(expected_id: int, entry_ids, *, actor, request=None) -> int:
    """A board member says which booked transfers were the approved one: made in
    parts, or for another amount. What is left of it stays on its way."""
    require(actor, "reserves.manage")
    if actor is SYSTEM:
        raise YearEndError("A board member chooses the bank lines.")
    wanted = {int(pk) for pk in entry_ids if str(pk).isdigit()}
    if not wanted:
        raise YearEndError("Check the bank lines that were this transfer.")
    with transaction.atomic():
        (x,) = _waiting(expected_id)
        entries = [g for g in booked_transfers(x) if g.pk in wanted]
        if len(entries) != len(wanted):
            raise YearEndError("One of those bank lines changed meanwhile. Choose them again.")
        for g in entries:
            _match(x, g, actor=actor, request=request)
    return len(entries)


def close_transfer(sweep_id: int, *, reason: str, actor, request=None) -> int:
    """A board member says nothing more comes for an approved transfer: what
    has not arrived stays where it is and no figure counts it as on its way.
    A later sweep works on the money there is then."""
    require(actor, "reserves.manage")
    if actor is SYSTEM:
        raise YearEndError("A board member closes the transfer.")
    reason = " ".join((reason or "").split())[:300]
    if not reason:
        raise YearEndError("Say why nothing more comes for this transfer.")
    with transaction.atomic():
        lines = _waiting(None, sweep_id)
        for x in lines:
            row = ExpectedTransferClose.objects.create(
                expected=x, reason=reason, closed_by=_user(actor)
            )
            record_event(
                "year_end.transfer_closed",
                actor=_user(actor),
                request=request,
                target=row,
                metadata={
                    "sweep_id": sweep_id,
                    "expected_id": x.pk,
                    "left_cents": x.left_cents,
                },
            )
    return len(lines)


def board_items(user) -> list:
    """My items: an approved transfer the bank has not shown in full after a month."""
    from django.urls import reverse

    from core import features
    from core.my_items import Item
    from core.policy import can

    if not can(user, "reserves.manage") or not features.enabled("reserves"):
        return []
    late = timezone.localdate() - datetime.timedelta(days=MATCH_DAYS_AFTER)
    sweeps = {}
    for x in open_expected():
        if x.expected_on < late:
            sweeps.setdefault(x.sweep_id, x)
    link = reverse("reserve_plan") + "#transfers-waiting"
    return [
        Item(
            "Finance overview",
            f"Check the transfer of {format_cents(x.sweep.amount_cents)} to the reserve",
            f"The board approved it on {x.expected_on:%B %-d, %Y} and the portal hasn't found all "
            "of it in the bank lines. Say which lines it was, or that it wasn't made: until then "
            "the reserve looks fuller than it is.",
            link,
            "warning",
            action_label="Check the transfer",
            action_url=link,
        )
        for x in sweeps.values()
    ]


# --- The daily run --------------------------------------------------------------------------


def run(today: datetime.date | None = None) -> dict:
    """Daily (``ledger.tasks.reserve_year_end``): from the sweep month, once
    the month before is closed, propose the November sweep and owner credit
    (once per fiscal year), and match expected transfer lines."""
    from ledger import reserve_due

    out = {"matched": match_expected_transfers(), "sweep": 0, "credit": 0, "excess": 0}
    if not features.enabled("reserves"):
        return out
    out.update(reserve_due.sync(today))
    today = today or timezone.localdate()
    fy = current_year(today)
    if not sweep_ready(fy, today):
        return out
    # Once per sweep month: a restatement earlier in the year does not stand
    # in for November's (0.111.0).
    last = latest(YearEndStep.SWEEP, fy)
    if last is not None and timezone.localtime(last.created_at).date() >= sweep_date(fy):
        return out
    prop = propose_sweep(fy)
    if prop is not None:
        out["sweep"] = 1
        out["credit"] = 1 if prop.credit_cents else 0
    return out


# --- What the agenda shows -------------------------------------------------------------------


def working_text(prop: YearEndProposal) -> str:
    lines = []
    for label, value in prop.working or []:
        shown = format_cents(value) if isinstance(value, int) else str(value)
        lines.append(f"{label}: {shown}" if shown else str(label))
    return "\n".join(lines)


def title(prop: YearEndProposal) -> str:
    if prop.step == YearEndStep.MINIMUM:
        words = (
            f"Set the reserve target for FY{prop.fiscal_year + 1} at "
            f"{format_cents(prop.amount_cents)}"
        )
        if prop.operating_minimum_cents is not None:
            words += f" and the operating minimum at {format_cents(prop.operating_minimum_cents)}"
        if prop.effective_on is not None:
            words += ", in force at once"
        return words
    if prop.step == YearEndStep.SWEEP:
        parts = []
        if prop.amount_cents:
            parts.append(f"move {format_cents(prop.amount_cents)} to reserve")
        if prop.credit_cents:
            parts.append(f"credit owners {format_cents(prop.credit_cents)}")
        if prop.release_cents and not prop.credit_cents:
            parts.append(f"release {format_cents(prop.release_cents)} to operating")
        text = " and ".join(parts) or "nothing to move"
        name = "Restated sweep" if prop.restates_id else "November sweep"
        return f"{name} FY{prop.fiscal_year}: {text}"
    return f"Owner credit of reserve above the minimum (FY{prop.fiscal_year}): retired"


def motion(prop: YearEndProposal) -> str:
    if prop.step == YearEndStep.MINIMUM:
        start, _end = _bounds(prop.fiscal_year + 1)
        text = (
            f"Resolved, that the board sets the reserve target at {format_cents(prop.amount_cents)}"
        )
        if prop.operating_minimum_cents is not None:
            text += (
                " and the minimum kept in the operating account before any owner credit at "
                f"{format_cents(prop.operating_minimum_cents)}"
            )
        if prop.effective_on is not None:
            return (
                text
                + f", in force from the day it is adopted for fiscal year {prop.fiscal_year + 1}."
            )
        return text + f", in force from {start:%B %-d, %Y} for fiscal year {prop.fiscal_year + 1}."
    if prop.step == YearEndStep.SWEEP:
        parts = []
        if prop.amount_cents:
            parts.append(
                f"transfers {format_cents(prop.amount_cents)} from the operating account to the "
                "reserve account, up to the reserve target"
            )
        if prop.credit_cents:
            parts.append(
                f"credits {format_cents(prop.credit_cents)}, the operating money left above the "
                "operating minimum, to the owners in proportion to what each paid, applied to "
                "their next assessments (Declaration § 8.10); the credits post once the "
                "disbursement has the approvals it needs"
            )
        if prop.release_cents:
            parts.append(
                f"re-designates {format_cents(prop.release_cents)} of the reserve contribution in "
                "the adopted budget, which the reserve has no room for under its target, as "
                "operating money" + (", included in the owner credit" if prop.credit_cents else "")
            )
        text = (
            "Resolved, that the board "
            + "; and ".join(parts)
            + ", as worked out on the agenda item. Nothing is paid out of the reserve."
        )
        if prop.restates_id:
            restated = prop.restates
            text += (
                f" This restates the sweep adopted on {restated.outcome.applied_at:%B %-d, %Y}, "
                "which stands as adopted; this one covers only what is left since."
            )
        return text
    return RETIRED_CREDIT


def get(pk) -> YearEndProposal | None:
    return YearEndProposal.objects.filter(pk=pk).select_related("excess").first()


def pending(step: str):
    return [p for p in waiting() if p.step == step]
