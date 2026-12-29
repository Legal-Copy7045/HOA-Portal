"""Pages of release 0.49.0: the audit export (D105), anomaly checks (D106),
and the budget and reserve changes the owner asked for (D115). Every view
checks its permission first; each service checks it again."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import conflicts, features, policy
from core.money import parse_cents
from ledger import anomalies, budget_versions, reserve_minimum
from ledger.books import audit_export, periods
from ledger.models import AnomalyFinding, AuditExport, Budget, BudgetLine

OWN_NOTE = "This finding is about your own action or home: another board member decides it."


def _feature(key, request):
    if not features.enabled(key, request):
        raise Http404


def _date(value) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _cents(value) -> int:
    text = (value or "").strip()
    if not text:
        raise ValueError("Enter an amount.")
    return parse_cents(text)


def _resolution(request):
    from governance.models import Resolution

    pk = (request.POST.get("resolution") or "").strip()
    return Resolution.objects.filter(pk=pk).first() if pk.isdigit() else None


def _resolutions():
    from governance.models import Resolution

    return Resolution.objects.order_by("-adopted_on", "-id")[:50]


# --- Audit export (D105) ------------------------------------------------------------------


@login_required
def audit_exports(request):
    """GET lists the exports; POST asks for one (fiscal year or dates)."""
    policy.require(request.user, "books.audit_export")
    _feature("financial_statements", request)
    if request.method == "POST":
        year = (request.POST.get("year") or "").strip()
        try:
            if year:
                start, end = periods.year_bounds(int(year))
                end = min(end, timezone.localdate())
            else:
                start, end = _date(request.POST.get("start")), _date(request.POST.get("end"))
                if start is None or end is None:
                    raise audit_export.AuditExportError(
                        "Choose a fiscal year, or a start and an end date."
                    )
            audit_export.request_export(start, end, actor=request.user, request=request)
            messages.success(
                request, "Export requested: it is built in the background; refresh in a minute."
            )
        except (audit_export.AuditExportError, ValueError) as exc:
            messages.error(request, str(exc) or "Choose a fiscal year.")
        return redirect("audit_exports")
    today = timezone.localdate()
    rows = [
        {"export": e, "status": audit_export.status(e), "result": getattr(e, "result", None)}
        for e in AuditExport.objects.select_related("result")[:20]
    ]
    return render(
        request,
        "ledger/books/audit_exports.html",
        {
            "rows": rows,
            "years": list(
                range(periods.fiscal_year_of(today), periods.fiscal_year_of(today) - 6, -1)
            ),
            "today": today,
        },
    )


@login_required
def audit_export_download(request, pk):
    policy.require(request.user, "books.audit_export")
    _feature("financial_statements", request)
    export = get_object_or_404(AuditExport, pk=pk)
    try:
        fh = audit_export.open_for_download(export, actor=request.user, request=request)
    except audit_export.AuditExportError as exc:
        messages.error(request, str(exc))
        return redirect("audit_exports")
    name = f"audit-export-{export.label.replace(' ', '_')}-{export.pk}.zip"
    return FileResponse(fh, as_attachment=True, filename=name, content_type="application/zip")


# --- Anomaly checks (D106) ----------------------------------------------------------------


@login_required
def anomalies_page(request):
    policy.require(request.user, "anomaly.view")
    _feature(anomalies.FEATURE, request)
    if request.method == "POST":
        policy.require(request.user, "anomaly.run")
        found = anomalies.run(actor=request.user, request=request)
        messages.success(request, f"Checks ran: {found.found if found else 0} new finding(s).")
        return redirect("anomalies")
    show = request.GET.get("show", "open")
    if show not in ANOMALY_SHOWS:
        show = "open"
    kind = request.GET.get("kind", "")
    if kind not in anomalies.RULE_LABELS:
        kind = ""
    qs = AnomalyFinding.objects.for_user(request.user).select_related("lot", "decision")
    if show == "open":
        qs = qs.filter(decision__isnull=True)
    elif show == "dismissed":
        qs = qs.filter(decision__isnull=False)
    if kind:
        qs = qs.filter(rule=kind)
    return render(
        request,
        "ledger/anomalies.html",
        {
            "groups": _anomaly_groups(request.user, list(qs), show_all=bool(kind)),
            "show": show,
            "kind": kind,
            "kinds": list(anomalies.RULE_LABELS.items()),
            "shows": ANOMALY_SHOWS,
            "can_run": policy.can(request.user, "anomaly.run"),
            "can_decide": policy.can(request.user, "anomaly.decide"),
        },
    )


# Walkthrough 0.53.0 (WT-021): the page was one 18,000 px list on a phone. The
# findings are grouped by kind with a count each; a group folds unless it holds
# open findings; each group shows its first ANOMALY_GROUP_LIMIT findings and a
# "Show all N" link (the kind filter) for the rest. Nothing is dropped.
ANOMALY_SHOWS = {"open": "Open", "dismissed": "Decided", "all": "All"}
ANOMALY_GROUP_LIMIT = 10


def _decided(finding) -> bool:
    """Whether the finding has a decision, read from the select_related join."""
    try:
        return finding.decision is not None
    except AnomalyFinding.decision.RelatedObjectDoesNotExist:
        return False


def _anomaly_groups(user, findings, *, show_all=False):
    by_rule: dict[str, list] = {}
    for f in findings:
        by_rule.setdefault(f.rule, []).append(f)
    order = list(anomalies.RULE_LABELS) + sorted(set(by_rule) - set(anomalies.RULE_LABELS))
    groups = []
    for rule in order:
        items = by_rule.get(rule)
        if not items:
            continue
        open_items = [f for f in items if not _decided(f)]
        # Open findings first (newest first within each), then decided ones.
        ordered = open_items + [f for f in items if _decided(f)]
        shown = ordered if show_all else ordered[:ANOMALY_GROUP_LIMIT]
        groups.append(
            {
                "rule": rule,
                "label": anomalies.RULE_LABELS.get(rule, rule),
                "count": len(items),
                "open_count": len(open_items),
                "hidden": len(items) - len(shown),
                "rows": [{"f": f, "own": conflicts.own_matter(user, f)} for f in shown],
            }
        )
    return groups


@login_required
def anomaly_detail(request, pk):
    policy.require(request.user, "anomaly.view")
    _feature(anomalies.FEATURE, request)
    finding = get_object_or_404(AnomalyFinding.objects.for_user(request.user), pk=pk)
    if request.method == "POST":
        try:
            anomalies.decide(
                finding,
                outcome=request.POST.get("outcome", ""),
                reason=request.POST.get("reason", ""),
                due_date=_date(request.POST.get("due_date")),
                actor=request.user,
                request=request,
            )
            messages.success(request, "Decision recorded.")
        except anomalies.AnomalyError as exc:
            messages.error(request, str(exc))
        return redirect("anomaly_detail", pk=finding.pk)
    own = conflicts.own_matter(request.user, finding)
    return render(
        request,
        "ledger/anomaly_detail.html",
        {
            "f": finding,
            "label": anomalies.RULE_LABELS.get(finding.rule, finding.rule),
            "decision": getattr(finding, "decision", None)
            if not anomalies.is_open(finding)
            else None,
            "can_decide": policy.can(request.user, "anomaly.decide") and not own,
            "own_note": OWN_NOTE if own else "",
        },
    )


# --- Budgets (D115) -----------------------------------------------------------------------


@login_required
@require_POST
def budget_action(request, pk):
    """Draft edits (board or manager), Balance to Zero, and restatement (board)."""
    policy.require(request.user, "budget.draft")
    budget = get_object_or_404(Budget, pk=pk)
    action = request.POST.get("action", "")
    line = None
    try:
        # One transaction: an expense line made for a chosen chart account is
        # kept only if the edit it belongs to is saved (PR 187 review).
        with transaction.atomic():
            if action in ("save_line", "remove_line", "spread_rest"):
                line = get_object_or_404(
                    BudgetLine, pk=request.POST.get("line") or 0, budget=budget
                )
                if action == "remove_line":
                    budget_versions.remove_line(line, actor=request.user, request=request)
                    messages.success(request, "Line removed.")
                else:
                    boxes = budget_versions.parse_month_boxes(request.POST, "m")
                    raw_annual = (request.POST.get("annual") or "").strip()
                    annual = parse_cents(raw_annual) if raw_annual else None
                    if action == "spread_rest":
                        # Owner, 2026-11-29: the blank months share what is left
                        # of the year, cents exact (budget_versions.spread_rest).
                        months = budget_versions.spread_rest(annual, boxes)
                        filled = sum(1 for c in boxes if c is None)
                    else:
                        months = budget_versions.parse_months(request.POST, "m")
                        if months is None and annual is None:
                            raise ValueError("Enter an amount.")
                    typed = {}
                    if "kind" in request.POST and not line.role:
                        # One Category, from the list matching the Type (owner,
                        # 2026-11-30); a value from the other list is refused.
                        from ledger import budget_line_form

                        kind = request.POST.get("kind", "")
                        try:
                            cat, source = budget_line_form.resolve(
                                kind,
                                request.POST.get("category", ""),
                                keep=line.category,
                                actor=request.user,
                                request=request,
                            )
                        except budget_line_form.LedgerError as exc:
                            raise budget_versions.BudgetError(str(exc)) from exc
                        typed = {"kind": kind, "category": cat, "income_source": source}
                    budget_versions.save_line(
                        line,
                        **typed,
                        name=request.POST.get("name"),
                        annual_cents=annual,
                        month_cents=months,
                        actor=request.user,
                        request=request,
                    )
                    if action == "spread_rest":
                        messages.success(
                            request,
                            f"Line saved: what was left of the year is spread over {filled} "
                            f"empty month{'s' if filled != 1 else ''}.",
                        )
                    else:
                        messages.success(request, "Line saved.")
            elif action == "link_increase_vote":
                # 0.55.0: the owners' vote approving an increase above the cap.
                policy.require(request.user, "budget.adopt")
                from governance.models import Vote
                from ledger import dues_cap

                vote = get_object_or_404(
                    Vote, pk=request.POST.get("vote") or 0, status="closed", kind="formal"
                )
                try:
                    dues_cap.link_vote(budget, vote, actor=request.user, request=request)
                except dues_cap.CapError as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, "The owners' vote approving the increase is linked.")
            elif action == "keep_current":
                # Owner 2026-12-12: the board keeps today's monthly amount (the
                # difference to the reserve) or lowers it to what the budget needs.
                keep = request.POST.get("keep") == "1"
                budget_versions.set_keep_current(budget, keep, actor=request.user, request=request)
                messages.success(
                    request,
                    "Today's monthly amount is kept; the difference goes into the reserve."
                    if keep
                    else "The monthly amount follows what the budget needs.",
                )
            elif action == "propose_amount":
                # Owner 2026-12-15: "Propose assessment amount", the amount the
                # draft is modeled on; the reserve contribution is the rest.
                from core.money import format_cents

                raw = (request.POST.get("amount") or "").strip()
                extra = {}
                if "homes" in request.POST:
                    raw_homes = (request.POST.get("homes") or "").strip()
                    if raw_homes and not raw_homes.isdigit():
                        raise budget_versions.BudgetError("Homes expected to pay: a whole number.")
                    extra["homes"] = int(raw_homes) if raw_homes else None
                budget = budget_versions.set_proposed_amount(
                    budget,
                    parse_cents(raw) if raw else None,
                    actor=request.user,
                    request=request,
                    **extra,
                )
                from ledger import budget_prep

                figures = budget_prep.per_home(budget)
                messages.success(
                    request,
                    f"The budget is modeled on {format_cents(figures['monthly_cents'])} a month "
                    "per home; the reserve contribution is the rest.",
                )
            elif action == "balance":
                r = budget_versions.balance_to_zero(
                    budget,
                    shortfall=request.POST.get("shortfall", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(
                    request,
                    f"Balanced: {r['line'].name} changed by ${r['amount_cents'] / 100:,.2f}.",
                )
            elif action == "restate":
                policy.require(request.user, "budget.adopt")
                from ledger import budget_line_form

                annual = {}
                for line in budget.lines.all():
                    raw = (request.POST.get(f"annual_{line.pk}") or "").strip()
                    if raw:
                        annual[line.pk] = parse_cents(raw)
                effective = _date(request.POST.get("effective_on"))
                if effective is None:
                    raise budget_versions.BudgetError(
                        "Enter the month the restatement takes effect."
                    )
                # Owner 2026-12-15: the lines open as in the draft's editor; a
                # changed year with its months untouched is spread over the
                # months from the effective month.
                line_months = budget_line_form.restated_months(budget, request.POST, effective)
                line = None  # the restatement's own refusal below, not a line edit's
                # Owner, 2026-11-30: a restatement can add lines (Type, one
                # Category from the Type's list, Name, Annual amount); blank rows
                # are ignored, a refused row keeps what was typed.
                new_lines, _typed, refused = budget_line_form.parse_new_lines(
                    request.POST, actor=request.user, request=request
                )
                if refused:
                    raise budget_versions.BudgetError(
                        "Check the new lines: nothing has been restated."
                    )
                # Over the assessment cap, the owners' approving vote (owner
                # 2026-11-30): a closed formal vote chosen on the form.
                increase_vote = None
                raw_vote = (request.POST.get("increase_vote") or "").strip()
                if raw_vote:
                    from ledger import dues_cap

                    increase_vote = next(
                        (v for v in dues_cap.vote_choices() if str(v.pk) == raw_vote), None
                    )
                    if increase_vote is None:
                        raise budget_versions.BudgetError("Choose a closed formal owners' vote.")
                raw_monthly = (request.POST.get("monthly_amount") or "").strip()
                monthly = parse_cents(raw_monthly) if raw_monthly else None
                extra = {}
                if "homes" in request.POST:
                    raw_homes = (request.POST.get("homes") or "").strip()
                    if raw_homes and not raw_homes.isdigit():
                        raise budget_versions.BudgetError("Homes expected to pay: a whole number.")
                    extra["homes"] = int(raw_homes) if raw_homes else None
                budget_versions.restate(
                    budget,
                    annual=annual,
                    line_months=line_months,
                    monthly_cents=monthly,
                    **extra,
                    new_lines=new_lines,
                    resolution=_resolution(request),
                    resolution_ref=request.POST.get("resolution_ref", ""),
                    effective_on=effective,
                    reason=request.POST.get("reason", ""),
                    increase_vote=increase_vote,
                    actor=request.user,
                    request=request,
                )
                added = ", ".join(x["name"] for x in new_lines)
                messages.success(
                    request,
                    "Budget restated: a new version is recorded."
                    + (f" Lines added: {added}." if added else ""),
                )
            else:
                raise Http404
    except (budget_versions.BudgetError, ValueError) as exc:
        if line is not None and action in ("save_line", "spread_rest") and budget.status == "draft":
            # A refused line edit comes back with what was typed (forms rule:
            # re-render, never redirect); nothing was saved.
            from ledger import budget_line_form
            from ledger.views import _budget_detail_context

            if not budget.lines.filter(pk=line.pk).exists():
                # Removed meanwhile: there is no row left to show it in.
                messages.error(request, str(exc))
                return redirect("budget_detail", budget.pk)
            typed = budget_line_form.typed_from(request.POST)
            typed["error"] = str(exc) or "Check the amounts."
            return render(
                request,
                "ledger/budget_detail.html",
                _budget_detail_context(request, budget, line_forms={line.pk: typed}),
            )
        if action == "restate" and budget.status == "adopted":
            # A refused restatement comes back with what was typed (forms
            # rule); nothing was restated.
            from ledger import budget_line_form
            from ledger.views import _budget_detail_context

            restate = {
                "amounts": {
                    k[len("annual_") :]: (v or "").strip()
                    for k, v in request.POST.items()
                    if k.startswith("annual_")
                },
                "resolution": request.POST.get("resolution", ""),
                "ref": request.POST.get("resolution_ref", ""),
                "effective_on": request.POST.get("effective_on", ""),
                "reason": request.POST.get("reason", ""),
                "increase_vote": request.POST.get("increase_vote", ""),
                "monthly": request.POST.get("monthly_amount", ""),
                "homes": request.POST.get("homes", ""),
                "lines": budget_line_form.restate_typed(request.POST),
                # Checked again for the form only: the refused restatement
                # was rolled back, so nothing (no expense line) is made here.
                "rows": budget_line_form.parse_new_lines(request.POST, create=False)[1],
                "error": str(exc) or "Check the amounts.",
            }
            return render(
                request,
                "ledger/budget_detail.html",
                _budget_detail_context(request, budget, restate=restate),
            )
        messages.error(request, str(exc) or "Check the amounts.")
    return redirect("budget_detail", pk=budget.pk)


@login_required
def budget_versions_page(request, pk):
    policy.require(request.user, "finance.view")
    budget = get_object_or_404(Budget, pk=pk)
    versions = list(budget.versions.select_related("resolution", "recorded_by"))
    rows = []
    a = b = None
    if len(versions) >= 2:
        by_n = {v.number: v for v in versions}
        try:
            a = by_n.get(int(request.GET.get("a") or versions[-2].number))
            b = by_n.get(int(request.GET.get("b") or versions[-1].number))
        except ValueError:
            raise Http404 from None
        if a and b:
            rows = budget_versions.compare(a, b)
    return render(
        request,
        "ledger/budget_versions.html",
        {"budget": budget, "versions": versions, "rows": rows, "a": a, "b": b},
    )


# --- Reserve minimum (D115) ---------------------------------------------------------------


@login_required
@require_POST
def reserve_minimum_action(request):
    policy.require(request.user, "reserves.view")
    _feature("reserves", request)
    action = request.POST.get("action", "")
    try:
        if action == "adopt":
            policy.require(request.user, "reserves.manage")
            reserve_minimum.adopt(
                amount_cents=_cents(request.POST.get("amount")),
                operating_minimum_cents=_optional_cents(request.POST.get("operating_minimum")),
                resolution=_resolution(request),
                resolution_ref=request.POST.get("resolution_ref", ""),
                effective_on=_date(request.POST.get("effective_on")),
                actor=request.user,
                request=request,
            )
            messages.success(request, "Reserve target recorded.")
        elif action == "year_end_minimum":
            from ledger import year_end

            prop = year_end.propose_minimum(
                fiscal_year=year_end.target_year() - 1,
                amount_cents=_cents(request.POST.get("amount")),
                operating_minimum_cents=_optional_cents(request.POST.get("operating_minimum")),
                from_today=request.POST.get("from") == "now",
                actor=request.user,
                request=request,
            )
            messages.success(request, "On the board agenda: " + year_end.title(prop) + ".")
            return redirect(reverse("reserve_plan") + "#year-end")
        elif action == "year_end_sweep":
            from ledger import year_end

            policy.require(request.user, "reserves.manage")
            prop = year_end.propose_sweep(
                year_end.current_year(), actor=request.user, request=request
            )
            messages.success(request, "On the board agenda: " + year_end.title(prop) + ".")
            return redirect(reverse("reserve_plan") + "#year-end")
        elif action == "transfer_lines":
            from ledger import year_end

            policy.require(request.user, "reserves.manage")
            n = year_end.choose_lines(
                _pk(request.POST.get("expected")),
                request.POST.getlist("entry"),
                actor=request.user,
                request=request,
            )
            messages.success(
                request,
                "1 bank line counted for the transfer."
                if n == 1
                else f"{n} bank lines counted for the transfer.",
            )
            return redirect(reverse("reserve_plan") + "#year-end")
        elif action == "transfer_close":
            from ledger import year_end

            policy.require(request.user, "reserves.manage")
            year_end.close_transfer(
                _pk(request.POST.get("sweep")),
                reason=request.POST.get("reason", ""),
                actor=request.user,
                request=request,
            )
            messages.success(
                request,
                "Recorded: nothing more comes for that transfer, so no figure counts it as on "
                "its way.",
            )
            return redirect(reverse("reserve_plan") + "#year-end")
        else:
            raise Http404
    except ValueError as exc:  # the services' refusals (disbursements' too)
        messages.error(request, str(exc) or "Check the amount.")
    return redirect(reverse("reserve_plan") + "#minimum")


def _pk(value) -> int:
    if not (value or "").isdigit():
        raise Http404
    return int(value)


def _optional_cents(value):
    """Blank stays blank (None); otherwise dollars as cents."""
    if not (value or "").strip():
        return None
    return _cents(value)


def reserve_context(request) -> dict:
    """Extra context for the Reserve page (reserve_views._render_plan)."""
    return {
        "minimum": reserve_minimum.status(),
        "can_propose": policy.can(request.user, "disbursement.propose"),
        "resolutions": _resolutions(),
        "budget_contribution": _budget_contribution(),
        "year_end": _year_end_context(),
    }


def _year_end_context() -> dict:
    from governance.models import AgendaItem
    from ledger import year_end
    from ledger.models import YearEndStep

    fy = year_end.current_year()
    target_fy = year_end.target_year()
    steps = []
    for step, year in ((YearEndStep.MINIMUM, target_fy - 1), (YearEndStep.SWEEP, fy)):
        prop = year_end.latest(step, year)
        item = None
        blocked = ""
        if prop is not None:
            item = (
                AgendaItem.objects.unscoped("reserve page: year-end items")
                .filter(source_key=year_end.SOURCE[step], source_id=prop.pk)
                .order_by("-pk")
                .first()
            )
            if step == YearEndStep.SWEEP and not hasattr(prop, "outcome"):
                blocked = year_end.sweep_blocked(prop)
        steps.append(
            {
                "label": step.label,
                "proposal": prop,
                "title": year_end.title(prop) if prop else "",
                "item": item,
                "state": item.get_state_display() if item else "",
                "blocked": blocked,
                "when": "" if prop else year_end.not_yet_words(step, year),
            }
        )
    from ledger import reserve_minimum

    row = reserve_minimum.in_force_row(timezone.localdate())
    floor, how = year_end.operating_floor(fy, on=timezone.localdate())
    from ledger import reserve_due

    transit = year_end.open_expected()
    due = reserve_due.year_to_date(fy)
    due["short"] = reserve_due.operating_short()[1]
    return {
        "fiscal_year": fy,
        "target_year": target_fy,
        "sweep_on": year_end.sweep_date(fy),
        "steps": steps,
        "transit": transit,
        "transfers": _transfers_waiting(transit),
        # The board may restate the sweep at any time of year (0.111.0).
        "restate": year_end.sweep_adopted(fy),
        "due": due,
        "operating_minimum": floor,
        "operating_minimum_how": how,
        "operating_minimum_set": row is not None and row.operating_minimum_cents is not None,
    }


def _transfers_waiting(transit) -> list[dict]:
    """Each approved transfer the bank has not shown in full, with its waiting
    lines and the booked transfers that may be it (D-YEAR-END-TRANSFER)."""
    from ledger import year_end

    out: dict[int, dict] = {}
    for x in transit:
        row = out.setdefault(x.sweep_id, {"sweep": x.sweep, "lines": []})
        row["lines"].append({"expected": x, "booked": year_end.booked_transfers(x)})
    return list(out.values())


def _budget_contribution():
    fy = periods.fiscal_year_of(timezone.localdate())
    cents = budget_versions.reserve_contribution(fy)
    return None if cents is None else {"fiscal_year": fy, "cents": cents}


# --- Accounting setup: expense and income lines (D115) --------------------------------------


@login_required
def accounting_lines(request):
    """The chart's expense lines (the categories invoices and budget lines
    use) created and edited here as on the budget page, through the same
    service; income lines are the budget's income sources and the books'
    income categories."""
    from operations import services as ops
    from operations.models import ExpenseCategory

    policy.require(request.user, "finance.view")
    if request.method == "POST":
        policy.require(request.user, "budget.manage")
        try:
            if request.POST.get("category"):
                cat = get_object_or_404(ExpenseCategory, pk=request.POST["category"])
                ops.update_category(
                    cat,
                    name=request.POST.get("name", ""),
                    active=bool(request.POST.get("active")),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Expense line saved.")
            else:
                ops.save_category(
                    code=request.POST.get("code", ""),
                    name=request.POST.get("name", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Expense line added.")
        except ops.OperationsError as exc:
            messages.error(request, str(exc))
        return redirect("chart_of_accounts")
    # 0.54.0: one editable Chart of accounts replaces this list (the same
    # expense lines, with their numbers, names and every other account).
    return redirect("chart_of_accounts")
