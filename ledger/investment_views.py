"""Investments pages (0.54.0): Finance overview → Investments.

Board, manager and auditor read the holdings ("investments.view": the last
four digits of an account at most); the board records purchases, interest,
redemptions and rollovers and links bank lines ("investments.manage"); a
different board member approves a purchase with reserve money
("investments.approve"). Owners never open these pages: they see the fund
totals in the reserve figure on Budget and reserves.
"""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core import approval_rules, policy
from core.money import parse_cents
from ledger import investments as inv_mod
from ledger.books import funds
from ledger.models import BankTransaction
from ledger.models_investments import (
    InterestPaid,
    Investment,
    InvestmentEvent,
    InvestmentKind,
)


def _date(value: str, what: str) -> datetime.date | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise inv_mod.InvestmentError(f"Give the {what} as a date.") from exc


def _cents(value: str, what: str, *, required: bool = True) -> int | None:
    value = (value or "").strip()
    if not value:
        if required:
            raise inv_mod.InvestmentError(f"Give the {what}.")
        return None
    try:
        return parse_cents(value)
    except ValueError as exc:
        raise inv_mod.InvestmentError(f"Give the {what} like 1250.00") from exc


def _rate(value: str) -> int:
    value = (value or "").strip().rstrip("%").strip()
    try:
        return parse_cents(value)
    except ValueError as exc:
        raise inv_mod.InvestmentError("Give the rate as a percent, like 4.25") from exc


def _connection(value: str):
    if not (value or "").strip():
        return None
    setup = funds.setup_for(int(value) if value.isdigit() else 0)
    if setup is None:
        raise inv_mod.InvestmentError("Choose one of the association's bank accounts.")
    return setup.connection


def _line(value: str):
    if not (value or "").strip():
        return None
    if not value.isdigit():
        raise inv_mod.InvestmentError("Choose a bank line from the list.")
    line = BankTransaction.objects.filter(pk=int(value)).select_related("connection").first()
    if line is None or funds.setup_for(line.connection_id) is None:
        raise inv_mod.InvestmentError("Choose a bank line from the list.")
    return line


def _bank_accounts() -> list[dict]:
    return [
        {
            "id": s.connection_id,
            "name": s.connection.display_name,
            "last_four": s.connection.account_last_four,
            "fund": funds.FUND_LABELS.get(s.fund, s.fund),
        }
        for s in funds.accounts()
    ]


def _money_out_lines(limit: int = 30) -> list:
    """Recent bank lines not yet in the books with money leaving: what a
    purchase may be linked to (date, amount and account only)."""
    from ledger.books.coding import unhandled_lines

    return [ln for ln in unhandled_lines() if ln.amount_cents < 0][-limit:][::-1]


@login_required
def investments(request):
    policy.require(request.user, "investments.view")
    user = request.user
    if request.method == "POST":
        policy.require(user, "investments.manage")
        p = request.POST
        try:
            inv = inv_mod.record_purchase(
                kind=p.get("kind", ""),
                institution=p.get("institution", ""),
                last_four=p.get("last_four", ""),
                fund=p.get("fund", ""),
                purchased_on=_date(p.get("purchased_on", ""), "purchase date"),
                principal_cents=_cents(p.get("principal", ""), "amount invested"),
                rate_bp=_rate(p.get("rate", "")),
                matures_on=_date(p.get("matures_on", ""), "maturity date"),
                interest_paid=p.get("interest_paid", ""),
                connection=_connection(p.get("connection", "")),
                line=_line(p.get("line", "")),
                note=p.get("note", ""),
                actor=user,
                request=request,
            )
        except inv_mod.InvestmentError as exc:
            messages.error(request, str(exc))
            return redirect("investments")
        if inv_mod.status(inv) == inv_mod.AWAITING:
            alone = policy.can(user, "investments.approve") and approval_rules.starter_could_finish(
                inv_mod.RULE,
                user,
                started_at=inv.recorded_at,
                amount_cents=None if inv.fund == funds.Fund.RESERVE else inv.principal_cents,
            )
            messages.success(
                request,
                "Purchase recorded, not posted yet: approve it below, or another board member does."
                if alone
                else "Purchase recorded: a second board member approves it before it is posted.",
            )
        else:
            messages.success(request, "Purchase recorded and posted.")
        return redirect("investment_detail", pk=inv.pk)
    today = timezone.localdate()
    rows = inv_mod.rows(today)
    held = [r for r in rows if r.open]
    return render(
        request,
        "ledger/investments.html",
        {
            "held": held,
            "past": [r for r in rows if not r.open and r.status != inv_mod.AWAITING],
            "awaiting": [r for r in rows if r.status == inv_mod.AWAITING],
            "by_fund": inv_mod.fund_totals_rows(),
            "maturing": {r.inv.pk for r in inv_mod.maturing(today)},
            "can_manage": policy.can(user, "investments.manage"),
            "kinds": InvestmentKind.choices,
            "paid": InterestPaid.choices,
            "fund_choices": [(f, funds.FUND_LABELS[f]) for f in funds.FUNDS],
            "bank_accounts": _bank_accounts(),
            "lines": _money_out_lines() if policy.can(user, "investments.manage") else [],
            "today": today,
        },
    )


@login_required
def investment_detail(request, pk):
    policy.require(request.user, "investments.view")
    user = request.user
    inv = get_object_or_404(Investment, pk=pk)
    if request.method == "POST":
        action = request.POST.get("action", "")
        p = request.POST
        try:
            if action in ("approve", "decline"):
                policy.require(user, "investments.approve")
                inv_mod.decide_purchase(
                    inv,
                    approve=action == "approve",
                    note=p.get("note", ""),
                    actor=user,
                    request=request,
                )
                messages.success(
                    request, "Purchase approved and posted." if action == "approve" else "Declined."
                )
            elif action == "interest":
                policy.require(user, "investments.manage")
                inv_mod.record_interest(
                    inv,
                    on=_date(p.get("on", ""), "date"),
                    cents=_cents(p.get("amount", ""), "interest"),
                    reinvested=p.get("how") == "reinvested",
                    connection=_connection(p.get("connection", "")),
                    line=_line(p.get("line", "")),
                    actor=user,
                    request=request,
                )
                messages.success(request, "Interest recorded.")
            elif action == "redeem":
                policy.require(user, "investments.manage")
                inv_mod.record_redemption(
                    inv,
                    on=_date(p.get("on", ""), "date"),
                    principal_cents=_cents(p.get("principal", ""), "principal", required=False),
                    interest_cents=_cents(p.get("interest", ""), "interest", required=False) or 0,
                    connection=_connection(p.get("connection", "")),
                    line=_line(p.get("line", "")),
                    actor=user,
                    request=request,
                )
                messages.success(request, "Redemption recorded.")
            elif action == "rollover":
                policy.require(user, "investments.manage")
                new = inv_mod.record_rollover(
                    inv,
                    on=_date(p.get("on", ""), "date"),
                    interest_cents=_cents(p.get("interest", ""), "interest", required=False) or 0,
                    rate_bp=_rate(p.get("rate", "")),
                    matures_on=_date(p.get("matures_on", ""), "new maturity date"),
                    last_four=p.get("last_four", ""),
                    actor=user,
                    request=request,
                )
                messages.success(request, "Rolled over: this is the new holding.")
                return redirect("investment_detail", pk=new.pk)
            elif action in ("link", "reverse"):
                policy.require(user, "investments.manage")
                event = get_object_or_404(InvestmentEvent, pk=p.get("event") or 0, investment=inv)
                if action == "link":
                    line = _line(p.get("line", ""))
                    if line is None:
                        raise inv_mod.InvestmentError("Choose the bank line.")
                    inv_mod.link_line(event, line, actor=user, request=request)
                    messages.success(request, "Linked to the bank line.")
                else:
                    inv_mod.reverse_event(
                        event, reason=p.get("reason", ""), actor=user, request=request
                    )
                    messages.success(request, "Reversed.")
            else:
                raise Http404
        except inv_mod.InvestmentError as exc:
            messages.error(request, str(exc))
        return redirect("investment_detail", pk=inv.pk)
    today = timezone.localdate()
    st = inv_mod.status(inv, today)
    events = list(
        inv.events.select_related("connection", "bank_link__transaction", "reverses").order_by(
            "posted_on", "id"
        )
    )
    reversed_ids = {e.reverses_id for e in events if e.reverses_id}
    can_manage = policy.can(user, "investments.manage")
    rows = []
    for e in events:
        link = getattr(e, "bank_link", None)  # none: RelatedObjectDoesNotExist
        standing = not e.reverses_id and e.pk not in reversed_ids
        rows.append(
            {
                "e": e,
                "link": link,
                "standing": standing,
                "reversible": can_manage and standing and inv_mod.reversible(e),
                "candidates": (
                    inv_mod.candidate_lines(e, e.connection_id)
                    if can_manage and standing and e.cash_cents and link is None
                    else []
                ),
            }
        )
    decision = inv_mod.decision_of(inv)
    return render(
        request,
        "ledger/investment_detail.html",
        {
            "inv": inv,
            "title": inv_mod.describe(inv),
            "status": st,
            "status_label": inv_mod.STATUS_LABELS[st],
            "open": st in (inv_mod.ACTIVE, inv_mod.MATURED),
            "principal": inv_mod.principal_now(inv),
            "interest": inv_mod.interest_earned(inv),
            "rows": rows,
            "decision": decision,
            "rolled_into": Investment.objects.filter(rolled_from=inv).order_by("-id").first(),
            "can_manage": can_manage,
            "can_decide": st == inv_mod.AWAITING and policy.can(user, "investments.approve"),
            "own_record": inv.recorded_by_id == user.pk,
            "finish_alone": approval_rules.starter_could_finish(
                inv_mod.RULE,
                user,
                started_at=inv.recorded_at,
                amount_cents=None if inv.fund == funds.Fund.RESERVE else inv.principal_cents,
            ),
            "fund_label": funds.FUND_LABELS.get(inv.fund, inv.fund),
            "bank_accounts": _bank_accounts(),
            "today": today,
        },
    )
