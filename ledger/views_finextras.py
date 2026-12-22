"""Finance extras (0.55): loans between funds, petty cash, payment slips and
the reserve study import. Each page checks its permission first; homes are
read through scoped querysets (another home is 404)."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from community.models import Lot
from core import approval_rules, policy
from core.money import parse_cents
from ledger import interfund, payment_slips, petty_cash, reserve_import
from ledger.books.models import Fund
from ledger.models_finextras import (
    InterfundLoan,
    InterfundLoanMovement,
    PettyCashReceipt,
    ReserveStudyImport,
)


def _date(value):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _cents(value, what="the amount"):
    try:
        # parse_cents takes a leading "$" and real thousands separators;
        # "12,50" is refused, never read as 1250 (CodeRabbit sweep).
        return parse_cents((value or "").strip())
    except ValueError as exc:
        raise ValueError(f"Check {what} (dollars, e.g. 1250.00).") from exc


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# --- Loans between funds -------------------------------------------------------------------------


@login_required
def interfund_loans(request):
    policy.require(request.user, "interfund.view")
    user = request.user
    if request.method == "POST":
        try:
            principal = _cents(request.POST.get("principal"), "the amount lent")
            first = _date(request.POST.get("first_due"))
            if first is None:
                raise interfund.LoanError("Give the first repayment's date.")
            schedule = interfund.even_schedule(principal, first, _int(request.POST.get("count"), 0))
            loan = interfund.propose(
                lender_fund=request.POST.get("lender_fund", ""),
                borrower_fund=request.POST.get("borrower_fund", ""),
                principal_cents=principal,
                purpose=request.POST.get("purpose", ""),
                resolution=request.POST.get("resolution", ""),
                schedule=schedule,
                actor=user,
                request=request,
            )
        except (interfund.LoanError, ValueError) as exc:
            messages.error(request, str(exc))
            return redirect("interfund_loans")
        messages.success(request, f"Loan {loan.number} proposed.")
        return redirect("interfund_loan", pk=loan.pk)
    rows = [
        (loan, interfund.status(loan), interfund.balance(loan), interfund.next_due(loan))
        for loan in interfund.loans()
    ]
    return render(
        request,
        "ledger/finextras/loans.html",
        {
            "rows": rows,
            "can_propose": policy.can(user, "interfund.propose"),
            "funds": Fund.choices,
            "today": timezone.localdate(),
        },
    )


@login_required
def interfund_loan(request, pk):
    policy.require(request.user, "interfund.view")
    user = request.user
    loan = get_object_or_404(InterfundLoan, pk=pk)
    if request.method == "POST":
        action = request.POST.get("do", "")
        try:
            if action == "approve":
                interfund.approve(
                    loan, note=request.POST.get("note", ""), actor=user, request=request
                )
            elif action == "refuse":
                interfund.refuse(
                    loan, note=request.POST.get("note", ""), actor=user, request=request
                )
            elif action == "move":
                interfund.record_movement(
                    loan,
                    kind=request.POST.get("kind", ""),
                    lender_line_id=_int(request.POST.get("lender_line")),
                    borrower_line_id=_int(request.POST.get("borrower_line")),
                    actor=user,
                    request=request,
                )
            else:
                raise Http404
        except interfund.LoanError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Saved.")
        return redirect("interfund_loan", pk=loan.pk)
    status = interfund.status(loan)
    b = interfund.balance(loan)
    kind = (
        InterfundLoanMovement.ADVANCE
        if b.advanced < loan.principal_cents
        else InterfundLoanMovement.REPAYMENT
    )
    if request.GET.get("kind") in (InterfundLoanMovement.ADVANCE, InterfundLoanMovement.REPAYMENT):
        kind = request.GET["kind"]
    can_move = status == "approved" and policy.can(user, "interfund.record")
    repaid = b.repaid
    schedule = []
    running = 0
    for i in loan.installments.all():
        running += i.amount_cents
        schedule.append(
            (
                i,
                "paid"
                if running <= repaid
                else ("due" if i.due_on <= timezone.localdate() else ""),
            )
        )
    return render(
        request,
        "ledger/finextras/loan.html",
        {
            "loan": loan,
            "status": status,
            "balance": b,
            "schedule": schedule,
            "movements": interfund.standing_movements(loan),
            "decision": loan.decision if status not in ("waiting",) else None,
            "can_decide": status == "waiting"
            and policy.can(user, "interfund.approve")
            and (
                loan.proposed_by_id != user.pk
                # Its approval rule (D181): the proposer alone after the notice.
                or (
                    approval_rules.starter_may_approve(interfund.RULE)
                    and not approval_rules.notice_waiting(interfund.RULE, loan.proposed_at)
                )
            ),
            "can_withdraw": status == "waiting" and loan.proposed_by_id == user.pk,
            "can_move": can_move,
            "kind": kind,
            "lines": interfund.line_choices(loan, kind) if can_move else None,
            "words": interfund.FUND_WORDS,
        },
    )


# --- Petty cash ----------------------------------------------------------------------------------


@login_required
def petty_cash_page(request):
    policy.require(request.user, "petty_cash.view")
    user = request.user
    if request.method == "POST":
        action = request.POST.get("do", "")
        try:
            if action == "setup":
                from django.contrib.auth import get_user_model

                custodian = (
                    get_user_model().objects.filter(pk=_int(request.POST.get("custodian"))).first()
                )
                petty_cash.set_up(
                    custodian=custodian,
                    float_cents=_cents(request.POST.get("float"), "the float"),
                    from_on=_date(request.POST.get("from_on")),
                    note=request.POST.get("note", ""),
                    actor=user,
                    request=request,
                )
            elif action == "receipt":
                petty_cash.record_receipt(
                    spent_on=_date(request.POST.get("spent_on")),
                    amount_cents=_cents(request.POST.get("amount")),
                    account=request.POST.get("account", ""),
                    paid_to=request.POST.get("paid_to", ""),
                    description=request.POST.get("description", ""),
                    actor=user,
                    request=request,
                )
            elif action == "reverse":
                receipt = get_object_or_404(PettyCashReceipt, pk=_int(request.POST.get("receipt")))
                petty_cash.reverse_receipt(
                    receipt, reason=request.POST.get("reason", ""), actor=user, request=request
                )
            elif action == "replenish":
                petty_cash.replenish(
                    on=_date(request.POST.get("on")),
                    check_number=request.POST.get("check_number", ""),
                    actor=user,
                    request=request,
                )
            elif action == "count":
                petty_cash.count(
                    counted_on=_date(request.POST.get("counted_on")),
                    cash_cents=_cents(request.POST.get("cash"), "the cash counted"),
                    note=request.POST.get("note", ""),
                    actor=user,
                    request=request,
                )
            else:
                raise Http404
        except (petty_cash.PettyCashError, ValueError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Saved.")
        return redirect("petty_cash")
    setup = petty_cash.current_setup()
    custodians = []
    if policy.can(user, "petty_cash.manage"):
        from community.models import Person
        from core.scoping import system_access

        with system_access("petty cash custodian choices"):
            people = list(Person.objects.filter(user__isnull=False).select_related("user"))
        custodians = [p for p in people if policy.can(p.user, "petty_cash.record")]
    reversed_ids = set(
        PettyCashReceipt.objects.filter(reverses__isnull=False).values_list(
            "reverses_id", flat=True
        )
    )
    return render(
        request,
        "ledger/finextras/petty_cash.html",
        {
            "setup": setup,
            "receipts": list(petty_cash.outstanding_receipts()),
            "recent": PettyCashReceipt.objects.order_by("-spent_on", "-id")[:30],
            "reversed_ids": reversed_ids,
            "outstanding": petty_cash.outstanding_cents(),
            "expected": petty_cash.expected_cash_cents(),
            "replenishments": petty_cash.PettyCashReplenishment.objects.order_by("-on", "-id")[:12],
            "counts": petty_cash.PettyCashCount.objects.select_related("counted_by")[:12],
            "counted": petty_cash.counted_this_month(),
            "accounts": [c.account for c in petty_cash._expense_choices()],
            "custodians": custodians,
            "can_manage": policy.can(user, "petty_cash.manage"),
            "can_record": setup is not None and petty_cash._may_record(user, setup),
            "can_count": setup is not None
            and policy.can(user, "petty_cash.record")
            and setup.custodian_id != user.pk,
            "today": timezone.localdate(),
        },
    )


# --- Payment slips -------------------------------------------------------------------------------


def _pdf(data: bytes, name: str) -> HttpResponse:
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


def _year(request) -> int:
    today = timezone.localdate()
    year = _int(request.GET.get("year"), today.year)
    if year not in payment_slips.years(today):
        raise Http404
    return year


@login_required
def payment_slips_page(request):
    policy.require(request.user, "payment_slips.print")
    from payments.services import checks_accepted

    checks_ok = checks_accepted(request)
    if request.GET.get("download") and checks_ok:
        year = _year(request)
        which = request.GET.get("lot", "all")
        if which == "all":
            lots = payment_slips.homes()
        else:
            lots = [get_object_or_404(Lot.objects.for_user(request.user), pk=_int(which, -1))]
        if not lots:
            raise Http404
        return _pdf(
            payment_slips.pdf_for(lots, year, actor=request.user, request=request),
            f"payment-slips-{year}.pdf",
        )
    return render(
        request,
        "ledger/finextras/payment_slips.html",
        {
            "homes": payment_slips.homes(),
            "years": payment_slips.years(timezone.localdate()),
            # Owner, 2026-12-01: no slips while checks are not accepted.
            "checks_ok": checks_ok,
        },
    )


@login_required
def my_payment_slips(request, lot_id):
    """An owner's own home only (another home is 404)."""
    policy.require(request.user, "ledger.view_own")
    if lot_id not in policy.roles_for(request.user).account_lot_ids:
        raise Http404
    from payments.services import checks_accepted

    if not checks_accepted(request):
        raise Http404  # checks are not accepted: no slips to mail (owner, 2026-12-01)
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=lot_id)
    year = _year(request)
    return _pdf(
        payment_slips.pdf_for([lot], year, actor=request.user, request=request),
        f"payment-slips-{year}.pdf",
    )


# --- Reserve study import ------------------------------------------------------------------------


@login_required
def reserve_import_page(request):
    policy.require(request.user, "reserves.import")
    if request.method == "POST":
        upload = request.FILES.get("file")
        try:
            if upload is None:
                raise reserve_import.ReserveImportError("Choose the CSV file.")
            if not upload.name.lower().endswith(".csv"):
                raise reserve_import.ReserveImportError("Upload the list as a .csv file.")
            if upload.size > reserve_import.MAX_BYTES:
                raise reserve_import.ReserveImportError(
                    "The file is too large for a component list (256 KB at most)."
                )
            study = reserve_import.upload(
                data=upload.read(reserve_import.MAX_BYTES + 1),
                study_name=request.POST.get("study_name", ""),
                actor=request.user,
                request=request,
            )
        except reserve_import.ReserveImportError as exc:
            messages.error(request, str(exc))
            return redirect("reserve_import")
        return redirect("reserve_import_detail", pk=study.pk)
    return render(
        request,
        "ledger/finextras/reserve_import.html",
        {
            "imports": ReserveStudyImport.objects.select_related("uploaded_by")[:20],
            "header": reserve_import.HEADER,
        },
    )


@login_required
def reserve_import_template(request):
    policy.require(request.user, "reserves.import")
    response = HttpResponse(reserve_import.template_csv(), content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="reserve-study-template.csv"'
    return response


@login_required
def reserve_import_detail(request, pk):
    policy.require(request.user, "reserves.import")
    study = get_object_or_404(ReserveStudyImport, pk=pk)
    if request.method == "POST":
        action = request.POST.get("do", "")
        try:
            if action == "apply":
                d = reserve_import.apply(study, actor=request.user, request=request)
                messages.success(
                    request,
                    f"Reserve plan updated: {d.added} added, {d.changed} changed. "
                    "Adopt the plan when the board is ready.",
                )
                return redirect("reserve_plan")
            if action == "discard":
                reserve_import.discard(study, actor=request.user, request=request)
                messages.success(request, "Import discarded; the plan is unchanged.")
                return redirect("reserve_import")
            raise Http404
        except reserve_import.ReserveImportError as exc:
            messages.error(request, str(exc))
        return redirect("reserve_import_detail", pk=study.pk)
    decided = reserve_import.decided(study)
    return render(
        request,
        "ledger/finextras/reserve_import_detail.html",
        {
            "study": study,
            "decision": study.decision if decided else None,
            "diff": None if decided else reserve_import.diff(study),
            "can_apply": not decided and policy.can(request.user, "reserves.manage"),
        },
    )
