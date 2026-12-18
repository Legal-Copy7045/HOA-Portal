"""My account on a phone (owner's 390 px screenshot, 2026-11-30): sentence-case
"Make a payment", each online payment's receipt on its own statement line
(D-RECEIPT-LINE), the check-mailing setting linked for
those who may change it, and the layout rules that keep sections distinct,
rows flush with the card and links 44 px tall."""

from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse

from community import services as community
from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from payments.tests.test_stripe import _return, _start

pytestmark = pytest.mark.django_db


def _page(client, user):
    client.force_login(user)
    response = client.get(reverse("my_account"))
    assert response.status_code == 200
    return response.content.decode()


def test_make_a_payment_heading_is_sentence_case(client, w):
    page = _page(client, w["owner"])
    assert "<h3>Make a payment</h3>" in page and "Make a Payment" not in page


def test_online_payment_line_shows_the_statement_amount_and_its_receipt(client, w):
    # D-RECEIPT-LINE (owner 2026-12-18): the receipt is on the payment's own
    # statement line; the surcharge is on the receipt, not the balance.
    checkout = _start(client, w, "credit")
    w["fake"].pay(checkout.session_id, funding="credit")
    _return(client, checkout)
    page = _page(client, w["owner"])
    assert 'data-testid="online-receipts"' not in page
    assert 'data-label="Payment">$100.00' in page
    assert 'class="receipt-link"' in page and "#receipt" in page
    # Another owner sees none of it.
    assert 'data-testid="receipt-link"' not in _page(client, w["owner_b"])


def test_a_bank_payment_line_has_no_surcharge_text(client, w):
    checkout = _start(client, w, "bank")
    w["fake"].pay(checkout.session_id, bank=True)
    _return(client, checkout)
    page = _page(client, w["owner"])
    assert 'data-testid="receipt-link"' in page and "card surcharge" not in page


def test_check_mailing_setting_is_linked_only_for_those_who_may_change_it(client, w):
    # Online payments are on in this world: checks are shown only when the
    # board accepts them (payments.accept_checks, owner 2026-12-01).
    community.set_rule(
        key="payments.accept_checks", value="yes", citation="Board resolution", actor=SYSTEM
    )
    with system_access("t"):
        CommunityProfile.objects.update(remit_to="")
    link = 'data-testid="remit-setting-link"'
    owner_page = _page(client, w["owner"])
    assert "Ask the board where to send checks." in owner_page and link not in owner_page
    lot = LotFactory(street_address="9 Charlie Way")
    board_owner = make_member(board=True, lots=[lot])
    page = _page(client, board_owner)
    assert link in page and reverse("setup_step", args=["community"]) in page
    with system_access("t"):
        CommunityProfile.objects.update(remit_to="Fictional HOA\nPO Box 0\nExampletown PA 00000")
    assert link not in _page(client, board_owner)


def test_phone_layout_rules():
    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    for rule in (
        ".account-card > h3, .account-card .make-payment > h3 { font-size: 1rem; "
        "margin: 1.5rem 0 .6rem; padding-top: 1rem; border-top: 1px solid var(--line-2); }",
        ".account-card .receipt-link, .account-card .remit-setting, "
        '.account-card [data-testid="account-people-link"] a { display: inline-flex; '
        "align-items: center; min-height: 44px; }",
        "  .account-card .card-head .balance { text-align: left; }",
        "  .account-card table.stack-sm tr { padding-left: 0; padding-right: 0; }",
        ".account-card .autopay-line .status { display: inline-block; vertical-align: baseline; }",
        ".account-card .pay-by-check > p:first-child { font-size: .87rem; }",
    ):
        assert rule in css, rule
