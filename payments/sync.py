"""Asking Stripe what happened (decision D32-payments): the poller that
records payments, notices failures, returns, refunds and disputes, copies
the Stripe balance and payouts, and the daily ledger-versus-Stripe
reconciliation.

Nothing here edits a recorded payment. A bank payment the bank took back
becomes a reversing ledger entry (Stripe reports it as a dispute that is
already final, ``_taken_back``); a refund, a card dispute or a bank's inquiry
becomes a board My item (the board records it); the portal never refunds (its
key cannot).
"""

from __future__ import annotations

import datetime
import logging

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from core.money import format_cents
from core.policy import SYSTEM
from core.scoping import internal, system_access
from core.site_name import short_name
from payments import stripe_api
from payments.checkout import _alert, _set_state, check
from payments.models import (
    AlertKind,
    CheckoutState,
    EventKind,
    Method,
    PaymentAlert,
    PendingCheckout,
    StripeBalanceTransaction,
    StripeEvent,
    StripePayment,
    StripePayout,
    StripePayoutItem,
    StripeReconciliation,
)
from payments.providers import config

logger = logging.getLogger("payments")

OPEN_HOURS = 24
UNANSWERED_DAYS = 3  # an open checkout Stripe has not answered about for this long
PROCESSING_DAYS = 14
WATCH_DAYS = 120  # refunds, disputes and bank returns after a payment
DAILY_LOOK_BACK_DAYS = 7  # refunds and disputes made while the 15-minute check was down
UNMATCHED_HOURS = 24
# A dispute in one of these has taken the money. Not in it: an inquiry (warning_*),
# "won" and "prevented" (docs.stripe.com/api/disputes/object, December 2026).
MONEY_TAKEN = {
    "lost",
    "needs_response",
    "under_review",
    "appeal_needs_response",
    "appeal_under_review",
}
SETTLED = {"won", "prevented", "warning_closed"}
PAYMENT_TYPES = {"charge", "payment"}
REFUND_TYPES = {"refund", "payment_refund", "payment_failure_refund"}


# --- Checkouts -----------------------------------------------------------------------------


def _due(checkout: PendingCheckout, now) -> bool:
    """Whether to ask Stripe about an open checkout on this run. Until its
    time is up, every run (15 minutes); after that Stripe should have
    answered, so hourly for a day, then daily (fixres BUG-005)."""
    if checkout.last_checked_at is None or now <= checkout.expires_at:
        return True
    late = now - checkout.expires_at
    every = (
        datetime.timedelta(hours=1)
        if late < datetime.timedelta(days=1)
        else (datetime.timedelta(days=1))
    )
    return now - checkout.last_checked_at >= every - datetime.timedelta(minutes=2)


@internal("payments poll")
def poll_open_checkouts(now=None) -> int:
    """Every 15 minutes: checkouts still open. A checkout is marked expired
    only from Stripe's answer (the session expired, or is past its time and
    not paid): while Stripe cannot be asked (network, rate limit), it stays
    open and is asked again, less often once its time is up (``_due``), so a
    payment made near the end is never lost (R2-004). One Stripe has not
    answered about for days becomes a board item; if Stripe says it has no
    such checkout (another key or account), it is then marked unreachable
    and no longer asked about (fixres BUG-005)."""
    if not config().available:
        return 0
    now = now or timezone.now()
    count = 0
    for checkout in PendingCheckout.objects.filter(
        state=CheckoutState.OPEN, session_id__isnull=False
    ):
        if not _due(checkout, now):
            continue
        check(checkout, now=now)
        count += 1
        if checkout.state == CheckoutState.OPEN and checkout.created_at < now - (
            datetime.timedelta(hours=OPEN_HOURS) + datetime.timedelta(days=UNANSWERED_DAYS)
        ):
            missing = getattr(checkout, "stripe_not_found", False)
            _alert(
                AlertKind.MISMATCH,
                f"unanswered-{checkout.pk}",
                lot_id=checkout.lot_id,
                amount=checkout.total_cents,
                ref=checkout.session_id or "",
                detail=(
                    f"Stripe cannot find online payment #{checkout.pk} (was the key or account "
                    "changed?). It is no longer checked. Look for it in the Stripe dashboard."
                    if missing
                    else f"Stripe has not answered about online payment #{checkout.pk} for "
                    f"over {UNANSWERED_DAYS} days. Check it in the Stripe dashboard."
                ),
            )
            if missing:
                _set_state(checkout, CheckoutState.UNREACHABLE)
                record_event(
                    "payments.unreachable",
                    actor=None,
                    target=checkout,
                    metadata={"lot_id": checkout.lot_id, "checkout_id": checkout.pk},
                )
    return count


@internal("payments poll")
def close_before_first_charge() -> int:
    """Checkout pages opened before the board recorded a first portal charge
    still ahead (G3): expired at Stripe, so nobody pays the portal before that
    day (#452). One already paid is left for the usual check to record."""
    from ledger import go_live
    from payments.pay_codes import _expire_at_stripe

    cfg = config()
    if go_live.before_first_charge() is None or not (cfg.available or cfg.held):
        return 0  # with live payments off too: an open page can still be paid
    count = 0
    for checkout in (
        PendingCheckout.objects.filter(
            state=CheckoutState.OPEN, livemode=cfg.livemode, session_id__isnull=False
        )
        .exclude(session_id="")
        .filter(expires_at__gt=timezone.now())
    ):
        if _expire_at_stripe(checkout) == "expired":
            _set_state(checkout, CheckoutState.EXPIRED)
            count += 1
    return count


@internal("payments poll")
def poll_processing(now=None) -> int:
    """Every 15 minutes (with the open checkouts, owner 2026-11-30; it was
    daily): one-time bank payments still processing (ACH takes a few
    business days), one Stripe request each. The 14-day board item is made
    once (``_alert`` is unique by kind and key). Automatic payments are asked
    about by payments.autopay (every few hours), which also handles their
    failures."""
    if not config().available:
        return 0
    now = now or timezone.now()
    count = 0
    for checkout in PendingCheckout.objects.filter(
        state=CheckoutState.PROCESSING, autopay_attempt__isnull=True
    ):
        check(checkout)
        count += 1
        if checkout.state == CheckoutState.PROCESSING and checkout.created_at < now - (
            datetime.timedelta(days=PROCESSING_DAYS)
        ):
            _alert(
                AlertKind.MISMATCH,
                f"stuck-{checkout.pk}",
                lot_id=checkout.lot_id,
                amount=checkout.total_cents,
                ref=checkout.payment_intent_id or "",
                detail=f"Bank payment #{checkout.pk} has been processing for over "
                f"{PROCESSING_DAYS} days. Check it in the Stripe dashboard.",
            )
    return count


# --- After a payment: returns, refunds, disputes -------------------------------------------


def _event(payment, kind, stripe_id, amount=0) -> bool:
    """Record what we saw once; False if already seen."""
    try:
        with transaction.atomic():
            StripeEvent.objects.create(
                payment=payment, kind=kind, stripe_id=stripe_id[:255], amount_cents=amount
            )
        return True
    except IntegrityError:
        return False


BY_HAND_DAYS = 30  # a bank payment clears or fails well within these


@internal("payments poll")
def poll_recorded_by_hand(now=None) -> int:
    """Daily: a bank payment the board recorded again after a restore while it was on its
    way (``restore_catchup``), which then failed: taken off the account like one that was
    returned, and the board told (#808). Only for what Stripe itself says of the reference."""
    from ledger import services as ledger
    from ledger.models import EntryKind, LedgerEntry

    cfg = config()
    if not cfg.available:
        return 0
    now = now or timezone.now()
    known = StripePayment.objects.values("payment_intent_id")
    count = 0
    for entry in (
        LedgerEntry.objects.filter(
            kind=EntryKind.PAYMENT,
            reference__startswith="pi_",
            reversed_by__isnull=True,
            created_at__gte=now - datetime.timedelta(days=BY_HAND_DAYS),
        )
        .exclude(reference__in=known)
        .select_related("lot")
    ):
        try:
            pi = stripe_api.retrieve_payment_intent(entry.reference)
        except (stripe_api.StripeError, ValueError):
            continue  # not one of Stripe's after all, or no answer: asked again tomorrow
        if pi.get("id") != entry.reference or bool(pi.get("livemode")) != cfg.livemode:
            continue
        if pi.get("status") not in ("requires_payment_method", "canceled"):
            continue
        meta = pi.get("metadata") if isinstance(pi.get("metadata"), dict) else {}
        if str(meta.get("lot_id") or entry.lot_id) != str(entry.lot_id):
            continue  # another home's reference: a person's to put right
        amount = format_cents(-entry.amount_cents)
        with transaction.atomic():
            detail = (
                f"Bank payment of {amount} for {entry.lot.label}, recorded by hand, did not go "
                "through; the payment was reversed on the account."
            )
            try:
                with transaction.atomic():
                    ledger.reverse_entry(
                        entry, reason="Bank payment did not go through (Stripe)", actor=SYSTEM
                    )
            except ledger.LedgerError:
                detail = (
                    f"Bank payment of {amount} for {entry.lot.label}, recorded by hand, did not "
                    "go through. Reverse it on the home's account."
                )
            _alert(
                AlertKind.RETURNED,
                f"{entry.reference}-{entry.pk}",  # two entries may name one payment
                lot_id=entry.lot_id,
                amount=-entry.amount_cents,
                ref=entry.reference,
                detail=detail,
            )
        count += 1
    return count


@internal("payments poll")
def poll_recorded(now=None) -> int:
    """Daily: recorded payments of the last 120 days."""
    if not config().available:
        return 0
    now = now or timezone.now()
    count = failed = 0
    from django.db.models import Q

    from payments.refund_receipts import pending_payment_ids
    from payments.refund_requests import watched_payment_ids

    # Beyond 120 days too: a payment with an approved refund not yet made
    # (D-REFUND-REQUEST), with a refund still pending (D-REFUND-RECEIPT), or with a
    # surcharge still to be given back (its pending refund is not stored yet), or a bank
    # payment its bank asked about, which it may still take back.
    surcharges_due = PaymentAlert.objects.filter(
        kind=AlertKind.SURCHARGE_REFUND, resolved_at__isnull=True
    ).values("key")
    for payment in StripePayment.objects.filter(
        Q(recorded_at__gte=now - datetime.timedelta(days=WATCH_DAYS))
        | Q(pk__in=watched_payment_ids())
        | Q(pk__in=pending_payment_ids(now))
        | Q(payment_intent_id__in=surcharges_due)
        | Q(pk__in=_bank_inquiries(now))
    ).select_related("lot", "entry", "checkout"):
        try:
            _watch(payment)
        except stripe_api.StripeError:
            continue
        except Exception as exc:  # one payment's problem never stops the others (BUG-004)
            # The error's type only: its message may carry data.
            logger.warning(
                "payments.watch_failed",
                extra={"payment": payment.pk, "error": type(exc).__name__},
            )
            failed += 1
            continue
        count += 1
    if failed:  # run again (D-FAILED-WORK): each payment keeps what it has seen
        raise RuntimeError(f"{failed} payment(s) could not be checked")
    return count


def _bank_inquiries(now):
    """Bank payments with a dispute seen in the last ``WATCH_DAYS`` and not taken back."""
    return (
        StripeEvent.objects.filter(
            kind=EventKind.DISPUTE_SEEN,
            payment__method=Method.BANK,
            seen_at__gte=now - datetime.timedelta(days=WATCH_DAYS),
        )
        .exclude(
            payment__in=StripeEvent.objects.filter(kind=EventKind.RETURNED).values("payment_id")
        )
        .values("payment_id")
    )


def _taken_back(payment: StripePayment, disputes: list[dict]) -> bool:
    """Whether the bank took a cleared bank payment back. Stripe reports that as a
    dispute (its reason may be a plain failure, such as insufficient_funds) while the
    charge itself stays "succeeded"; it is final and always for the whole payment
    (docs.stripe.com/payments/ach-direct-debit). A card dispute can be answered and won,
    so it stays the board's."""
    return payment.method == Method.BANK and any(
        d.get("status") in MONEY_TAKEN and int(d.get("amount") or 0) >= payment.total_cents
        for d in disputes
    )


def _returned(payment: StripePayment) -> None:
    """A bank payment returned after it succeeded: reverse it on the account
    and tell the board, all or nothing, with the "seen" mark in the same
    transaction (BUG-004), so a failure is tried again on the next run. If
    part of it is recorded as refunded, the portal does not guess (did the
    refund go out before the return?): the board gets an item to reverse it
    by hand."""
    from ledger import services as ledger
    from payments import refund_requests
    from payments.services import refund_portions

    with transaction.atomic():
        if not _event(payment, EventKind.RETURNED, payment.charge_id, payment.base_cents):
            return
        # A payment moved to another account lives on as its copy: the move's own
        # reversal is not the return's (stand-in SIR-503, as catch-up #326).
        # One moved again just before the reversal is looked up again, never left to the
        # board as if part of it were refunded (catch-up #464).
        done, tried = False, None
        for _attempt in range(3):
            live = ledger.live_copy(payment.entry)
            if live is None:
                done = True
                break
            if live.pk == tried:
                break  # it hasn't moved: the refusal stands
            tried = live.pk
            try:
                with transaction.atomic():
                    ledger.reverse_entry(
                        live, reason="Bank payment returned (Stripe)", actor=SYSTEM
                    )
                done = True
                break
            except ledger.LedgerError:
                continue
        amount = format_cents(payment.base_cents)
        if done:
            detail = (
                f"Bank payment of {amount} for {payment.lot.label} was returned; the "
                "payment was reversed on the account."
            )
            if refund_portions(payment):
                detail += " It was refunded too: check at Stripe if the payer got it back twice."
        else:
            detail = (
                f"Bank payment of {amount} for {payment.lot.label} was returned, but part "
                "of it is recorded as refunded. Check at Stripe whether that refund went out; "
                "reverse the refund entry if it did not, then reverse the payment."
            )
        if refund_requests.has_approved(payment):
            detail += " Don't make its approved refund: cancel that request."
        _alert(
            AlertKind.RETURNED,
            payment.charge_id,
            lot_id=payment.lot_id,
            amount=payment.base_cents,
            ref=payment.payment_intent_id,
            detail=detail,
        )
        # An inquiry about it, answered or not, is over.
        PaymentAlert.objects.filter(
            kind=AlertKind.DISPUTE,
            key__in=StripeEvent.objects.filter(payment=payment, kind=EventKind.DISPUTE_SEEN).values(
                "stripe_id"
            ),
            resolved_at__isnull=True,
        ).update(resolved_at=timezone.now(), resolution="The bank took the payment back.")
        record_event(
            "payments.returned" if done else "payments.return_needs_board",
            actor=None,
            target=payment.checkout,
            metadata={"lot_id": payment.lot_id, "checkout_id": payment.checkout_id},
        )
        from payments import saved_bank
        from payments.bank_status import email_returned

        # D-SAVED-BANK: a returned payment that used or saved a bank makes
        # that saved bank unusable (the email below says so).
        saved_bank.debit_failed(payment.checkout, "returned")
        # The payer is told once, with the "returned" mark above (owner,
        # 2026-11-30); automatic payments tell theirs (autopay._failed).
        email_returned(payment, reversed_=done)


class PaymentsUnread(RuntimeError):
    """The lists of refunds and disputes were read, but not every payment they name."""


REFUNDS_READ = "payments_refunds_read"  # Heartbeat: up to when the daily check read them all
RECENT_HOURS = 2  # the 15-minute check looks back this far (missed runs, clock skew)


@internal("payments poll")
def poll_recent_refunds(now=None, since=None, limit_pages: int = 5, *, strict: bool = False) -> int:
    """Every 15 minutes (owner 2026-12-17: "I'd like it to show quicker than
    overnight"): refunds and disputes made on the Stripe account in the last
    ``RECENT_HOURS`` (or after ``since``), one list call each, whoever made them (in the
    Dashboard, with or without a refund request). Each new one on a recorded
    payment runs that payment's usual check (``_watch``), so it becomes a
    "Refund to record" item, or is recorded by itself when it matches an
    approved refund request, within about 15 minutes. Ones already seen are
    skipped without another call. The daily check stays the safety net
    (``poll_missed_refunds``). ``strict``: a list Stripe did not give is an error."""
    if not config().available:
        return 0
    now = now or timezone.now()
    since = int((since or now - datetime.timedelta(hours=RECENT_HOURS)).timestamp())
    charges: set[str] = set()
    for fetch, kind in (
        (stripe_api.list_recent_refunds, EventKind.REFUND_SEEN),
        (stripe_api.list_recent_disputes, EventKind.DISPUTE_SEEN),
    ):
        try:
            items = list(_paged(fetch, {"created": {"gte": since}}, limit_pages, whole=strict))
        except stripe_api.StripeError:
            if strict:
                raise
            continue
        seen = set(
            StripeEvent.objects.filter(
                kind=kind, stripe_id__in=[str(i.get("id") or "") for i in items]
            ).values_list("stripe_id", flat=True)
        )
        found: set[str] = set()
        for item in items:
            charge = item.get("charge")
            if isinstance(charge, dict):
                charge = charge.get("id")
            if item.get("id") and str(item["id"]) not in seen and isinstance(charge, str):
                found.add(charge)
        if kind == EventKind.DISPUTE_SEEN:  # a payment already taken back is done with
            found -= set(
                StripeEvent.objects.filter(
                    kind=EventKind.RETURNED, stripe_id__in=found
                ).values_list("stripe_id", flat=True)
            )
        charges |= found
    count, unread = 0, None
    for payment in StripePayment.objects.filter(charge_id__in=charges).select_related(
        "lot", "entry", "checkout"
    ):
        try:
            if not watch_one(payment) and strict:
                # As ``poll_recorded``: the daily check then isn't recorded as finished (#744).
                unread = unread or PaymentsUnread("A payment could not be checked")
                continue
        except stripe_api.StripeError as exc:
            unread = PaymentsUnread("Stripe did not answer about a payment")
            unread.__cause__ = exc
            continue
        count += 1
    if strict and unread is not None:
        raise unread  # the others are done
    return count


@internal("payments daily")
def poll_missed_refunds(now=None) -> int:
    """The daily look for refunds and disputes the 15-minute check missed, on payments of
    any age (``poll_recorded`` reads each payment only for ``WATCH_DAYS``): back a week, or
    to a day before the last daily check that finished when the portal was down for longer,
    however long that was. When Stripe gives no list it fails, so that day's check is not
    recorded as finished and the next one looks back as far. A payment that can't be read
    (``PaymentsUnread``) doesn't stop the day's reconciliation: ``REFUNDS_READ`` then stays,
    so the payment is asked about every day until it is read."""
    from core.models import Heartbeat

    now = now or timezone.now()
    day = datetime.timedelta(days=1)
    since = now - day * DAILY_LOOK_BACK_DAYS
    last = StripeReconciliation.objects.order_by("-ran_at").values_list("ran_at", flat=True).first()
    read = Heartbeat.objects.filter(name=REFUNDS_READ).values_list("at", flat=True).first()
    since = min([since, *(at - day for at in (last, read) if at is not None)])
    try:
        count = poll_recent_refunds(now, since, ALL_PAGES, strict=True)
    except PaymentsUnread:
        if read is None:
            Heartbeat.objects.create(name=REFUNDS_READ, at=since + day)
        raise
    Heartbeat.objects.update_or_create(name=REFUNDS_READ, defaults={"at": now})
    return count


def watch_one(payment: StripePayment) -> bool:
    """One payment's refunds, disputes and return, now (the 15-minute check
    of payments with an approved refund request, D-REFUND-REQUEST). Stripe
    errors are the caller's; anything else is logged, never raised. False then."""
    try:
        _watch(payment)
    except stripe_api.StripeError:
        raise
    except Exception as exc:
        logger.warning(
            "payments.watch_failed", extra={"payment": payment.pk, "error": type(exc).__name__}
        )
        return False
    return True


def _watch(payment: StripePayment) -> None:
    from payments import refund_receipts, refund_requests

    charge = stripe_api.retrieve_charge(payment.charge_id)
    if bool(charge.get("livemode")) != payment.livemode:
        return
    # Read first, so a payment taken back is reversed before a refund of it is recorded;
    # if Stripe can't list them now, the refunds are still seen and the error follows.
    disputes, unread = [], None
    try:
        rows = stripe_api.list_disputes(payment.charge_id).get("data") or []
        disputes = [d for d in rows if isinstance(d, dict)]
    except stripe_api.StripeError as exc:
        unread = exc
    taken_back = charge.get("status") == "failed" or _taken_back(payment, disputes)
    if taken_back:
        _returned(payment)
    last4 = refund_receipts.last4_of(charge)
    # Oldest first (Stripe lists the newest first), and what is known of the ones
    # already seen before any new one is stored: a refund made again after one
    # failed is split knowing that failure (``services.refund_portions``).
    refunds = [
        r
        for r in reversed(stripe_api.list_refunds(payment.charge_id).get("data") or [])
        if isinstance(r, dict)
    ]
    for refund in refunds:
        # The status of a refund already seen, for its receipt (D-REFUND-RECEIPT);
        # one that failed after it was recorded becomes a board item.
        try:
            refund_receipts.note_status(
                payment, str(refund.get("id") or ""), str(refund.get("status") or ""), last4
            )
        except Exception as exc:  # waits for the next check; later refunds still recorded
            logger.warning(
                "payments.refund_status_failed",
                extra={"payment": payment.pk, "error": type(exc).__name__},
            )
    due = _surcharge_due(payment)  # before this check records any (note_pending below)
    for refund in refunds:
        if refund.get("status") not in ("succeeded", "pending"):
            continue
        if (
            refund.get("status") == "pending"
            and int(refund.get("amount") or 0) == payment.surcharge_cents
            # Asked each time: an earlier one in this list may have settled it (#619).
            and _surcharge_due(payment) is not None
        ):
            # The surcharge on its way back: it may still fail, so its item stays and the
            # refund is read again on the next check (catch-up #399). The ones after it
            # wait too: refunds are split in the order they were made.
            break
        # A pending refund is never recorded by itself (release 0.137.0, Aikido): it
        # may still fail. On a payment with an approved request it is left unseen
        # and read again on the next check (those payments are checked every 15
        # minutes until the request closes); otherwise the board is told now, as
        # before, and records it by hand.
        if refund.get("status") == "pending" and refund_requests.has_approved(payment):
            continue
        refund_id, amount = str(refund.get("id") or ""), int(refund.get("amount") or 0)
        if not refund_id:
            continue
        # The marker and all that follows from it, or nothing: a refund marked
        # seen without its board item would never be read again (catch-up #399).
        with transaction.atomic():
            _refund_seen(payment, refund_id, amount, str(refund.get("status")), last4)
    if not taken_back and refund_requests.has_approved(payment):
        refund_requests.note_pending(
            payment,
            [
                (
                    str(r.get("id") or ""),
                    int(r.get("amount") or 0),
                    str(r.get("status") or ""),
                    int(r.get("created") or 0),
                )
                for r in refunds
                if due is None or int(r.get("amount") or 0) != payment.surcharge_cents
            ],
        )
    if unread is not None:
        raise unread
    if taken_back:
        return  # nothing to answer: the "Bank payment returned" item says it all
    for dispute in disputes:
        dispute_id, amount = str(dispute.get("id") or ""), int(dispute.get("amount") or 0)
        if dispute_id:
            with transaction.atomic():
                _dispute_seen(payment, dispute_id, amount, str(dispute.get("status") or ""))


def _surcharge_due(payment) -> PaymentAlert | None:
    return PaymentAlert.objects.filter(
        kind=AlertKind.SURCHARGE_REFUND,
        key=payment.payment_intent_id,
        resolved_at__isnull=True,
    ).first()


def _refund_seen(payment, refund_id: str, amount: int, status: str, last4: str) -> None:
    from payments import refund_receipts, refund_requests

    due = _surcharge_due(payment)
    if not _event(payment, EventKind.REFUND_SEEN, refund_id, amount):
        return
    try:
        refund_receipts.note_status(payment, refund_id, status, last4)
    except Exception as exc:  # the receipt's status waits for the next check;
        # the refund's recording and board item below must still happen.
        logger.warning(
            "payments.refund_status_failed",
            extra={"payment": payment.pk, "error": type(exc).__name__},
        )
    record_event(
        "payments.refund_seen",
        actor=None,
        target=payment.checkout,
        metadata={"checkout_id": payment.checkout_id, "amount_cents": amount},
    )
    if due is not None and amount == payment.surcharge_cents:
        PaymentAlert.objects.filter(pk=due.pk).update(
            resolved_at=timezone.now(), resolution="Surcharge refund seen at Stripe."
        )
        return
    # An approved refund request for this amount (D-REFUND-REQUEST) is
    # recorded on the account by itself; its item is made already done.
    matched = refund_requests.on_refund_seen(payment, refund_id, amount)
    detail = (
        f"A refund of {format_cents(amount)} was made at Stripe for "
        f"{payment.lot.label}. Record it on the home's account (reverse or adjust)."
    )
    if StripeEvent.objects.filter(payment=payment, kind=EventKind.RETURNED).exists():
        detail = (
            f"A refund of {format_cents(amount)} was made at Stripe for {payment.lot.label}, "
            "but the bank took that payment back too, so the payer may have the money twice. "
            "Check it at Stripe and charge the home for the refund if so."
        )
    elif refund_requests._reversed(payment):  # recording it would be refused (#744)
        detail = (
            f"A refund of {format_cents(amount)} was made at Stripe for {payment.lot.label}. "
            "The payment was reversed on the home's account already, so there is nothing to "
            "record. Check that the home isn't owed the money twice, then close this item."
        )
    if matched.get("recorded"):
        detail = f"A refund of {format_cents(amount)} was made at Stripe for {payment.lot.label}."
    alert = _alert(
        AlertKind.REFUND,
        refund_id,
        lot_id=payment.lot_id,
        amount=amount,
        ref=payment.payment_intent_id,
        detail=(detail + matched.get("note", ""))[:300],
    )
    if alert is not None and matched.get("recorded"):
        PaymentAlert.objects.filter(pk=alert.pk).update(
            resolved_at=timezone.now(), resolution=matched["recorded"][:300]
        )


def _dispute_seen(payment, dispute_id: str, amount: int, status: str) -> None:
    if not _event(payment, EventKind.DISPUTE_SEEN, dispute_id, amount):
        if payment.method == Method.BANK and status in SETTLED:
            # The bank's question ended without taking anything back (#744).
            PaymentAlert.objects.filter(
                kind=AlertKind.DISPUTE, key=dispute_id[:255], resolved_at__isnull=True
            ).update(
                resolved_at=timezone.now(),
                resolution="The bank closed its question; the payment stands.",
            )
        return
    record_event(
        "payments.dispute_seen",
        actor=None,
        target=payment.checkout,
        metadata={"checkout_id": payment.checkout_id},
    )
    if payment.method == Method.BANK and status in SETTLED:
        return  # a bank's question that is over and took nothing
    if payment.method == Method.BANK and status in MONEY_TAKEN:
        detail = (  # not the whole payment, which Stripe says does not happen
            f"The payer's bank took back {format_cents(amount)} of a bank payment for "
            f"{payment.lot.label}. Check it in the Stripe dashboard and correct the account."
        )
    elif payment.method == Method.BANK:
        # The payer's bank asks for proof that the payment was authorized.
        detail = (
            f"The payer's bank is asking about a bank payment of {format_cents(amount)} for "
            f"{payment.lot.label}. Answer in the Stripe dashboard before its deadline. If the "
            "bank takes the payment back, the portal reverses it by itself."
        )
    else:
        detail = (
            f"The payer disputed {format_cents(amount)} for {payment.lot.label}. "
            "Answer it in the Stripe dashboard, then record the outcome on the account."
        )
    _alert(
        AlertKind.DISPUTE,
        dispute_id,
        lot_id=payment.lot_id,
        amount=amount,
        ref=payment.payment_intent_id,
        detail=detail,
    )


# --- Balance and payouts -------------------------------------------------------------------


class ImportIncomplete(Exception):
    """Stripe had more lines than one import reads: said, never passed over (#583)."""


LOOK_BACK_DAYS = 400  # how old a payment without its balance line is still looked for
ALL_PAGES = 500  # 50,000 lines: far past anything a community has


def _paged(fetch, params: dict, limit_pages: int = 20, *, whole: bool = False):
    """The rows of a Stripe list. ``whole``: every one is needed, so past the cap it fails
    (the day's check then isn't recorded, and the next one starts from the same day)."""
    params = {**params, "limit": 100}
    for _ in range(limit_pages):
        page = fetch(params)
        data = [d for d in (page.get("data") or []) if isinstance(d, dict)]
        yield from data
        if not page.get("has_more") or not data:
            return
        params = {**params, "starting_after": data[-1].get("id")}
    if whole:
        raise ImportIncomplete("More Stripe lines than one import reads.")


def _store_bt(bt: dict, livemode: bool) -> None:
    """Copy one balance line once. The daily sync reads a 7-day window, so
    most lines are already here: skip them without an insert (a failed insert
    is harmless but logs a duplicate-key error in Postgres every day); the
    IntegrityError guard stays for two syncs racing."""
    bt_id = str(bt["id"])[:255]
    if StripeBalanceTransaction.objects.filter(bt_id=bt_id).exists():
        return
    source = bt.get("source")
    source_id = source.get("id") if isinstance(source, dict) else (source or "")
    intent = source.get("payment_intent") if isinstance(source, dict) else ""
    if isinstance(intent, dict):
        intent = intent.get("id") or ""
    try:
        with transaction.atomic():
            StripeBalanceTransaction.objects.create(
                bt_id=bt_id,
                type=str(bt.get("type") or "")[:40],
                source_id=str(source_id)[:255],
                payment_intent_id=str(intent or "")[:255],
                amount_cents=int(bt.get("amount") or 0),
                fee_cents=int(bt.get("fee") or 0),
                net_cents=int(bt.get("net") or 0),
                created=datetime.datetime.fromtimestamp(
                    int(bt.get("created") or 0), tz=datetime.UTC
                ),
                livemode=livemode,
            )
    except IntegrityError:
        pass


def sync_balance(now=None, days: int = 7) -> dict:
    """Daily: copy the Stripe balance lines and paid-out payouts of the last ``days``
    days, further back when the check last ran before that (live payments were off:
    a page already open could still be paid; #480 SIR-528)."""
    cfg = config()
    if not cfg.available:
        return {"balance": 0, "payouts": 0}
    now = now or timezone.now()
    start = now - datetime.timedelta(days=days)
    last = StripeReconciliation.objects.order_by("-ran_at").values_list("ran_at", flat=True).first()
    if last is not None:
        start = min(start, last - datetime.timedelta(days=days))
    # An earlier check may itself have read too short a stretch: also from the oldest
    # payment whose balance line is still missing (#583).
    missing = (
        StripePayment.objects.unscoped("balance check: oldest payment without its line")
        .filter(
            livemode=cfg.livemode, recorded_at__gte=now - datetime.timedelta(days=LOOK_BACK_DAYS)
        )
        .exclude(
            charge_id__in=StripeBalanceTransaction.objects.filter(
                type__in=PAYMENT_TYPES, livemode=cfg.livemode
            ).values("source_id")
        )
        .order_by("recorded_at")
        .values_list("recorded_at", flat=True)
        .first()
    )
    if missing is not None:
        start = min(start, missing - datetime.timedelta(days=days))
    since = int(start.timestamp())
    seen = 0
    window = {"created": {"gte": since}, "expand": ["data.source"]}
    for bt in _paged(stripe_api.list_balance_transactions, window, ALL_PAGES, whole=True):
        if bool(bt.get("livemode", cfg.livemode)) != cfg.livemode or not bt.get("id"):
            continue
        _store_bt(bt, cfg.livemode)
        seen += 1
    payouts = 0
    paid_out = _paged(stripe_api.list_payouts, {"created": {"gte": since}}, ALL_PAGES, whole=True)
    for po in paid_out:
        if po.get("status") != "paid" or bool(po.get("livemode")) != cfg.livemode:
            continue
        payout_id = str(po.get("id") or "")
        if not payout_id or StripePayout.objects.filter(payout_id=payout_id).exists():
            continue
        items = list(
            _paged(
                stripe_api.list_balance_transactions,
                # The intent ties a charge to its home (0.118 Aikido PR comment).
                {"payout": payout_id, "expand": ["data.source"]},
                ALL_PAGES,
                whole=True,
            )
        )
        gross = refunds = fees = other = 0
        for bt in items:
            if bt.get("type") == "payout":
                continue
            _store_bt(bt, cfg.livemode)
            amount, fee = int(bt.get("amount") or 0), int(bt.get("fee") or 0)
            fees += fee
            if bt.get("type") in PAYMENT_TYPES:
                gross += amount
            elif bt.get("type") in REFUND_TYPES:
                refunds += -amount
            else:
                other += amount
        with transaction.atomic():
            payout = StripePayout.objects.create(
                payout_id=payout_id[:255],
                amount_cents=int(po.get("amount") or 0),
                gross_cents=gross,
                refunds_cents=refunds,
                fees_cents=fees,
                other_cents=other,
                arrival_date=datetime.datetime.fromtimestamp(
                    int(po.get("arrival_date") or 0), tz=datetime.UTC
                ).date(),
                status="paid",
                livemode=cfg.livemode,
                created=datetime.datetime.fromtimestamp(int(po["created"]), tz=datetime.UTC)
                if po.get("created")
                else None,
            )
            for bt in items:
                if bt.get("type") != "payout" and bt.get("id"):
                    StripePayoutItem.objects.create(payout=payout, bt_id=str(bt["id"])[:255])
        payouts += 1
    return {"balance": seen, "payouts": payouts}


def payouts_for_matching(start: datetime.date, end: datetime.date) -> list[dict]:
    """Stripe payouts arriving in the bank between ``start`` and ``end``
    (inclusive), for bank reconciliation: match each ``amount_cents`` (the
    net deposit) to a bank line on ``arrival_date``. Gross payments, refunds
    and fees explain the difference from the online payments recorded. The
    cash book counts each as a deposit on its arrival date (bank
    reconciliation, D33-acctfix-6)."""
    return [
        {
            "id": p.pk,
            "status": p.status,
            "payout_id": p.payout_id,
            "arrival_date": p.arrival_date,
            "amount_cents": p.amount_cents,
            "gross_cents": p.gross_cents,
            "refunds_cents": p.refunds_cents,
            "fees_cents": p.fees_cents,
            "other_cents": p.other_cents,
            "adds_up": p.adds_up,
        }
        for p in StripePayout.objects.filter(
            arrival_date__gte=start, arrival_date__lte=end
        ).order_by("arrival_date", "id")
    ]


# --- Three-way reconciliation ---------------------------------------------------------------


PAYOUT_BANK_DAYS = 3  # a payout lands within this many days of its arrival date


def check_payouts_against_bank(payouts: list[StripePayout]) -> list[dict]:
    """Check (c) of the reconciliation: every paid-out payout must appear in
    the bank feed. A payout a person matched to a bank line (Bank matching)
    is found. Otherwise it needs a bank line of exactly its net amount, sign
    included (a negative payout is Stripe's withdrawal from the bank), within
    PAYOUT_BANK_DAYS of its arrival date, not already matched to something
    else. Only dates the bank feed covers are judged (no feed, not imported that
    far yet, or from before its first line: nothing to say). Each bank line matches one payout
    at most. Returns problems as {"code", "id"}."""
    from ledger.bankfeeds import services as bank

    through = bank.lines_through()
    first = bank.lines_from()
    if through is None or first is None:
        return []
    matched = bank.matched_payouts()
    due = sorted(
        (
            p
            for p in payouts
            if p.status == "paid"
            and p.pk not in matched
            and p.arrival_date + datetime.timedelta(days=PAYOUT_BANK_DAYS) <= through
            # Nor from before the feed's first line (catch-up #399).
            and p.arrival_date - datetime.timedelta(days=PAYOUT_BANK_DAYS) >= first
        ),
        key=lambda p: (p.arrival_date, p.id),
    )
    if not due:
        return []
    window = datetime.timedelta(days=PAYOUT_BANK_DAYS)
    lines = bank.lines_between(due[0].arrival_date - window, due[-1].arrival_date + window)
    used: set[int] = bank.matched_line_ids()
    problems = []
    for p in due:
        match = next(
            (
                line_id
                for line_id, posted_on, cents in lines
                if line_id not in used
                and cents == p.amount_cents
                and abs((posted_on - p.arrival_date).days) <= PAYOUT_BANK_DAYS
            ),
            None,
        )
        if match is None:
            problems.append({"code": "payout_not_in_bank", "id": p.payout_id})
        else:
            used.add(match)
    return problems


def _recorded_by_hand() -> dict[str, int]:
    """Payments the board recorded again after a restore, with the reference it was given
    (``restore_catchup``; kept in 40 characters): reference -> cents."""
    from django.db.models import Sum

    from ledger.models import EntryKind, LedgerEntry

    rows = (
        LedgerEntry.objects.filter(
            kind=EntryKind.PAYMENT, reference__startswith="pi_", reversed_by__isnull=True
        )
        .values_list("reference")
        .annotate(cents=Sum("amount_cents"))
        .order_by()
    )
    return {reference: -cents for reference, cents in rows}


def _matches(bt: StripeBalanceTransaction, by_hand: dict[str, int]) -> bool:
    """Recorded by hand for its amount, or less a card surcharge, which isn't owed to the
    home (#808)."""
    from payments.services import MAX_SURCHARGE_BP

    cents = by_hand.get(bt.payment_intent_id[:40], 0) if bt.payment_intent_id else 0
    return 0 < cents <= bt.amount_cents <= cents * (10_000 + MAX_SURCHARGE_BP) // 10_000 + 1


def _nothing_new(problems: list[dict], before, now) -> bool:
    """The last check found all of them, and it isn't Monday: the open item says it already
    (#808: the board got the same email every day for months)."""
    if before is None or timezone.localdate(now).weekday() == 0 or len(problems) > 200:
        return False  # only 200 are kept to compare with
    known = {(p.get("code"), p.get("id")) for p in before.problems}
    return all((p["code"], p["id"]) in known for p in problems)


@internal("payments reconcile")
def reconcile(now=None) -> StripeReconciliation | None:
    """Daily, after sync_balance: (a) online payments in the ledger against
    (b) Stripe's balance lines and payouts, and (c) the bank (hook above).
    Any difference fails the "Online payments" health check, emails the
    board and sysadmins, and gives the treasurer a My item."""
    cfg = config()
    if not cfg.available:
        return None
    now = now or timezone.now()
    cutoff = now - datetime.timedelta(hours=UNMATCHED_HOURS)
    problems: list[dict] = []
    stripe_charges = set(
        StripeBalanceTransaction.objects.filter(
            type__in=PAYMENT_TYPES, livemode=cfg.livemode
        ).values_list("source_id", flat=True)
    )
    payments = list(StripePayment.objects.filter(livemode=cfg.livemode))
    recorded_charges = {p.charge_id for p in payments}
    for p in payments:
        if p.recorded_at < cutoff and p.charge_id not in stripe_charges:
            problems.append({"code": "ledger_without_stripe", "id": p.payment_intent_id})
    by_hand = _recorded_by_hand()
    for bt in StripeBalanceTransaction.objects.filter(
        type__in=PAYMENT_TYPES, livemode=cfg.livemode, created__lt=cutoff
    ):
        if bt.source_id not in recorded_charges and not _matches(bt, by_hand):
            problems.append({"code": "stripe_without_ledger", "id": bt.source_id})
    payouts = list(StripePayout.objects.filter(livemode=cfg.livemode))
    for po in payouts:
        if not po.adds_up:
            problems.append({"code": "payout_does_not_add_up", "id": po.payout_id})
    problems += check_payouts_against_bank(payouts)
    # Differences two board members explained and closed are left out of the
    # count and the email; a new one, or the same one with other amounts, is
    # not (payments.differences, D-STRIPE-CLOSE).
    from payments.differences import _settle_alerts, close_for_test_resets, split

    close_for_test_resets(problems, cfg.livemode)
    problems, closed = split(problems, cfg.livemode)
    # The day's job may run again (D-FAILED-WORK): one email a day about the same differences.
    before = StripeReconciliation.objects.filter(ran_at__lt=now).order_by("-ran_at").first()
    told = (
        before is not None
        and timezone.localdate(before.ran_at) == timezone.localdate(now)
        and before.problems == problems[:200]
    )
    run = StripeReconciliation.objects.create(
        ran_at=now,
        ok=not problems,
        problems=problems[:200],
        closed_problems=closed[:200],
        checked_payments=len(payments),
        checked_payouts=len(payouts),
    )
    record_event(
        "payments.reconciled",
        actor=None,
        metadata={"ok": run.ok, "problems": len(problems), "closed": len(closed)},
    )
    if problems:
        key = f"reconcile-{timezone.localdate(now).isoformat()}"
        # Settled earlier today and back since: a new item (#619), unless one of today's is
        # still open. The day's job run again over the same difference is not new either.
        open_ = PaymentAlert.objects.filter(kind=AlertKind.RECONCILIATION, resolved_at__isnull=True)
        if _nothing_new(problems, before, now) and open_.exists():
            return run
        today = PaymentAlert.objects.filter(key__startswith=key)
        if not told and today.exists() and not today.filter(resolved_at__isnull=True).exists():
            key += f"-{run.pk}"
        _alert(
            AlertKind.RECONCILIATION,
            key,
            detail=f"{len(problems)} difference(s) between the ledger and Stripe "
            f"({', '.join(sorted({p['code'] for p in problems}))}). See Online payments.",
        )
        if not told:
            _email_board_and_sysadmins(len(problems))
    else:
        # Earlier days' items have nothing left to say (catch-up #399).
        _settle_alerts("The next daily check found no difference left.")
    return run


def _email_board_and_sysadmins(count: int) -> None:
    from comms.notify import send_now
    from core.health import sysadmin_emails

    with system_access("reconciliation alert"):
        from community.models import BoardSeat

        board = [
            seat.person.user.email
            for seat in BoardSeat.objects.active().select_related("person__user")
            if seat.person.user_id and seat.person.user.is_active
        ]
    send_now(
        set(board) | set(sysadmin_emails()),
        subject=f"[{short_name()}] Online payments: records do not match Stripe",
        body=(
            f"The daily check found {count} difference(s) between our online payment records "
            "and Stripe's. Nothing was changed.\n\nPlease review them under Finance, Online "
            f"payments:\n{settings.PORTAL_BASE_URL}/finance/online-payments/\n\n-- \n"
            f"{settings.SITE_NAME}"
        ),
        board=True,
        urgent=True,
    )


def health() -> tuple[bool, str]:
    """For core.health: the latest reconciliation and open mismatches."""
    cfg = config()
    if not cfg.available:
        return True, "Not set up" if cfg.provider == "none" else f"Off: {cfg.problem}"
    with system_access("payments health"):
        mismatches = PaymentAlert.objects.filter(
            kind__in=[AlertKind.MISMATCH, AlertKind.RECONCILIATION], resolved_at__isnull=True
        ).count()
    last = StripeReconciliation.objects.first()
    if last is None:
        if mismatches:
            return False, f"{mismatches} payment problem(s) waiting for the board"
        return True, f"{cfg.mode_label}; not reconciled yet"
    hours = int((timezone.now() - last.ran_at).total_seconds() // 3600)
    from payments.differences import open_problems

    still = open_problems(last)  # less any closed since the run (D-STRIPE-CLOSE)
    if still:
        return False, f"{len(still)} difference(s) with Stripe ({hours} h ago)"
    if mismatches:
        return False, f"{mismatches} payment problem(s) waiting for the board"
    if hours > 36:
        return False, f"No reconciliation for {hours} h"
    return True, f"{cfg.mode_label}; reconciled {hours} h ago"
