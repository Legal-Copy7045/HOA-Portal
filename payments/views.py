"""Online payment pages (decision D32-payments). Every page needs sign-in;
there is no webhook or other anonymous endpoint."""

from __future__ import annotations

import functools

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from audit.services import record_event
from community.models import Lot
from core import policy, setup_mode
from core.money import format_cents, parse_cents
from documents.attachments import pdf_response
from payments import checkout as flow
from payments import differences, hub, refund_requests
from payments import services as fees
from payments.models import (
    AlertKind,
    CheckoutState,
    EventKind,
    PaymentAlert,
    PendingCheckout,
    RefundRequest,
    StripeDifferenceClosure,
    StripeEvent,
    StripePayment,
    StripePayout,
    StripeReconciliation,
)
from payments.providers import config


def _lot_for_payer(request, lot_id) -> Lot:
    if lot_id not in flow.payable_lot_ids(request.user):
        raise Http404
    return get_object_or_404(Lot.objects.for_user(request.user), pk=lot_id)


def _available_or_404():
    if not config().available:
        raise Http404


def _on_my_account(request, lot, option=hub.PAY, **state):
    """The payment forms live on My account (Make a Payment, 2026-11-29): a
    posted form's quote or error is shown there, in place."""
    from ledger.views import render_my_account

    return render_my_account(request, lot_id=lot.pk, option=option, **state)


def _picked(values) -> list[int]:
    return [int(c) for c in values if c.isascii() and c.isdigit() and len(c) <= 9]


@login_required
def pay_start(request):
    """Where a printed statement's QR code leads (D43): the ways to pay for
    the reader's own home, every open charge included. ``?home=`` is only a
    hint: it is followed when the signed-in login may pay for that home, and
    otherwise ignored, so a scanned statement never opens anyone else's
    account. With several homes and no usable hint, My account lists them."""
    _available_or_404()
    payable = flow.payable_lot_ids(request.user)
    hint = request.GET.get("home", "")
    lot_id = None
    if hint.isascii() and hint.isdigit() and len(hint) <= 9 and int(hint) in payable:
        lot_id = int(hint)
    elif len(payable) == 1:
        lot_id = next(iter(payable))
    if lot_id is None:
        return redirect("my_account")
    return redirect(hub.option_url(lot_id, hub.PAY, all=1))


@login_required
def pay_online(request, lot_id):
    """The one-time payment, on My account. Opened by address (the old Pay
    online page, an emailed or dashboard "Pay $X" with ?all=1, ?choose=1 for
    some charges), it redirects to Make a payment for that home, the same
    step picked. Posted from that form (the charges ticked, or an amount up
    to the balance due or a year of dues), it shows each way to pay with its
    exact fee and total there. Which charges and how much are always worked
    out again on the server."""
    policy.require(request.user, "payments.pay")
    _available_or_404()
    lot = _lot_for_payer(request, lot_id)
    if request.method != "POST":
        step = {}
        if request.GET.get("choose"):
            step["choose"] = 1
        elif request.GET.get("all") or not request.GET:
            step["all"] = 1
        return redirect(hub.option_url(lot.pk, hub.PAY, **step))
    chosen = request.POST.getlist("charge")
    raw_amount = (request.POST.get("amount") or "").strip()
    amount = None
    try:
        if raw_amount:
            amount = parse_cents(raw_amount)
        q = flow.quote(request.user, lot, charge_ids=chosen, amount_cents=amount)
    except ValueError as exc:
        message = str(exc) if isinstance(exc, flow.PaymentError) else "Enter dollars, e.g. 45.00."
        return _on_my_account(
            request,
            lot,
            error=message,
            chosen=_picked(chosen),
            amount=raw_amount,
            choose=bool(chosen) and not raw_amount,
        )
    return _on_my_account(request, lot, quote=q, amount=raw_amount)


@login_required
@require_POST
def pay_checkout(request, lot_id):
    """Create the server-side checkout record, then send the payer to
    Stripe's hosted page."""
    policy.require(request.user, "payments.pay")
    _available_or_404()
    lot = _lot_for_payer(request, lot_id)
    chosen = request.POST.getlist("charge")
    raw_amount = (request.POST.get("amount") or "").strip()
    try:
        amount = parse_cents(raw_amount) if raw_amount else None
        url = flow.start(
            request.user,
            lot,
            method=request.POST.get("method", ""),
            charge_ids=chosen,
            amount_cents=amount,
            save_bank=request.POST.get("save_bank") == "1",
            request=request,
        )
    except PermissionDenied:
        raise
    except ValueError as exc:
        message = str(exc) if isinstance(exc, flow.PaymentError) else "Enter dollars, e.g. 45.00."
        return _on_my_account(
            request, lot, error=message, chosen=_picked(chosen), amount=raw_amount
        )
    return _to_stripe(request, url)


@login_required
@require_POST
def pay_saved_bank(request, lot_id):
    """Pay from the account's saved bank (D-SAVED-BANK): first a confirm
    step showing the amount and the debit authorization, then (confirmed
    and ticked) the debit, started here with no Stripe page. Which charges
    and how much are worked out again on the server, as Pay online."""
    from payments import saved_bank

    policy.require(request.user, "payments.pay")
    _available_or_404()
    lot = _lot_for_payer(request, lot_id)
    chosen = request.POST.getlist("charge")
    raw_amount = (request.POST.get("amount") or "").strip()
    try:
        amount = parse_cents(raw_amount) if raw_amount else None
        if request.POST.get("confirm") != "1" or not request.POST.get("authorize"):
            event, q = saved_bank.prepare(request.user, lot, charge_ids=chosen, amount_cents=amount)
            return render(
                request,
                "payments/saved_bank_confirm.html",
                {
                    "lot": lot,
                    "quote": q,
                    "amount": raw_amount if not q.charge_ids else "",
                    "bank_label": saved_bank.label(event),
                    "authorization": saved_bank.authorization_text(event, q.base_cents, lot.label),
                    "unticked": request.POST.get("confirm") == "1",
                    "test_mode": not config().livemode,
                    "back_url": hub.option_url(lot.pk, hub.PAY),
                    "anchor": hub.anchor(lot.pk),
                },
            )
        checkout = saved_bank.start(
            request.user, lot, charge_ids=chosen, amount_cents=amount, request=request
        )
    except PermissionDenied:
        raise
    except ValueError as exc:
        message = (
            str(exc)
            if isinstance(exc, flow.PaymentError | saved_bank.SavedBankError)
            else "Enter dollars, e.g. 45.00."
        )
        return _on_my_account(
            request, lot, error=message, chosen=_picked(chosen), amount=raw_amount
        )
    return redirect("pay_return", pk=checkout.pk)


@login_required
@require_POST
def saved_bank_remove(request, lot_id):
    """A payer of the account removes its saved bank (D-SAVED-BANK), also
    while online payments are off or unavailable (catch-up #399)."""
    from payments import saved_bank

    policy.require(request.user, "payments.pay")
    lot = _lot_for_payer(request, lot_id)  # also while online payments are off (#482)
    try:
        saved_bank.remove(request.user, lot, request=request)
    except saved_bank.SavedBankError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "The saved bank account was removed. Nothing more can be taken from it through "
            "the portal.",
        )
    return redirect(hub.panel_url(lot.pk))


def _own_checkout(request, pk) -> PendingCheckout:
    """A checkout this signed-in person started, on a lot they can still pay
    for. Anything else is 404 (another person's, another lot's, forged)."""
    checkout = get_object_or_404(PendingCheckout.objects.for_user(request.user), pk=pk)
    if checkout.user_id != request.user.pk or checkout.lot_id not in flow.payable_lot_ids(
        request.user
    ):
        raise Http404
    return checkout


def _went_through(checkout) -> bool:
    """The cancel address is only a hint too: the payment may have been made in
    another tab, so Stripe is asked before "nothing was charged" (#399). True also
    when there was no answer: the payment's own page then says it is waiting."""
    if checkout.state in (CheckoutState.OPEN, CheckoutState.PROCESSING):
        flow.check(checkout)
        checkout.refresh_from_db()
        if getattr(checkout, "not_answered", False):
            return True
    return checkout.state in (
        CheckoutState.PAID,
        CheckoutState.PROCESSING,
        CheckoutState.MISMATCH,
        CheckoutState.UNREACHABLE,  # its own page says it was not found
    )


@login_required
def pay_return(request, pk):
    """Where Stripe sends the payer back. Only a hint to check now: the
    session id from the address must be the one stored on this person's
    checkout, and the payment is read from Stripe by the server."""
    policy.require(request.user, "payments.pay")
    _available_or_404()
    checkout = _own_checkout(request, pk)
    session_id = request.GET.get("session_id", "")
    if request.GET.get("cancelled") and not _went_through(checkout):
        messages.info(request, "Payment canceled. Nothing was charged.")
        # Back to the one-time payment it came from, at the panel (2026-12-02).
        return redirect(hub.option_url(checkout.lot_id, hub.PAY))
    if session_id and session_id != checkout.session_id:
        raise Http404
    if checkout.state in (CheckoutState.OPEN, CheckoutState.PROCESSING):
        flow.check(checkout)
        checkout.refresh_from_db()
    payment = StripePayment.objects.for_user(request.user).filter(checkout=checkout).first()
    from payments import saved_bank

    save, saved_label = saved_bank.save_status(checkout)
    return render(
        request,
        "payments/return.html",
        {
            "checkout": checkout,
            "payment": payment,
            "test_mode": not checkout.livemode,
            "save_status": save,
            "saved_label": saved_label,
        },
    )


@login_required
def payment_receipt(request, pk):
    """Receipt PDF: the payer, people on that account, and finance staff."""
    payment = get_object_or_404(
        StripePayment.objects.for_user(request.user).select_related("checkout", "lot"), pk=pk
    )
    roles = policy.roles_for(request.user)
    if not policy.can(request.user, "finance.view"):
        from ledger.accounts import current_account_id

        # Everyone on the account it was paid on (D-OWN-ERA: the household
        # shares one account): the account match below is the only gate.
        if (
            payment.lot_id not in roles.account_lot_ids
            # Only the people of the account it was paid on: a buyer never
            # sees the seller's receipt, whenever it was recorded (SEC-001).
            or payment.entry.account_id != current_account_id(payment.lot_id)
        ):
            raise Http404
    from payments.receipts import receipt_pdf

    record_event(
        "payments.receipt_downloaded",
        actor=request.user,
        request=request,
        target=payment.checkout,
        metadata={"checkout_id": payment.checkout_id},
    )
    return pdf_response(receipt_pdf(payment), f"receipt-{payment.receipt_number}.pdf")


@login_required
def refund_receipt(request, pk):
    """Refund receipt PDF (D-REFUND-RECEIPT): exactly who may open the
    payment's receipt, and only once the refund is on the account."""
    from payments.models import StripeEvent
    from payments.refund_receipts import receipt_pdf, recorded_entry

    event = get_object_or_404(
        StripeEvent.objects.for_user(request.user)
        .filter(kind=EventKind.REFUND_SEEN)
        .select_related("payment__checkout", "payment__lot", "payment__entry"),
        pk=pk,
    )
    payment = event.payment
    roles = policy.roles_for(request.user)
    entry = recorded_entry(event)
    if entry is None:
        raise Http404
    if not policy.can(request.user, "finance.view"):
        from ledger.accounts import current_account_id

        # Only the people of the account the refund is on (D-OWN-ERA), never a buyer
        # for the seller's refund (SEC-001). A moved payment's refund is on the account
        # it was moved to, not the one it was paid on (stand-in SIR-952).
        if payment.lot_id not in roles.account_lot_ids or entry.account_id != current_account_id(
            payment.lot_id
        ):
            raise Http404
    record_event(
        "payments.refund_receipt_downloaded",
        actor=request.user,
        request=request,
        target=payment.checkout,
        metadata={"event_id": event.pk},
    )
    return pdf_response(receipt_pdf(event, entry), f"refund-{event.receipt_number}.pdf")


# --- Board -------------------------------------------------------------------------------

RECENT_LIMIT = 50
# What each kind of Stripe event reads as in "Recent online transactions", and
# the open board item that says it is not on the home's account yet.
_EVENT_WORDS = {
    EventKind.REFUND_SEEN: ("Refund", AlertKind.REFUND, "To record"),
    EventKind.DISPUTE_SEEN: ("Dispute", AlertKind.DISPUTE, "To answer"),
    EventKind.RETURNED: ("Bank payment returned", AlertKind.RETURNED, "To record"),
}


def recent_transactions(user) -> list[dict]:
    """Recent online payments with the refunds, disputes and bank returns
    Stripe reported after them, newest first (owner 2026-12-18: "Recent
    online transactions, to cover all"). Each money-out row names the payment
    it came from by its receipt number and says when it still waits in
    "Needs the board" (not on the home's account yet). Three queries,
    whatever the number of rows."""
    payments = list(
        StripePayment.objects.for_user(user).select_related("lot", "checkout")[:RECENT_LIMIT]
    )
    events = list(
        StripeEvent.objects.for_user(user)
        .filter(kind__in=list(_EVENT_WORDS))
        .select_related("payment__lot")
        .order_by("-seen_at", "-id")[:RECENT_LIMIT]
    )
    open_keys = set(
        PaymentAlert.objects.for_user(user)
        .filter(
            resolved_at__isnull=True,
            kind__in=[kind for _w, kind, _s in _EVENT_WORDS.values()],
            key__in=[e.stripe_id for e in events],
        )
        .values_list("kind", "key")
    )
    rows = [
        {
            "when": p.recorded_at,
            "kind": "Payment",
            "payment": p,
            "lot": p.lot,
            "amount_cents": p.base_cents,
            "surcharge_cents": p.surcharge_cents,
            "ref": p.payment_intent_id,
            "money_out": False,
            "waiting": "",
        }
        for p in payments
    ]
    for e in events:
        words, alert_kind, waiting = _EVENT_WORDS[e.kind]
        rows.append(
            {
                "when": e.seen_at,
                "kind": words,
                "payment": e.payment,
                "lot": e.payment.lot,
                "amount_cents": e.amount_cents,
                "surcharge_cents": 0,
                "ref": e.stripe_id,
                "money_out": True,
                "waiting": waiting if (alert_kind, e.stripe_id) in open_keys else "",
            }
        )
    rows.sort(key=lambda r: r["when"], reverse=True)
    return rows[:RECENT_LIMIT]


@login_required
def online_payments(request):
    policy.require(request.user, "finance.view")
    cfg = config()
    alerts = PaymentAlert.objects.for_user(request.user)
    return render(
        request,
        "payments/board.html",
        {
            "config": cfg,
            "transactions": recent_transactions(request.user),
            "processing": PendingCheckout.objects.for_user(request.user)
            .filter(state=CheckoutState.PROCESSING)
            .select_related("lot"),
            "failed": PendingCheckout.objects.for_user(request.user)
            .filter(state__in=[CheckoutState.FAILED, CheckoutState.MISMATCH])
            .select_related("lot")[:20],
            "open_alerts": alerts.filter(resolved_at__isnull=True).select_related("lot"),
            "closed_alerts": alerts.filter(resolved_at__isnull=False).select_related("lot")[:20],
            "payouts": StripePayout.objects.all()[:20],
            "reconciliation": StripeReconciliation.objects.first(),
            "can_manage": policy.can(request.user, "payments.manage"),
            "disclosure": fees.disclosure(),
            "surcharge_bp": fees.surcharge_bp(),
            "autopay": _autopay_board(request),
            "autopay_pause": _autopay_pause_card(request),
            "differences": differences.page(request.user),
        },
    )


def _autopay_pause_card(request) -> dict | None:
    """G6: pause or resume every automatic payment (autopay on only)."""
    from core import features
    from payments import autopay_pause

    if not features.enabled("autopay", request):
        return None
    return autopay_pause.board_context(request)


@login_required
@require_POST
def autopay_pause_all(request):
    """G6 (go-live plan, owner 2026-12-21): one board member pauses every
    automatic payment at once; resuming waits for a second board member."""
    from core import delayed, features
    from payments import autopay_pause

    policy.require(request.user, autopay_pause.PERMISSION)
    action = request.POST.get("action", "")
    # Nothing to pause with automatic payments off (release stand-in
    # SIR-004); a resume already asked for can still be finished.
    if action == "pause" and not features.enabled("autopay", request):
        raise Http404
    try:
        if action == "pause":
            autopay_pause.pause(
                actor=request.user, request=request, reason=request.POST.get("reason", "")
            )
            messages.success(
                request,
                "Every automatic payment is paused: nothing new is charged automatically. "
                "The board has been told.",
            )
        elif action == "resume":
            proposal = autopay_pause.propose_resume(actor=request.user, request=request)
            if delayed.state(proposal).state == delayed.APPLIED:
                messages.success(request, "Automatic payments resumed. The board has been told.")
            else:
                messages.success(
                    request,
                    "Asked. Automatic payments resume when a different board member agrees; "
                    "the board has been told.",
                )
        else:
            raise Http404
    except autopay_pause.PauseError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("online_payments") + "#autopay-pause")


@login_required
@require_POST
def stripe_difference_propose(request):
    """Propose closing one difference with a reason (D-STRIPE-CLOSE)."""
    policy.require(request.user, differences.PROPOSE)
    try:
        closure = differences.propose(
            code=request.POST.get("code", ""),
            stripe_id=request.POST.get("stripe_id", ""),
            reason=request.POST.get("reason", ""),
            actor=request.user,
            request=request,
        )
    except differences.DifferenceError as exc:
        messages.error(request, str(exc))
    else:
        if hasattr(closure, "decision"):
            messages.success(request, f"Closed ({setup_mode.alone_words(closure)}).")
        else:
            messages.success(
                request, "Proposed. It closes once a different board member confirms it."
            )
    return redirect(reverse("online_payments") + "#stripe-differences")


@login_required
@require_POST
def stripe_difference_decide(request, pk):
    """Confirm, refuse or withdraw a proposed closure (D-STRIPE-CLOSE)."""
    if not (
        policy.can(request.user, differences.CONFIRM)
        or policy.can(request.user, differences.PROPOSE)
    ):
        raise PermissionDenied
    closure = get_object_or_404(StripeDifferenceClosure, pk=pk, decision__isnull=True)
    decision = request.POST.get("decision", "")
    try:
        if decision == "confirm":
            differences.confirm(
                closure, note=request.POST.get("note", ""), actor=request.user, request=request
            )
            messages.success(request, "Confirmed. The difference is closed.")
        elif decision == "refuse":
            outcome = differences.refuse(
                closure, note=request.POST.get("note", ""), actor=request.user, request=request
            ).outcome
            messages.success(request, "Withdrawn." if outcome == "withdrawn" else "Refused.")
        else:
            messages.error(request, "Choose confirm or refuse.")
    except differences.DifferenceError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("online_payments") + "#stripe-differences")


def _autopay_board(request) -> dict | None:
    """Automatic payments for the board (payments.manage; D46):
    statuses and failure counts, no card or bank details."""
    from core import features

    if not features.enabled("autopay", request) or not policy.can(request.user, "payments.manage"):
        return None
    from payments import autopay_review
    from payments.autopay import board_summary, review_cents

    return {
        **board_summary(),
        "reviews": autopay_review.board_list(request.user),
        "review_cents": review_cents(),
    }


@login_required
@require_POST
def payment_alert_resolve(request, pk):
    policy.require(request.user, "payments.manage")
    alert = get_object_or_404(
        PaymentAlert.objects.for_user(request.user), pk=pk, resolved_at__isnull=True
    )
    from core import conflicts
    from ledger.services import LedgerError

    try:
        # Own matters (D65): a problem with one's own home's payment is
        # another board member's to close.
        conflicts.refuse(
            request.user,
            alert,
            area="payments",
            action="resolve",
            request=request,
            error=LedgerError,
        )
    except LedgerError as exc:
        messages.error(request, str(exc))
        return redirect("online_payments")
    if request.POST.get("record_refund") and alert.kind == AlertKind.REFUND:
        from payments.services import record_refund

        try:
            record_refund(alert, actor=request.user, request=request)
        except LedgerError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Refund recorded on the account.")
        return redirect("online_payments")
    note = " ".join((request.POST.get("note") or "").split())[:300]
    if not note:
        messages.error(request, "Say what was done (for example: refund recorded on the account).")
        return redirect("online_payments")
    PaymentAlert.objects.unscoped("resolve").filter(pk=alert.pk).update(
        resolved_at=timezone.now(), resolved_by=request.user, resolution=note
    )
    if alert.kind == AlertKind.REFUND and alert.lot_id:
        from ledger import allocation

        allocation.release_held(alert.lot_id)  # no credit is kept for it now (#744)
    record_event(
        "payments.alert_resolved",
        actor=request.user,
        request=request,
        target=alert,
        metadata={"alert_id": alert.pk, "kind": alert.kind},
    )
    messages.success(request, "Marked as done.")
    return redirect("online_payments")


# --- Automatic payments (payments.autopay, D46) -----------------------------------


def _autopay_lot(request, lot_id) -> Lot:
    """A lot this person may pay for, with automatic payments available
    (feature on, online payments on, Stripe set up); otherwise 404."""
    from payments.autopay import autopay_enabled

    if not autopay_enabled(request):
        raise Http404
    return _lot_for_payer(request, lot_id)


def _autopay_payer(view):
    """Who may use the page is checked before the password check, so another
    home's address is a plain 404 (cross-owner rule)."""

    @functools.wraps(view)
    def wrapper(request, lot_id, *args, **kwargs):
        policy.require(request.user, "payments.pay")
        _autopay_lot(request, lot_id)
        return view(request, lot_id, *args, **kwargs)

    return wrapper


@login_required
@_autopay_payer
def autopay(request, lot_id):
    """The old automatic payments page: monthly and annual autopay are now
    options on My account (Make a Payment, 2026-11-29). Redirects to the
    option on the schedule in use (monthly when none). No re-check: the
    signed-in session is enough (D168)."""
    from payments import autopay as auto

    policy.require(request.user, "payments.pay")
    lot = _autopay_lot(request, lot_id)
    info = auto.for_payer(request.user, lot)
    if info is None:
        raise Http404
    option = (
        hub.ANNUAL if info["status"] != "off" and info["schedule"] == auto.ANNUAL else (hub.MONTHLY)
    )
    return redirect(hub.option_url(lot.pk, option))


def _autopay_back(request, lot) -> str:
    """Back to the autopay option the form came from."""
    option = request.POST.get("schedule") or request.POST.get("option")
    return hub.option_url(lot.pk, option if option in hub.AUTOPAY_OPTIONS else hub.MONTHLY)


@login_required
@_autopay_payer
def autopay_start(request, lot_id):
    """POST: start the set-up on Stripe's hosted page. (A GET returns to the
    page.)"""
    from core import demo_mode
    from payments import autopay as auto

    policy.require(request.user, "payments.pay")
    # Demo mode refuses this page by its address; the setup steps call it from
    # theirs, so the refusal is here too (0.238.0 security review, SIR-505).
    demo_mode.refuse_switched(request)
    lot = _autopay_lot(request, lot_id)
    if request.method != "POST":
        return redirect(hub.option_url(lot.pk, hub.MONTHLY))
    # PR 172 review: the cards showed the amount for the month selected when
    # the page opened. Another month with a different yearly amount goes back
    # to the cards with that month's figures before anything is set up.
    chosen, quoted = request.POST.get("annual_month", ""), request.POST.get("quoted_month", "")
    if (
        request.POST.get("schedule") == auto.ANNUAL
        and chosen.isdigit()
        and quoted.isdigit()
        and chosen != quoted
        and 1 <= int(chosen) <= 12
        and 1 <= int(quoted) <= 12
        and auto.annual_cents(int(chosen)) != auto.annual_cents(int(quoted))
    ):
        messages.info(
            request,
            f"A yearly payment in {auto.month_name(int(chosen))} is "
            f"{format_cents(auto.annual_cents(int(chosen)))}: check the amounts and choose again.",
        )
        return redirect(hub.option_url(lot.pk, hub.ANNUAL, month=int(chosen)))
    try:
        url, setup_id = auto.start_setup_with_id(
            request.user,
            lot,
            method_type=request.POST.get("method", ""),
            schedule=request.POST.get("schedule", auto.MONTHLY),
            annual_month=request.POST.get("annual_month"),
            request=request,
        )
    except auto.AutopayError as exc:
        from community import owner_setup

        if request.POST.get("from_wizard") == "1" and owner_setup.may_use(request.user):
            # Never dropped out of the setup steps half way (owner 2026-12-30).
            messages.error(
                request, f"{exc} You can press Skip for now and set this up later on My account."
            )
            return redirect("owner_setup_step", step=owner_setup.PAY)
        messages.error(request, str(exc))
        return redirect(_autopay_back(request, lot))
    _mark_wizard_start(request, lot, setup_id)
    return _to_stripe(request, url)


def _mark_wizard_start(request, lot, setup_id: int) -> None:
    """A set-up started from the owner setup wizard's paying step: its return
    from the hosted page goes back to the wizard (only the set-up this start
    made, catch-up #298)."""
    import time

    from community import owner_setup
    from community.owner_setup_views import PAY_RETURN_KEY

    if request.POST.get("from_wizard") == "1" and owner_setup.may_use(request.user):
        request.session[PAY_RETURN_KEY] = {
            "lot": lot.pk,
            "setup": setup_id,
            "at": int(time.time()),
        }
    else:
        request.session.pop(PAY_RETURN_KEY, None)


@login_required
def autopay_return(request, pk):
    """Where Stripe sends the payer back: only a hint to check now. The
    session id must be the one stored on this person's set-up."""
    from community.terms import term_text
    from ledger import go_live
    from payments import autopay as auto
    from payments.models import AutopaySetup, SetupState

    policy.require(request.user, "payments.pay")
    if not auto.autopay_enabled(request):
        raise Http404
    setup = get_object_or_404(AutopaySetup.objects.for_user(request.user), pk=pk)
    if setup.user_id != request.user.pk or setup.lot_id not in flow.payable_lot_ids(request.user):
        raise Http404
    session_id = request.GET.get("session_id", "")
    if session_id and session_id != setup.session_id:
        raise Http404
    state = auto.check_setup(setup)
    # Only a hint too: it may have been finished in another tab (catch-up #399).
    done = state in (SetupState.DONE, SetupState.WAITING) or getattr(setup, "not_answered", False)
    if request.GET.get("cancelled") and not done:
        messages.info(request, "Nothing was set up.")
        return redirect(_wizard_back(request, setup, None) or _setup_back(setup))
    if state == SetupState.DONE:
        if setup.schedule == auto.ANNUAL:
            messages.success(
                request,
                term_text(
                    "Automatic payments are set up: the next 12 months' {terms} are paid once "
                    f"a year in {auto.month_name(setup.annual_month)}."
                ),
            )
        else:
            messages.success(
                request,
                term_text(
                    "Automatic payments are set up. Each monthly {term} is paid on its due day."
                )
                # The first date again, while it is still ahead (#671); not for a home with a
                # sale on record, which may close before it.
                + (
                    f" {first}"
                    if setup.account.closed_on is None and (first := go_live.autopay_words())
                    else ""
                ),
            )
    elif state == SetupState.WAITING:
        messages.info(
            request,
            "Your bank account needs to be verified first (you are emailed about small test "
            "deposits). Automatic payments start once it is verified.",
        )
    elif state == SetupState.OPEN:
        messages.info(request, "Waiting for the payment provider. Refresh My account in a minute.")
    elif setup.schedule == auto.ANNUAL and setup.account.closed_on is not None:
        messages.error(
            request,
            "A sale of this home is on record, so a yearly payment can't be set up. Nothing "
            "was saved. You can set up monthly payments until the sale.",
        )
    else:
        messages.error(request, "Automatic payments were not set up. Nothing was saved.")
    return redirect(_wizard_back(request, setup, state) or _setup_back(setup))


def _wizard_back(request, setup, state) -> str:
    """Started from the owner setup wizard (D-OWNER-SETUP): back to it, at
    the step after paying once something was set up, else to paying."""
    import time

    from community import owner_setup
    from community.owner_setup_views import PAY_RETURN_KEY, PAY_RETURN_SECONDS
    from payments.models import SetupState

    marker = request.session.pop(PAY_RETURN_KEY, None)
    if not isinstance(marker, dict):
        return ""
    try:
        lot_id, started = int(marker.get("lot") or 0), int(marker.get("at") or 0)
        setup_id = int(marker.get("setup") or 0)
    except (TypeError, ValueError):
        return ""
    if (
        lot_id != setup.lot_id
        # Only the set-up the wizard's start made, never an overlapping one.
        or setup_id != setup.pk
        or time.time() - started > PAY_RETURN_SECONDS
        or not owner_setup.may_use(request.user)
    ):
        return ""
    if state in (SetupState.DONE, SetupState.WAITING):
        owner_setup.mark(request.user, owner_setup.PAY, request=request)
        return reverse("owner_setup_step", args=[owner_setup.next_step(owner_setup.PAY, request)])
    return reverse("owner_setup_step", args=[owner_setup.PAY])


def _setup_back(setup) -> str:
    """Back to the autopay option the set-up was started from, at the panel."""
    option = setup.schedule if setup.schedule in hub.AUTOPAY_OPTIONS else hub.MONTHLY
    return hub.option_url(setup.lot_id, option)


@login_required
@require_POST
def autopay_cancel(request, lot_id):
    from payments import autopay as auto

    policy.require(request.user, "payments.pay")
    lot = _lot_for_payer(request, lot_id)  # also while online payments are off (#482)
    try:
        auto.cancel(request.user, lot, request=request)
    except auto.AutopayError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request, "Automatic payments are off. Nothing more will be charged automatically."
        )
    return redirect(hub.panel_url(lot.pk))


@login_required
@_autopay_payer
def autopay_schedule(request, lot_id):
    """POST: the payer switches between monthly and once a year (D47).
    Audited; takes effect from the next charge."""
    from payments import autopay as auto

    policy.require(request.user, "payments.pay")
    lot = _autopay_lot(request, lot_id)
    if request.method != "POST":
        return redirect(hub.option_url(lot.pk, hub.MONTHLY))
    back = _autopay_back(request, lot)
    if not request.POST.get("authorize"):
        messages.error(request, "Check the box to authorize the new schedule.")
        return redirect(back)
    try:
        auto.change_schedule(
            request.user,
            lot,
            schedule=request.POST.get("schedule", ""),
            annual_month=request.POST.get("annual_month"),
            request=request,
        )
    except auto.AutopayError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Schedule changed. It takes effect from the next charge.")
    return redirect(back)


@login_required
@_autopay_payer
def autopay_installments(request, lot_id):
    """POST: the payer includes special assessment installments in the
    monthly automatic payment, or takes them out (owner 2026-12-10).
    Including them needs the authorization ticked. Audited."""
    from payments import autopay as auto

    policy.require(request.user, "payments.pay")
    lot = _autopay_lot(request, lot_id)
    back = hub.option_url(lot.pk, hub.MONTHLY)
    if request.method != "POST":
        return redirect(back)
    include = request.POST.get("include") == "1"
    if include and not request.POST.get("authorize"):
        messages.error(request, "Check the box to authorize including special assessments.")
        return redirect(back)
    try:
        auto.set_installments(request.user, lot, include=include, request=request)
    except auto.AutopayError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Special assessments are now included in your monthly automatic payment, from the "
            "next charge."
            if include
            else "Special assessments are no longer included in your monthly automatic payment. "
            "Pay them with Pay now.",
        )
    return redirect(back)


@login_required
@require_POST
def autopay_review(request, pk):
    """The board approves or declines an automatic payment above the review
    limit (D47). Board only (payments.manage), never for a home the board
    member pays for."""
    from core import features
    from payments import autopay_review as review

    policy.require(request.user, "payments.manage")
    if not features.enabled("autopay", request):
        raise Http404
    decision = request.POST.get("decision", "")
    try:
        if decision == "approve":
            review.approve(request.user, pk, request=request)
            messages.success(request, "Approved. It is charged on the next automatic run.")
        elif decision == "decline":
            review.decline(request.user, pk, reason=request.POST.get("reason", ""), request=request)
            messages.success(request, "Declined. Nothing is charged; the owners are emailed.")
        else:
            messages.error(request, "Choose approve or decline.")
    except review.ReviewError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("online_payments") + "#autopay-reviews")


def _to_stripe(request, url: str):
    """Hand over to Stripe's hosted page. Not a redirect from the form's POST:
    the portal's CSP allows forms to post only to the portal (form-action
    'self'), and browsers apply that to the redirect too, so a 302 to Stripe
    was silently blocked (owner, 0.52.0). An ordinary link is not a form, so
    this page opens it (static/js/app.js follows it at once; the button is
    there if scripts are off). ``url`` was checked to be Stripe Checkout."""
    if not url.startswith("https://checkout.stripe.com/"):
        raise Http404
    return render(request, "payments/to_stripe.html", {"stripe_url": url})


# --- Refund requests (D-REFUND-REQUEST) -------------------------------------------------


def _refund_viewer(request) -> None:
    if not (
        policy.can(request.user, refund_requests.PROPOSE)
        or policy.can(request.user, refund_requests.APPROVE)
    ):
        raise PermissionDenied


@login_required
def refund_request_new(request, pk):
    """ "Refund this payment" on a home's account: the amount off the account
    and the reason; a different board member approves (POST proposes)."""
    policy.require(request.user, refund_requests.PROPOSE)
    payment = get_object_or_404(
        StripePayment.objects.for_user(request.user).select_related("lot", "entry"), pk=pk
    )
    own = refund_requests.own_payment(request.user, payment)
    room = refund_requests.limits(payment)
    error = ""
    amount_text = request.POST.get("amount", "") if request.method == "POST" else ""
    reason = request.POST.get("reason", "") if request.method == "POST" else ""
    if request.method == "POST":
        try:
            cents = parse_cents(amount_text)
        except ValueError:
            error = "Enter the amount in dollars and cents, for example 360.00."
        else:
            try:
                req = refund_requests.propose(
                    payment,
                    account_cents=cents,
                    reason=reason,
                    actor=request.user,
                    request=request,
                )
            except refund_requests.RefundRequestError as exc:
                error = str(exc)
            else:
                if refund_requests.status(req) == refund_requests.APPROVED:
                    messages.success(
                        request,
                        f"Refund approved ({setup_mode.alone_words(req)}). Make it at Stripe: "
                        "the steps are below.",
                    )
                else:
                    messages.success(
                        request,
                        "Refund asked. A different board member approves it; then anyone on "
                        "the board makes it in the Stripe Dashboard.",
                    )
                return redirect("refund_request", req.pk)
    return render(
        request,
        "payments/refund_new.html",
        {
            "payment": payment,
            "room": room,
            "own": own,
            "error": error,
            "amount_text": amount_text,
            "reason": reason,
            "reason_max": refund_requests.REASON_MAX,
            "max_days": refund_requests.MAX_DAYS,
        },
        status=400 if error else 200,
    )


@login_required
def refund_request(request, pk):
    """One refund request: its state, the decision, and once approved the
    steps for that exact payment in the Stripe Dashboard."""
    _refund_viewer(request)
    req = get_object_or_404(
        RefundRequest.objects.for_user(request.user).select_related(
            "payment", "lot", "proposed_by"
        ),
        pk=pk,
    )
    return render(
        request,
        "payments/refund_request.html",
        {
            "r": refund_requests.describe(req, request.user),
            "remind_days": refund_requests.REMIND_DAYS,
        },
    )


@login_required
@require_POST
def refund_request_decide(request, pk):
    """Approve, refuse, withdraw (the one who asked) or cancel (approved,
    not made)."""
    _refund_viewer(request)
    req = get_object_or_404(RefundRequest.objects.for_user(request.user), pk=pk)
    decision = request.POST.get("decision", "")
    note = request.POST.get("note", "")
    try:
        if decision == "approve":
            refund_requests.approve(req, actor=request.user, request=request, note=note)
            messages.success(request, "Approved. Make the refund at Stripe: the steps are below.")
        elif decision == "refuse":
            kind = refund_requests.refuse(req, note=note, actor=request.user, request=request).kind
            messages.success(request, "Withdrawn." if kind == "withdrawn" else "Refused.")
        elif decision == "cancel":
            refund_requests.cancel(req, note=note, actor=request.user, request=request)
            messages.success(request, "Canceled. Nothing will be refunded for this request.")
        else:
            messages.error(request, "Choose approve, refuse or cancel.")
    except refund_requests.RefundRequestError as exc:
        messages.error(request, str(exc))
    return redirect("refund_request", req.pk)
