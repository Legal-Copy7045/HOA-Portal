"""Budget preparation (D78): "Start next year's budget".

What already existed and is reused, not duplicated: budgets with income and
expense lines and their budget-versus-actual report, the proposed and
adopted owner notices with paper copies, adoption (ledger/services.py), and
the adopted reserve plan (ledger/reserve_plan.py). What this adds:

* ``prepare_next``: a draft budget for the next fiscal year, pre-filled from
  this year's lines and actuals by expense category (approved and paid
  invoices dated in the fiscal year, the same source as the budget report):
  each line from this year's budget, its actual, or the higher of the two,
  plus an optional increase (whole hundredths of a percent, rounded half
  up to the cent). Expense categories spent in this year without a line get
  one. The reserve contribution line comes from the adopted reserve plan
  when there is one. Other income lines are carried over; the {term} income
  line is the per-home amount below times the homes and twelve months.
* ``per_home``: the monthly {term} per home: the net need (expenses less
  other income) divided by the homes (equal per lot, the Declaration's
  allocation, 68 Pa.C.S. § 5314) and by twelve, rounded up to a multiple of
  rule ``budget.assessment_rounding_cents`` (with its citation), and the
  change from today's monthly {term} (``ledger.dues.current_amount``, D149).
* ``comparison``: this year's budget, this year's actuals and next year's
  draft side by side, by line.

Integer cents throughout (CLAUDE.md rule 7).
"""

from __future__ import annotations

from django.db import transaction

import ledger.chart_audit
import ledger.finance_gaps_audit  # noqa: F401  (registers the audit actions)
from audit.services import record_event
from community.models import Lot
from community.rules import rule_with_citation
from community.terms import term_text
from core.policy import require
from core.scoping import system_access
from ledger import services
from ledger.models import Budget, BudgetLine, IncomeSource, LedgerEntry, LineKind

BASES = {
    "budget": "This year's budget",
    "actual": "This year's actual spending",
    "higher": "The higher of the two",
}
ROUNDING_RULE = "budget.assessment_rounding_cents"
RESERVE_CODE = "RESERVE"
RESERVE_NAME = "Reserve contribution"
MAX_INCREASE_BP = 5000  # 50%: anything above is a typing mistake


class BudgetPrepError(ValueError):
    """A step the service refuses (shown on the page)."""


def grow(cents: int, increase_bp: int) -> int:
    """``cents`` increased by ``increase_bp`` hundredths of a percent, to the
    nearest cent (half up)."""
    return (cents * (10_000 + increase_bp) + 5_000) // 10_000


def _fiscal_range(year: int):
    months = services.fiscal_months(year)
    return months


def expense_actuals(fiscal_year: int) -> dict[int, int]:
    """Expense category id -> approved or paid invoices dated in the fiscal year."""
    from operations.models import Invoice

    totals: dict[int, int] = {}
    for year, month in _fiscal_range(fiscal_year):
        for cat_id, cents in Invoice.objects.filter(
            state__in=["approved", "paid"], invoice_date__year=year, invoice_date__month=month
        ).values_list("category_id", "amount_cents"):
            totals[cat_id] = totals.get(cat_id, 0) + cents
    return totals


def income_actuals(fiscal_year: int, present=None) -> dict[str, int]:
    """Each income source's owner charges in the fiscal year (before the
    books: ``services.income_entries``). ``present``: the sources the budget
    has lines for; a fee with no line of its own counts in Other income."""
    present = set(IncomeSource.values if present is None else present)
    sources = [
        IncomeSource.ASSESSMENTS,
        IncomeSource.RESALE_FEES,
        IncomeSource.OTHER,
        *(s for s in services.FEE_ENTRY_SOURCES if s in present),
    ]
    out = dict.fromkeys(sources, 0)
    with system_access("budget preparation income"):
        for year, month in _fiscal_range(fiscal_year):
            for source in sources:
                out[source] += sum(
                    LedgerEntry.objects.filter(
                        services.income_entries(source, present),
                        posted_on__year=year,
                        posted_on__month=month,
                        reversed_by__isnull=True,
                    ).values_list("amount_cents", flat=True)
                )
    return out


def homes() -> int:
    return Lot.objects.unscoped("budget homes").count()


def paying_homes(budget: Budget | None) -> int:
    """The homes expected to pay the {term} (owner 2026-12-15): the budget's
    own figure when the board set one, else every home."""
    if budget is not None and budget.paying_homes:
        return budget.paying_homes
    return homes()


def reserve_contribution() -> tuple[int | None, object]:
    """(annual contribution of the latest adopted reserve plan, snapshot)."""
    from ledger import reserve_plan

    snapshot = reserve_plan.latest_snapshot()
    if snapshot is None:
        return None, None
    return snapshot.annual_contribution_cents, snapshot


def _pick(budget_cents: int, actual_cents: int, basis: str) -> int:
    if basis == "actual":
        return actual_cents
    if basis == "higher":
        return max(budget_cents, actual_cents)
    return budget_cents


def offsets_assessment(line) -> bool:
    """An income line that lowers what the {term} must raise: income other
    than the {term} itself and other than reserve-bound capital
    contributions, which always go to the reserve fund (D-CAPRES)."""
    return line.kind == LineKind.INCOME and line.income_source not in (
        IncomeSource.ASSESSMENTS,
        IncomeSource.CAPITAL,
    )


def per_home(
    budget: Budget | None,
    *,
    lines=None,
    keep: bool | None = None,
    proposed: int | None = None,
) -> dict:
    """The monthly {term} per home this budget needs, and the amount adopting
    it charges.

    On a draft the reserve contribution is the rest of the {term} (owner
    2026-12-15: one reserve contribution line), so it never sets the amount:
    the need is operating expenses less the income that lowers the {term}.
    The amount is the board's proposed amount (``Budget.proposed_monthly_cents``,
    "Propose assessment amount", owner 2026-12-15; ``proposed`` overrides it),
    never below the need; with none proposed, today's amount when the draft's
    "keep today's amount" default applies (owner 2026-12-12; ``keep``
    overrides it), else the need rounded up. An adopted budget's lines are
    the amount."""
    from ledger.budget_versions import is_rest_line

    lines = list(budget.lines.all()) if lines is None else lines
    draft = budget is None or budget.status == "draft"
    if draft:
        lines = [line for line in lines if not is_rest_line(line)]
    expense = sum(line.annual_cents for line in lines if line.kind == LineKind.EXPENSE)
    other = sum(line.annual_cents for line in lines if offsets_assessment(line))
    count = paying_homes(budget)
    need = max(expense - other, 0)
    step, citation = rule_with_citation(ROUNDING_RULE)
    step = max(int(step or 1), 1)
    exact = -(-need // (count * 12)) if count else 0  # ceiling, whole cents
    needed = -(-exact // step) * step
    # Today's amount, the one in effect this month (D149).
    from ledger.dues import current_amount

    current = current_amount()
    if proposed is None and budget is not None and budget.proposed_monthly_cents is not None:
        if draft:
            proposed = budget.proposed_monthly_cents
        elif (
            count
            and sum(
                line.annual_cents
                for line in lines
                if line.kind == LineKind.INCOME and line.income_source == IncomeSource.ASSESSMENTS
            )
            == budget.proposed_monthly_cents * count * 12
        ):
            # Adopted on the proposed amount: its lines collect exactly that
            # (no rounding step applies to an amount the board proposed).
            proposed = needed = budget.proposed_monthly_cents
    if keep is None:
        keep = budget is not None and draft and budget.keep_current_assessment
    # A draft with nothing to pay for yet (no need) has nothing to keep.
    can_keep = bool(current and count and need and needed < current)
    short = bool(proposed is not None and count and proposed < needed)
    if proposed is not None and count:
        monthly = max(proposed, needed)
    else:
        monthly = current if keep and can_keep else needed
    # Today's amount kept above the need (the difference goes to the reserve).
    kept = bool(can_keep and monthly == current)
    change = monthly - current if current is not None else None
    return {
        "expense_cents": expense,
        "other_income_cents": other,
        "need_cents": need,
        "homes": count,
        "all_homes": homes(),
        "exact_cents": exact,
        "needed_monthly_cents": needed,
        "monthly_cents": monthly,
        "kept": kept,
        "can_keep": can_keep,
        # The board's proposed amount (None: the default above), and whether
        # it is below what the operating costs need (the need is used).
        "proposed_cents": proposed,
        "proposal_short": short,
        "rounding_cents": step,
        "citation": citation,
        "annual_total_cents": monthly * count * 12,
        "current_cents": current,
        "change_cents": change,
        # Basis points of the change, for "+4.2%" (None without a current amount).
        "change_bp": (change * 10_000 // current) if current else None,
    }


def assessment_split(budget: Budget | None, *, lines=None, keep: bool | None = None) -> dict:
    """Where each home's monthly {term} goes (owner 2026-12-12: "very
    transparent to the homeowners where the money is going ... and
    accurate"): the one source for the budget page, the board pack, the
    owners' budget page and the budget notices, so they always agree with
    what adoption schedules (``per_home``, ``ledger.dues.budget_amount``).

    The monthly amount per home is split in two that add up to it exactly:

    * ``operating_month_cents``: operating expenses less the income that
      lowers the {term} (``offsets_assessment``: fees, interest; never
      reserve-bound capital contributions), per home per month, rounded UP to
      the cent, so the running costs are always covered;
    * ``reserve_month_cents``: the rest of the amount, the reserve
      contribution: everything above the operating costs (one line, owner
      2026-12-15).

    The year's figures add up the same way: ``operating_year_cents`` is the
    budget's own operating need and ``reserve_year_cents`` the rest of what
    the amount collects, which is the budget's reserve contribution once the
    draft balances to zero (``budget_versions.sync_assessment``).
    ``capital_cents`` is the budget's capital contributions income (always
    the reserve fund's, D-CAPRES: shown apart, it lowers nothing).
    ``reserve_plan_cents`` is the adopted reserve plan's suggested
    contribution (None without one) and
    ``reserve_short_cents`` how far this budget's reserve contribution is
    below it. ``unassigned_cents`` is the operating income less expenses
    less the reserve contribution (0 when it balances, D115) and
    ``needs_sync`` whether the assessment line is not yet what the amount
    collects."""
    from ledger import budget_versions
    from ledger.models import LineRole

    lines = list(budget.lines.all()) if lines is None else list(lines)
    figures = per_home(budget, lines=lines, keep=keep)
    capital = sum(
        line.annual_cents
        for line in lines
        if line.kind == LineKind.INCOME and line.income_source == IncomeSource.CAPITAL
    )
    operating = sum(
        line.annual_cents
        for line in lines
        if line.kind == LineKind.EXPENSE and line.role != LineRole.RESERVE_CONTRIBUTION
    )
    other = figures["other_income_cents"]
    count = figures["homes"]
    monthly = figures["monthly_cents"]
    months = count * 12
    operating_need = max(operating - other, 0)
    operating_month = min(-(-operating_need // months), monthly) if months else 0
    reserve_month = monthly - operating_month
    collected = monthly * months
    operating_year = min(operating_need, collected)
    reserve_year = collected - operating_year
    from ledger import reserve_plan

    plan_cents = None
    snapshot = reserve_plan.latest_snapshot()
    if snapshot is not None:
        plan_cents = snapshot.needed_contribution_cents
    return {
        **figures,
        "operating_expense_cents": operating,
        "operating_net_cents": operating - other,
        "kept_year_cents": collected - figures["need_cents"] if figures["kept"] else 0,
        "capital_cents": capital,
        "operating_month_cents": operating_month,
        "reserve_month_cents": reserve_month,
        "operating_year_cents": operating_year,
        "reserve_year_cents": reserve_year,
        "monthly_year_cents": collected,
        "reserve_plan": snapshot,
        "reserve_plan_cents": plan_cents,
        "reserve_plan_month_cents": (plan_cents // months)
        if plan_cents is not None and months
        else None,
        "reserve_short_cents": max(plan_cents - reserve_year, 0) if plan_cents is not None else 0,
        "unassigned_cents": budget_versions.summary(budget, lines)["net_total"] if lines else 0,
        "needs_sync": budget is not None
        and budget.status == "draft"
        and bool(months)
        and budget_versions.needs_sync(budget, lines=lines),
    }


SPENDING_WARN_PERCENT = 80  # budgeted operating spending under this share of last year's: warn


def spending_check(budget: Budget, split: dict | None = None) -> dict | None:
    """A draft whose operating expenses are well below the last full year's
    actual operating spending (owner 2026-12-12: a $6,184 draft against
    about $16,600 spent): lines are probably missing. The latest complete
    fiscal year before the budget's with actuals (the portal's books, the
    imported history before go-live: ``insights.budget_progress``); None when
    there is none or the draft is within ``SPENDING_WARN_PERCENT``."""
    from ledger import insights

    if budget.status != "draft":
        return None
    split = split or assessment_split(budget)
    for year in (budget.fiscal_year - 1, budget.fiscal_year - 2):
        progress = insights.budget_progress(year)
        if not progress.get("full_year"):
            continue
        actual = progress["totals"]["expense"]["actual"]
        if actual <= 0:
            continue
        budgeted = split["operating_expense_cents"]
        if budgeted * 100 >= actual * SPENDING_WARN_PERCENT:
            return None
        return {"year": year, "actual_cents": actual, "budgeted_cents": budgeted}
    return None


def _reserve_proposal(plan: list[dict], figures: dict) -> int | None:
    """A new draft's proposed monthly amount (owner 2026-12-15): when it
    starts with a reserve contribution (the reserve plan's, or the historic
    budget's transfer), the amount that covers the costs and that
    contribution, if today's amount does not already; else None (today's
    amount, or the need). The reserve contribution itself is then the rest
    of the amount, one line (``budget_versions.sync_assessment``)."""
    from ledger.dues import current_amount

    if not any(p.get("role") and p["annual_cents"] > 0 for p in plan):
        return None
    amount = figures["monthly_cents"]
    current = current_amount()
    if not amount or (current is not None and amount <= current):
        return None
    return amount


def prepare_next(
    source: Budget,
    *,
    basis: str = "budget",
    increase_bp: int = 0,
    include_reserve: bool = True,
    actor,
    request=None,
) -> Budget:
    """A draft budget for the year after ``source``, pre-filled (see module)."""
    from operations.models import ExpenseCategory

    require(actor, "budget.manage")
    if basis not in BASES:
        raise BudgetPrepError("Choose what to start from.")
    if not isinstance(increase_bp, int) or not 0 <= increase_bp <= MAX_INCREASE_BP:
        raise BudgetPrepError("The increase is 0 to 50%.")
    year = source.fiscal_year + 1
    if Budget.objects.filter(fiscal_year=year).exists():
        raise BudgetPrepError(f"FY{year} already has a budget.")
    actuals = expense_actuals(source.fiscal_year)
    income = income_actuals(
        source.fiscal_year,
        {x.income_source for x in source.lines.all() if x.kind == LineKind.INCOME},
    )
    reserve_cents, _snapshot = reserve_contribution() if include_reserve else (None, None)
    # The reserve contribution is a transfer between the funds (3900), never
    # an expense line (owner 2026-12-16): before 0.121 it was carried by an
    # expense line coded RESERVE, which older budgets still name.
    legacy = ExpenseCategory.objects.filter(code=RESERVE_CODE).first()
    plan: list[dict] = []
    seen: set[int] = set()
    for line in source.lines.select_related("category").order_by("kind", "name"):
        if line.kind == LineKind.EXPENSE and line.role:
            # The Balance-to-Zero reserve contribution (no category, D115;
            # 0.48.0 BUG-002): the reserve plan's figure replaces it below, or
            # it is carried as it is, with its role.
            if reserve_cents is None:
                plan.append(
                    {
                        "kind": LineKind.EXPENSE,
                        "name": line.name,
                        "category": None,
                        "annual_cents": line.annual_cents,
                        "role": line.role,
                    }
                )
            continue
        if line.kind == LineKind.EXPENSE:
            seen.add(line.category_id)
            if legacy is not None and line.category_id == legacy.pk:
                if reserve_cents is not None:
                    continue  # replaced by the adopted reserve plan's figure below
                # An older budget's reserve contribution: carried as the
                # contribution line, without the old expense line.
                plan.append(
                    {
                        "kind": LineKind.EXPENSE,
                        "name": RESERVE_NAME,
                        "category": None,
                        "annual_cents": line.annual_cents,
                        "role": "reserve",
                    }
                )
                continue
            cents = _pick(line.annual_cents, actuals.get(line.category_id, 0), basis)
            plan.append(
                {
                    "kind": LineKind.EXPENSE,
                    "name": line.name,
                    "category": line.category,
                    "annual_cents": grow(cents, increase_bp),
                }
            )
        elif line.income_source != IncomeSource.ASSESSMENTS:
            cents = _pick(line.annual_cents, income.get(line.income_source, 0), basis)
            plan.append(
                {
                    "kind": LineKind.INCOME,
                    "name": line.name,
                    "income_source": line.income_source,
                    "annual_cents": cents,
                }
            )
    if basis != "budget":
        for cat in ExpenseCategory.objects.filter(pk__in=set(actuals) - seen).order_by("code"):
            if legacy is not None and cat.pk == legacy.pk:
                continue
            plan.append(
                {
                    "kind": LineKind.EXPENSE,
                    "name": cat.name,
                    "category": cat,
                    "annual_cents": grow(actuals[cat.pk], increase_bp),
                }
            )
    if reserve_cents is not None:
        plan.append(
            {
                "kind": LineKind.EXPENSE,
                "name": RESERVE_NAME,
                "category": None,
                "annual_cents": reserve_cents,
                "role": "reserve",  # the equity contribution, shown apart (D115)
            }
        )
    fake = [
        BudgetLine(
            kind=p["kind"],
            name=p["name"],
            annual_cents=p["annual_cents"],
            income_source=p.get("income_source", ""),
        )
        for p in plan
    ]
    figures = per_home(None, lines=fake, keep=False)
    plan.append(
        {
            "kind": LineKind.INCOME,
            "name": term_text("{Terms}"),
            "income_source": IncomeSource.ASSESSMENTS,
            "annual_cents": figures["annual_total_cents"],
        }
    )
    with transaction.atomic():
        budget = services.create_budget(fiscal_year=year, actor=actor, request=request)
        for p in plan:
            if p["annual_cents"] <= 0 and p["kind"] == LineKind.INCOME:
                continue
            services.add_line(
                budget,
                kind=p["kind"],
                name=p["name"],
                annual_cents=p["annual_cents"],
                category=p.get("category"),
                income_source=p.get("income_source", ""),
                role=p.get("role", ""),
                actor=actor,
                request=request,
            )
        increase = f", plus {increase_bp / 100:g}%" if increase_bp else ""
        Budget.objects.filter(pk=budget.pk).update(
            notes=f"Prepared from the FY{source.fiscal_year} budget: {BASES[basis].lower()}"
            f"{increase}.",
            proposed_monthly_cents=_reserve_proposal(plan, figures),
        )
    record_event(
        "budget.prepared",
        actor=actor,
        request=request,
        target=budget,
        metadata={
            "fiscal_year": year,
            "source_year": source.fiscal_year,
            "lines": len(plan),
            "basis": basis,
        },
    )
    # Owner 2026-12-12: it starts balanced to zero, the assessment line what
    # the monthly amount collects and the reserve contribution the rest.
    from ledger import budget_versions

    budget.refresh_from_db()  # the proposed amount was set by an update
    budget_versions.sync_assessment(budget, actor=actor, request=request)
    budget.refresh_from_db()
    return budget


def comparison(budget: Budget) -> dict:
    """This draft beside the year before: last year's budget and actuals by
    line (matched by expense category or income source), with the change."""
    prior = Budget.objects.filter(fiscal_year=budget.fiscal_year - 1).first()
    actuals = expense_actuals(budget.fiscal_year - 1)
    income = income_actuals(
        budget.fiscal_year - 1,
        {x.income_source for x in budget.lines.all() if x.kind == LineKind.INCOME},
    )
    prior_lines = list(prior.lines.select_related("category")) if prior else []

    def key(line):
        if line.kind == LineKind.EXPENSE:
            return ("expense", line.category_id)
        return ("income", line.income_source)

    prior_by_key: dict = {}
    for line in prior_lines:
        prior_by_key[key(line)] = prior_by_key.get(key(line), 0) + line.annual_cents
    rows, used = [], set()
    for line in budget.lines.select_related("category").order_by("kind", "name"):
        k = key(line)
        first = k not in used
        used.add(k)
        actual = (
            actuals.get(line.category_id, 0)
            if line.kind == LineKind.EXPENSE
            else income.get(line.income_source, 0)
        )
        before = prior_by_key.get(k, 0) if first else 0
        rows.append(
            {
                "line": line,
                "prior_cents": before if first else None,
                "actual_cents": actual if first else None,
                "next_cents": line.annual_cents,
                "change_cents": line.annual_cents - before if first else None,
            }
        )
    for line in prior_lines:
        if key(line) not in used:
            used.add(key(line))
            rows.append(
                {
                    "line": line,
                    "prior_cents": prior_by_key[key(line)],
                    "actual_cents": actuals.get(line.category_id, 0)
                    if line.kind == LineKind.EXPENSE
                    else income.get(line.income_source, 0),
                    "next_cents": 0,
                    "change_cents": -prior_by_key[key(line)],
                    "dropped": True,
                }
            )
    reserve_cents, snapshot = reserve_contribution()
    return {
        "prior": prior,
        "rows": rows,
        "per_home": per_home(budget),
        "reserve_cents": reserve_cents,
        "snapshot": snapshot,
    }


# --- From a historic budget (0.54.0) ------------------------------------------------------


NEW_LINE = "new"  # the board's choice: make the account an expense line


def _income_source(account: str, setup_accounts: dict[str, str]) -> str:
    """The income source a historic budget row's account is: each fee with
    its own account keeps its own source (D-FEES; Aikido PR 210), anything
    else is Other income. Accounts compare in the chart's own spelling."""
    from ledger import chart
    from ledger.models import FEE_INCOME_KEYS

    sources = {
        "assessment": IncomeSource.ASSESSMENTS,
        "resale_fee": IncomeSource.RESALE_FEES,
        "capital_contrib": IncomeSource.CAPITAL,
        **{keys[0]: source for source, keys in FEE_INCOME_KEYS.items()},
    }
    mine = chart.canonical(account) if account else account
    for key, source in sources.items():
        named = setup_accounts.get(key)
        if named and (account == named or mine == chart.canonical(named)):
            return source
    return IncomeSource.OTHER


def historic_plan(fiscal_year: int) -> dict:
    """What "Prepare next year's budget" takes from the historic budget of
    ``fiscal_year`` (``ledger.historic.budgets.planned``, the budget rows
    mapped to the chart): the operating income and expense rows by account,
    each expense row with the expense line its account is (through the chart
    of accounts), ``needs`` the expense accounts without one (the board
    chooses one before preparing), the planned reserve transfer, and the
    reserve fund's own rows (left out: an operating budget)."""
    from ledger import chart
    from ledger.historic import budgets as hb
    from ledger.models import AccountingSetup

    planned = hb.planned(fiscal_year)
    setup_accounts = AccountingSetup.get().accounts()
    expense, income, needs, reserve_fund = [], [], [], 0
    reserve = 0
    for (kind, account), months in sorted(planned.items()):
        cents = sum(months)
        if kind == hb.EXPENSE:
            found = chart.resolve(account)
            category = chart.expense_category_of(found) if found is not None else None
            if category is not None and not category.active:
                category = None
            row = {
                "account": account,
                "chart": found,
                "category": category,
                "annual_cents": cents,
                # The board may make the account itself an expense line.
                "can_make": found is not None
                and bool(found.number)
                and found.active
                and found.kind == "expense",
            }
            expense.append(row)
            if category is None:
                needs.append(row)
        elif kind == hb.INCOME:
            income.append(
                {
                    "account": account,
                    "income_source": _income_source(account, setup_accounts),
                    "annual_cents": cents,
                }
            )
        elif kind == hb.RESERVE:
            reserve += cents
        else:
            reserve_fund += cents
    return {
        "fiscal_year": fiscal_year,
        "expense": expense,
        "income": income,
        "needs": needs,
        "reserve_cents": reserve,
        "reserve_fund_rows": reserve_fund,
    }


def prepare_from_historic(
    fiscal_year: int,
    *,
    chosen: dict[str, str] | None = None,
    increase_bp: int = 0,
    include_reserve: bool = True,
    actor,
    request=None,
) -> Budget:
    """A draft budget for ``fiscal_year + 1`` from the historic budget of
    ``fiscal_year`` (no portal budget that year). Each expense row goes to
    the expense line of its chart account; ``chosen`` maps an account
    without one to an expense line id, or ``NEW_LINE`` to make the account
    itself an expense line. Rows sharing a line are added together. The
    {term} income line is computed as in ``prepare_next``."""
    from ledger import chart
    from operations import services as ops
    from operations.models import ExpenseCategory

    require(actor, "budget.manage")
    chosen = chosen or {}
    if not isinstance(increase_bp, int) or not 0 <= increase_bp <= MAX_INCREASE_BP:
        raise BudgetPrepError("The increase is 0 to 50%.")
    year = fiscal_year + 1
    if Budget.objects.filter(fiscal_year=year).exists():
        raise BudgetPrepError(f"FY{year} already has a budget.")
    data = historic_plan(fiscal_year)
    if not data["expense"] and not data["income"]:
        raise BudgetPrepError(f"No historic budget for FY{fiscal_year}.")
    missing = []
    with transaction.atomic():
        by_category: dict[int, dict] = {}
        for row in data["expense"]:
            category = row["category"]
            if category is None:
                choice = (chosen.get(row["account"]) or "").strip()
                if choice == NEW_LINE and row["can_make"]:
                    try:
                        category = chart.use_for_expenses(
                            row["chart"], actor=actor, request=request
                        )
                    except (chart.ChartError, ops.OperationsError) as exc:
                        raise BudgetPrepError(str(exc)) from exc
                elif choice.isdigit():
                    category = ExpenseCategory.objects.filter(pk=int(choice), active=True).first()
            if category is None:
                missing.append(row["account"])
                continue
            entry = by_category.setdefault(
                category.pk, {"category": category, "annual_cents": 0, "name": category.name}
            )
            entry["annual_cents"] += row["annual_cents"]
        if missing:
            raise BudgetPrepError(
                "Choose an expense line for: " + "; ".join(missing[:10]) + ". Then prepare again."
            )
        plan: list[dict] = [
            {
                "kind": LineKind.EXPENSE,
                "name": e["name"],
                "category": e["category"],
                "annual_cents": grow(e["annual_cents"], increase_bp),
            }
            for e in sorted(by_category.values(), key=lambda e: e["category"].code)
        ]
        others: dict[str, int] = {}
        for row in data["income"]:
            if row["income_source"] != IncomeSource.ASSESSMENTS:
                others[row["income_source"]] = (
                    others.get(row["income_source"], 0) + row["annual_cents"]
                )
        labels = dict(IncomeSource.choices)
        for source, cents in others.items():
            plan.append(
                {
                    "kind": LineKind.INCOME,
                    "name": labels[source],
                    "income_source": source,
                    "annual_cents": cents,
                }
            )
        reserve_cents, _snapshot = reserve_contribution() if include_reserve else (None, None)
        if reserve_cents is not None:
            plan.append(
                {
                    "kind": LineKind.EXPENSE,
                    "name": RESERVE_NAME,
                    "category": None,
                    "annual_cents": reserve_cents,
                    "role": "reserve",
                }
            )
        elif data["reserve_cents"] > 0:
            # The historic budget's planned transfer to the reserve fund, as
            # the Balance-to-Zero reserve contribution (no category, D115).
            plan.append(
                {
                    "kind": LineKind.EXPENSE,
                    "name": RESERVE_NAME,
                    "category": None,
                    "annual_cents": data["reserve_cents"],
                    "role": "reserve",
                }
            )
        fake = [
            BudgetLine(
                kind=p["kind"],
                name=p["name"],
                annual_cents=p["annual_cents"],
                income_source=p.get("income_source", ""),
            )
            for p in plan
        ]
        figures = per_home(None, lines=fake, keep=False)
        plan.append(
            {
                "kind": LineKind.INCOME,
                "name": term_text("{Terms}"),
                "income_source": IncomeSource.ASSESSMENTS,
                "annual_cents": figures["annual_total_cents"],
            }
        )
        budget = services.create_budget(fiscal_year=year, actor=actor, request=request)
        for p in plan:
            if p["annual_cents"] <= 0:
                continue
            services.add_line(
                budget,
                kind=p["kind"],
                name=p["name"],
                annual_cents=p["annual_cents"],
                category=p.get("category"),
                income_source=p.get("income_source", ""),
                role=p.get("role", ""),
                actor=actor,
                request=request,
            )
        increase = f", plus {increase_bp / 100:g}%" if increase_bp else ""
        Budget.objects.filter(pk=budget.pk).update(
            notes=f"Prepared from the historic FY{fiscal_year} budget (imported, unaudited)"
            f"{increase}.",
            proposed_monthly_cents=_reserve_proposal(plan, figures),
        )
    record_event(
        "budget.prepared_from_historic",
        actor=actor,
        request=request,
        target=budget,
        metadata={
            "fiscal_year": year,
            "source_year": fiscal_year,
            "lines": len(plan),
            "chosen": len(chosen),
        },
    )
    # Owner 2026-12-12: it starts balanced to zero, the assessment line what
    # the monthly amount collects and the reserve contribution the rest.
    from ledger import budget_versions

    budget.refresh_from_db()  # the proposed amount was set by an update
    budget_versions.sync_assessment(budget, actor=actor, request=request)
    budget.refresh_from_db()
    return budget
