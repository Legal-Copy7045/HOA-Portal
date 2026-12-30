"""The setup steps' Paying step opens the secure payment page (owner 2026-12-30, a buyer
after a sale: "doesn't seem to take me to the actual Stripe portal, it just let me pick an
option and continue on"). A fake stands in for Stripe: nothing here reaches the network."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import OwnerSetupProgress, Person
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access
from payments import autopay, stripe_api
from payments.models import AutopaySetup

pytestmark = pytest.mark.django_db


@pytest.fixture
def buyer(client, aw, monkeypatch):
    """The new owner of a home sold yesterday, signed in."""
    monkeypatch.setattr(autopay, "_today", timezone.localdate)
    user = make_member()
    with system_access("t"):
        person = Person.objects.get(user=user)
    community.transfer_lot(
        aw["lot"],
        new_owners=[person],
        transfer_date=timezone.localdate() - datetime.timedelta(days=1),
        actor=SYSTEM,
    )
    client.force_login(user)
    return user


def _pay():
    return reverse("owner_setup_step", args=["pay"])


def _send(client, **data):
    return client.post(
        _pay(), {"action": "next", "schedule": "monthly", "from_wizard": "1", **data}
    )


def _setups():
    with system_access("t"):
        return list(AutopaySetup.objects.all())


def _passed(user):
    with system_access("t"):
        return OwnerSetupProgress.objects.get(person__user=user).pay_at


@pytest.mark.parametrize("method", ["us_bank_account", "card"])
def test_continue_with_a_card_picked_opens_the_payment_page_and_comes_back(
    client, aw, buyer, method
):
    page = client.get(_pay()).content.decode()
    assert page.count('type="radio" name="method"') == 3
    response = _send(client, method=method)
    assert response.status_code == 200
    assert 'href="https://checkout.stripe.com/' in response.content.decode()
    (setup,) = _setups()
    assert setup.user_id == buyer.pk and setup.method_type == method
    assert _passed(buyer) is None  # only the return from the payment page passes the step
    aw["fake"].complete_setup(setup.session_id)
    back = client.get(reverse("autopay_return", args=[setup.pk]), {"session_id": setup.session_id})
    assert back["Location"] == reverse("owner_setup_step", args=["done"])
    assert _passed(buyer)


def test_continue_with_nothing_picked_says_so_and_stays(client, buyer):
    for data in ({}, {"method": "cash"}):
        response = _send(client, **data)
        assert response["Location"] == _pay()
        assert "Pick how to pay, or press Skip for now." in client.get(_pay()).content.decode()
    assert _passed(buyer) is None and not _setups()
    assert client.post(_pay(), {"action": "skip"})["Location"] == reverse(
        "owner_setup_step", args=["done"]
    )


def test_a_payment_page_that_cannot_open_keeps_them_on_the_step(client, buyer, monkeypatch):
    monkeypatch.setattr(
        stripe_api, "transport", lambda *a: (503, b'{"error": {"type": "api_error"}}')
    )
    response = _send(client, method="card")
    assert response["Location"] == _pay()
    page = client.get(_pay()).content.decode()
    assert "could not be set up right now" in page and "Skip for now and set this up" in page
    assert _passed(buyer) is None
