"""The yearly summary pages and PDFs (D202; ``ledger/yearly_summary.py``).

* ``my_yearly_summary`` / ``_pdf``: an owner, household member or former
  owner, for a home they have (or had) their own time with; only their own
  eras. Another home, or one they never had, is not found.
* ``lot_yearly_summary`` / ``_pdf``: board, manager and auditor
  (``finance.view``, the home fetched through its scope): the whole year with
  every account's era marked. Read-only for everyone; the board's Send goes
  through Send statement (``statements.send``, never one's own home).
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from audit.services import record_event
from community.models import Lot
from core import conflicts, policy
from core.scoping import system_access
from documents.attachments import pdf_response
from ledger import letters
from ledger import yearly_summary as ys


def _owner_lot(request, lot_id: int):
    """The home, when the reader has (or had) their own time with it."""
    if not (
        policy.can(request.user, "ledger.view_own") or policy.can(request.user, "history.view_own")
    ):
        policy.require(request.user, "ledger.view_own")
    roles = policy.roles_for(request.user)
    if lot_id not in roles.account_lot_ids and lot_id not in {p[0] for p in roles.former_periods}:
        raise Http404
    with system_access("yearly summary: a home the reader has their own time with"):
        lot = get_object_or_404(Lot, pk=lot_id)
    first = ys.owner_first_day(request.user, lot)
    if first is None:
        raise Http404
    return lot, first


def _board_lot(request, pk: int):
    if not (policy.can(request.user, "finance.view") or policy.can(request.user, "ledger.manage")):
        policy.require(request.user, "finance.view")
    lot = get_object_or_404(Lot.objects.for_user(request.user), pk=pk)
    return lot, ys.board_first_day(lot)


def _year(request, first, back: str):
    offered = ys.years(first)
    try:
        return ys.read_year(request.GET.get("year"), offered), offered
    except ys.SummaryError as exc:
        messages.error(request, str(exc))
        raise _Back(back) from None


class _Back(Exception):
    def __init__(self, url: str):
        self.url = url


def _page(request, lot, summary, offered, *, pdf_url: str, back: str, send_url: str = ""):
    return render(
        request,
        "ledger/yearly_summary.html",
        {
            "lot": lot,
            "summary": summary,
            "years": offered,
            "pdf_url": pdf_url,
            "back": back,
            "send_url": send_url,
        },
    )


def _download(request, lot, summary, *, board: bool):
    record_event(
        "ledger.yearly_summary_downloaded",
        request=request,
        actor=request.user,
        target=lot,
        metadata={"lot_id": lot.pk, "year": summary.year, "board": board},
    )
    # No names in the file name.
    return pdf_response(
        letters.yearly_summary_pdf(summary),
        f"yearly-summary-lot-{lot.number}-{summary.year}.pdf",
    )


@login_required
@require_GET  # read-only: a POST is 405 (0.91.0 integration)
def my_yearly_summary(request, lot_id):
    lot, first = _owner_lot(request, lot_id)
    back = reverse("my_account")
    try:
        year, offered = _year(request, first, back)
    except _Back as b:
        return redirect(b.url)
    summary = ys.for_owner(request.user, lot, year)
    pdf_url = reverse("my_yearly_summary_pdf", args=[lot.pk]) + f"?year={year}"
    return _page(request, lot, summary, offered, pdf_url=pdf_url, back=back)


@login_required
@require_GET  # read-only: a POST is 405 (0.91.0 integration)
def my_yearly_summary_pdf(request, lot_id):
    lot, first = _owner_lot(request, lot_id)
    try:
        year, _offered = _year(request, first, reverse("my_yearly_summary", args=[lot.pk]))
    except _Back as b:
        return redirect(b.url)
    return _download(request, lot, ys.for_owner(request.user, lot, year), board=False)


def _send_url(request, lot, year: int) -> str:
    """Send statement with this year's summary, for the current owners only
    (statements.send; never one's own home, D65)."""
    from ledger import statement_send

    if not policy.can(request.user, "statements.send") or conflicts.own_matter(request.user, lot):
        return ""
    account = statement_send.current_account(lot)
    if account is None or account.opened_on.year > year or year > timezone.localdate().year:
        return ""
    return reverse("lot_statement_send", args=[lot.pk]) + f"?period=s{year:04d}"


@login_required
@require_GET  # read-only: a POST is 405 (0.91.0 integration)
def lot_yearly_summary(request, pk):
    lot, first = _board_lot(request, pk)
    back = reverse("lot_ledger", args=[lot.pk])
    try:
        year, offered = _year(request, first, back)
    except _Back as b:
        return redirect(b.url)
    summary = ys.for_board(request.user, lot, year)
    pdf_url = reverse("lot_yearly_summary_pdf", args=[lot.pk]) + f"?year={year}"
    return _page(
        request,
        lot,
        summary,
        offered,
        pdf_url=pdf_url,
        back=back,
        send_url=_send_url(request, lot, year),
    )


@login_required
@require_GET  # read-only: a POST is 405 (0.91.0 integration)
def lot_yearly_summary_pdf(request, pk):
    lot, first = _board_lot(request, pk)
    try:
        year, _offered = _year(request, first, reverse("lot_yearly_summary", args=[lot.pk]))
    except _Back as b:
        return redirect(b.url)
    return _download(request, lot, ys.for_board(request.user, lot, year), board=True)
