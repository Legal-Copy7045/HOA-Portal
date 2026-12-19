"""D-RECEIPT-LINE (owner 2026-12-18): "the option to download that receipt from
their account on each transaction line". Each online payment's line on My
account's statement carries a Receipt link to the same PDF the receipt email
offers; only the people of the account it was paid on see or open it."""

import re

import pytest
from django.urls import reverse

from community import services as community
from community.tests.factories import days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from payments.models import StripePayment
from payments.tests.test_stripe import _contact, _return, _start, w  # noqa: F401 (fixtures)

pytestmark = pytest.mark.django_db

ROW = re.compile(r"<tr>.*?</tr>", re.S)


def _paid(client, w):  # noqa: F811
    checkout = _start(client, w, "credit")
    w["fake"].pay(checkout.session_id, funding="credit")
    _return(client, checkout)
    with system_access("t"):
        return StripePayment.objects.get()


def _page(client, user):
    client.force_login(user)
    response = client.get(reverse("my_account"))
    assert response.status_code == 200
    return response.content.decode()


def _rows_with_link(page):
    return [r for r in ROW.findall(page) if 'data-testid="receipt-link"' in r]


def test_the_payment_line_carries_its_receipt_link(client, w):  # noqa: F811
    payment = _paid(client, w)
    url = reverse("payment_receipt", args=[payment.pk])
    page = _page(client, w["owner"])
    rows = _rows_with_link(page)
    assert len(rows) == 1
    # On the payment's own line: the amount in the Payments column, and the
    # receipt number for screen readers; no supplier named.
    assert url in rows[0] and 'data-label="Payment">$100.00' in rows[0]
    assert f'aria-label="Download receipt {payment.receipt_number} (PDF)"' in rows[0]
    # A small receipt icon (owner 2026-12-18), named for screen readers.
    assert "icons.svg#receipt" in rows[0]
    assert "stripe" not in rows[0].lower()
    # The old separate Online payments list is gone (one place per receipt).
    assert 'data-testid="online-receipts"' not in page
    response = client.get(url)
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"


def test_charge_lines_and_check_payments_have_no_receipt_link(client, w):  # noqa: F811
    ledger.record_payment(
        lot=w["lot"], amount_cents=5_000, received_on=days_ago(0), actor=w["board"]
    )
    page = _page(client, w["owner"])
    assert 'data-testid="receipt-link"' not in page


def test_another_owner_sees_no_link_and_cannot_open_it(client, w):  # noqa: F811
    payment = _paid(client, w)
    url = reverse("payment_receipt", args=[payment.pk])
    page = _page(client, w["owner_b"])
    assert 'data-testid="receipt-link"' not in page and url not in page
    assert client.get(url).status_code == 404


def test_people_on_the_account_see_the_link(client, w):  # noqa: F811
    payment = _paid(client, w)
    url = reverse("payment_receipt", args=[payment.pk])
    viewer = _contact(w["lot"], "view_only")
    assert url in _page(client, viewer)
    assert client.get(url).status_code == 200


def test_a_tenant_or_manager_sees_no_link(client, w):  # noqa: F811
    from community.models import Role

    payment = _paid(client, w)
    url = reverse("payment_receipt", args=[payment.pk])
    for user in (_contact(w["lot"], "tenant"), make_member(roles=[Role.MANAGER])):
        client.force_login(user)
        response = client.get(reverse("my_account"))
        assert response.status_code in (200, 403)
        assert url not in response.content.decode()


def test_after_a_sale_the_buyer_never_sees_the_sellers_receipt(client, w):  # noqa: F811
    payment = _paid(client, w)
    url = reverse("payment_receipt", args=[payment.pk])
    buyer_user = make_member()
    with system_access("t"):
        buyer = buyer_user.person
    community.transfer_lot(w["lot"], new_owners=[buyer], transfer_date=days_ago(0), actor=SYSTEM)
    page = _page(client, buyer_user)
    assert 'data-testid="receipt-link"' not in page and url not in page
    assert client.get(url).status_code == 404


def test_the_board_still_opens_any_receipt(client, w):  # noqa: F811
    payment = _paid(client, w)
    client.force_login(w["board"])
    assert client.get(reverse("payment_receipt", args=[payment.pk])).status_code == 200
