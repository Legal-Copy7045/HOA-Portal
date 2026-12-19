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
    from payments.checkout import _alert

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
            return False
        # A pending report never follows a final one: a poll that read the refund
        # before it changed must not cover the newer status.
        final = (RefundState.SUCCEEDED, RefundState.FAILED, RefundState.CANCELED)
        if status == RefundState.PENDING and before is not None and before.status in final:
            return False
        # Failed and canceled are final at Stripe: a stale "succeeded" read never
        # hides a refund that did not go through.
        if before is not None and before.status in NOT_SENT:
            return False
        StripeRefundStatus.objects.create(event=event, status=status, last4=last4)
        failed_now = status in NOT_SENT and (before is None or before.status not in NOT_SENT)
        entry = recorded_entry(event) if failed_now else None
        # A full refund the board recorded by reversing the payment instead
        # (CodeRabbit, PR 293): the account changed all the same.
        reversal = payment_reversal(payment) if failed_now and entry is None else None
        if entry is not None or reversal is not None:
            how = "a refund entry" if entry is not None else "reversing the payment"
            _alert(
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
    return True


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
    """The refund entry this refund became on the account the payment was
    paid on, or None (not recorded, or all surcharge)."""
    from ledger.models import LedgerEntry
    from ledger.services import online_refund_description

    payment = event.payment
    return (
        LedgerEntry.objects.filter(
            kind="refund",
            lot_id=payment.lot_id,
            account_id=payment.entry.account_id,
            reference=payment.payment_intent_id,
            description=online_refund_description(event.stripe_id),
        )
        .order_by("pk")
        .first()
    )


@internal("refund receipt")
def payment_reversal(payment):
    """The entry reversing the payment, or None (a full refund recorded by
    reversing the payment, or a bank return)."""
    from ledger.models import LedgerEntry

    return LedgerEntry.objects.filter(reverses_id=payment.entry_id).order_by("pk").first()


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


def where_words(event) -> str:
    """Where the money went: the kind of card or bank account the payment
    was made with, and its last four digits when Stripe gave them."""
    payment = event.payment
    kind = _METHOD_WORDS.get(payment.method, "The card or bank account")
    row = latest(event)
    last4 = row.last4 if row is not None else ""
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
    surcharge = max(0, event.amount_cents - entry.amount_cents)
    paras = [
        *pdf.letterhead(profile.legal_name),
        ("gap", ""),
        ("heading", "REFUND RECEIPT"),
        ("normal", payment.lot.label),
        ("normal", f"Refunded on {entry.posted_on:%B %-d, %Y}"),
        ("normal", f"Refunded to: {where_words(event)}"),
        ("normal", f"Status: {status}"),
        ("normal", f"Refund number: {event.receipt_number}"),
        (
            "normal",
            f"Original payment: {format_cents(payment.total_cents)} by {method} (online) on "
            f"{paid:%B %-d, %Y}, receipt {payment.receipt_number}",
        ),
        ("gap", ""),
        ("mono", pdf.label_values("REFUNDED", "AMOUNT")),
        (
            "mono",
            pdf.label_values(
                f"Part of payment {payment.receipt_number}", format_cents(entry.amount_cents)
            ),
        ),
    ]
    if surcharge:
        paras.append(("mono", pdf.label_values("Credit card surcharge", format_cents(surcharge))))
    paras += [
        ("mono", pdf.label_values("TOTAL REFUNDED", format_cents(event.amount_cents))),
        ("gap", ""),
        ("small", meaning),
        (
            "small",
            "The refunded part of the payment is added back to your account balance, so your "
            "statement shows it as a charge. A surcharge refunded was never part of the balance.",
        ),
    ]
    return pdf.render(paras, title=f"Refund receipt {event.receipt_number}")
