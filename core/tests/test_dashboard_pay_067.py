"""0.67.0 walkthrough (WD-HOME-001, WP-HOME-001, WD-HOME-012, WP-HOME-011,
WP-HOME-004): the homeowner dashboard's pay step tells the truth. With
online payment not available it says "Pay by check" with the mailing
address and the payment slip, never "takes about 3 minutes"; a view-only
contact reads the balance for information with no Pay button and no
"You owe" step; the amount owed has one route on the page."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.models import CommunityProfile, Lot
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_nav_streamline import _contact
from ledger import services as ledger

pytestmark = pytest.mark.django_db

REMIT = "Example HOA (demo)\nPO Box 100\nAnytown, PA 17000"


def _owing_lot(street="7 Pretend Pay Lane"):
    lot = LotFactory(street_address=street)
    owner = make_member(lots=[lot])
    with system_access("test"):
        lot = Lot.objects.get(pk=lot.pk)
    ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=30838, description="Dues", actor=SYSTEM
    )
    return lot, owner


def _remit(text=REMIT):
    profile = CommunityProfile.get()
    profile.remit_to = text
    profile.save()


def _home(client, user) -> str:
    client.force_login(user)
    response = client.get(reverse("home"))
    assert response.status_code == 200
    return response.content.decode()


def _part(html: str, testid: str) -> str:
    return html.split(f'data-testid="{testid}"', 1)[1].split("</section>", 1)[0]


def test_offline_pay_step_says_pay_by_check_with_address_and_slip(client):
    _remit()
    lot, owner = _owing_lot()
    html = _home(client, owner)
    banner = _part(html, "owner-banner")
    assert "Pay $308.38" in banner
    assert ">Pay by check</a>" in banner
    assert f'href="{reverse("my_account")}#how-to-pay-{lot.pk}"' in banner
    assert "PO Box 100" in banner and "It takes" not in banner and "minutes" not in banner
    assert reverse("my_payment_slips", args=[lot.pk]) in banner
    card = _part(html, "owner-balance")
    assert "You owe $308.38." in card and "pay by check" in card
    # One route: the step's button, not a second "See my account" beside it.
    assert 'data-testid="owner-see-account"' not in card
    assert 'data-testid="owner-task-balance"' not in html
    assert "3 minutes" not in html


def test_offline_with_checks_not_accepted_asks_the_board(client, monkeypatch):
    from payments import services as pay

    real = pay.rule
    monkeypatch.setattr(
        pay, "rule", lambda key, *a, **k: "no" if key == "payments.accept_checks" else real(key)
    )
    _lot, owner = _owing_lot()
    banner = _part(_home(client, owner), "owner-banner")
    assert ">Ask how to pay</a>" in banner and reverse("ask_board") in banner
    assert "It takes" not in banner and "payment-slips" not in banner


def test_online_payment_keeps_pay_now_and_its_time(client, monkeypatch):
    lot, owner = _owing_lot()
    monkeypatch.setattr(my_items, "_payable_online", lambda user: frozenset({lot.pk}))
    html = _home(client, owner)
    # Owner 2026-12-13: the You owe card's Pay now is the one route; For you to
    # do does not draw "Pay $X ... Pay now" a second time.
    assert html.count(">Pay now</a>") == 1
    assert 'data-testid="owner-pay-now"' in _part(html, "owner-balance")
    assert "Pay $308.38" not in html and 'data-testid="pay-now"' not in html
    assert "Pay by check" not in html


def test_view_only_contact_reads_the_balance_for_information(client):
    _remit()
    lot, _owner = _owing_lot()
    viewer = _contact(lot, "view_only")
    assert not [i for i in my_items.items_for(viewer) if i.kind == "owe"]
    html = _home(client, viewer)
    card = _part(html, "owner-balance")
    assert "Balance on this home (for your information): $308.38." in card
    assert "You owe" not in html and "Pay $308.38" not in html
    assert 'data-testid="owner-pay-now"' not in html and "Pay by check" not in html
    assert ">See the account</a>" in card


def test_authorized_contact_still_asked_to_pay(client):
    _remit()
    lot, _owner = _owing_lot()
    authorized = _contact(lot, "authorized")
    owe = [i for i in my_items.items_for(authorized) if i.kind == "owe"]
    assert owe and owe[0].action_label == "Pay by check"
    assert "You owe $308.38." in _part(_home(client, authorized), "owner-balance")


def test_another_homes_balance_never_reaches_the_card(client):
    """Cross-owner: owner B's balance and pay step never show on A's home."""
    _lot_b, owner_b = _owing_lot("9 Other Pay Row")
    owner_a = make_member(lots=[LotFactory(street_address="3 Quiet Pay Court")])
    html = _home(client, owner_a)
    assert "$308.38" not in html and "9 Other Pay Row" not in html
    assert "$308.38" in _home(client, owner_b)


def test_payer_lot_ids_never_include_a_view_only_lot():
    lot, owner = _owing_lot()
    viewer = _contact(lot, "view_only")
    authorized = _contact(lot, "authorized")
    assert my_items.payer_lot_ids(viewer) == frozenset()
    assert my_items.payer_lot_ids(authorized) == {lot.pk}
    assert my_items.payer_lot_ids(owner) == {lot.pk}
