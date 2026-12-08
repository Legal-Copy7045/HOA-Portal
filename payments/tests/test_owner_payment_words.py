"""Owners see online payments in plain words, never Stripe's code (owner
change 2026-11-30): "Online payment (credit card)" on My account and the
statement PDF, a receipt number "OP-00012" on receipts; board pages keep the
Stripe reference. Presentation only: stored entries are unchanged."""

import re

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import letters
from ledger import services as ledger
from ledger.models import EntryKind, LedgerEntry
from payments import receipts
from payments.models import StripePayment
from payments.services import owner_payment_text
from payments.tests.test_stripe import _return, _start

pytestmark = pytest.mark.django_db

PI = re.compile(r"\bpi_\w+")


def _pay(client, w, method="credit", **kw):
    checkout = _start(client, w, method)
    w["fake"].pay(checkout.session_id, **kw)
    _return(client, checkout)
    with system_access("t"):
        return StripePayment.objects.get(checkout=checkout)


def _body(response) -> bytes:
    if hasattr(response, "streaming_content"):
        return b"".join(response.streaming_content)
    return response.content


def test_my_account_and_statement_pdf_say_online_payment_credit_card(client, w):
    payment = _pay(client, w, "credit")
    with system_access("t"):
        assert payment.entry.reference == payment.payment_intent_id  # stored as posted
        assert payment.entry.description == "Payment (online)"
    page = client.get(reverse("my_account")).content.decode()
    assert "Online payment (credit card)" in page
    assert payment.payment_intent_id not in page and not PI.search(page)
    rows = ledger.statement_rows(ledger.owner_statement(w["lot"].pk, None))
    assert "Online payment (credit card)" in [r.description for r in rows]
    response = client.get(reverse("my_statement_pdf", args=[w["lot"].pk]))
    assert response.status_code == 200
    text = pdf_text(_body(response))
    assert "Online payment (credit card)" in text and "pi_" not in text
    assert "pi_" not in pdf_text(letters.statement_pdf(w["lot"]))


def test_bank_and_debit_payments_name_their_method(client, w):
    _pay(client, w, "bank", bank=True)
    text = pdf_text(letters.statement_pdf(w["lot"]))
    assert "Online payment (bank account)" in text and "pi_" not in text
    with system_access("t"):
        entries = list(LedgerEntry.objects.filter(lot=w["lot"], kind=EntryKind.PAYMENT))
    assert set(owner_payment_text(entries).values()) == {"Online payment (bank account)"}


def test_debit_card_words(client, w):
    _pay(client, w, "debit", funding="debit")
    page = client.get(reverse("my_account")).content.decode()
    assert "Online payment (debit card)" in page and not PI.search(page)


def test_check_payment_keeps_its_number(client, w):
    ledger.record_payment(
        lot=w["lot"],
        amount_cents=5_000,
        received_on=timezone.localdate(),
        reference="4417",
        actor=w["board"],
    )
    text = pdf_text(letters.statement_pdf(w["lot"]))
    assert "#4417" in text and "Online payment" not in text


def test_board_lot_page_keeps_the_stripe_reference(client, w):
    payment = _pay(client, w, "credit")
    client.force_login(w["board"])
    page = client.get(reverse("lot_ledger", args=[w["lot"].pk])).content.decode()
    assert payment.payment_intent_id in page


def test_receipts_show_a_receipt_number_not_the_stripe_code(
    client, w, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        payment = _pay(client, w, "credit")
    number = f"OP-{payment.pk:05d}"
    assert payment.receipt_number == number
    (receipt,) = [m for m in mail.outbox if "Payment received" in m.subject]
    assert f"Receipt number: {number}" in receipt.body and "pi_" not in receipt.body
    # 0.60.0: the subject names the amount, the home and the receipt; the text
    # says there is nothing to do and links the account.
    from core.money import format_cents

    assert format_cents(payment.total_cents) in receipt.subject
    assert payment.lot.label in receipt.subject and number in receipt.subject
    assert "You do not need to do anything." in receipt.body
    assert reverse("my_account") in receipt.body
    text = pdf_text(receipts.receipt_pdf(payment))
    assert f"Receipt number: {number}" in text and "pi_" not in text
    response = client.get(reverse("payment_receipt", args=[payment.pk]))
    assert response.status_code == 200 and number in response["Content-Disposition"]
    assert "pi_" not in response["Content-Disposition"]
    assert b"pi_" not in _body(response)


def test_a_refund_of_an_online_payment_reads_in_plain_words(client, w):
    payment = _pay(client, w, "credit")
    with system_access("t"):
        refund = LedgerEntry.objects.create(
            lot=w["lot"],
            account_id=payment.entry.account_id,
            posted_on=payment.entry.posted_on,
            kind=EntryKind.REFUND,
            amount_cents=1_000,
            description="Refund at Stripe re_TESTONLY",
            reference=payment.payment_intent_id,
        )
    assert owner_payment_text([refund]) == {refund.pk: "Refund of online payment (credit card)"}


def test_another_owner_never_sees_this_lots_payments(client, w):
    payment = _pay(client, w, "credit")
    client.force_login(w["owner_b"])
    page = client.get(reverse("my_account")).content.decode()
    assert "Online payment" not in page and payment.payment_intent_id not in page
    assert client.get(reverse("my_statement_pdf", args=[w["lot"].pk])).status_code == 404
    response = client.get(reverse("my_statement_pdf", args=[w["other_lot"].pk]))
    assert response.status_code == 200
    assert "Online payment" not in pdf_text(_body(response))
    assert client.get(reverse("payment_receipt", args=[payment.pk])).status_code == 404
