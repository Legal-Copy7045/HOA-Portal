"""Pages for bad-debt write-offs and what the association owes (0.55.0).

Each service checks its own permission; these views fetch records through
scoped managers only (owners see no write-off: ``WriteOff.scope_for_owner``
is empty, so a write-off page is 404 for them)."""

from __future__ import annotations

import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.models import Lot
from core import approval_rules, conflicts, policy
from core.money import MoneyField
from ledger import accounts as ledger_accounts
from ledger import payables, writeoffs
from ledger.models import WriteOff, WriteOffLien, WriteOffReason


def _finance(request):
    policy.require(request.user, "finance.view")


class WriteOffForm(forms.Form):
    reason = forms.ChoiceField(label="Why they cannot be collected", choices=WriteOffReason.choices)
    citation = forms.CharField(
        label="Collection policy or board resolution",
        max_length=300,
        help_text='The section or resolution that allows it, e.g. "Collection policy §6" or '
        '"Resolution 2026-31".',
    )
    lien = forms.ChoiceField(label="Lien", choices=WriteOffLien.choices, widget=forms.RadioSelect)
    note = forms.CharField(
        label="Note for the board",
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="The facts the board decides on (e.g. the discharge date). Never shown to "
        "the owner.",
    )


class RecoveryForm(forms.Form):
    amount_cents = MoneyField(label="Amount received ($)")
    received_on = forms.DateField(
        label="Received on", widget=forms.DateInput(attrs={"type": "date"})
    )
    method = forms.ChoiceField(
        label="How",
        choices=[
            ("check", "Check"),
            ("ach", "Bank transfer"),
            ("cash", "Cash"),
            ("other", "Other"),
        ],
    )
    reference = forms.CharField(
        label="Check number or reference",
        required=False,
        max_length=40,
        help_text="Never an account number.",
    )


class CreditRecoveryForm(forms.Form):
    amount_cents = MoneyField(label="Credit to apply ($)")


@login_required
def writeoffs_list(request):
    _finance(request)
    items = writeoffs.rows()
    today = timezone.localdate()
    from ledger.books.periods import fiscal_year_of

    year = fiscal_year_of(today)
    years = [(y, writeoffs.year_totals(y)) for y in range(year, year - 3, -1)]
    return render(
        request,
        "ledger/writeoffs.html",
        {
            "waiting": [r for r in items if r["status"] == writeoffs.PROPOSED],
            "approved": [r for r in items if r["status"] == writeoffs.APPROVED],
            "declined": [r for r in items if r["status"] == writeoffs.DECLINED],
            "years": years,
        },
    )


@login_required
def writeoff_new(request, pk):
    policy.require(request.user, "writeoff.propose")
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    lot_accounts = ledger_accounts.lot_accounts(lot.pk)
    current = ledger_accounts.current_account_id(lot.pk)
    try:
        account_id = int(request.POST.get("account") or request.GET.get("account") or current or 0)
    except ValueError:
        account_id = current or 0
    if account_id not in {a.pk for a in lot_accounts}:
        account_id = current
    charges = writeoffs.candidates(lot.pk, account_id)
    initial = {"lien": WriteOffLien.KEPT if writeoffs._lien_open(lot.pk) else WriteOffLien.NONE}
    form = WriteOffForm(request.POST or None, initial=initial)
    chosen = request.POST.getlist("charge") if request.method == "POST" else []
    if request.method == "POST" and form.is_valid():
        try:
            wo = writeoffs.propose(
                lot=lot,
                account_id=account_id,
                charge_ids=chosen,
                actor=request.user,
                request=request,
                **form.cleaned_data,
            )
        except writeoffs.WriteOffError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(
                request,
                "Proposed. It waits in the other board members' My items for one of them to "
                "approve it; you can also put it on the board agenda.",
            )
            return redirect("writeoff_detail", pk=wo.pk)
    return render(
        request,
        "ledger/writeoff_new.html",
        {
            "lot": lot,
            "form": form,
            "charges": charges,
            "chosen": {str(c) for c in chosen},
            "lot_accounts": lot_accounts,
            "account_id": account_id,
            "lien_open": initial["lien"] == WriteOffLien.KEPT,
            **conflicts.page_context(request.user, lot),
        },
        status=400 if request.method == "POST" else 200,
    )


@login_required
def writeoff_detail(request, pk):
    _finance(request)
    wo = get_object_or_404(
        WriteOff.objects.for_user(request.user).select_related("lot", "proposed_by"), pk=pk
    )
    info = writeoffs.overview(wo)
    own = conflicts.page_context(request.user, wo)
    user = request.user
    approved = info["status"] == writeoffs.APPROVED
    from governance import record_sources

    return render(
        request,
        "ledger/writeoff_detail.html",
        {
            **info,
            **own,
            "can_decide": info["status"] == writeoffs.PROPOSED
            and policy.can(user, "writeoff.approve")
            and not conflicts.bars_decision(user, wo),
            "proposer": wo.proposed_by_id == user.pk,
            # The proposer sees Approve only when they could finish it alone
            # (the rule, setup mode, sole board member); otherwise "Waiting
            # for another board member", never a button that refuses them.
            "proposer_alone": wo.proposed_by_id == user.pk
            and approval_rules.starter_could_finish(writeoffs.RULE, user, started_at=wo.created_at),
            # Owner report 2026-12-12: "Put on the board agenda" (D204).
            "put_agenda": record_sources.put_offer(user, "writeoff", wo),
            "can_recover": approved
            and info["unrecovered_cents"] > 0
            and policy.can(user, "writeoff.recover")
            and not own["own_matter"],
            "can_apply_credit": approved
            and info["unrecovered_cents"] > 0
            and info["credit_cents"] > 0
            and policy.can(user, "writeoff.apply_credit")
            and not own["own_matter"],
            "recovery_form": RecoveryForm(initial={"received_on": timezone.localdate()}),
            "credit_form": CreditRecoveryForm(
                initial={"amount_cents": min(info["credit_cents"], info["unrecovered_cents"])}
            ),
        },
    )


@login_required
@require_POST
def writeoff_action(request, pk, action):
    _finance(request)
    wo = get_object_or_404(WriteOff.objects.for_user(request.user), pk=pk)
    note = request.POST.get("note", "")
    try:
        if action == "approve":
            writeoffs.approve(wo, note=note, actor=request.user, request=request)
            messages.success(
                request, "Approved. The charges are written off; collections on them stop."
            )
        elif action == "decline":
            writeoffs.decline(wo, note=note, actor=request.user, request=request)
            messages.success(request, "Declined. The charges stay open.")
        elif action == "recover":
            form = RecoveryForm(request.POST)
            if not form.is_valid():
                raise writeoffs.WriteOffError("Enter the amount, the date and how it was paid.")
            writeoffs.recover(wo, actor=request.user, request=request, **form.cleaned_data)
            messages.success(request, "Recorded as a recovery of written-off charges.")
        elif action == "credit":
            form = CreditRecoveryForm(request.POST)
            if not form.is_valid():
                raise writeoffs.WriteOffError("Enter the amount of credit to apply.")
            writeoffs.recover(
                wo,
                amount_cents=form.cleaned_data["amount_cents"],
                from_credit=True,
                actor=request.user,
                request=request,
            )
            messages.success(request, "The credit was applied as a recovery.")
        else:
            raise Http404
    except writeoffs.WriteOffError as exc:
        messages.error(request, str(exc))
    return redirect("writeoff_detail", pk=wo.pk)


# --- What the association owes ---------------------------------------------------------------


def _as_of(request) -> datetime.date:
    try:
        return datetime.date.fromisoformat(request.GET.get("as_of", ""))
    except ValueError:
        return timezone.localdate()


@login_required
def payables_aging(request):
    _finance(request)
    return render(request, "ledger/payables_aging.html", payables.aging(_as_of(request)))


def _vendor(request, pk):
    from operations.models import Vendor

    _finance(request)
    return get_object_or_404(Vendor.objects.all(), pk=pk)


@login_required
def vendor_statement(request, pk):
    vendor = _vendor(request, pk)
    return render(request, "ledger/vendor_statement.html", payables.vendor_statement(vendor))


@login_required
def vendor_statement_csv(request, pk):
    vendor = _vendor(request, pk)
    body = payables.statement_csv(vendor, actor=request.user, request=request)
    response = HttpResponse(body, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="vendor-{vendor.pk}-statement.csv"'
    return response
