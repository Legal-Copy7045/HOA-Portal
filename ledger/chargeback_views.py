"""Charge-backs (0.54.0): Owner accounts → a home's account → Charge back a
cost, and each charge-back's page. Finance readers see them; a board member
proposes and a different board member decides (never on their own home)."""

from __future__ import annotations

import datetime
import secrets

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from community.models import Lot
from core import approval_rules, conflicts, policy, setup_mode, sole_board
from core.money import parse_cents
from ledger import chargebacks
from ledger.models_adjustments import ChargeBack, CitationKind, Outcome

# Board members only (both charge-back actions are the board's).
FILE_PERMISSION = "chargeback.propose"


def _finance(request):
    policy.require(request.user, "finance.view")


def _invoices():
    from operations.models import Invoice

    return list(Invoice.objects.select_related("vendor").order_by("-invoice_date", "-id")[:60])


def _date(value):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


@login_required
def lot_chargeback(request, pk):
    _finance(request)
    user = request.user
    lot = get_object_or_404(Lot.objects.for_user(user), pk=pk)
    own = conflicts.own_matter(user, lot)
    typed = {}
    status = 200
    if request.method == "POST":
        policy.require(user, "chargeback.propose")
        typed = {
            k: request.POST.get(k, "")
            for k in ("amount", "description", "citation_kind", "citation", "charge_on", "invoice")
        }
        try:
            try:
                amount = parse_cents(typed["amount"])
            except ValueError as exc:
                raise chargebacks.ChargeBackError(
                    "Check the amount (dollars, e.g. 125.00)."
                ) from exc
            invoice = None
            if typed["invoice"]:
                invoice = next((i for i in _invoices() if str(i.pk) == typed["invoice"]), None)
                if invoice is None:
                    raise chargebacks.ChargeBackError("Choose one of the invoices listed.")
            cb = chargebacks.propose(
                lot=lot,
                amount_cents=amount,
                description=typed["description"],
                citation_kind=typed["citation_kind"],
                citation=typed["citation"],
                charge_on=_date(typed["charge_on"]),
                invoice=invoice,
                document=request.FILES.get("document"),
                form_key=request.POST.get("form_key", ""),
                actor=user,
                request=request,
            )
        except chargebacks.ChargeBackError as exc:
            messages.error(request, str(exc))
            status = 400
        except PermissionDenied as exc:
            messages.error(request, str(exc) or conflicts.NOTE)
            status = 403
        else:
            if chargebacks.status(cb) == Outcome.APPROVED:
                messages.success(
                    request,
                    f"Charge-back {setup_mode.alone_words(cb)}: the charge is on the account and "
                    "the owners were emailed.",
                )
            else:
                messages.success(request, "Charge-back proposed: a second board member decides.")
            return redirect("chargeback_detail", pk=cb.pk)
    return render(
        request,
        "ledger/chargeback_new.html",
        {
            "lot": lot,
            "own_matter": own,
            "own_note": conflicts.note_for(lot, user),
            "can_propose": policy.can(user, "chargeback.propose") and not own,
            "kinds": CitationKind.choices,
            "invoices": _invoices(),
            "typed": typed,
            "form_key": request.POST.get("form_key") or secrets.token_hex(16),
            "today": timezone.localdate(),
            "chargebacks": chargebacks.for_lot(user, lot.pk),
        },
        status=status,
    )


def _files(cb):
    from documents.attachments import attachments_for

    return list(attachments_for(cb).filter(label=chargebacks.FILE_LABEL))


@login_required
def chargeback_detail(request, pk):
    _finance(request)
    user = request.user
    cb = get_object_or_404(
        ChargeBack.objects.for_user(user).select_related("lot", "proposed_by", "invoice__vendor"),
        pk=pk,
    )
    if request.method == "POST":
        action = request.POST.get("action", "")
        note = request.POST.get("note", "")
        try:
            if action == "approve":
                chargebacks.approve(cb, note=note, actor=user, request=request)
                messages.success(
                    request, "Approved: the charge is on the account and the owners were emailed."
                )
            elif action == "refuse":
                chargebacks.refuse(cb, note=note, actor=user, request=request)
                messages.success(request, "Recorded.")
            elif action == "reverse":
                chargebacks.reverse(
                    cb, reason=request.POST.get("reason", ""), actor=user, request=request
                )
                messages.success(request, "Reversed: the charge is taken off the account.")
            else:
                raise Http404
        except chargebacks.ChargeBackError as exc:
            messages.error(request, str(exc))
        except PermissionDenied as exc:
            messages.error(request, str(exc) or conflicts.NOTE)
        return redirect("chargeback_detail", pk=cb.pk)
    state = chargebacks.status(cb)
    waiting = state == "waiting"
    is_proposer = cb.proposed_by_id == user.pk
    own = chargebacks.own_home(user, cb) if is_proposer else conflicts.own_matter(user, cb)
    entry = cb.decision.entry if state == Outcome.APPROVED else None
    reversed_ = False
    if entry is not None:
        from ledger.services import live_copy

        # A move to another account also reverses the first entry: its copy is
        # still charged, and can still be reversed (catch-up #399).
        reversed_ = live_copy(entry) is None
    may_decide = policy.can(user, chargebacks.ACTION) and (
        # The sole board member's press asks for the check (#556).
        not own or sole_board.applies(user)
    )
    return render(
        request,
        "ledger/chargeback_detail.html",
        {
            "cb": cb,
            "state": state,
            "decision": None if waiting else cb.decision,
            "entry": entry,
            "reversed": reversed_,
            "files": _files(cb) if policy.can(user, FILE_PERMISSION) else [],
            "own_matter": own,
            "own_note": conflicts.note_for(cb, user),
            "can_approve": waiting
            and may_decide
            and approval_rules.decide_offered(
                chargebacks.RULE,
                user,
                cb.proposed_by_id,
                started_at=cb.proposed_at,
                within_limit=chargebacks.small(cb),
            ),
            "can_refuse": waiting and may_decide and not is_proposer,
            "can_withdraw": waiting and is_proposer,
            "can_reverse": entry is not None and not reversed_ and may_decide,
        },
    )


@login_required
def chargeback_file(request, pk, file_id):
    """The supporting document is the board's (docs/claude/finance.md):
    the manager and the auditor read the charge-back, never its file
    (0.54.0 claims review SEC-002)."""
    from documents.attachments import serve

    _finance(request)
    cb = get_object_or_404(ChargeBack.objects.for_user(request.user), pk=pk)
    policy.require(request.user, FILE_PERMISSION)
    return serve(request, cb, file_id)
