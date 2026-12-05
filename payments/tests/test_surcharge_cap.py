"""The credit card surcharge is capped at the association's real credit
card cost for each payment (owner 2026-12-04, D-B076-COSTS, security review
PC-1: "Cap surcharge at cost", then "Real cost (Recommended)"): the largest
whole-cent surcharge s with s <= the surcharge rule (at most 3%, rounded up)
and s <= the "HOA costs" figure for the amount charged (amount + s). At the
defaults (3%; 2.9% + $0.30) that is the full 3% up to about $2,307.69 and
slightly less above. Fictional data."""

import pytest
from django.urls import reverse

from community import services as community
from core.policy import SYSTEM
from core.scoping import system_access
from payments import autopay, costs
from payments import checkout as flow
from payments.models import PendingCheckout
from payments.services import disclosure, payment_options, surcharge, surcharge_applies
from payments.tests.test_stripe import fake, w  # noqa: F401

pytestmark = pytest.mark.django_db


def _rule(key, value):
    community.set_rule(key=key, value=value, citation="Res. (test)", actor=SYSTEM)


def _credit_cost(bp, fixed):
    _rule(costs.percent_key(costs.CREDIT), str(bp))
    _rule(costs.fixed_key(costs.CREDIT), str(fixed))


def _flat(cents):
    return -(-cents * 300 // 10_000)


def _reference(cents):
    """Brute force: the largest s up to 3% that the cost on cents + s covers
    (counting down from 3%; the cost schedule read once)."""
    bp, fixed, cap = costs.schedule(costs.CREDIT)
    for s in range(_flat(cents), -1, -1):
        if s <= costs.calculate(cents + s, bp=bp, fixed_cents=fixed, cap_cents=cap):
            return s
    return 0


def test_small_payments_are_unchanged():
    assert surcharge(10_000, "credit") == 300  # $100.00: $3.00
    assert surcharge(100_000, "credit") == 3_000  # $1,000.00: $30.00
    assert surcharge(230_000, "credit") == 6_900  # $2,300.00: $69.00
    for cents in (1, 99, 1_000, 30_000, 30_001, 150_000, 229_999):
        assert surcharge(cents, "credit") == _flat(cents) == _reference(cents), cents


def test_both_sides_of_the_boundary_near_2307_69():
    # Below: the full 3%. From about $2,307.69: a cent or more less.
    assert surcharge(230_000, "credit") == _flat(230_000) == 6_900
    assert surcharge(230_769, "credit") == 6_923 < _flat(230_769) == 6_924
    assert surcharge(240_000, "credit") == 7_199 < _flat(240_000) == 7_200
    for cents in range(229_000, 232_000, 7):
        assert surcharge(cents, "credit") == _reference(cents), cents


def test_five_thousand_dollars():
    # $149.64, not $150.00; the HOA costs shown on $5,149.64 cover it.
    assert surcharge(500_000, "credit") == 14_964
    assert costs.cost(514_964, "credit") == 14_964
    assert costs.cost(514_965, "credit") < 14_965  # one cent more would not be covered
    options = {o["method"]: o for o in payment_options(500_000)}
    assert options["credit"]["fee_cents"] == 14_964
    assert options["credit"]["total_cents"] == 514_964
    assert options["credit"]["hoa_cost_cents"] >= options["credit"]["fee_cents"]


def test_a_lower_credit_cost_lowers_the_surcharge():
    _credit_cost(200, 0)  # 2%
    assert surcharge(10_000, "credit") == 204  # 2% of $102.04, the amount charged
    _credit_cost(0, 25)  # a fixed $0.25
    assert surcharge(10_000, "credit") == 25
    _rule(costs.cap_key(costs.CREDIT), "100")  # at most $1.00 per payment
    _credit_cost(290, 30)
    assert surcharge(500_000, "credit") == 100
    assert surcharge(500_000, "credit") == _reference(500_000)


def test_a_credit_cost_of_zero_means_no_surcharge(client, w):  # noqa: F811
    _credit_cost(0, 0)
    assert surcharge(500_000, "credit") == 0 and not surcharge_applies()
    assert disclosure() == "No surcharge applies to any online payment."
    options = {o["method"]: o for o in payment_options(10_000)}
    assert options["credit"]["label"] == "Credit card" and options["credit"]["fee_cents"] == 0
    client.force_login(w["owner"])
    page = client.post(
        reverse("pay_online", args=[w["lot"].pk]), {"charge": [w["c1"].pk, w["c2"].pk]}
    ).content.decode()
    assert "No surcharge applies to any online payment." in page
    assert "+ $" not in page.split("Choose how to pay")[1].split("</form>")[2]


def test_bank_and_debit_stay_free():
    assert surcharge(500_000, "bank") == surcharge(500_000, "debit") == 0


def test_the_disclosure_stays_true_for_a_sweep_of_amounts():
    for bp, fixed in ((290, 30), (250, 0), (100, 10), (300, 0), (1000, 1000)):
        _credit_cost(bp, fixed)
        for cents in list(range(1, 2_000, 37)) + list(range(2_000, 2_000_001, 9_973)):
            fee = surcharge(cents, "credit")
            options = {o["method"]: o for o in payment_options(cents)}
            # The HOA costs shown for the amount charged always cover it, and
            # it is the largest surcharge that is so (never more than 3%).
            assert options["credit"]["hoa_cost_cents"] >= fee, (bp, fixed, cents)
            assert fee <= _flat(cents)
            assert fee == _flat(cents) or costs.cost(cents + fee + 1, "credit") < fee + 1
            assert options["credit"]["fee_cents"] == fee


def test_the_checkout_charges_what_the_quote_shows(client, w):  # noqa: F811
    _credit_cost(100, 0)  # 1% of $151.52 charged: $1.52 on the $150.00 open
    client.force_login(w["owner"])
    page = client.post(
        reverse("pay_online", args=[w["lot"].pk]), {"charge": [w["c1"].pk, w["c2"].pk]}
    ).content.decode()
    assert "$151.52" in page and "+ $1.52 surcharge" in page
    flow.start(w["owner"], w["lot"], method="credit", charge_ids=[w["c1"].pk, w["c2"].pk])
    with system_access("t"):
        checkout = PendingCheckout.objects.latest("id")
    assert (checkout.base_cents, checkout.surcharge_cents, checkout.total_cents) == (
        15_000,
        152,
        15_152,
    )
    body = w["fake"].sessions[checkout.session_id]["_body"]
    names = [i["price_data"]["product_data"]["name"] for i in body["line_items"]]
    assert "Credit card surcharge" in names  # no percent: it may be capped


def test_automatic_payments_and_the_quote_agree(aw):
    yearly = autopay.yearly_cents()
    text = autopay.authorization_text("annual", 1, "card")
    capped = surcharge(yearly, "credit")
    assert capped < _flat(yearly)  # a year of assessments is past about $2,307.69
    assert f"(${capped / 100:,.2f} on ${yearly / 100:,.2f})" in text
    assert payment_options(yearly)[2]["fee_cents"] == capped
    monthly = autopay.authorization_text("monthly", None, "card")
    assert "surcharge of up to 3%" in monthly and "never more than our cost" in monthly
