"""The credit card surcharge is capped at the association's credit card cost
for each payment (owner 2026-12-04, D-B076-COSTS, security review PC-1:
"Cap surcharge at cost"). surcharge = min(the surcharge rule, at most 3%,
rounded up; the credit card cost on the amount before the surcharge). At
the defaults (3%; 2.9% + $0.30) the two meet at $300.00: payments above it
pay a little less, smaller payments are unchanged. Fictional data."""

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


def test_small_payments_are_unchanged():
    assert surcharge(10_000, "credit") == 300  # $100.00: 3% is below 2.9% + $0.30
    assert surcharge(15_000, "credit") == 450
    assert surcharge(20_000, "credit") == 600
    for cents in (1, 99, 1_000, 29_999, 30_000):
        assert surcharge(cents, "credit") == min(_flat(cents), costs.cost(cents, "credit"))
        assert surcharge(cents, "credit") == _flat(cents), cents


def test_the_boundary_is_three_hundred_dollars_at_the_defaults():
    # 3% of $300.00 = $9.00 = 2.9% + $0.30: equal. One cent more and the cost wins.
    assert surcharge(30_000, "credit") == 900 == _flat(30_000)
    assert surcharge(30_001, "credit") == 900 < _flat(30_001) == 901
    # The PC-1 figure ($2,307.69, where the cost on the amount charged met 3%) is
    # now well inside the capped range: $66.92, not $69.24.
    assert surcharge(230_769, "credit") == 6_692 + 30 == 6_722
    assert _flat(230_769) == 6_924


def test_five_thousand_dollars():
    # 2.9% of $5,000.00 = $145.00, + $0.30 = $145.30 (was $150.00).
    assert surcharge(500_000, "credit") == 14_530
    options = {o["method"]: o for o in payment_options(500_000)}
    assert options["credit"]["fee_cents"] == 14_530
    assert options["credit"]["total_cents"] == 514_530
    assert options["credit"]["hoa_cost_cents"] >= options["credit"]["fee_cents"]


def test_a_lower_credit_cost_lowers_the_surcharge():
    _credit_cost(200, 0)  # 2%
    assert surcharge(10_000, "credit") == 200
    _credit_cost(0, 25)  # a fixed $0.25
    assert surcharge(10_000, "credit") == 25
    _rule(costs.cap_key(costs.CREDIT), "100")  # at most $1.00 per payment
    _credit_cost(290, 30)
    assert surcharge(500_000, "credit") == 100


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
    for bp, fixed in ((290, 30), (250, 0), (100, 10), (300, 0)):
        _credit_cost(bp, fixed)
        for cents in list(range(1, 2_000, 37)) + list(range(2_000, 1_000_001, 4_999)):
            fee = surcharge(cents, "credit")
            # Never more than the cost of accepting the card, on the amount
            # before the surcharge and on the amount actually charged.
            assert fee <= costs.cost(cents, "credit"), (bp, fixed, cents)
            assert fee <= costs.cost(cents + fee, "credit"), (bp, fixed, cents)
            assert fee <= _flat(cents)


def test_the_checkout_charges_what_the_quote_shows(client, w):  # noqa: F811
    _credit_cost(100, 0)  # 1%: $1.50 on the $150.00 open
    client.force_login(w["owner"])
    page = client.post(
        reverse("pay_online", args=[w["lot"].pk]), {"charge": [w["c1"].pk, w["c2"].pk]}
    ).content.decode()
    assert "$151.50" in page and "+ $1.50 surcharge" in page
    flow.start(w["owner"], w["lot"], method="credit", charge_ids=[w["c1"].pk, w["c2"].pk])
    with system_access("t"):
        checkout = PendingCheckout.objects.latest("id")
    assert (checkout.base_cents, checkout.surcharge_cents, checkout.total_cents) == (
        15_000,
        150,
        15_150,
    )
    body = w["fake"].sessions[checkout.session_id]["_body"]
    names = [i["price_data"]["product_data"]["name"] for i in body["line_items"]]
    assert "Credit card surcharge" in names  # no percent: it may be capped


def test_automatic_payments_and_the_quote_agree(aw):
    yearly = autopay.yearly_cents()
    text = autopay.authorization_text("annual", 1, "card")
    capped = surcharge(yearly, "credit")
    assert capped < _flat(yearly)  # a year of assessments is past $300.00
    assert f"(${capped / 100:,.2f} on ${yearly / 100:,.2f})" in text
    assert payment_options(yearly)[2]["fee_cents"] == capped
    monthly = autopay.authorization_text("monthly", None, "card")
    assert "surcharge of up to 3%" in monthly and "never more than our cost" in monthly
