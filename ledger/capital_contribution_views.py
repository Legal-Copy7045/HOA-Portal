"""The capital contribution of one sale (0.55.0): what was recorded with the
transfer, and the exemption decision by a second board member."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core import approval_rules, conflicts, policy
from ledger import capital_contribution as cc
from ledger.models import CapitalContribution, CapitalContributionEntry


def _get(request, pk) -> CapitalContribution:
    policy.require(request.user, "capital_contribution.view")
    return get_object_or_404(
        CapitalContribution.objects.for_user(request.user).select_related("lot", "account"),
        pk=pk,
    )


@login_required
def capital_contribution_detail(request, pk):
    c = _get(request, pk)
    status = cc.status(c)
    own = conflicts.page_context(request.user, c)
    entries = [
        r.entry
        for r in CapitalContributionEntry.objects.for_user(request.user)
        .filter(contribution=c)
        .select_related("entry")
        .order_by("id")
    ]
    may_decide = (
        status == "awaiting"
        and policy.can(request.user, "capital_contribution.decide")
        and not conflicts.bars_decision(request.user, c)
    )
    return render(
        request,
        "ledger/capital_contribution_detail.html",
        {
            **own,
            "c": c,
            "status": status,
            "status_words": cc.STATUS_WORDS[status],
            "fund_words": cc.FUND_WORDS.get(c.fund, c.fund),
            "exemption_words": dict(cc.REGISTRY[cc.EXEMPTIONS_RULE].choices).get(c.exemption, ""),
            "decision": getattr(c, "decision", None) if status != "awaiting" else None,
            "entries": entries,
            "can_decide": may_decide
            and approval_rules.decide_offered(
                cc.RULE, request.user, c.recorded_by_id, started_at=c.created_at
            ),
            "recorded_by_you": may_decide and c.recorded_by_id == request.user.pk,
            "alone_possible": approval_rules.starter_could_finish(
                cc.RULE, request.user, started_at=c.created_at
            ),
        },
    )


@login_required
@require_POST
def capital_contribution_decide(request, pk):
    c = _get(request, pk)
    approve = request.POST.get("decision") == "approve"
    try:
        cc.decide(
            c,
            approve=approve,
            note=request.POST.get("note", ""),
            actor=request.user,
            request=request,
        )
    except cc.ContributionError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Exemption approved: nothing is charged."
            if approve
            else "Exemption declined: the contribution is charged to the buyers' account.",
        )
    return redirect("capital_contribution_detail", pk=c.pk)
