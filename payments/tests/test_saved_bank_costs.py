"""The saved bank (D-SAVED-BANK) and the HOA's processing costs with the
Cheapest badge (D-B076-COSTS) together on the One-time payment cards
(0.76.0 integration). The "Pay $X from <bank>" card is costed as a bank
payment, joins the Cheapest choice with no fee for the payer and wins a tie
with a new bank payment; exactly one card is ever marked. Fictional data;
a fake stands in for Stripe."""

import html
import re

import pytest

from community import services as community
from core.policy import SYSTEM
from payments import costs, hub
from payments.tests.test_saved_bank import _save
from payments.tests.test_stripe import _contact, fake, w  # noqa: F401

pytestmark = pytest.mark.django_db


def _page(client, user, lot) -> str:
    client.force_login(user)
    response = client.get(hub.option_url(lot.pk, hub.PAY, all=1))
    assert response.status_code == 200
    return html.unescape(response.content.decode())


def _cards(page: str) -> dict[str, str]:
    """Each One-time payment card by its method (``saved`` for the saved bank)."""
    out = {}
    for form in re.findall(r'<form[^>]*class="stat pay-method".*?</form>', page, re.S):
        if 'data-testid="pay-saved-bank"' in form:
            out["saved"] = form
        else:
            out[re.search(r'name="method" value="(\w+)"', form).group(1)] = form
    return out


def _show(on=True):
    community.set_rule(key=costs.SHOW_RULE, value="true" if on else "false", actor=SYSTEM)


def test_the_saved_bank_card_shows_its_cost_and_is_the_cheapest(client, w):  # noqa: F811
    _save(client, w)  # pays the $100.00 charge; $50.00 stays open
    _show()
    page = _page(client, w["owner"], w["lot"])
    cards = _cards(page)
    assert set(cards) == {"saved", "bank", "debit", "credit"}
    # Every card carries its HOA cost: bank 0.8% of $50.00, cards 2.9% + $0.30
    # (credit on $51.50 with the 3% surcharge).
    assert (
        "HOA costs: <strong>$0.40</strong>" in cards["saved"]
        and "HOA costs: <strong>$0.40</strong>" in cards["bank"]
    )
    assert (
        "HOA costs: <strong>$1.75</strong>" in cards["debit"]
        and "HOA costs: <strong>$1.79</strong>" in cards["credit"]
    )
    assert "Pay $50.00 from CHASE ••6789" in cards["saved"]
    # Same price as a new bank payment; the saved bank wins the tie. One badge.
    assert 'data-testid="cheapest"' in cards["saved"]
    assert page.count('data-testid="cheapest"') == 1
    assert page.count('-cheapest">Cheapest way to pay') == 1
    assert "aria-describedby" in cards["saved"] and "aria-describedby" not in cards["bank"]
    # The "Save this bank" tick is not offered while one is saved.
    assert 'data-testid="save-bank"' not in page


def test_costs_hidden_the_badge_stays_on_the_saved_bank(client, w):  # noqa: F811
    _save(client, w)
    _show(False)
    page = _page(client, w["owner"], w["lot"])
    assert 'data-testid="hoa-cost"' not in page and "HOA costs" not in page
    assert 'data-testid="cheapest"' in _cards(page)["saved"]
    assert page.count('data-testid="cheapest"') == 1


def test_a_cheaper_card_takes_the_badge_from_the_saved_bank(client, w):  # noqa: F811
    _save(client, w)
    _show()
    # Debit costs the association nothing; same $50.00 for the payer.
    community.set_rule(key=costs.percent_key("debit"), value="0", actor=SYSTEM)
    community.set_rule(key=costs.fixed_key("debit"), value="0", actor=SYSTEM)
    page = _page(client, w["owner"], w["lot"])
    cards = _cards(page)
    assert 'data-testid="cheapest"' in cards["debit"]
    assert 'data-testid="cheapest"' not in cards["saved"]
    assert page.count('data-testid="cheapest"') == 1


def test_another_payer_gets_no_saved_bank_card_and_the_bank_is_cheapest(client, w):  # noqa: F811
    _save(client, w)
    _show()
    page = _page(client, _contact(w["lot"], "authorized"), w["lot"])
    cards = _cards(page)
    assert "saved" not in cards and "saved by another payer" in page
    assert 'data-testid="cheapest"' in cards["bank"]
    assert page.count('data-testid="cheapest"') == 1


def test_another_home_never_sees_the_saved_bank_or_its_cost(client, w):  # noqa: F811
    _save(client, w)
    _show()
    page = _page(client, w["owner_b"], w["other_lot"])
    assert "CHASE" not in page and "saved" not in _cards(page)
    assert page.count('data-testid="cheapest"') == 1


def test_the_quote_keeps_its_own_options():
    class Quote:
        base_cents = 5_000
        options = [
            {"method": "bank", "total_cents": 5_000, "hoa_cost_cents": 40, "cheapest": True},
            {"method": "debit", "total_cents": 5_000, "hoa_cost_cents": 175, "cheapest": False},
        ]

    quote = Quote()
    out = hub._pay_options(quote, {"usable": True})
    assert out["saved_bank_option"]["cheapest"] is True
    assert [o["cheapest"] for o in out["pay_options"]] == [False, False]
    assert quote.options[0]["cheapest"] is True  # copies; the quote is unchanged
    assert hub._pay_options(None, {"usable": True}) == {
        "pay_options": [],
        "saved_bank_option": None,
        "pay_cards": [],
        "saved_card": None,
        "other_cards": [],
    }
    out = hub._pay_options(quote, {"usable": False})
    assert out["saved_bank_option"] is None and out["pay_options"][0]["cheapest"] is True
