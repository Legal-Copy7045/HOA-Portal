"""The payment page says what a payment pays when fees are owed (D-LAW-ORDER)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from core.scoping import system_access
from ledger.models import LedgerEntry
from payments.tests.test_make_payment import _hub

pytestmark = pytest.mark.django_db


def _fee(aw):
    with system_access("t"):
        dues = LedgerEntry.objects.filter(lot=aw["lot"], amount_cents__gt=0).first()
        LedgerEntry.objects.create(
            lot=aw["lot"],
            account_id=dues.account_id,
            kind="late_fee",
            amount_cents=25_00,
            posted_on=dues.posted_on,
            description="Late fee",
        )
    return dues


def test_the_page_shows_what_the_payment_pays(client, aw):
    client.force_login(aw["owner"])
    assert (
        "Interest, late fees and collection" not in _hub(client, aw["lot"], "pay").content.decode()
    )
    dues = _fee(aw)
    page = _hub(client, aw["lot"], "pay").content.decode()
    assert "Interest, late fees and collection costs are paid first" in page
    assert "are paid before the charges you choose" in page
    page = client.post(
        reverse("pay_online", args=[aw["lot"].pk]), {"charge": [dues.pk]}, follow=True
    ).content.decode()
    shares = page.split('data-testid="pay-shares"')[1].split("</ul>")[0]
    assert "$25.00" in shares and shares.index("Late fee") < shares.rindex("<strong>")
