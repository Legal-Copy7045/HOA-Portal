"""The year-end reserve process: three board resolutions (0.48.0; D115, D124).

After a fiscal year ends (and its last month is closed in the books), the
board decides three separate resolutions on its agenda, each its own item
(``governance.agenda.propose``), decided asynchronously by written consent
by default (the board may put any of them on a meeting instead):

1. **The new reserve minimum for the coming year**: the board sets the
   amount (``propose_minimum``, Reserve page). Adopted, it is recorded as the
   ``ReserveMinimum`` in force from the coming year's first day, under the
   resolution.
2. **The sweep from operating to reserve**: proposed by the portal with its
   working (``sweep_working``): the operating fund's cash at the year end
   (its surplus) less the operating cash floor (rule
   ``finance.operating_cash_floor_cents``; blank: next month's budgeted
   operating expenses, else a twelfth of the year's), and never more than
   the operating account holds now counting uncleared items, so the bank
   balance cannot go negative. Adopted, it records the interfund transfer
   (``ReserveSweep``) with two expected bank lines, one per account, in
   transit until the real lines arrive; ``match_expected_transfers`` codes
   them as a transfer between the association's accounts when they do.
3. **The owner credit of the reserve above the minimum**: proposed
   automatically when the reserve balance is above the minimum by more than
   rule ``reserve.excess_margin_pct`` (default 10%) and no planned outflow
   within the plan horizon (capital projects approved or planned, approved
   contracts charged to the reserve, special-assessment-funded work,
   scheduled reserve spending) would take it below the minimum after the
   credit; otherwise the item says why not and cannot be sent. Adopted, the
   credit becomes a surplus-style disbursement (D52, D67) that goes through
   the normal disbursement approvals (the amount and the security level
   decide how many): nothing is credited by the resolution itself.

Every step is audited (ids, amounts and codes only).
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
    ExpectedTransferLine,
    ExpectedTransferMatch,
    ReserveExcess,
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


def not_yet_words(step: str, fy: int) -> str:
    """For a step with no proposal yet: when it will be proposed, in words, so
    "not proposed yet" never reads as "you can do it now" (owner, 0.52.0)."""
    from ledger.models import YearEndStep

    _start, end = _bounds(fy)
    closed = year_closed(fy)
    if step == YearEndStep.MINIMUM:
        return "proposed when a board member enters the minimum below"
    if step == YearEndStep.SWEEP:
        if not closed:
            return f"proposed automatically once {end:%B %Y} is closed in the books"
        problem = sweep_working(fy).get("problem") or ""
        if problem:
            return "nothing to propose: " + problem[0].lower() + problem[1:].rstrip(".")
        return "ready: the portal proposes it at its next daily check"
    if step == YearEndStep.CREDIT:
        if not rule("reserves.year_end_credit"):
            return (
                "not proposed: owner credits of excess reserve are turned off (Community settings)"
            )
        if not closed:
            return (
                f"checked automatically once {end:%B %Y} is closed; proposed only if the reserve "
                "is above the minimum by the set margin"
            )
        return "not proposed: the reserve is not above the minimum by the set margin"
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


def _create(step, fy, amount, working, *, actor, request=None, excess=None) -> YearEndProposal:
    from governance import agenda

    with transaction.atomic():
        prop = YearEndProposal.objects.create(
            step=step,
            fiscal_year=fy,
            amount_cents=max(0, int(amount)),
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
            },
        )
        agenda.propose(SOURCE[step], prop, actor=actor, request=request)
    return prop


def propose_minimum(*, fiscal_year: int, amount_cents: int, actor, request=None):
    """The board sets the minimum reserve for the year after ``fiscal_year``
    (resolution 1); it goes on the board agenda."""
    require(actor, "reserves.manage")
    if actor is SYSTEM:
        raise YearEndError("A board member sets the amount of the new reserve minimum.")
    if amount_cents is None or int(amount_cents) < 0:
        raise YearEndError("Enter the minimum reserve balance for the coming year (0 to end it).")
    start, _end = _bounds(fiscal_year + 1)
    working = [
        [f"Minimum reserve balance for FY{fiscal_year + 1}", int(amount_cents)],
        ["In force from", start.isoformat()],
    ]
    from ledger import reserve_minimum

    now = reserve_minimum.current()
    if now is not None:
        working.insert(0, ["Minimum in force now", now.amount_cents])
    return _create(
        YearEndStep.MINIMUM, fiscal_year, amount_cents, working, actor=actor, request=request
    )


# --- The operating cash floor and the sweep ---------------------------------------------------


def operating_floor(fy: int) -> tuple[int, str]:
    """(floor, how it was set) for the sweep at the end of ``fy``."""
    from ledger import budget_versions
    from ledger.models import Budget, BudgetStatus

    value = rule("finance.operating_cash_floor_cents")
    if value is not None:
        return int(value), "the board's operating cash floor"
    start, _end = _bounds(fy + 1)
    (month,) = budget_versions.monthly_operating_expense([start])
    if month:
        return month, f"{start:%B %Y}'s budgeted operating expenses"
    for year in (fy + 1, fy):
        budget = Budget.objects.filter(fiscal_year=year, status=BudgetStatus.ADOPTED).first()
        if budget is not None:
            annual = budget_versions.summary(budget)["expense_total"]
            return annual // 12, f"a twelfth of FY{year}'s budgeted operating expenses"
    return 0, "no adopted budget (no floor)"


def _account(fund: str):
    from ledger.books.models import BankAccountSetup

    rows = list(
        BankAccountSetup.objects.filter(fund=fund)
        .select_related("connection")
        .order_by("-is_primary", "id")
    )
    return rows[0] if rows else None


def _in_transit_out(connection_id: int) -> int:
    return sum(
        -x.amount_cents
        for x in ExpectedTransferLine.objects.filter(
            connection_id=connection_id, amount_cents__lt=0, match__isnull=True
        )
    )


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


def sweep_working(fy: int) -> dict:
    """The sweep the portal proposes for the end of ``fy`` with its working."""
    from ledger.books import close

    _start, end = _bounds(fy)
    with system_access("year end: operating surplus"):
        pos = close.fund_positions(end).get("operating") if close.books_in_use() else None
    if pos is None:
        return {"amount": 0, "working": [], "problem": "The books are not set up."}
    surplus = pos["cash"]
    floor, how = operating_floor(fy)
    available, rows = operating_available()
    amount = max(0, surplus - floor)
    working = [
        [f"Operating cash at the end of FY{fy}", surplus],
        [f"Less the operating cash floor ({how})", -floor],
        ["Surplus above the floor", surplus - floor],
        *rows,
    ]
    problem = ""
    if available is None:
        problem = "No operating bank account is in the books."
        amount = 0
    elif amount > available:
        working.append(["Limited to what the operating account holds now", available])
        amount = max(0, available)
    working.append(["Transfer to reserve", amount])
    if not problem and amount <= 0:
        problem = "Nothing is above the operating cash floor."
    return {"amount": amount, "working": working, "problem": problem}


def propose_sweep(fy: int, *, actor=SYSTEM, request=None) -> YearEndProposal | None:
    if actor is not SYSTEM:
        require(actor, "reserves.manage")
    w = sweep_working(fy)
    if w["problem"]:
        if actor is not SYSTEM:
            raise YearEndError(w["problem"])
        return None
    return _create(YearEndStep.SWEEP, fy, w["amount"], w["working"], actor=actor, request=request)


def sweep_blocked(prop: YearEndProposal) -> str:
    available, _rows = operating_available()
    if available is None:
        return "No operating bank account is in the books."
    if prop.amount_cents > available:
        return (
            f"The operating account holds {format_cents(available)} now counting uncleared "
            f"items, less than the {format_cents(prop.amount_cents)} proposed: propose the "
            "sweep again."
        )
    if _account("reserve") is None:
        return "No reserve bank account is in the books."
    return ""


# --- The owner credit ------------------------------------------------------------------------


def planned_outflows(horizon_years: int, today: datetime.date | None = None) -> list[dict]:
    """Money planned to leave the reserve within the horizon, apart from the
    reserve plan's own scheduled spending: capital projects approved or
    planned (reserve, mixed or special-assessment funding, not already a
    plan component), and active contracts charged to the reserve category."""
    from ledger.budget_prep import RESERVE_CODE
    from operations.models import Contract
    from operations.models_options import CapitalProject, Funding, ProjectState

    today = today or timezone.localdate()
    out = []
    for p in CapitalProject.objects.filter(
        state__in=[ProjectState.PLANNED, ProjectState.APPROVED, ProjectState.IN_PROGRESS],
        funding__in=[Funding.RESERVE, Funding.MIXED, Funding.SPECIAL],
        reserve_component__isnull=True,
    ):
        what = (
            "special-assessment-funded work"
            if p.funding == Funding.SPECIAL
            else "capital project " + p.get_state_display().lower()
        )
        out.append({"what": f"{p.title} ({what})", "cents": p.budget_cents, "year_index": 0})
    for c in Contract.objects.filter(state="active", category__code=RESERVE_CODE):
        if c.ends_on is not None and c.ends_on < today:
            continue
        per_year = {"monthly": 12, "quarterly": 4, "yearly": 1, "annual": 1}.get(c.schedule, 1)
        for i in range(horizon_years):
            out.append(
                {
                    "what": f"Contract: {c.title}",
                    "cents": c.amount_cap_cents * per_year,
                    "year_index": i,
                }
            )
    return out


def credit_check(excess: ReserveExcess) -> dict:
    """Whether the year's reserve above the minimum may be credited now:
    {"ok", "reason", "working"}."""
    from ledger import reserve_minimum, reserve_plan, reserves

    minimum = excess.minimum_cents
    margin = int(rule("reserve.excess_margin_pct") or 0)
    cents, _source, _as_of = reserve_minimum.balance()
    threshold = minimum * (100 + margin) // 100
    working = [
        ["Reserve balance now", cents],
        ["Minimum in force", minimum],
        [f"Minimum plus the {margin}% margin", threshold],
        [f"Above the minimum at the end of FY{excess.fiscal_year}", excess.excess_cents],
    ]
    if excess.excess_cents <= 0:
        return {"ok": False, "reason": "Nothing was above the minimum.", "working": working}
    if cents <= threshold:
        return {
            "ok": False,
            "reason": f"The reserve ({format_cents(cents)}) is not above the minimum plus the "
            f"{margin}% margin ({format_cents(threshold)}).",
            "working": working,
        }
    credit = min(excess.excess_cents, cents - minimum)
    inputs, _balance = reserve_plan.current_inputs()
    horizon = inputs.horizon_years
    from dataclasses import replace

    rows = reserves.project(replace(inputs, starting_balance_cents=cents - credit))
    extra = planned_outflows(horizon)
    taken = 0
    for row in rows:
        taken += sum(o["cents"] for o in extra if o["year_index"] == row.index)
        end = row.end_cents - taken
        if end < minimum:
            named = [n for n, _c in row.items] + [
                o["what"] for o in extra if o["year_index"] <= row.index
            ]
            reason = (
                f"After a credit of {format_cents(credit)} the reserve would fall to "
                f"{format_cents(end)} in {row.year}, below the minimum of "
                f"{format_cents(minimum)}"
            )
            if named:
                reason += " (planned: " + "; ".join(named[:5]) + ")"
            working.append([f"Projected reserve in {row.year} after the credit", end])
            return {"ok": False, "reason": reason + ".", "working": working}
    working.append(["Credit to owners", credit])
    working.append(
        [f"Lowest projected reserve within {horizon} years stays at or above the minimum", ""]
    )
    return {"ok": True, "reason": "", "working": working, "amount": credit}


def propose_credit(excess: ReserveExcess, *, actor=SYSTEM, request=None) -> YearEndProposal:
    """Resolution 3 on the agenda: the credit when it qualifies, else the
    item that says why not (it cannot be sent until it qualifies)."""
    check = credit_check(excess)
    amount = check.get("amount", 0) if check["ok"] else 0
    return _create(
        YearEndStep.CREDIT,
        excess.fiscal_year,
        amount,
        check["working"],
        actor=actor,
        request=request,
        excess=excess,
    )


def credit_blocked(prop: YearEndProposal) -> str:
    if prop.excess is None:
        return "No year-end reserve figure was recorded."
    check = credit_check(prop.excess)
    if not check["ok"]:
        return "Not proposed: " + check["reason"]
    if prop.amount_cents <= 0 or check.get("amount", 0) < prop.amount_cents:
        return "The reserve changed since: the credit is proposed again with the new amount."
    return ""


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
        },
    )
    return row


def _ref(resolution) -> str:
    return f"Resolution {resolution.number}" if resolution else "Board decision (agenda)"


def apply_minimum(prop, resolution, actor, request) -> str:
    from ledger import reserve_minimum

    start, _end = _bounds(prop.fiscal_year + 1)
    row = reserve_minimum.adopt(
        amount_cents=prop.amount_cents,
        resolution=resolution,
        resolution_ref="" if resolution else _ref(None),
        effective_on=start,
        actor=actor,
        request=request,
    )
    _outcome(prop, resolution, actor, request, minimum=row)
    return f"Reserve minimum of {format_cents(prop.amount_cents)} from {start:%B %-d, %Y}"


def apply_sweep(prop, resolution, actor, request) -> str:
    from ledger.books.models import Fund

    reason = sweep_blocked(prop)
    if reason:
        raise YearEndError(reason)
    operating, reserve = _account(Fund.OPERATING), _account(Fund.RESERVE)
    today = timezone.localdate()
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
    _outcome(prop, resolution, actor, request, sweep=sweep)
    return (
        f"Transfer of {format_cents(prop.amount_cents)} to reserve recorded; in transit until "
        "the bank lines arrive"
    )


def apply_credit(prop, resolution, actor, request) -> str:
    from ledger import reserve_minimum

    reason = credit_blocked(prop)
    if reason:
        raise YearEndError(reason)
    row = reserve_minimum.propose(
        prop.excess,
        actor=actor,
        request=request,
        resolution=resolution,
        amount_cents=prop.amount_cents,
    )
    _outcome(prop, resolution, actor, request, credit=row)
    return (
        f"Credit of {format_cents(prop.amount_cents)} proposed as disbursement {row.batch_id}: "
        "it posts once its approvals are given"
    )


# --- Expected transfer lines ----------------------------------------------------------------


def open_expected(connection_id: int | None = None):
    qs = ExpectedTransferLine.objects.filter(match__isnull=True).select_related("sweep")
    if connection_id is not None:
        qs = qs.filter(connection_id=connection_id)
    return list(qs.order_by("expected_on", "id"))


def match_expected_transfers() -> int:
    """Code each real bank line that an expected transfer line is waiting
    for (same account, the exact amount, dated from a few days before to a
    month after) as a transfer between the association's accounts. One line
    per expected line, the closest date first; nothing else is touched."""
    from ledger.books import coding
    from ledger.books.models import GLCategory

    expected = open_expected()
    if not expected:
        return 0
    category = GLCategory.objects.filter(key="transfer", active=True).first()
    if category is None:
        return 0
    done = 0
    for x in expected:
        lines = [
            line
            for line in coding.unhandled_lines(
                since=x.expected_on - datetime.timedelta(days=MATCH_DAYS_BEFORE),
                through=x.expected_on + datetime.timedelta(days=MATCH_DAYS_AFTER),
                connection_ids={x.connection_id},
            )
            if line.amount_cents == x.amount_cents
        ]
        if not lines:
            continue
        line = min(lines, key=lambda t: (abs((t.posted_on - x.expected_on).days), t.pk))
        try:
            with transaction.atomic():
                entry = coding.code_line(
                    line,
                    category,
                    actor=SYSTEM,
                    automatic=f"year-end sweep {x.sweep_id}",
                    memo=f"Transfer to reserve under {_ref(x.sweep.resolution)}",
                )
                match = ExpectedTransferMatch.objects.create(
                    expected=x, transaction=line, gl_entry=entry
                )
        except (ValueError, IntegrityError):
            continue
        record_event(
            "year_end.transfer_matched",
            target=match,
            metadata={"sweep_id": x.sweep_id, "line_id": line.pk, "expected_id": x.pk},
        )
        done += 1
    return done


# --- The daily run --------------------------------------------------------------------------


def run(today: datetime.date | None = None) -> dict:
    """Daily (``ledger.tasks.reserve_year_end``): once the ended year is
    closed, record its reserve figure, propose the sweep and the credit
    (each once per year), and match expected transfer lines."""
    from ledger import reserve_minimum

    out = {"matched": match_expected_transfers(), "sweep": 0, "credit": 0, "excess": 0}
    if not features.enabled("reserves"):
        return out
    excess = reserve_minimum.find_year_end(today)
    out["excess"] = 1 if excess else 0
    fy = ended_year(today)
    if not year_closed(fy):
        return out
    if latest(YearEndStep.SWEEP, fy) is None and propose_sweep(fy) is not None:
        out["sweep"] = 1
    row = ReserveExcess.objects.filter(fiscal_year=fy).first()
    if (
        row is not None
        and row.excess_cents > 0
        and rule("reserves.year_end_credit")
        and latest(YearEndStep.CREDIT, fy) is None
        and not hasattr(row, "proposal")
    ):
        propose_credit(row)
        out["credit"] = 1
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
        return (
            f"Set the reserve minimum for FY{prop.fiscal_year + 1} at "
            f"{format_cents(prop.amount_cents)}"
        )
    if prop.step == YearEndStep.SWEEP:
        return (
            f"Transfer {format_cents(prop.amount_cents)} of the FY{prop.fiscal_year} operating "
            "surplus to reserve"
        )
    if prop.amount_cents:
        return (
            f"Credit owners {format_cents(prop.amount_cents)} of reserve above the minimum "
            f"(FY{prop.fiscal_year})"
        )
    return f"Owner credit of reserve above the minimum (FY{prop.fiscal_year}): not proposed"


def motion(prop: YearEndProposal) -> str:
    if prop.step == YearEndStep.MINIMUM:
        start, _end = _bounds(prop.fiscal_year + 1)
        return (
            f"Resolved, that the board sets the minimum reserve balance the association holds "
            f"at {format_cents(prop.amount_cents)}, in force from {start:%B %-d, %Y} for fiscal "
            f"year {prop.fiscal_year + 1}."
        )
    if prop.step == YearEndStep.SWEEP:
        return (
            f"Resolved, that the board transfers {format_cents(prop.amount_cents)} from the "
            "operating account to the reserve account: the operating surplus at the end of "
            f"fiscal year {prop.fiscal_year} above the operating cash floor, as worked out on "
            "the agenda item."
        )
    return (
        f"Resolved, that the board credits {format_cents(prop.amount_cents)}, the reserve above "
        f"the board's minimum at the end of fiscal year {prop.fiscal_year}, to the homes' "
        "accounts, split by the community's surplus rule; the credits post once the "
        "disbursement has the approvals it needs."
    )


def get(pk) -> YearEndProposal | None:
    return YearEndProposal.objects.filter(pk=pk).select_related("excess").first()


def pending(step: str):
    return [p for p in waiting() if p.step == step]
