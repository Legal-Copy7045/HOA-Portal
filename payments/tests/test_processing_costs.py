"""The HOA's cost to process each way of paying, and the Cheapest badge
(owner 2026-12-04, D-B076-COSTS): a percent plus a fixed fee with an optional
cap per method, shown under each Pay button only when switched on; exactly
one option is marked Cheapest for the payer, costs shown or not. Nothing
changes what anyone is charged. Fictional data; a fake stands in for Stripe."""

import html
import re

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import GoverningRule, Role
from community.rule_input import to_stored
from community.rules import REGISTRY, validate_value
from community.tests.factories import make_member
from core.policy import SYSTEM
from payments import costs
from payments.services import payment_options, surcharge
from payments.tests.test_autopay import _fresh

pytestmark = pytest.mark.django_db


def _set(key, value, actor=SYSTEM):
    community.set_rule(key=key, value=value, actor=actor)


def _show(on=True):
    _set(costs.SHOW_RULE, "true" if on else "false")


def _quote_page(client, user, lot) -> str:
    """The one-time payment cards for everything open on ``lot``."""
    _fresh(client, user)
    response = client.get(reverse("pay_online", args=[lot.pk]), follow=True)
    assert response.status_code == 200
    return html.unescape(response.content.decode())


def _cards(page: str) -> list[str]:
    return re.findall(r'<form[^>]*class="stat pay-method".*?</form>', page, re.S)


# --- The calculation ------------------------------------------------------------------------


def test_percent_plus_fixed_rounds_half_up_to_the_cent():
    # 2.9% of $10.00 = 29.0c + 30c
    assert costs.calculate(1_000, bp=290, fixed_cents=30, cap_cents=None) == 59
    # 2.9% of $0.50 = 1.45c -> 1c (below half), of $1.50 = 4.35c -> 4c
    assert costs.calculate(50, bp=290, fixed_cents=0, cap_cents=None) == 1
    # exactly half rounds up: 0.5% of $1.00 = 0.5c -> 1c; 2.5% of $0.10 = 0.25c -> 0c
    assert costs.calculate(100, bp=50, fixed_cents=0, cap_cents=None) == 1
    assert costs.calculate(10, bp=250, fixed_cents=0, cap_cents=None) == 0
    # 2.9% of $154.50 = 448.05c -> 448c, + 30c
    assert costs.calculate(15_450, bp=290, fixed_cents=30, cap_cents=None) == 478


def test_the_cap_limits_the_whole_cost():
    # Bank: 0.8% capped at $5.00
    assert costs.calculate(15_000, bp=80, fixed_cents=0, cap_cents=500) == 120
    assert costs.calculate(62_500, bp=80, fixed_cents=0, cap_cents=500) == 500
    assert costs.calculate(240_000, bp=80, fixed_cents=0, cap_cents=500) == 500
    assert costs.calculate(240_000, bp=80, fixed_cents=25, cap_cents=500) == 500


def test_zero_costs_nothing():
    assert costs.calculate(0, bp=290, fixed_cents=30, cap_cents=None) == 0
    assert costs.calculate(-100, bp=290, fixed_cents=30, cap_cents=None) == 0
    assert costs.calculate(10_000, bp=0, fixed_cents=0, cap_cents=None) == 0


def test_defaults_are_the_processors_prices():
    assert costs.schedule("bank") == (80, 0, 500)
    assert costs.schedule("debit") == (290, 30, None)
    assert costs.schedule("credit") == (290, 30, None)
    assert costs.shown() is False
    with pytest.raises(ValueError):
        costs.schedule("crypto")


def test_a_cleared_cap_means_no_cap():
    _set("payments.cost_bank_cap_cents", "")
    assert costs.schedule("bank") == (80, 0, None)
    assert costs.cost(240_000, "bank") == 1_920
    _set("payments.cost_debit_cap_cents", "200")
    assert costs.cost(240_000, "debit") == 200


def test_credit_cost_is_on_the_total_charged_and_charges_are_unchanged():
    options = {o["method"]: o for o in payment_options(15_000)}  # 3% surcharge by default
    assert options["credit"]["total_cents"] == 15_450 == 15_000 + surcharge(15_000, "credit")
    assert options["credit"]["hoa_cost_cents"] == 478  # on $154.50, not $150.00
    assert options["debit"]["hoa_cost_cents"] == 465
    assert options["bank"]["hoa_cost_cents"] == 120
    assert [o["total_cents"] for o in payment_options(15_000)] == [15_000, 15_000, 15_450]
    assert [o["fee_cents"] for o in payment_options(15_000)] == [0, 0, 450]


# --- The Cheapest badge ---------------------------------------------------------------------


def _marked(amount=15_000):
    return [o["method"] for o in payment_options(amount) if o["cheapest"]]


def test_exactly_one_cheapest_and_bank_beats_debit_when_both_free():
    assert _marked() == ["bank"]
    assert _marked(240_000) == ["bank"]


def test_a_tie_for_the_payer_goes_to_the_lower_hoa_cost():
    # Bank now costs the HOA more than a debit card: debit is cheapest.
    _set("payments.cost_bank_bp", "500")
    assert _marked() == ["debit"]
    # No credit surcharge and credit cheaper to process than debit: credit.
    _set("payments.credit_card_surcharge_bp", "0")
    _set("payments.cost_credit_bp", "100")
    assert _marked() == ["credit"]


def test_a_full_tie_goes_to_the_first_option_and_the_lowest_total_wins_first():
    for method in ("bank", "debit", "credit"):
        _set(f"payments.cost_{method}_bp", "0")
        _set(f"payments.cost_{method}_fixed_cents", "0")
    _set("payments.credit_card_surcharge_bp", "0")
    assert _marked() == ["bank"]
    options = [
        {"method": "bank", "total_cents": 10_100, "hoa_cost_cents": 0},
        {"method": "debit", "total_cents": 10_000, "hoa_cost_cents": 900},
        {"method": "credit", "total_cents": 10_000, "hoa_cost_cents": 900},
    ]
    assert costs.cheapest(options) == "debit"


# --- Settings: validation, who changes them, audit, wizard -----------------------------------


def test_input_is_validated():
    for key, bad, message in (
        ("payments.cost_bank_bp", "1001", "at most 10%"),
        ("payments.cost_debit_fixed_cents", "1001", "at most 1000"),
        ("payments.cost_credit_cap_cents", "0", "at least 1"),
        ("payments.cost_credit_fixed_cents", "-30", "whole number"),
        ("payments.cost_bank_bp", "-80", "whole number"),
        ("payments.cost_bank_cap_cents", "-500", "whole number"),
    ):
        with pytest.raises(ValueError, match=message):
            validate_value(key, bad)
    assert validate_value("payments.cost_bank_bp", "1000") == "1000"
    assert validate_value("payments.cost_debit_fixed_cents", "1000") == "1000"
    assert validate_value("payments.cost_credit_cap_cents", "") == ""
    # Typed as a percent and dollars; stored exactly as basis points and cents.
    assert to_stored(REGISTRY["payments.cost_debit_bp"], "2.9") == "290"
    assert to_stored(REGISTRY["payments.cost_debit_bp"], "2.95") == "295"
    assert to_stored(REGISTRY["payments.cost_bank_cap_cents"], "5.00") == "500"
    with pytest.raises(ValueError):
        to_stored(REGISTRY["payments.cost_debit_bp"], "2.955")


def test_only_the_board_changes_them_and_each_change_is_audited_by_name(client, aw):
    manager = make_member(roles=[Role.MANAGER])
    for actor in (aw["owner"], manager):
        with pytest.raises(PermissionDenied):
            _set("payments.cost_debit_bp", "300", actor=actor)
        with pytest.raises(PermissionDenied):
            _set(costs.SHOW_RULE, "true", actor=actor)
        client.force_login(actor)
        response = client.post(
            reverse("community_rule_save"), {"key": "payments.cost_debit_bp", "value": "3"}
        )
        assert response.status_code == 403
    assert not GoverningRule.objects.filter(key__startswith="payments.cost_").exists()
    client.force_login(aw["board"])
    client.post(reverse("community_rule_save"), {"key": "payments.cost_debit_bp", "value": "3.1"})
    assert GoverningRule.objects.get(key="payments.cost_debit_bp").value == "310"
    event = AuditEvent.objects.filter(action="community.rule_changed").latest("id")
    assert event.metadata == {"key": "payments.cost_debit_bp", "has_citation": False}
    # Refused input records nothing.
    client.post(reverse("community_rule_save"), {"key": "payments.cost_debit_bp", "value": "11"})
    assert GoverningRule.objects.get(key="payments.cost_debit_bp").value == "310"


def test_they_are_operational_settings_on_the_wizards_payments_step(client, aw):
    from community import setup

    keys = [costs.SHOW_RULE] + [
        f"payments.cost_{m}_{p}" for m in costs.METHODS for p in ("bp", "fixed_cents", "cap_cents")
    ]
    on_step = {s.key for s in setup.rules_for("payments")}
    for key in keys:
        assert key in on_step, key
        assert not REGISTRY[key].cited, key  # the processor's prices, no citation asked
    client.force_login(aw["board"])
    page = html.unescape(client.get(reverse("setup_step", args=["payments"])).content.decode())
    for key in keys:
        assert f'name="{key.replace(".", "-", 1)}__value"' in page, key
    assert "Show HOA costs to payers" in page
    page = client.get(reverse("community_settings")).content.decode()
    assert "HOA cost to process a bank account payment: most per payment" in page


# --- The page ---------------------------------------------------------------------------------


def test_costs_show_under_each_pay_button_only_when_switched_on(client, aw):
    page = _quote_page(client, aw["owner"], aw["lot"])
    assert "Choose how to pay $150.00" in page
    cards = _cards(page)
    assert len(cards) == 3
    assert "HOA costs" not in page and 'data-testid="hoa-cost"' not in page
    _show()
    cards = _cards(_quote_page(client, aw["owner"], aw["lot"]))
    for card, pay, cost in zip(
        cards,
        ("Pay $150.00", "Pay $150.00", "Pay $154.50"),
        (
            "HOA costs: <strong>$1.20</strong>",
            "HOA costs: <strong>$4.65</strong>",
            "HOA costs: <strong>$4.78</strong>",
        ),
        strict=True,
    ):
        assert pay in card and cost in card
        assert card.index(pay) < card.index(cost)  # under the button


def test_one_cheapest_badge_as_text_whether_costs_show_or_not(client, aw):
    for on in (False, True):
        _show(on)
        page = _quote_page(client, aw["owner"], aw["lot"])
        cards = _cards(page)
        marked = [c for c in cards if 'data-testid="cheapest"' in c]
        assert len(marked) == 1 and "Bank account" in marked[0]
        assert ">Cheapest</span>" in marked[0]  # words, not only colour
        assert "Cheapest way to pay" in marked[0] and "aria-describedby" in marked[0]


def test_the_page_stays_scoped_to_the_payers_own_home(client, aw):
    _show()
    # Owner B cannot open A's cards, and their own show only their own amount.
    _fresh(client, aw["owner_b"])
    assert client.get(reverse("pay_online", args=[aw["lot"].pk])).status_code == 404
    page = _quote_page(client, aw["owner_b"], aw["other_lot"])
    assert "Choose how to pay $70.00" in page
    assert "1 Alpha Way" not in page and "$150.00" not in page and "$154.50" not in page
    # Bank 0.8% of $70.00 = 56c; debit 2.9% + 30c = 233c; credit on $72.10 = 239c.
    for cost in (
        "HOA costs: <strong>$0.56</strong>",
        "HOA costs: <strong>$2.33</strong>",
        "HOA costs: <strong>$2.39</strong>",
    ):
        assert cost in page
    # The board and the manager see no payment cards for A's home.
    for user in (aw["board"], make_member(roles=[Role.MANAGER])):
        _fresh(client, user)
        response = client.get(reverse("pay_online", args=[aw["lot"].pk]), follow=True)
        assert b'data-testid="hoa-cost"' not in response.content
        assert b'data-testid="cheapest"' not in response.content
