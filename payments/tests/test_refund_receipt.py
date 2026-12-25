"""D-REFUND-RECEIPT (owner 2026-12-19: "Why doesn't a refund have a receipt?").
Each online refund recorded on an owner's account gets a receipt like the
payment's, from the same small icon on its statement line: the amount, the
date, the payment it gives back (receipt number, date, kind of card or bank),
where the money went (kind and last four digits only) and its status as
Stripe last reported it. Scoped exactly like the payment receipt."""

import datetime
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.tests.factories import days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import services as ledger
from payments import refund_receipts, sync
from payments import services as pay_services
from payments.models import (
    AlertKind,
    PaymentAlert,
    RefundState,
    StripeEvent,
    StripePayment,
    StripeRefundStatus,
)
from payments.tests.test_stripe import _contact, _return, _start, fake, w  # noqa: F401

pytestmark = pytest.mark.django_db

ROW = re.compile(r"<tr>.*?</tr>", re.S)


def _body(response) -> bytes:
    return b"".join(response.streaming_content) if response.streaming else response.content


def _paid(client, w, method="credit"):  # noqa: F811
    checkout = _start(client, w, method)
    if method == "bank":
        _pi, ch_id = w["fake"].pay(checkout.session_id, bank=True)
    else:
        _pi, ch_id = w["fake"].pay(checkout.session_id, funding=method)
    _return(client, checkout)
    with system_access("t"):
        return StripePayment.objects.get(), ch_id


def _refunded(client, w, *, amount=2_060, status="succeeded", method="credit"):  # noqa: F811
    """A refund made at Stripe, seen by the poller and recorded by the board."""
    payment, ch_id = _paid(client, w, method)
    w["fake"].refunds[ch_id] = [{"id": "re_test000777", "amount": amount, "status": status}]
    sync.poll_recorded()
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
        pay_services.record_refund(alert, actor=w["board"])
        event = StripeEvent.objects.get(stripe_id="re_test000777")
    return payment, ch_id, event


def _page(client, user):
    client.force_login(user)
    response = client.get(reverse("my_account"))
    assert response.status_code == 200
    return response.content.decode()


def _refund_rows(page):
    return [r for r in ROW.findall(page) if "Refund of online payment" in r]


def test_the_refund_line_carries_its_receipt_icon(client, w):  # noqa: F811
    _payment, _ch, event = _refunded(client, w)
    url = reverse("refund_receipt", args=[event.pk])
    (row,) = _refund_rows(_page(client, w["owner"]))
    assert url in row and 'data-testid="receipt-link"' in row and "icons.svg#receipt" in row
    assert f'aria-label="Download receipt {event.receipt_number} (PDF)"' in row
    assert event.receipt_number == f"RF-{event.pk:05d}"
    assert "stripe" not in row.lower() and "re_test" not in row


def test_the_receipt_shows_amount_date_payment_where_and_status(client, w):  # noqa: F811
    payment, _ch, event = _refunded(client, w)
    client.force_login(w["owner"])
    response = client.get(reverse("refund_receipt", args=[event.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert event.receipt_number in response["Content-Disposition"]
    text = pdf_text(_body(response))
    assert "REFUND RECEIPT" in text
    assert f"Refund number: {event.receipt_number}" in text
    assert f"receipt {payment.receipt_number}" in text  # the payment it gives back
    assert "by credit card (online)" in text
    assert "Refunded to: Credit card ending 4242" in text
    assert "Status: Completed" in text
    # $20.60 refunded of a $100 + $3 surcharge payment: $20.00 of the payment
    # and $0.60 of the surcharge (pro rata), as the account shows.
    assert "$20.00" in text and "$0.60" in text and "$20.60" in text
    assert "Refunded on" in text
    # Never the supplier or its ids.
    for word in ("Stripe", "re_test", "pi_", "ch_"):
        assert word not in text
    assert AuditEvent.objects.filter(action="payments.refund_receipt_downloaded").exists()


def test_a_bank_refund_is_pending_then_completed(client, w):  # noqa: F811
    payment, ch_id, event = _refunded(client, w, amount=1_000, status="pending", method="bank")
    text = pdf_text(refund_receipts.receipt_pdf(event, refund_receipts.recorded_entry(event)))
    assert "Status: Pending" in text and "Bank account ending 6789" in text
    with system_access("t"):
        assert refund_receipts.pending_payment_ids() == {payment.pk}
    w["fake"].refunds[ch_id][0]["status"] = "succeeded"
    sync.poll_recorded()
    sync.poll_recorded()  # an unchanged status adds nothing
    text = pdf_text(refund_receipts.receipt_pdf(event, refund_receipts.recorded_entry(event)))
    assert "Status: Completed" in text
    with system_access("t"):
        statuses = list(
            StripeRefundStatus.objects.filter(event=event).values_list("status", flat=True)
        )
        assert refund_receipts.pending_payment_ids() == set()
    assert statuses == [RefundState.PENDING, RefundState.SUCCEEDED]


def test_a_recorded_refund_that_fails_tells_the_board(client, w):  # noqa: F811
    _payment, ch_id, event = _refunded(client, w)
    w["fake"].refunds[ch_id][0]["status"] = "failed"
    sync.poll_recorded()
    sync.poll_recorded()
    with system_access("t"):
        (alert,) = PaymentAlert.objects.filter(kind=AlertKind.REFUND_FAILED)
    assert alert.key == "re_test000777" and alert.resolved_at is None
    assert "did not go back" in alert.detail
    assert AuditEvent.objects.filter(action="payments.refund_failed").count() == 1
    text = pdf_text(refund_receipts.receipt_pdf(event, refund_receipts.recorded_entry(event)))
    assert "Status: Did not go through" in text


def test_a_refund_seen_before_statuses_were_kept_reads_sent(client, w):  # noqa: F811
    payment, _ch = _paid(client, w)
    with system_access("t"):
        event = StripeEvent.objects.create(
            payment=payment, kind="refund", stripe_id="re_test000999", amount_cents=500
        )
    assert refund_receipts.status_words(event)[0] == "Sent"
    assert refund_receipts.where_words(event) == "Credit card used for the payment"


def test_payment_and_check_lines_keep_their_own_receipts_only(client, w):  # noqa: F811
    payment, _ch, event = _refunded(client, w)
    ledger.record_payment(
        lot=w["lot"], amount_cents=5_000, received_on=days_ago(0), actor=w["board"]
    )
    page = _page(client, w["owner"])
    links = re.findall(r'href="([^"]+)" data-testid="receipt-link"', page)
    assert sorted(links) == sorted(
        [
            reverse("payment_receipt", args=[payment.pk]),
            reverse("refund_receipt", args=[event.pk]),
        ]
    )


def test_an_unrecorded_refund_has_no_receipt(client, w):  # noqa: F811
    _payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000888", "amount": 1_000, "status": "succeeded"}]
    sync.poll_recorded()
    with system_access("t"):
        event = StripeEvent.objects.get(stripe_id="re_test000888")
    client.force_login(w["board"])
    assert client.get(reverse("refund_receipt", args=[event.pk])).status_code == 404


def test_another_owner_sees_no_link_and_cannot_open_it(client, w):  # noqa: F811
    _payment, _ch, event = _refunded(client, w)
    url = reverse("refund_receipt", args=[event.pk])
    page = _page(client, w["owner_b"])
    assert url not in page
    assert client.get(url).status_code == 404


def test_people_on_the_account_see_it_and_a_tenant_or_manager_does_not(client, w):  # noqa: F811
    from community.models import Role

    payment, _ch, event = _refunded(client, w)
    url = reverse("refund_receipt", args=[event.pk])
    viewer = _contact(w["lot"], "view_only")
    assert url in _page(client, viewer)
    assert client.get(url).status_code == 200
    tenant = _contact(w["lot"], "tenant")
    for user in (tenant, make_member(roles=[Role.MANAGER])):
        client.force_login(user)
        response = client.get(reverse("my_account"))
        assert response.status_code in (200, 403)
        assert url not in response.content.decode()
        # Exactly the payment receipt's rule: finance staff open it from the
        # board's pages; a tenant never.
        same = client.get(reverse("payment_receipt", args=[payment.pk])).status_code
        assert client.get(url).status_code == same
    client.force_login(tenant)
    assert client.get(url).status_code == 404


def test_after_a_sale_the_buyer_never_sees_the_sellers_refund_receipt(client, w):  # noqa: F811
    _payment, _ch, event = _refunded(client, w)
    url = reverse("refund_receipt", args=[event.pk])
    buyer_user = make_member()
    with system_access("t"):
        buyer = buyer_user.person
    community.transfer_lot(w["lot"], new_owners=[buyer], transfer_date=days_ago(0), actor=SYSTEM)
    assert url not in _page(client, buyer_user)
    assert client.get(url).status_code == 404


def test_the_board_opens_any_refund_receipt(client, w):  # noqa: F811
    _payment, _ch, event = _refunded(client, w)
    client.force_login(w["board"])
    assert client.get(reverse("refund_receipt", args=[event.pk])).status_code == 200


def test_last_four_digits_only_from_stripes_display_details():
    card = {"payment_method_details": {"type": "card", "card": {"last4": "4242"}}}
    bank = {
        "payment_method_details": {"type": "us_bank_account", "us_bank_account": {"last4": "6789"}}
    }
    assert refund_receipts.last4_of(card) == "4242"
    assert refund_receipts.last4_of(bank) == "6789"
    for bad in ({}, {"payment_method_details": {"type": "card", "card": {"last4": "42a2"}}}):
        assert refund_receipts.last4_of(bad) == ""


def test_a_refund_that_failed_before_it_was_recorded_is_not_recorded(client, w):  # noqa: F811
    _payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000555", "amount": 1_000, "status": "pending"}]
    sync.poll_recorded()
    w["fake"].refunds[ch_id][0]["status"] = "failed"
    sync.poll_recorded()
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
        # Not on the account, so no board item about it failing either.
        assert not PaymentAlert.objects.filter(kind=AlertKind.REFUND_FAILED).exists()
    with pytest.raises(ledger.LedgerError, match="did not go through"):
        pay_services.record_refund(alert, actor=w["board"])
    assert ledger.balance(w["lot"].pk) == 15_000 - 10_000


def test_a_failed_full_refund_recorded_by_reversing_the_payment_tells_the_board(client, w):  # noqa: F811
    payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000444", "amount": 10_300, "status": "pending"}]
    sync.poll_recorded()
    ledger.reverse_entry(payment.entry, reason="Refunded in full", actor=w["board"])
    w["fake"].refunds[ch_id][0]["status"] = "failed"
    sync.poll_recorded()
    with system_access("t"):
        (alert,) = PaymentAlert.objects.filter(kind=AlertKind.REFUND_FAILED)
    assert "reversing the payment" in alert.detail and alert.amount_cents == 10_000


def test_refunds_seen_before_statuses_were_kept_are_asked_about_whatever_their_age(client, w):  # noqa: F811
    payment, ch_id = _paid(client, w)
    with system_access("t"):
        StripeEvent.objects.create(
            payment=payment, kind="refund", stripe_id="re_test000333", amount_cents=500
        )
    later = timezone.now() + datetime.timedelta(days=400)  # long past the 120-day watch
    with system_access("t"):
        assert payment.pk in refund_receipts.pending_payment_ids(later)
    w["fake"].refunds[ch_id] = [{"id": "re_test000333", "amount": 500, "status": "succeeded"}]
    sync.poll_recorded(now=later)
    with system_access("t"):
        assert refund_receipts.pending_payment_ids() == set()
        event = StripeEvent.objects.get(stripe_id="re_test000333")
    assert refund_receipts.status_words(event)[0] == "Completed"


def test_a_masked_copy_keeps_each_refund_matched_to_its_masked_id():
    from core.maskcopy import _Masker
    from core.maskcopy_fields import REF, TEXT

    masker = _Masker("copy", b"salt")
    masked_id = masker.value(REF, "re_test000222", None, 1)
    text = masker.value(TEXT, "Refund at Stripe re_test000222", None, 1)
    assert text == f"Refund at Stripe {masked_id}" and "test000222" not in text
    assert masker.value(TEXT, "Refund at Stripe re_x and a note", None, 1) != (
        "Refund at Stripe re_x and a note"
    )


def test_a_status_error_never_stops_the_refund_being_seen(client, w, monkeypatch):  # noqa: F811
    _payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000999", "amount": 1_000, "status": "succeeded"}]

    def _broken(*_a, **_k):
        raise RuntimeError("status store down")

    monkeypatch.setattr(refund_receipts, "note_status", _broken)
    sync.poll_recorded()
    with system_access("t"):
        assert StripeEvent.objects.filter(stripe_id="re_test000999").exists()
        assert PaymentAlert.objects.filter(kind=AlertKind.REFUND).exists()


def test_a_stale_pending_report_never_covers_a_final_status(client, w):  # noqa: F811
    payment, _ch_id, event = _refunded(client, w, amount=1_000, status="pending", method="bank")
    with system_access("t"):
        refund_receipts.note_status(payment, event.stripe_id, RefundState.SUCCEEDED, "6789")
        refund_receipts.note_status(payment, event.stripe_id, RefundState.PENDING, "6789")
        assert refund_receipts.latest(event).status == RefundState.SUCCEEDED


def test_a_stale_completed_report_never_covers_a_failed_one(client, w):  # noqa: F811
    payment, _ch_id, event = _refunded(client, w, amount=1_000, status="pending", method="bank")
    with system_access("t"):
        refund_receipts.note_status(payment, event.stripe_id, RefundState.FAILED, "6789")
        refund_receipts.note_status(payment, event.stripe_id, RefundState.SUCCEEDED, "6789")
        assert refund_receipts.latest(event).status == RefundState.FAILED


# --- Catch-up #309 (CodeRabbit on PR 306) ------------------------------------------------------


def _failed_alerts():
    with system_access("t"):
        return list(PaymentAlert.objects.filter(kind=AlertKind.REFUND_FAILED))


def test_a_reversal_made_after_the_failure_was_first_seen_still_tells_the_board(client, w):  # noqa: F811
    payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000333", "amount": 10_300, "status": "pending"}]
    sync.poll_recorded()
    with system_access("t"):
        event = StripeEvent.objects.get(stripe_id="re_test000333")
        refund_receipts.note_status(payment, event.stripe_id, RefundState.FAILED)
    assert _failed_alerts() == []
    # The board's reversal commits between two reports of the same failure.
    ledger.reverse_entry(payment.entry, reason="Refunded in full", actor=w["board"])
    with system_access("t"):
        refund_receipts.note_status(payment, event.stripe_id, RefundState.FAILED)
        refund_receipts.note_status(payment, event.stripe_id, RefundState.FAILED)
    (alert,) = _failed_alerts()
    assert "reversing the payment" in alert.detail
    with system_access("t"):
        assert AuditEvent.objects.filter(action="payments.refund_failed").count() == 1


def test_a_payment_moved_to_another_account_is_not_a_refund_reversal(client, w):  # noqa: F811
    payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000222", "amount": 10_300, "status": "pending"}]
    sync.poll_recorded()
    ledger.reverse_entry(payment.entry, reason="Moved to the buyer's account", actor=w["board"])
    with system_access("t"):
        entry = payment.entry
        type(entry).objects.create(
            lot_id=entry.lot_id,
            account_id=entry.account_id,
            posted_on=entry.posted_on,
            kind=entry.kind,
            amount_cents=entry.amount_cents,
            description=entry.description,
            reference=entry.reference,
            moved_from=entry,
        )
        assert refund_receipts.payment_reversal(payment) is None
        refund_receipts.note_status(payment, "re_test000222", RefundState.FAILED)
    assert _failed_alerts() == []


def test_a_bank_return_is_not_a_refund_reversal(client, w):  # noqa: F811
    payment, ch_id = _paid(client, w, "bank")
    w["fake"].refunds[ch_id] = [{"id": "re_test000111", "amount": 10_000, "status": "pending"}]
    sync.poll_recorded()
    with system_access("t"):
        sync._returned(payment)
        assert refund_receipts.payment_reversal(payment) is None
        refund_receipts.note_status(payment, "re_test000111", RefundState.FAILED)
    assert _failed_alerts() == []


def test_a_full_refund_recorded_on_a_moved_payment_still_tells_the_board(client, w):  # noqa: F811
    """Stand-in SIR-503: the move's own reversal is no refund, but reversing the
    copy the payment now lives as is."""
    payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000666", "amount": 10_300, "status": "pending"}]
    sync.poll_recorded()
    ledger.reverse_entry(payment.entry, reason="Moved to the buyer's account", actor=w["board"])
    with system_access("t"):
        entry = payment.entry
        copy = type(entry).objects.create(
            lot_id=entry.lot_id,
            account_id=entry.account_id,
            posted_on=entry.posted_on,
            kind=entry.kind,
            amount_cents=entry.amount_cents,
            description=entry.description,
            reference=entry.reference,
            moved_from=entry,
        )
    refund = ledger.reverse_entry(copy, reason="Refunded in full", actor=w["board"])
    with system_access("t"):
        assert refund_receipts.payment_reversal(payment) == refund
        refund_receipts.note_status(payment, "re_test000666", RefundState.FAILED)
    (alert,) = _failed_alerts()
    assert "reversing the payment" in alert.detail


def test_a_failed_refund_is_asked_about_until_the_board_is_told(client, w):  # noqa: F811
    """Stand-in SIR-504: a failed refund with no board item yet stays watched, so a
    reversal recorded after the payment's own 120 days still raises it."""
    payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000888", "amount": 10_300, "status": "pending"}]
    sync.poll_recorded()
    with system_access("t"):
        refund_receipts.note_status(payment, "re_test000888", RefundState.FAILED)
        assert payment.pk in refund_receipts.pending_payment_ids()
        # Long after the failure was first seen too (stand-in SIR-509).
        later = timezone.now() + datetime.timedelta(days=refund_receipts.PENDING_WATCH_DAYS + 30)
        assert payment.pk in refund_receipts.pending_payment_ids(now=later)
    ledger.reverse_entry(payment.entry, reason="Refunded in full", actor=w["board"])
    with system_access("t"):
        refund_receipts.note_status(payment, "re_test000888", RefundState.FAILED)
        assert len(_failed_alerts()) == 1
        assert payment.pk not in refund_receipts.pending_payment_ids()


def test_part_of_a_moved_payment_refunded_is_recorded_on_the_copy(client, w):  # noqa: F811
    """Catch-up #326: the move's own reversal is no refund, so recording a
    partial refund on a moved payment works, on the copy it lives as now."""
    payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000888", "amount": 2_060, "status": "succeeded"}]
    sync.poll_recorded()
    ledger.reverse_entry(payment.entry, reason="Moved to the buyer's account", actor=w["board"])
    with system_access("t"):
        entry = payment.entry
        copy = type(entry).objects.create(
            lot_id=entry.lot_id,
            account_id=entry.account_id,
            posted_on=entry.posted_on,
            kind=entry.kind,
            amount_cents=entry.amount_cents,
            description=entry.description,
            reference=entry.reference,
            moved_from=entry,
        )
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    recorded = pay_services.record_refund(alert, actor=w["board"])
    assert recorded is not None and recorded.account_id == copy.account_id
    assert recorded.amount_cents > 0
    with system_access("t"):
        assert PaymentAlert.objects.get(pk=alert.pk).resolved_at is not None
    # Once the copy itself is reversed, there is nothing standing to refund.
    ledger.reverse_entry(recorded, reason="Typed twice", actor=w["board"])
    ledger.reverse_entry(copy, reason="Refunded in full", actor=w["board"])
    with pytest.raises(ledger.LedgerError, match="reversed"):
        ledger.record_online_refund(
            payment=payment.entry, amount_cents=100, refund_id="re_test000889", actor=w["board"]
        )


def test_a_failed_refund_that_was_made_again_raises_no_item(client, w):  # noqa: F811
    """Stand-in SIR-501: the first refund failed, the second gave the money
    back and was recorded by reversing the payment. The next look at the
    failed one must not tell the board to refund a second time."""
    payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [
        {"id": "re_test000801", "amount": 10_300, "status": "pending"},
        {"id": "re_test000802", "amount": 10_300, "status": "succeeded"},
    ]
    sync.poll_recorded()
    with system_access("t"):
        refund_receipts.note_status(payment, "re_test000801", RefundState.FAILED)
    ledger.reverse_entry(payment.entry, reason="Refunded in full", actor=w["board"])
    with system_access("t"):
        refund_receipts.note_status(payment, "re_test000801", RefundState.FAILED)
    assert _failed_alerts() == []
    assert payment.pk not in refund_receipts.pending_payment_ids()


def test_a_bank_return_reverses_the_copy_a_moved_payment_lives_on(client, w):  # noqa: F811
    """Stand-in SIR-503: the move's own reversal is not the return's."""
    from ledger.models import LedgerEntry

    payment, _ch_id = _paid(client, w, "bank")
    ledger.reverse_entry(payment.entry, reason="Moved to the buyer's account", actor=w["board"])
    with system_access("t"):
        entry = payment.entry
        copy = LedgerEntry.objects.create(
            lot_id=entry.lot_id,
            account_id=entry.account_id,
            posted_on=entry.posted_on,
            kind=entry.kind,
            amount_cents=entry.amount_cents,
            description=entry.description,
            reference=entry.reference,
            moved_from=entry,
        )
        sync._returned(payment)
        assert LedgerEntry.objects.filter(reverses=copy).count() == 1
        sync._returned(payment)  # once
        assert LedgerEntry.objects.filter(reverses=copy).count() == 1


def _moved_to_the_buyer(w, payment):  # noqa: F811
    """The home is sold and the payment moved to the buyer's account (what a sale
    recorded late does): (buyer's login, the copy)."""
    from community.models import Account

    buyer_user = make_member()
    with system_access("t"):
        buyer = buyer_user.person
    community.transfer_lot(w["lot"], new_owners=[buyer], transfer_date=days_ago(0), actor=SYSTEM)
    ledger.reverse_entry(payment.entry, reason="Moved to the buyer's account", actor=w["board"])
    with system_access("t"):
        entry = payment.entry
        account = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
        assert account.pk != entry.account_id
        copy = type(entry).objects.create(
            lot_id=entry.lot_id,
            account=account,
            posted_on=entry.posted_on,
            kind=entry.kind,
            amount_cents=entry.amount_cents,
            description=entry.description,
            reference=entry.reference,
            moved_from=entry,
        )
    return buyer_user, copy


def test_a_moved_payments_refund_receipt_goes_to_the_account_it_is_on(client, w):  # noqa: F811
    """Stand-in SIR-952: the refund is booked on the buyer's account, so the buyer opens
    its receipt from the statement line and the seller does not."""
    payment, ch_id = _paid(client, w)
    buyer, copy = _moved_to_the_buyer(w, payment)
    w["fake"].refunds[ch_id] = [{"id": "re_test000952", "amount": 2_060, "status": "succeeded"}]
    sync.poll_recorded()
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert pay_services.record_refund(alert, actor=w["board"]).account_id == copy.account_id
    with system_access("t"):
        event = StripeEvent.objects.get(stripe_id="re_test000952")
    url = reverse("refund_receipt", args=[event.pk])
    assert url in _page(client, buyer)
    opened = client.get(url)
    assert opened.status_code == 200
    # Never the payer's card digits on another account's receipt (stand-in SIR-982).
    text = pdf_text(_body(opened))
    assert "Refunded to:" in text and "ending" not in text
    client.force_login(w["owner"])
    assert client.get(url).status_code == 404


def test_a_moved_online_payment_is_never_cash_to_deposit(client, w):  # noqa: F811
    """0.159 review BUG-001: the copy of a moved online payment came through Stripe too,
    so it is neither an undeposited check nor booked to the bank."""
    from ledger import accounting

    payment, _ch = _paid(client, w)
    _buyer, copy = _moved_to_the_buyer(w, payment)
    assert {payment.entry_id, copy.pk} <= pay_services.online_entry_ids()
    assert copy.pk not in {e.pk for e in accounting.undeposited_payments()}


def test_a_moved_payments_alert_concerns_the_account_it_moved_to(client, w):  # noqa: F811
    """0.159 review BUG-004: a board member who bought the home can't settle the alert
    of a payment that was moved to their own account."""
    payment, ch_id = _paid(client, w)
    before = payment.entry.account_id
    _buyer, copy = _moved_to_the_buyer(w, payment)
    w["fake"].refunds[ch_id] = [{"id": "re_test000904", "amount": 2_060, "status": "succeeded"}]
    sync.poll_recorded()
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    assert {before, copy.account_id} <= alert.account_ids()
    # The same for a Stripe difference about that payment (stand-in SIR-961).
    from payments import differences

    lots, accounts = differences._ties(payment.payment_intent_id)
    assert lots == {payment.lot_id} and {before, copy.account_id} <= accounts


def test_a_moved_payments_refund_receipt_leaves_out_the_receipt_number(client, w):  # noqa: F811
    """Catch-up #462 (SIR-1003): the account it moved to has no receipt with that number."""
    payment, ch_id = _paid(client, w)
    _buyer, _copy = _moved_to_the_buyer(w, payment)
    w["fake"].refunds[ch_id] = [{"id": "re_test001003", "amount": 2_060, "status": "succeeded"}]
    sync.poll_recorded()
    with system_access("t"):
        alert = PaymentAlert.objects.get(kind=AlertKind.REFUND)
    pay_services.record_refund(alert, actor=w["board"])
    with system_access("t"):
        event = StripeEvent.objects.get(stripe_id="re_test001003")
        text = pdf_text(refund_receipts.receipt_pdf(event, refund_receipts.recorded_entry(event)))
    assert "Part of the payment" in text
    assert payment.receipt_number not in text
    # Nor the payer's own total, method or surcharge (release 0.166 review SEC-004).
    assert "$103.00" not in text and "redit card" not in text and "$20.60" not in text


def test_a_reversal_that_answers_a_dispute_is_no_failed_refund(client, w):  # noqa: F811
    """Catch-up #462 (SIR-953): a refund failed, then the card holder's bank took the money
    back: reversing the payment for the dispute raises no "Refund did not go through" item."""
    from django.utils import timezone

    from payments.models import EventKind

    payment, ch_id = _paid(client, w)
    w["fake"].refunds[ch_id] = [{"id": "re_test000953", "amount": 10_300, "status": "pending"}]
    sync.poll_recorded()
    with system_access("t"):
        StripeEvent.objects.create(
            payment=payment,
            kind=EventKind.DISPUTE_SEEN,
            stripe_id="dp_test000953",
            amount_cents=10_300,
            seen_at=timezone.now(),
        )
    ledger.reverse_entry(payment.entry, reason="Dispute lost", actor=w["board"])
    with system_access("t"):
        refund_receipts.note_status(payment, "re_test000953", RefundState.FAILED)
        assert refund_receipts.payment_reversal(payment) is not None
    assert _failed_alerts() == []


def test_a_bank_return_looks_again_when_the_payment_has_just_moved(client, w, monkeypatch):  # noqa: F811
    """Catch-up #464: the copy read first was moved a moment later; the return reverses the
    one the payment is on now, instead of leaving it to the board."""
    from ledger.models import LedgerEntry

    payment, _ch_id = _paid(client, w, "bank")
    _buyer, copy = _moved_to_the_buyer(w, payment)
    real, seen = ledger.live_copy, []

    def stale(entry):
        seen.append(entry.pk)
        return payment.entry if len(seen) == 1 else real(entry)

    monkeypatch.setattr(ledger, "live_copy", stale)
    with system_access("t"):
        sync._returned(payment)
        assert LedgerEntry.objects.filter(reverses=copy).count() == 1
        assert AuditEvent.objects.filter(action="payments.returned").count() == 1
        assert not AuditEvent.objects.filter(action="payments.return_needs_board").exists()
