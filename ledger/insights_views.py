"""Finance insights pages (D130): "Where our money stands" for owners and
authorized contacts (association totals only) and the board's Finance
insights. Both URLs are in the feature ``finance_insights``."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from core import features, policy
from ledger import insights


@login_required
@require_GET
def money_stands(request):
    policy.require(request.user, "insights.view_owner")
    # ?fy= picks the year (checked against the years with figures; anything
    # else is the current year). Association totals only, as before.
    fy = insights.choose_year(request.GET.get("fy"))
    return render(request, "ledger/insights/money_stands.html", insights.owner_view(fiscal_year=fy))


@login_required
@require_GET
def finance_insights(request):
    policy.require(request.user, "insights.view")
    ctx = insights.board_view(fiscal_year=insights.choose_year(request.GET.get("fy")))
    ctx["can_flag"] = policy.can(request.user, "insights.flag")
    # The working's links to the imported lines (Historic data's own page).
    ctx["historic_links"] = features.enabled("historic_import", request) and policy.can(
        request.user, "historic.view"
    )
    return render(request, "ledger/insights/board.html", ctx)


@login_required
@require_POST
def finance_insights_flag(request):
    policy.require(request.user, "insights.view")
    policy.require(request.user, "insights.flag")
    account = request.POST.get("account", "")
    one_off = request.POST.get("one_off") == "1"
    if account not in set(insights.income_accounts()) | insights.one_off_accounts():
        messages.error(request, "Choose one of the income accounts listed.")
    else:
        insights.set_one_off(account, one_off, actor=request.user, request=request)
        messages.success(
            request,
            f"{account} is now shown as {'one-off' if one_off else 'regular'} income.",
        )
    return redirect("finance_insights")
