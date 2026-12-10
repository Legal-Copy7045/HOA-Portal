"""0.89.0 hand-off gaps walked by the personas: an expense claim paid by check
tells the claimant (with the check's number), and a refund check for the
credit left on a sold home's account tells the former owner by their delivery
choice; the buyer hears nothing. The vendor's own activation email is checked
in test_flow_vendor_comms_money_088.py's vendor flow."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import flows as F

pytestmark = pytest.mark.django_db

MANAGER = pytest.mark.parametrize("manager", [True, False], ids=["manager", "no_manager"])


def _sys():
    from core.scoping import system_access

    return system_access("flow: 0.89.0 notices")


@pytest.mark.scenario("flow.reimbursement", persona="committee_member")
@MANAGER
def test_flow_an_expense_claim_paid_by_check_tells_the_claimant(world, as_, effects, manager):
    from core.models import FeatureSetting
    from documents.tests.helpers import pdf
    from operations import reimbursements as rb
    from operations.models import ExpenseCategory, ReimbursementClaim

    FeatureSetting.objects.update_or_create(key="reimbursements", defaults={"enabled": True})
    with _sys():
        category = ExpenseCategory.objects.create(code="5413", name="Supplies (flow 089)")
    F.setup(world, manager)
    payer = F.first_staff(manager)
    response = as_("committee_member").post(
        reverse("reimbursement_new"),
        {
            "amount_cents": "21.00",
            "spent_on": (timezone.localdate() - datetime.timedelta(days=1)).isoformat(),
            "payee": "Hardware (flow 089)",
            "category": category.pk,
            "description": "Hinges for the pool gate",
            "receipts": pdf("receipt.pdf"),
        },
    )
    assert response.status_code == 302
    with _sys():
        claim = ReimbursementClaim.objects.get(payee="Hardware (flow 089)")
    for key in sorted(F.BOARD):
        if rb.state(claim)["status"] != "awaiting":
            break
        as_(key).post(reverse("reimbursement_action", args=[claim.pk, "approve"]))
    assert rb.state(claim)["status"] == "approved"
    invoice = rb.state(claim)["invoice"]

    # The check is written on Vendor checks: the claimant is told, with its number.
    effects.mark()
    response = as_(payer).post(
        reverse("vendor_checks"),
        {
            "invoice": invoice.pk,
            "first_number": "8901",
            "issued_on": timezone.localdate().isoformat(),
        },
    )
    assert response.status_code == 302
    assert rb.state(claim)["status"] == "paid"
    F.emailed(effects, ["committee_member"], "paid by check #8901")
    assert not effects.emailed("sole_owner")
    url = reverse("reimbursement_detail", args=[claim.pk])
    F.handed_to(world, as_, url, set(), step="paid by check")


@pytest.mark.scenario("flow.disbursement")
@MANAGER
def test_flow_a_refund_to_a_former_owner_tells_them(world, as_, effects, manager):
    from community.models import Account
    from ledger import disbursements, services

    F.setup(world, manager)
    proposer = F.first_staff(manager)
    lot = world.lots["sold"]
    with _sys():
        closed = Account.objects.filter(lot=lot, closed_on__isnull=False).latest("closed_on")
    # The former owner overpaid before the sale: a credit stays on their account.
    owed = max(0, services.balance(lot.pk, account=closed.pk))
    services.record_payment(
        lot=lot,
        amount_cents=owed + 6_000,
        received_on=timezone.localdate() - datetime.timedelta(days=40),
        reference="Overpaid (flow 089)",
        account_id=closed.pk,
        actor=world.user("treasurer"),
    )
    available = disbursements.refund_defaults(closed)["available_cents"]
    assert available > 0
    batch = disbursements.propose_refund(
        account=closed,
        amount_cents=available,
        forwarding_address="7 Faraway Lane\nElsewhere, PA 17001",
        actor=world.user(proposer),
    )
    for key in sorted(set(F.BOARD) - {proposer}):
        if disbursements.batch_state(batch).status != "awaiting":
            break
        as_(key).post(
            reverse("disbursement_action", args=[batch.pk, "approve"]), {"note": "Checked"}
        )
    assert disbursements.batch_state(batch).status == "approved"

    effects.mark()
    response = as_(proposer).post(
        reverse("disbursement_action", args=[batch.pk, "issue"]),
        {"first_number": "8911", "issued_on": timezone.localdate().isoformat()},
    )
    assert response.status_code == 302
    # The former owner chose email for notices: one email, no letter; the buyer hears nothing.
    (message,) = [m for m in effects.emailed("former_owner") if "Your refund" in m.subject]
    assert "check #8911" in message.body and "Faraway" not in message.body
    assert not effects.letters_for("former_owner")
    assert not [m for m in effects.emailed("buyer") if "refund" in m.subject.lower()]
