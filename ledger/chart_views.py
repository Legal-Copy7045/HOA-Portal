"""Chart of accounts and General ledger (0.54.0): Finance → Accounting.

Chart of accounts: the board (``books.manage``) adds, renames, renumbers,
moves and retires accounts; the manager and the auditor read it
(``books.view``). General ledger: read-only, board, manager and auditor."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from core import policy
from ledger import chart
from ledger.books import funds, periods
from ledger.books.models import Fund
from ledger.models_chart import ChartAccount


def _kind_rank(kind: str) -> int:
    order = list(chart.KIND_ORDER)
    return order.index(kind) if kind in order else len(order)


def _suggest(number: str | None) -> str:
    """A free number near the one wanted: the next hundred, then the next ten,
    then the next one (5300 taken -> 5400)."""
    if not number or not number.isdigit():
        return ""
    taken = set(ChartAccount.objects.exclude(number__isnull=True).values_list("number", flat=True))
    base = int(number)
    for step in (100, 10, 1):
        n = base + step
        while str(n)[:1] == number[:1] and len(str(n)) == len(number):
            if str(n) not in taken:
                return str(n)
            n += step
    return ""


def _parent(request) -> ChartAccount | None:
    pk = request.POST.get("parent") or ""
    if not pk:
        return None
    return get_object_or_404(ChartAccount, pk=pk)


@login_required
def chart_of_accounts(request):
    policy.require(request.user, "books.view")
    user = request.user
    if request.method == "POST":
        policy.require(user, "books.manage")
        from operations.services import OperationsError

        action = request.POST.get("action", "")
        try:
            if action == "add":
                account = chart.add(
                    number=request.POST.get("number", ""),
                    name=request.POST.get("name", ""),
                    kind=request.POST.get("kind", ""),
                    fund=request.POST.get("fund", ""),
                    parent=_parent(request),
                    for_expenses=bool(request.POST.get("for_expenses")),
                    actor=user,
                    request=request,
                )
                messages.success(request, f"{account.label} added.")
            elif action == "group":
                added, placed = chart.group(actor=user, request=request)
                if added or placed:
                    messages.success(
                        request,
                        f"Grouped: {added} heading{'s' if added != 1 else ''} added, "
                        f"{placed} account{'s' if placed != 1 else ''} placed under one.",
                    )
                else:
                    messages.success(request, "Every account is already under a heading.")
            else:
                account = get_object_or_404(ChartAccount, pk=request.POST.get("account") or 0)
                if action == "update":
                    before = account.label
                    account = chart.update(
                        account,
                        number=request.POST.get("number", ""),
                        name=request.POST.get("name", ""),
                        kind=request.POST.get("kind") or None,
                        fund=request.POST.get("fund", account.fund),
                        parent=_parent(request),
                        actor=user,
                        request=request,
                    )
                    if before != account.label:
                        messages.success(
                            request,
                            f"{before} is now {account.label}, with all its postings, "
                            "categories, expense line, budget lines and historic mapping.",
                        )
                    else:
                        messages.success(request, f"{account.label} saved.")
                elif action == "merge":
                    into = get_object_or_404(ChartAccount, pk=request.POST.get("into") or 0)
                    before = account.label
                    chart.merge(account, into, actor=user, request=request)
                    messages.success(
                        request,
                        f"{before} is merged into {into.label}: its postings, categories and "
                        "historic mapping now report there.",
                    )
                elif action == "retire":
                    chart.retire(account, actor=user, request=request)
                    messages.success(
                        request, f"{account.label} retired: no longer offered for new entries."
                    )
                elif action == "reactivate":
                    chart.reactivate(account, actor=user, request=request)
                    messages.success(request, f"{account.label} is in use again.")
                elif action == "expense_line":
                    chart.use_for_expenses(account, actor=user, request=request)
                    messages.success(
                        request, f"Invoices and budget lines can now use {account.label}."
                    )
                else:
                    raise Http404
        except (chart.ChartError, OperationsError) as exc:
            messages.error(request, str(exc))
        return redirect("chart_of_accounts")
    chart.sync()
    uses = chart.uses()
    from operations.models import ExpenseCategory

    expense_labels = {
        chart.norm(f"{c.code} {c.name}") for c in ExpenseCategory.objects.filter(active=True)
    }
    index = chart._index()
    with_line = {a.pk for label, a in index.items() if label in expense_labels}
    can_manage = policy.can(user, "books.manage")
    rows = []
    previous_kind = None
    for account, depth in chart.tree():
        rows.append(
            {
                "a": account,
                "depth": depth,
                "section": chart.KINDS[account.kind]
                if depth == 0 and account.active and account.kind != previous_kind
                else "",
                "depth_class": min(depth, 4),
                "uses": uses.get(account.pk, []),
                "expense_line": account.pk in with_line,
                "merge_into": chart.merge_choices(account)
                if account.active and can_manage and not account.fixed
                else [],
            }
        )
        if depth == 0 and account.active:
            previous_kind = account.kind
    needs = chart.needs_number()
    for n in needs:
        n["suggest"] = _suggest(n["wanted"])
        n["merge_into"] = chart.merge_choices(n["account"]) if can_manage else []
    accounts = [r["a"] for r in rows]
    return render(
        request,
        "ledger/chart_of_accounts.html",
        {
            # WT-020: grouped by type on the page (one folded group each), in
            # the type order and, within a type, the chart's own tree order.
            "active_rows": sorted(
                (r for r in rows if r["a"].active), key=lambda r: _kind_rank(r["a"].kind)
            ),
            "retired_rows": [r for r in rows if not r["a"].active],
            "needs": needs,
            "kind_pairs": [(k, chart.KINDS[k]) for k in chart.KIND_ORDER],
            "funds": Fund.choices,
            "parents": [a for a in accounts if a.active],
            "can_manage": can_manage,
        },
    )


# --- General ledger ---------------------------------------------------------------------------


def _date(value, default):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return default


def _ledger(request) -> dict:
    from ledger.books import basis as basis_mod
    from ledger.books import general_ledger as gl

    today = timezone.localdate()
    fy = periods.fiscal_year_of(today)
    first_day, _last = periods.year_bounds(fy)
    start = _date(request.GET.get("start"), first_day)
    end = _date(request.GET.get("end"), today)
    if end < start:
        start, end = end, start
    if (end - start).days > 3 * 366 + 1:
        start = end - datetime.timedelta(days=3 * 366)
    official = basis_mod.official_basis(periods.fiscal_year_of(end))
    shown = basis_mod.clean(request.GET.get("basis")) or official
    fund = request.GET.get("fund", "")
    fund = fund if fund in dict(Fund.choices) else ""
    source = request.GET.get("source", "")
    source = source if source in gl.SOURCES else ""
    account = None
    if request.GET.get("account"):
        if not request.GET["account"].isdigit():
            raise Http404
        account = ChartAccount.objects.filter(pk=request.GET["account"]).first()
        if account is None:
            raise Http404
    data = gl.build(start=start, end=end, basis=shown, account=account, fund=fund, source=source)
    return {
        "data": data,
        "start": start,
        "end": end,
        "basis": shown,
        "official_basis": official,
        "bases": [(b, basis_mod.LABELS[b]) for b in basis_mod.BASES],
        "basis_label": basis_mod.LABELS[shown],
        "supplementary": shown != official and source != "historic",
        "supplementary_words": basis_mod.SUPPLEMENTARY,
        "fund": fund,
        "funds": Fund.choices,
        "source": source,
        "sources": gl.SOURCE_CHOICES,
        "account": account,
    }


@login_required
def general_ledger(request):
    policy.require(request.user, "books.view")
    ctx = _ledger(request)
    chart.sync()
    ctx["accounts"] = [(a, d, "\u00a0\u00a0" * d) for a, d in chart.tree()]
    ctx["query"] = request.GET.urlencode()
    ctx["books_start"] = funds.books_start()
    ctx["csv_url"] = reverse("general_ledger_csv")
    return render(request, "ledger/general_ledger.html", ctx)


@login_required
def general_ledger_csv(request):
    from ledger.books import general_ledger as gl

    policy.require(request.user, "books.view")
    ctx = _ledger(request)
    body = gl.export_csv(ctx["data"], actor=request.user, request=request, basis=ctx["basis"])
    name = f"general-ledger-{ctx['start']:%Y-%m-%d}-to-{ctx['end']:%Y-%m-%d}"
    if ctx["supplementary"]:
        name += f"-supplementary-{ctx['basis'].replace('_', '-')}"
    response = HttpResponse(body, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    return response


# --- Prepare next year's budget from a historic budget ----------------------------------------


@login_required
def budget_prepare_historic(request, fiscal_year):
    """The historic budget of ``fiscal_year`` mapped through the chart of
    accounts to the budget's expense lines; any account without one is listed
    for the board to choose before the draft for the next year is made."""
    from core import features
    from ledger import budget_prep
    from ledger.historic import budgets as historic_budgets
    from ledger.models import Budget
    from operations.models import ExpenseCategory

    policy.require(request.user, "finance.view")
    policy.require(request.user, "historic.view")
    if not features.enabled("historic_import", request):
        raise Http404
    if fiscal_year not in historic_budgets.years():
        raise Http404
    if request.method == "POST":
        policy.require(request.user, "budget.manage")
        from community.rules import percent_to_bp

        try:
            increase = percent_to_bp(request.POST.get("increase") or "0")
        except ValueError:
            increase = -1
        chosen = {
            key[len("line:") :]: value
            for key, value in request.POST.items()
            if key.startswith("line:") and value
        }
        try:
            budget = budget_prep.prepare_from_historic(
                fiscal_year,
                chosen=chosen,
                increase_bp=int(increase),
                include_reserve=bool(request.POST.get("reserve")),
                actor=request.user,
                request=request,
            )
        except (budget_prep.BudgetPrepError, ValueError) as exc:
            messages.error(request, str(exc))
            return redirect("budget_prepare_historic", fiscal_year=fiscal_year)
        messages.success(
            request,
            f"FY{budget.fiscal_year} draft budget prepared from the historic FY{fiscal_year} "
            "budget. Check each line.",
        )
        return redirect("budget_compare", pk=budget.pk)
    plan = budget_prep.historic_plan(fiscal_year)
    return render(
        request,
        "ledger/budget_prepare_historic.html",
        {
            "fiscal_year": fiscal_year,
            "next_year": fiscal_year + 1,
            "plan": plan,
            "exists": Budget.objects.filter(fiscal_year=fiscal_year + 1).first(),
            "categories": ExpenseCategory.objects.filter(active=True).order_by("code"),
            "new_line": budget_prep.NEW_LINE,
            "can_manage": policy.can(request.user, "budget.manage"),
            "income_labels": dict(budget_prep.IncomeSource.choices),
        },
    )
