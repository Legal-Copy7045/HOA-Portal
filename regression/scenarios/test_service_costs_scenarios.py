"""Persona walks for D-SERVICE-COSTS (owner 2026-12-22): Outside service costs.

The board and the sysadmin see what the outside services cost (opening the page
changes nothing and asks no provider) and type in a fixed price; no invoice or
ledger row comes of it. The manager, the auditor and owners are refused with
403, reading and typing, and a visitor is sent to sign in. All data is
fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

FUNCTION = "sysadmin.service_costs"
REFUSED = ("manager", "auditor", "sole_owner", "phone_only")


def _price():
    return {
        "action": "add",
        "name": "Domain name",
        "amount": "12.00",
        "per": "year",
        "first_month": f"{timezone.localdate():%Y-%m}",
    }


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["sysadmin", "president"])
def test_the_board_and_the_sysadmin_see_costs_and_type_a_price(world, as_, effects, who):
    from core.models import ServicePrice
    from operations.models import Invoice

    client = as_(who)
    effects.mark()
    assert client.get(reverse("service_costs")).status_code == 200
    assert effects.nothing_changed(), effects.changes()
    before = Invoice.objects.count()
    page = client.post(reverse("service_costs"), _price(), follow=True).content.decode()
    assert "Domain name" in page and ServicePrice.objects.count() == 1
    assert Invoice.objects.count() == before


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["president", "sysadmin"])
def test_only_the_board_has_a_services_bills_entered(world, as_, who):
    """D-SERVICE-INVOICES: the sysadmin sees the costs, never this choice."""
    from operations.models import ExpenseCategory, ServiceBilling, ServiceInvoiceRule

    line = ExpenseCategory.objects.create(code="6155", name="Software")
    # D-SERVICE-TOPUPS: first the board says the service is billed afterward.
    paid = {
        "action": "paid-how",
        "service": "twilio",
        "how": "after",
        "first_month": f"{timezone.localdate():%Y-%m}",
    }
    said = as_(who).post(reverse("service_costs"), paid)
    assert said.status_code == (302 if who == "president" else 403)
    assert ServiceBilling.objects.exists() is (who == "president")
    choice = {
        "action": "invoice-rule",
        "service": "twilio",
        "category": str(line.pk),
        "vendor": "new",
    }
    response = as_(who).post(reverse("service_costs"), choice)
    assert response.status_code == (302 if who == "president" else 403)
    assert ServiceInvoiceRule.objects.exists() is (who == "president")


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", REFUSED)
def test_everyone_else_is_refused(world, as_, effects, who):
    effects.mark()
    client = as_(who)
    assert client.get(reverse("service_costs")).status_code == 403, who
    assert client.post(reverse("service_costs"), _price()).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_, effects):
    effects.mark()
    response = as_("anonymous").get(reverse("service_costs"))
    assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed(), effects.changes()
