"""Catch-up 0.179.5 (#583): the daily Stripe check leaves nothing out without a word.
Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.utils import timezone

from payments import stripe_api, sync
from payments.models import StripeBalanceTransaction, StripePayment, StripeReconciliation
from payments.tests.test_stripe import _paid
from payments.tests.test_stripe import w as w

pytestmark = pytest.mark.django_db


def test_an_import_past_its_limit_fails_instead_of_stopping_quietly(monkeypatch):
    def fetch(params):
        return {"data": [{"id": "x"}], "has_more": True}

    assert len(list(sync._paged(fetch, {}, 3))) == 3
    with pytest.raises(sync.ImportIncomplete):
        list(sync._paged(fetch, {}, 3, whole=True))


def test_a_payment_without_its_balance_line_is_looked_for_from_its_day(client, w, monkeypatch):
    _paid(client, w)
    now = timezone.now()
    seen = []

    def listed(params):
        seen.append(params["created"]["gte"])
        return {"data": [], "has_more": False}

    monkeypatch.setattr(stripe_api, "list_balance_transactions", listed)
    monkeypatch.setattr(stripe_api, "list_payouts", listed)
    StripeReconciliation.objects.create(ran_at=now, ok=True)  # says nothing of the days before

    def from_day(days):
        return int((now - datetime.timedelta(days=days)).timestamp())

    paid = StripePayment.objects.unscoped("t").get()
    old = now + datetime.timedelta(days=40)  # forty days later, still no line
    StripeReconciliation.objects.create(ran_at=old, ok=True)
    sync.sync_balance(old)
    assert seen[0] <= int((paid.recorded_at - datetime.timedelta(days=7)).timestamp())
    seen.clear()
    StripeBalanceTransaction.objects.create(
        bt_id="txn_demo",
        type="charge",
        source_id=paid.charge_id,
        amount_cents=100,
        fee_cents=0,
        net_cents=100,
        created=paid.recorded_at,
        livemode=paid.livemode,
    )
    sync.sync_balance(old)
    assert seen[0] == int((old - datetime.timedelta(days=7)).timestamp()) > from_day(0)
