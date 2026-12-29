"""Fees and fines (D-FEES, owner 2026-12-17): one page with every charge an
owner can be asked to pay besides the {term}. Owners read the schedule;
the board, the manager and the auditor also see how each fee is booked and
the setting that changes it (``ledger.fee_schedule``)."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from core import policy
from ledger import fee_schedule


@login_required
def fees_and_fines(request):
    policy.require(request.user, "budget.view_owner")
    board = policy.can(request.user, "finance.view")
    rows = fee_schedule.schedule(request)
    return render(
        request,
        "ledger/fees.html",
        {
            "rows": rows,
            "board": board,
            "can_change": policy.can(request.user, "community.manage_rules"),
            "charged": sum(1 for r in rows if r.charged),
            "not_charged": [r for r in rows if not r.charged and not r.upcoming],
            "lien_note": fee_schedule.LIEN,
        },
    )
