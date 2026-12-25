"""Refund receipts (D-REFUND-RECEIPT, owner 2026-12-19: "Why doesn't a refund
have a receipt?"). Each online refund recorded on an owner's account gets a
receipt like the payment's: the amount, the date, the payment it gives back
(its receipt number, date and kind of card or bank), where the money went
(kind and last four digits only) and its status as Stripe last reported it.

Stripe's refund status is kept as append-only ``StripeRefundStatus`` rows,
written by the poller (``payments.sync._watch``) whenever it changes. A
refund that was recorded on the account and then fails or is canceled at
Stripe becomes a board item, so the account is corrected. Nothing here
names the payment supplier to an owner."""

from __future__ import annotations

import datetime

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import pdf
from core.locks import lock
from core.money import format_cents
from core.scoping import internal
from payments.models import (
    AlertKind,
    EventKind,
    PaymentAlert,
    RefundState,
    StripeEvent,
    StripeRefundStatus,
)

# Statuses that mean the money did not go back.
NOT_SENT = frozenset({RefundState.FAILED, RefundState.CANCELED})
# How long a pending refund on an older payment is still asked about daily.
PENDING_WATCH_DAYS = 60

_METHOD_WORDS = {"bank": "Bank account", "debit": "Debit card", "credit": "Credit card"}


def last4_of(charge: dict) -> str:
    """The last four digits of the card or bank account a Stripe charge was
    paid with, or "" (display details only, never a number)."""
    details = charge.get("payment_method_details")
    details = details if isinstance(details, dict) else {}
    kind = details.get("type")
    inner = details.get(kind) if isinstance(kind, str) else None
    value = inner.get("last4") if isinstance(inner, dict) else None
    return value if isinstance(value, str) and len(value) == 4 and value.isdigit() else ""


# --- Status, from the poller ------------------------------------------------------------------


def latest(event) -> StripeRefundStatus | None:
    return StripeRefundStatus.objects.unscoped("refund status").filter(event=event).last()


@internal("refund status")
def note_status(payment, refund_id: str, status: str, last4: str = "") -> bool:
    """Keep what Stripe now says about a refund already seen: one row when
    its status (or the last four digits) is new. True when a row was added.
    A refund recorded on the account that failed or was canceled becomes a
    board item ("Refund did not go through")."""
    if status not in RefundState.values or not refund_id:
        return False
    event = StripeEvent.objects.filter(
        payment=payment, kind=EventKind.REFUND_SEEN, stripe_id=refund_id[:255]
    ).first()
    if event is None:
        return False
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(StripeEvent, event.pk)
        before = latest(event)
        last4 = last4 or (before.last4 if before else "")
        if before is not None and before.status == status and before.last4 == last4:
            # Seen before: a failed refund is reconciled again on every
            # report, so a reversal that committed after the first report
            # still raises the board item (the alert's key makes it once).
            if status in NOT_SENT:
                _tell_board_refund_failed(payment, event, status)
            return False
        # A pending report never follows a final one: a poll that read the refund
        # before it changed must not cover the newer status.
        final = (RefundState.SUCCEEDED, RefundState.FAILED, RefundState.CANCELED)
        if status == RefundState.PENDING and before is not None and before.status in final:
            return False
        # Failed and canceled are final at Stripe: a stale "succeeded" read never
        # hides a refund that did not go through.
        if before is not None and before.status in NOT_SENT:
            _tell_board_refund_failed(payment, event, before.status)
            return False
        StripeRefundStatus.objects.create(event=event, status=status, last4=last4)
        if status in NOT_SENT:
            _tell_board_refund_failed(payment, event, status)
    return True


def _tell_board_refund_failed(payment, event, status) -> None:
    """Inside ``note_status``'s transaction: a refund that failed or was
    canceled but is recorded on the account becomes one board item. Called
    on every report of the failure; the alert's unique key keeps it to one
    item and one audit row."""
    from payments.checkout import _alert

    entry = recorded_entry(event)
    # A full refund the board recorded by reversing the payment instead
    # (CodeRabbit, PR 293): the account changed all the same.
    reversal = payment_reversal(payment, failed=event) if entry is None else None
    if entry is None and reversal is None:
        return
    if entry is None and _made_again(payment, event):
        return  # the reversal is the later refund's, and that money went back (SIR-501)
    how = "a refund entry" if entry is not None else "reversing the payment"
    made = _alert(
        AlertKind.REFUND_FAILED,
        event.stripe_id,
        lot_id=payment.lot_id,
        amount=(entry or reversal).amount_cents,
        ref=payment.payment_intent_id,
        detail=(
            f"A refund of {format_cents(event.amount_cents)} for {payment.lot.label} "
            f"(receipt {payment.receipt_number}) was recorded on the account by {how}, "
            f"but Stripe reports it {RefundState(status).label.lower()}: the money did "
            "not go back. Correct the home's account, or make the refund again."
        ),
    )
    if made is None:
        return
    record_event(
        "payments.refund_failed",
        actor=None,
        target=payment.checkout,
        metadata={
            "event_id": event.pk,
            "status": status,
            "amount_cents": event.amount_cents,
        },
    )


def _made_again(payment, failed) -> bool:
    """Whether the payment's other refunds, the ones that did not fail, give
    the whole payment back: a refund that failed and was made again."""
    others = StripeEvent.objects.filter(payment=payment, kind=EventKind.REFUND_SEEN).exclude(
        pk=failed.pk
    )
    back = 0
    for event in others:
        now = latest(event)
        if now is None or now.status not in NOT_SENT:
            back += event.amount_cents
    return back >= payment.base_cents


@internal("refund status")
def pending_payment_ids(now=None) -> set[int]:
    """Payments with a refund whose latest status is pending, seen in the
    last ``PENDING_WATCH_DAYS``, or with a refund that has no status yet:
    the daily check keeps asking about them even after the payment's own
    120 days."""
    now = now or timezone.now()
    since = now - datetime.timedelta(days=PENDING_WATCH_DAYS)
    last: dict[int, tuple[str, int]] = {}
    for event_id, status, payment_id in (
        StripeRefundStatus.objects.filter(seen_at__gte=since)
        .order_by("seen_at", "id")
        .values_list("event_id", "status", "event__payment_id")
    ):
        last[event_id] = (status, payment_id)
    pending = {pid for status, pid in last.values() if status == RefundState.PENDING}
    # A failed or canceled refund with no board item yet is asked about again
    # too, however long ago it failed, so a reversal or refund entry recorded
    # later still raises it (stand-in SIR-504, SIR-509); the item's key is the
    # refund's id. Failed and canceled are final (note_status), so any such row
    # is the refund's latest.
    failed = dict(
        StripeRefundStatus.objects.filter(status__in=list(NOT_SENT)).values_list(
            "event_id", "event__payment_id"
        )
    )
    if failed:
        told = set(
            PaymentAlert.objects.filter(
                kind=AlertKind.REFUND_FAILED,
                key__in=list(
                    StripeEvent.objects.filter(pk__in=list(failed)).values_list(
                        "stripe_id", flat=True
                    )
                ),
            ).values_list("key", flat=True)
        )
        for event in StripeEvent.objects.filter(pk__in=list(failed)).select_related("payment"):
            # Nothing more to tell once the refund was made again (SIR-509).
            if event.stripe_id not in told and not _made_again(event.payment, event):
                pending.add(failed[event.pk])
    # Refunds seen before statuses were kept, whatever the payment's age: asked
    # about once, so their receipt's "checked again within a day" holds.
    never = (
        StripeEvent.objects.filter(kind=EventKind.REFUND_SEEN, statuses__isnull=True)
        .values_list("payment_id", flat=True)
        .distinct()
    )
    return pending | set(never)


# --- Which refund a statement line is ---------------------------------------------------------


def refund_id_of(entry) -> str:
    """The Stripe refund an online refund entry records, or ""."""
    from ledger.services import ONLINE_REFUND_PREFIX

    if entry.kind != "refund" or not entry.description.startswith(ONLINE_REFUND_PREFIX):
        return ""
    return entry.description[len(ONLINE_REFUND_PREFIX) :]


@internal("refund receipt")
def recorded_entry(event):
    """The refund entry this refund became, on whichever account the payment was
    paid on or moved to, or None (not recorded, or all surcharge)."""
    from ledger.models import LedgerEntry
    from ledger.services import online_refund_description, with_moved_copies

    payment = event.payment
    copies = with_moved_copies({payment.entry_id})
    accounts = set(LedgerEntry.objects.filter(pk__in=copies).values_list("account_id", flat=True))
    return (
        LedgerEntry.objects.filter(
            kind="refund",
            lot_id=payment.lot_id,
            account_id__in=accounts,
            reference=payment.payment_intent_id,
            description=online_refund_description(event.stripe_id),
        )
        .order_by("pk")
        .first()
    )


@internal("refund receipt")
def payment_reversal(payment, *, failed=None):
    """The entry reversing the payment when that reversal recorded a full
    refund, or None. The payment may have moved to another account (a
    reversal and a ``moved_from`` copy, copies of copies too): a reversal that
    is part of such a move is not a refund, but a reversal of the copy the
    payment now lives as is (CodeRabbit, PR 306; catch-up #309; stand-in
    SIR-503). A bank return's reversal is not a refund either, and nor is one
    that answers a dispute: with ``failed`` (the refund that did not go
    through), a dispute seen after it and before the reversal is what the
    board reversed the payment for (catch-up #462 SIR-953)."""
    from ledger.models import LedgerEntry
    from ledger.services import with_moved_copies

    if StripeEvent.objects.filter(payment=payment, kind=EventKind.RETURNED).exists():
        return None
    copies = with_moved_copies({payment.entry_id})
    moved = set(
        LedgerEntry.objects.filter(moved_from_id__in=copies).values_list("moved_from_id", flat=True)
    )
    reversal = LedgerEntry.objects.filter(reverses_id__in=copies - moved).order_by("pk").first()
    if reversal is None or failed is None:
        return reversal
    disputed = StripeEvent.objects.filter(
        payment=payment,
        kind=EventKind.DISPUTE_SEEN,
        seen_at__gte=failed.seen_at,
        seen_at__lte=reversal.created_at,
    )
    return None if disputed.exists() else reversal


# --- The receipt ------------------------------------------------------------------------------


def status_words(event) -> tuple[str, str]:
    """(status, what it means) for the receipt, from Stripe's last report.
    A refund seen before statuses were kept reads "Sent" until the next
    daily check reports it."""
    row = latest(event)
    if row is None:
        return "Sent", "The refund was sent. Its status is checked again within a day."
    if row.status == RefundState.SUCCEEDED:
        return "Completed", "The refund has been sent back."
    if row.status == RefundState.PENDING:
        return (
            "Pending",
            "The refund is on its way back. Most banks show it within 5 to 10 business days.",
        )
    return (
        RefundState(row.status).label,
        "The money did not go back to you. The board has been told and will correct your account.",
    )


def status_failed(event) -> bool:
    """The money did not go back (the refund failed or was canceled)."""
    row = latest(event)
    return row is not None and row.status not in ("", RefundState.SUCCEEDED, RefundState.PENDING)


def where_words(event, entry=None) -> str:
    """Where the money went: the kind of card or bank account the payment
    was made with, and its last four digits when Stripe gave them. Neither
    when the refund (``entry``) is on another account than the payment
    was made on: its people may not be the payer (stand-in SIR-982)."""
    payment = event.payment
    kind = _METHOD_WORDS.get(payment.method, "The card or bank account")
    row = latest(event)
    last4 = row.last4 if row is not None else ""
    if entry is not None and entry.account_id != payment.entry.account_id:
        return "The card or bank account the payment was made with"
    if last4:
        return f"{kind} ending {last4}"
    return f"{kind} used for the payment"


@internal("refund receipt")
def receipt_pdf(event, entry) -> bytes:
    """The refund receipt PDF, laid out like the payment receipt."""
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    payment = event.payment
    paid = timezone.localtime(payment.recorded_at)
    status, meaning = status_words(event)
    method = _METHOD_WORDS.get(payment.method, payment.method).lower()
    # On another account than the payment was made on, its people read what their account
    # shows, never the payer's own payment: no number, total, method or surcharge
    # (catch-up #462 SIR-1003; release 0.166 review SEC-004).
    moved = entry.account_id != payment.entry.account_id
    refunded = entry.amount_cents if moved else event.amount_cents
    surcharge = max(0, refunded - entry.amount_cents)
    number = "" if moved else payment.receipt_number
    original = (
        "Original payment: an online payment moved to this account"
        if moved
        else f"Original payment: {format_cents(payment.total_cents)} by {method} (online) on "
        f"{paid:%B %-d, %Y}, receipt {number}"
    )
    paras = [
        *pdf.letterhead(profile.legal_name),
        ("gap", ""),
        ("heading", "REFUND RECEIPT"),
        ("normal", payment.lot.label),
        ("normal", f"Refunded on {entry.posted_on:%B %-d, %Y}"),
        ("normal", f"Refunded to: {where_words(event, entry)}"),
        ("normal", f"Status: {status}"),
        ("normal", f"Refund number: {event.receipt_number}"),
        ("normal", original),
        ("gap", ""),
        ("mono", pdf.label_values("REFUNDED", "AMOUNT")),
        (
            "mono",
            pdf.label_values(
                f"Part of payment {number}" if number else "Part of the payment",
                format_cents(entry.amount_cents),
            ),
        ),
    ]
    if surcharge:
        paras.append(("mono", pdf.label_values("Credit card surcharge", format_cents(surcharge))))
    paras += [
        (
            "mono",
            pdf.label_values(
                "NOT REFUNDED" if status_failed(event) else "TOTAL REFUNDED",
                format_cents(refunded),
            ),
        ),
        ("gap", ""),
        ("small", meaning),
    ]
    if not status_failed(event):  # the money is still with the association (#690)
        paras.append(
            (
                "small",
                "The refunded part of the payment is added back to your account balance, so your "
                "statement shows it as a charge."
                + ("" if moved else " A surcharge refunded was never part of the balance."),
            )
        )
    return pdf.render(paras, title=f"Refund receipt {event.receipt_number}")
