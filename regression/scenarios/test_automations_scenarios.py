"""Persona walks for D-AUTOMATIONS (owner 2026-12-24): bills that need nobody.

The president turns routine bills and bank payments on, the treasurer approves
them, and one bill then goes from submitted to paid with nobody asked. The
sysadmin, the manager, the auditor and owners are refused, and a visitor is
sent to sign in. All data is fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

FUNCTION = "board.automations"
REFUSED = ("sysadmin", "manager", "auditor", "sole_owner", "phone_only")


@pytest.mark.scenario(FUNCTION, persona="president")
def test_the_board_turns_it_on_and_a_routine_bill_is_approved(world, as_, effects):
    from documents.attachments import attach
    from ledger.models import Budget, BudgetLine, BudgetStatus
    from operations import services, standing
    from operations.bill_models import BillReading, BillState
    from operations.bill_reader import BillRead
    from operations.demo_files import text_pdf
    from operations.models import ExpenseCategory, Vendor

    url = reverse("automations")
    today = timezone.localdate()
    line = ExpenseCategory.objects.create(code="5299", name="Mowing")
    vendor = Vendor.objects.create(name="Bramblewick Lawns LLC (test)")
    budget = Budget.objects.filter(
        fiscal_year=today.year, status=BudgetStatus.ADOPTED
    ).first() or Budget.objects.create(fiscal_year=today.year)
    BudgetLine.objects.create(
        budget=budget, kind="expense", name="Mowing", annual_cents=1_200_000, category=line
    )
    Budget.objects.filter(pk=budget.pk).update(status=BudgetStatus.ADOPTED)
    effects.mark()
    assert as_("president").get(url).status_code == 200
    assert effects.nothing_changed(), effects.changes()
    asked = {
        "action": "propose",
        "kind": "bills_routine",
        "vendor": vendor.pk,
        "category": line.pk,
        "expected_cents": "500.00",
        "tolerance_percent": "10",
        "year_cents": "6000",
    }
    as_("president").post(url, asked)
    (row,) = standing.StandingApproval.objects.all()
    approve = {"action": "approve", "approval": row.pk}
    as_("president").post(url, approve)
    assert standing.in_force("bills_routine", vendor.pk) is None  # never by the one who asked
    as_("treasurer").post(url, approve)
    assert standing.in_force("bills_routine", vendor.pk) is not None

    manager = world.user("manager")
    invoice = services.create_invoice(
        vendor=vendor,
        number="BW-1",
        invoice_date=today,
        amount_cents=52_000,
        category=line,
        actor=manager,
    )
    attach(invoice, text_pdf("bill.pdf", ["Invoice BW-1"]), actor=manager)
    said = BillRead(
        vendor_name=vendor.name, invoice_number="BW-1", invoice_date=today, total_cents=52_000
    )
    BillReading.objects.create(state=BillState.READ, proposal=said.as_json(), invoice=invoice)
    services.INVOICE.apply(invoice, "submit", actor=manager)
    invoice.refresh_from_db()
    assert invoice.state == "approved"
    as_("treasurer").post(url, {"action": "stop", "approval": row.pk})
    assert standing.in_force("bills_routine", vendor.pk) is None


@pytest.mark.scenario(FUNCTION, persona="president")
def test_the_automations_are_set_up_together(world, as_, effects):
    """D-SIMPLER-AUTO: one page, one approval by a second board member, one resolution."""
    from operations import standing

    url = reverse("automations_together")
    effects.mark()
    assert as_("president").get(url).status_code == 200
    assert effects.nothing_changed(), effects.changes()
    rows = [
        standing.StandingApproval.objects.create(
            kind=kind, limits=limits, proposed_by=world.user("president")
        )
        for kind, limits in (
            ("vendor_certificates", {}),
            ("late_fees", {"fee_cents": 25_00, "homes": 20, "bank_days": 3}),
        )
    ]
    approve = {
        "action": "approve",
        "approval": [r.pk for r in rows],
        "note": "Resolution 2027-02 (test)",
    }
    as_("president").post(url, approve)
    assert standing.in_force("late_fees") is None  # never by the one who asked
    as_("treasurer").post(url, approve)
    for r in rows:
        assert standing.in_force(r.kind).resolution == "Resolution 2027-02 (test)"
    effects.mark()
    for who in REFUSED:
        assert as_(who).get(url).status_code == 403, who
        assert as_(who).post(url, approve).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", REFUSED)
def test_everyone_else_is_refused(world, as_, effects, who):
    effects.mark()
    client = as_(who)
    asked = {"action": "propose", "kind": "bills_pay"}
    assert client.get(reverse("automations")).status_code == 403, who
    assert client.post(reverse("automations"), asked).status_code == 403, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_, effects):
    effects.mark()
    response = as_("anonymous").get(reverse("automations"))
    assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed(), effects.changes()
