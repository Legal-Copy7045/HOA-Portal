"""Go-live pages (D169): the collection stage carried over (a form on
the Collections page), Opening statements and Possible double payments
(both opened from the Finance overview). Board only; owners get 403."""

from __future__ import annotations

import datetime
import secrets

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, csrf_protect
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


# --- Opening balances (G4) ---------------------------------------

OPENING_SESSION = "ledger_opening_import"


def _opening_page(request, *, result=None, error: str = "", status: int = 200):
    from core import delayed
    from ledger import opening_import
    from ledger.books.funds import books_start

    waiting = opening_import.pending()
    checked = request.session.get(OPENING_SESSION) if result is not None and result.ok else None
    return render(
        request,
        "ledger/opening_import.html",
        {
            "result": result,
            "checked": checked,
            "error": error,
            "waiting": delayed.state(waiting) if waiting is not None else None,
            "can_agree": bool(
                waiting is not None
                and policy.roles_for(request.user).has(policy.BOARD)
                and delayed.could_agree(waiting, request.user)
            ),
            "waiting_lines": (
                opening_import.waiting_lines(waiting, request.user) if waiting is not None else []
            ),
            "own_left_out": _own_left_out(request.user, checked),
            "posted": opening_import.posted(),
            "books_start": books_start(),
            "today": timezone.localdate(),
            "max_kb": opening_import.MAX_BYTES // 1000,
        },
        status=status,
    )


def _own_left_out(user, checked) -> list[str]:
    """The checked file's homes that are the board member's own (D65): sent
    without them, for another board member to load."""
    from community.models import Lot
    from core.scoping import system_access
    from ledger import opening_import

    if not checked:
        return []
    ids = opening_import.own_lot_ids(
        user,
        [line[0] for line in checked.get("lines", [])],
        datetime.date.fromisoformat(checked["as_of"]),
    )
    if not ids:
        return []
    with system_access("opening balances: own homes"):
        return sorted(lot.label for lot in Lot.objects.filter(pk__in=ids))


@csrf_exempt  # so the size limit is in place before the body is read; checked below
@login_required
def opening_import_page(request):
    """G4 (go-live plan, owner 2026-12-21): each home's opening balance
    from the final ledger handed over, checked in a dry run, sent by one board
    member and posted when a different board member agrees."""
    from core.uploads import limit_uploads
    from ledger import opening_import

    policy.require(request.user, opening_import.PERMISSION)
    if request.method != "POST":
        request.session.pop(OPENING_SESSION, None)
        return _opening_page(request)
    if not limit_uploads(request, opening_import.MAX_BYTES):
        return _opening_page(request, error="The file is too large.", status=413)
    return _opening_post(request)


@csrf_protect
def _opening_post(request):
    from ledger import opening_import

    if getattr(request, "upload_too_large", False):
        return _opening_page(request, error="The file is too large.", status=413)
    if request.POST.get("step") == "send":
        checked = request.session.get(OPENING_SESSION)
        if not checked:
            return _opening_page(request, error="Check the file first.", status=400)
        if request.POST.get("draft", "") != checked.get("draft"):
            # Another file was checked since, in another tab: what is sent is
            # always what this page showed (#452).
            return _opening_page(
                request,
                error="Another file was checked after this one. Check this file again.",
                status=400,
            )
        try:
            opening_import.send(
                actor=request.user,
                request=request,
                lines=checked["lines"],
                as_of=datetime.date.fromisoformat(checked["as_of"]),
                citation=request.POST.get("citation", ""),
            )
        except opening_import.ImportError_ as exc:
            messages.error(request, str(exc))
            return redirect("ledger_opening_import")
        request.session.pop(OPENING_SESSION, None)
        messages.success(
            request,
            "Sent. The balances are posted when a different board member agrees here; the board "
            "has been told.",
        )
        return redirect("ledger_opening_import")
    uploaded = request.FILES.get("file")
    data = uploaded.read() if uploaded is not None else b""
    as_of = _date(request.POST.get("as_of", ""))
    result = opening_import.check(data, as_of=as_of)
    if result.ok:
        request.session[OPENING_SESSION] = {
            "draft": secrets.token_hex(8),
            "as_of": as_of.isoformat(),
            "lines": opening_import.lines_of(result),
        }
    else:
        request.session.pop(OPENING_SESSION, None)
    return _opening_page(request, result=result)
