"""Online payments page (owner 2026-12-18): what needs the board comes first,
and "Recent online transactions" lists refunds, disputes and bank returns
beside the payments, each naming its payment by receipt number, so a refund
can be found without knowing which home it was for. Presentation only: who
may open the page is unchanged (finance.view)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from core.scoping import system_access
from payments import sync
from payments.models import StripePayment
from payments.tests.test_stripe import _paid

pytestmark = pytest.mark.django_db


def _page(client, user):
    client.force_login(user)
    response = client.get(reverse("online_payments"))
    assert response.status_code == 200
    return response.content.decode()


def _payment():
    with system_access("t"):
        return StripePayment.objects.select_related("lot").get()


def test_needs_the_board_comes_before_everything_else(client, w):
    page = _page(client, w["board"])
    needs = page.index('data-testid="needs-the-board"')
    for later in (
        'data-testid="stripe-differences"',
        'data-testid="payments-config"',
        'data-testid="recent-transactions"',
        'data-testid="bank-processing-board"',
    ):
        assert needs < page.index(later), later


def test_a_refund_made_at_stripe_shows_with_its_payment_number(client, w):
    _paid(client, w, "debit", funding="debit")
    payment = _payment()
    w["fake"].refunds[payment.charge_id] = [
        {"id": "re_test_direct1", "amount": 2_500, "status": "succeeded"}
    ]
    assert sync.poll_recent_refunds() == 1
    page = _page(client, w["board"])
    assert "Recent online transactions" in page
    assert "Recent online payments" not in page
    assert 'data-kind="refund"' in page and 'data-kind="payment"' in page
    assert f"of {payment.receipt_number}" in page
    assert "re_test_direct1" in page
    # Not on the home's account until the board records it: the row says so
    # and links to the item at the top of the page.
    assert 'data-testid="transaction-waiting"' in page and "To record" in page
    # Newest first: the refund is above the payment it came from.
    assert page.index('data-kind="refund"') < page.index('data-kind="payment"')


def test_owners_still_cannot_open_the_page(client, w):
    client.force_login(w["owner"])
    assert client.get(reverse("online_payments")).status_code == 403
