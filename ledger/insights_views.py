"""Finance insights pages (D130): the board's Finance insights, and the old
"Where our money stands" address, which forwards to the owners' Budget and
money page (owner, 2026-11-30)."""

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
    """The old "Where our money stands" address: a permanent redirect to
    Budget and money (owner, 2026-11-30), keeping the year asked for
    (``?fy=``, checked again there by ``insights.choose_year``)."""
    from django.http import HttpResponsePermanentRedirect
    from django.urls import reverse
    from django.utils.http import urlencode

    policy.require(request.user, "budget.view_owner")
    target = reverse("owner_budget")
    fy = request.GET.get("fy")
    if fy:
        target += "?" + urlencode({"fy": fy})
    return HttpResponsePermanentRedirect(target + "#money")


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
