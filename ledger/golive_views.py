"""Go-live pages (D169): the collection stage carried over (a form on
the Collections page), Opening statements and Possible double payments
(both opened from the Finance overview). Board only; owners get 403."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.models import Account, Lot
from core import background, policy
from documents.attachments import pdf_response
from ledger import carried_stage, double_payments, opening_statements


def _date(value: str) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


# --- The collection stage carried over ---------------------------------------------------


@login_required
@require_POST
def collection_carry_over(request, pk):
    policy.require(request.user, "collections.carry_over")
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    stage = request.POST.get("stage", "")
    raw_date = request.POST.get("last_notice_on", "")
    on = _date(raw_date)
    if raw_date.strip() and on is None:
        messages.error(request, "Enter the last notice's date as a date.")
        return redirect(reverse("collections") + "#carried")
    try:
        rec = carried_stage.record(
            lot,
            stage=stage,
            last_notice_on=on,
            citation=request.POST.get("citation", ""),
            reason=request.POST.get("reason", ""),
            actor=request.user,
            request=request,
        )
    except carried_stage.CarriedStageError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Recorded." if rec is not None else "Nothing changed: that stage is already recorded.",
        )
    return redirect(reverse("collections") + f"#carried-{lot.pk}")


# --- Opening statements ---------------------------------------------------------------------


def _day(request) -> datetime.date:
    return _date(request.POST.get("day") or request.GET.get("day")) or (
        opening_statements.default_day()
    )


@login_required
def opening_statements_page(request):
    policy.require(request.user, "statements.opening_send")
    day = _day(request)
    if request.method == "POST":
        # Made and emailed on the worker (owner 2026-12-04); this page shows
        # the progress. The preview's fingerprint keys the run, so a double
        # press or reload finds the same one.
        try:
            _, created = opening_statements.queue_send(
                day=day,
                expect=request.POST.get("expect", ""),
                actor=request.user,
                page=reverse("opening_statements"),
            )
        except opening_statements.OpeningStatementError as exc:
            messages.error(request, str(exc))
        else:
            if created:
                messages.success(request, "The opening statements are being sent: see below.")
        return redirect(f"{request.path}?day={day.isoformat()}#send-run")
    plan = opening_statements.plan(day)
    run = opening_statements.send_run()
    from ledger.books.funds import books_start

    return render(
        request,
        "ledger/opening_statements.html",
        {
            "plan": plan,
            "counts": plan.counts(),
            "fingerprint": opening_statements.fingerprint(plan),
            "day": day,
            "books_start": books_start(),
            "sent": opening_statements.sent_rows(),
            "today": timezone.localdate(),
            "send_run": background.shown(run),
            "send_busy": bool(run and not run.finished),
        },
    )


@login_required
def opening_statement_sample(request):
    policy.require(request.user, "statements.opening_send")
    data = opening_statements.sample_pdf(_day(request))
    if data is None:
        raise Http404
    return pdf_response(data, "opening-statement-sample.pdf")


@login_required
@require_POST
def opening_statement_resend(request, pk):
    policy.require(request.user, "statements.opening_send")
    account = get_object_or_404(Account.objects.for_user(request.user), pk=pk)
    try:
        result = opening_statements.resend(account, actor=request.user, request=request)
    except opening_statements.OpeningStatementError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Opening statement sent again: {result['emails']} email(s), "
            f"{result['letters']} paper letter(s).",
        )
    return redirect("opening_statements")


# --- Possible double payments -----------------------------------------------------------


@login_required
def double_payments_page(request):
    policy.require(request.user, "payments.double_check")
    return render(
        request,
        "ledger/double_payments.html",
        {
            "rows": double_payments.rows_for(request.user),
            "window": double_payments.window(),
            "window_days": double_payments.WINDOW_DAYS,
        },
    )


@login_required
@require_POST
def double_payment_check(request, pk):
    policy.require(request.user, "payments.double_check")
    account = get_object_or_404(Account.objects.for_user(request.user), pk=pk)
    try:
        double_payments.mark_checked(
            account.pk,
            request.POST.get("month", ""),
            note=request.POST.get("note", ""),
            actor=request.user,
            request=request,
        )
    except double_payments.DoublePaymentError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Marked checked.")
    return redirect("double_payments")
