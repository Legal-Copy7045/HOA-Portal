"""Payments UX (0.60.0, owner 2026-12-02): opening Make a payment keeps the
person where they were (an anchor on every link, form and redirect; the
trigger says what it opens and whether it is open), and on the board's
Online payments page the Bank payments processing box is a table like the
others, every home address linking to that home's account page."""

import re

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from core.scoping import system_access
from payments import hub
from payments.models import CheckoutState, PendingCheckout
from payments.tests.test_autopay import _enrol, _fresh
from payments.tests.test_bank_status import _processing
from payments.tests.test_stripe import _start

pytestmark = pytest.mark.django_db


def _box(page: str, testid: str) -> str:
    match = re.search(rf'<section class="card" data-testid="{testid}".*?</section>', page, re.S)
    assert match, testid
    return match.group(0)


# --- Make a payment keeps its place ------------------------------------------------------


def test_triggers_carry_aria_expanded_controls_and_the_anchor(client, aw):
    client.force_login(aw["owner"])
    lot = aw["lot"]
    anchor = hub.anchor(lot.pk)
    page = client.get(reverse("my_account")).content.decode()
    triggers = re.findall(r'<a [^>]*data-testid="option-(\w+)"[^>]*>', page)
    assert triggers == ["pay", "monthly", "annual"]
    for tag in re.findall(r'<a [^>]*data-testid="option-\w+"[^>]*>', page):
        assert f'aria-controls="{anchor}-open"' in tag
        assert 'aria-expanded="false"' in tag
        assert f'#{anchor}"' in tag
    # The panel is the anchor, swappable in place, and the controlled region exists.
    assert f'id="{anchor}"' in page and "data-pay-panel" in page
    assert f'id="{anchor}-open"' in page and "data-pay-swap" in page
    page = client.get(reverse("my_account"), {"option": "pay", "home": lot.pk}).content.decode()
    opened = re.search(r'<a [^>]*data-testid="option-pay"[^>]*>', page).group(0)
    assert 'aria-expanded="true"' in opened and 'aria-current="true"' in opened
    closed = re.search(r'<a [^>]*data-testid="option-monthly"[^>]*>', page).group(0)
    assert 'aria-expanded="false"' in closed


def test_one_time_forms_post_back_to_the_panel(client, aw):
    client.force_login(aw["owner"])
    lot = aw["lot"]
    page = client.get(reverse("my_account"), {"option": "pay", "home": lot.pk}).content.decode()
    action = reverse("pay_online", args=[lot.pk]) + "#" + hub.anchor(lot.pk) + "-choose"
    assert page.count(f'action="{action}"') == 2  # the amount, and some charges


def test_pay_shortcuts_land_on_the_panel(client, aw):
    client.force_login(aw["owner"])
    lot = aw["lot"]
    for name, query in (("pay_online", {}), ("pay_online", {"all": 1}), ("autopay", {})):
        response = client.get(reverse(name, args=[lot.pk]), query)
        assert response.status_code == 302
        assert response["Location"].endswith("#" + hub.anchor(lot.pk)), name
    response = client.get(reverse("pay_start"), {"home": lot.pk})
    assert response["Location"].endswith("#" + hub.anchor(lot.pk))


def test_cancelled_payment_returns_to_the_panel(client, w):
    checkout = _start(client, w, "credit")
    response = client.get(reverse("pay_return", args=[checkout.pk]), {"cancelled": 1})
    assert response.status_code == 302
    assert response["Location"] == hub.option_url(w["lot"].pk, hub.PAY)


def test_autopay_return_and_turn_off_come_back_to_the_panel(client, aw):
    setup = _enrol(client, aw, "card")  # asserts the return lands on the option
    assert setup.lot_id == aw["lot"].pk
    _fresh(client, aw["owner"])
    response = client.post(reverse("autopay_cancel", args=[aw["lot"].pk]))
    assert response.status_code == 302
    assert response["Location"] == hub.panel_url(aw["lot"].pk)
    assert response["Location"].endswith("#" + hub.anchor(aw["lot"].pk))


# --- The board's Online payments page ---------------------------------------------------


def test_processing_box_is_a_table_with_account_links(client, w):
    checkout, _ = _processing(client, w)
    failed = _start(client, w, "bank")
    with system_access("t"):
        PendingCheckout.objects.filter(pk=failed.pk).update(state=CheckoutState.FAILED)
    client.force_login(w["board"])
    page = client.get(reverse("online_payments")).content.decode()
    box = _box(page, "bank-processing-board")
    account = reverse("lot_ledger", args=[w["lot"].pk])
    assert box.count("<table") == 2 and "<th>Home</th>" in box
    assert f'<a href="{account}" data-testid="home-account-link">{w["lot"].label}</a>' in box
    assert '<span class="status tone-info">Processing</span>' in box
    assert '<span class="status tone-danger">Failed</span>' in box
    assert f"#{checkout.pk}" in box and f"#{failed.pk}" in box
    # The old plain-text rows are gone.
    assert "&middot; started" not in box and '<p class="small muted">None.</p>' not in box


def test_processing_box_empty_state(client, w):
    client.force_login(w["board"])
    box = _box(client.get(reverse("online_payments")).content.decode(), "bank-processing-board")
    assert "No bank payments on their way." in box and "None failed or not matched." in box


def test_every_address_on_the_board_page_links_to_its_account(client, aw):
    _enrol(client, aw, "card")
    _processing(client, aw)
    client.force_login(aw["board"])
    page = client.get(reverse("online_payments")).content.decode()
    label = aw["lot"].label
    account = reverse("lot_ledger", args=[aw["lot"].pk])
    # Each place the address appears, it is the link to its account page.
    shown = page.count(f">{label}<")
    assert shown >= 2  # processing, the automatic payments accounts table
    assert page.count(f'<a href="{account}" data-testid="home-account-link">{label}</a>') == shown
    assert client.get(account).status_code == 200  # the board may open it


@pytest.mark.parametrize("who", ["owner", "contact"])
def test_owners_still_cannot_open_the_board_page(client, w, who):
    from payments.tests.test_stripe import _contact

    user = w["owner"] if who == "owner" else _contact(w["lot"], "view_only")
    client.force_login(user)
    assert client.get(reverse("online_payments")).status_code in (403, 404)
    assert client.get(reverse("lot_ledger", args=[w["lot"].pk])).status_code in (403, 404)


def test_manager_sees_links_but_not_automatic_payments(client, w):
    _processing(client, w)
    client.force_login(make_member(roles=[Role.MANAGER]))
    page = client.get(reverse("online_payments")).content.decode()
    assert 'data-testid="autopay-board"' not in page
    account = reverse("lot_ledger", args=[w["lot"].pk])
    assert f'href="{account}"' in _box(page, "bank-processing-board")
    assert client.get(account).status_code == 200
