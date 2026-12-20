"""Financial controls (0.55.0): Bank signers (the register, board records
changes) and Duties and controls (segregation of duties, read-only). Both
open from the Finance overview and the Books step of Community setup."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core import policy
from ledger import duties, signers
from ledger.models import BankConnection


def _resolutions():
    from governance.models import Resolution

    return list(Resolution.objects.order_by("-adopted_on", "-id")[:50])


def _resolution(request):
    from governance.models import Resolution

    pk = (request.POST.get("resolution") or "").strip()
    if not pk:
        return None
    return get_object_or_404(Resolution, pk=pk)


@login_required
def bank_signers(request):
    user = request.user
    policy.require(user, "signers.view")
    can_manage = policy.can(user, "signers.manage")
    typed: dict = {}
    status = 200
    if request.method == "POST":
        policy.require(user, "signers.manage")
        conn = get_object_or_404(BankConnection, pk=request.POST.get("connection") or 0)
        action = request.POST.get("action", "")
        typed = {
            k: request.POST.get(k, "") for k in ("connection", "person", "on", "resolution_ref")
        }
        typed["action"] = action
        try:
            try:
                on = datetime.date.fromisoformat((request.POST.get("on") or "").strip())
            except ValueError as exc:
                raise signers.SignerError("Give the date the bank made the change.") from exc
            try:
                person_id = int(request.POST.get("person") or 0)
            except ValueError as exc:
                raise signers.SignerError("Choose the person.") from exc
            kwargs = {
                "person_id": person_id,
                "on": on,
                "resolution": _resolution(request),
                "resolution_ref": request.POST.get("resolution_ref", ""),
                "actor": user,
                "request": request,
            }
            if action == "add":
                signers.add(conn, **kwargs)
                messages.success(request, "Signer added to the register.")
            elif action == "remove":
                signers.remove(conn, **kwargs)
                messages.success(request, "Signer removed from the register.")
            else:
                raise signers.SignerError("Choose what to record.")
        except signers.SignerError as exc:
            messages.error(request, str(exc))
            status = 400
        else:
            return redirect("bank_signers")
    current = signers.current()
    threshold, citation = signers.two_signatures_rule()
    rows = [
        {
            "conn": conn,
            "signers": current.get(conn.pk, []),
            "history": signers.history(conn.pk),
        }
        for conn in signers.accounts()
    ]
    return render(
        request,
        "ledger/bank_signers.html",
        {
            "rows": rows,
            "can_manage": can_manage,
            "people": signers.eligible_people() if can_manage else [],
            "resolutions": _resolutions() if can_manage else [],
            "off_board": signers.off_board_signers(),
            "threshold": threshold,
            "citation": citation,
            "check_account_id": signers.check_account_id(),
            "typed": typed,
            "today": timezone.localdate(),
        },
        status=status,
    )


@login_required
def finance_duties(request):
    policy.require(request.user, "controls.view")
    from core import board_matrix

    # b068 (WD-BOARD-037): the page says the same as Board permissions about
    # what offices allow, with how many actions the board has narrowed now.
    return render(
        request,
        "ledger/finance_duties.html",
        {**duties.build(), "narrowed_count": len(board_matrix.current(request.user))},
    )
