"""Approvals in "Decisions waiting for you" (0.48.0, core/batch_decisions.py):
invoices, disbursements and the other approve steps in My items are listed
with the written consents, decided with one fresh confirmation, and each is
recorded through its own service and rules (who entered or proposed it,
the approvals it needs, own matters)."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import batch_decisions
from core.policy import SYSTEM
from ledger import disbursements as disb
from operations import services as ops
from operations.demo_files import attach_sample_invoice
from operations.models import ExpenseCategory, InvoiceApproval, Vendor

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    community.set_rule(
        key="disbursement.surplus_by_share_paid", value="false", citation="t", actor=SYSTEM
    )
    for n in (1, 2):
        make_member(lots=[LotFactory(street_address=f"{n} Alpha Way")])
    data = {
        "manager": make_member(roles=[Role.MANAGER]),
        "b1": make_member(board=True),
        "b2": make_member(board=True),
        "owner": make_member(lots=[LotFactory(street_address="9 Owner Way")]),
    }
    vendor = Vendor.objects.create(name="Green Lawns (demo)")
    cat = ExpenseCategory.objects.create(code="5200", name="Landscaping")
    inv = ops.create_invoice(
        vendor=vendor,
        number="A-1",
        invoice_date=timezone.localdate(),
        amount_cents=12000,
        category=cat,
        actor=data["manager"],
    )
    attach_sample_invoice(inv, data["manager"])
    data["invoice"] = ops.INVOICE.apply(inv, "submit", actor=data["manager"])
    data["batch"] = disb.propose_surplus(
        total_cents=1000, year=2026, resolution_ref="Resolution 2026-14", actor=data["b1"]
    )
    return data


def test_the_approvals_are_listed_for_the_board_member_they_wait_on(w):
    kinds = {(r["kind"], r["target_id"]) for r in batch_decisions.waiting(w["b2"])}
    assert ("invoice", w["invoice"].pk) in kinds
    assert ("disbursement", w["batch"].pk) in kinds
    # b1 proposed the disbursement: it does not wait on b1.
    assert ("disbursement", w["batch"].pk) not in {
        (r["kind"], r["target_id"]) for r in batch_decisions.waiting(w["b1"])
    }
    assert batch_decisions.waiting(w["manager"]) == []
    assert batch_decisions.waiting_count(w["owner"]) == 0
    assert batch_decisions.waiting_count(w["b2"]) >= 2


def test_one_submission_records_each_under_its_own_rules(client, w):
    url = reverse("decisions")
    client.force_login(w["b2"])
    page = client.get(url).content.decode()
    assert "Invoice A-1" in page and "Reject" in page and "Decline" in page
    choices = {
        f"choice_invoice_{w['invoice'].pk}": "approve",
        f"seen_invoice_{w['invoice'].pk}": str(w["invoice"].category_id),
        f"choice_disbursement_{w['batch'].pk}": "object",
        f"note_disbursement_{w['batch'].pk}": "Wait for the audit",
    }
    response = client.post(url, {"action": "review", **choices})
    assert response.status_code == 302
    review = client.get(response["Location"]).content.decode()
    assert "You are approving 1 and objecting to 1." in review
    response = client.post(
        url, {"action": "confirm", "reviewed_list": client.session["decisions_batch"]["id"]}
    )
    assert "reauthenticate" not in response["Location"]  # D168: no fresh check
    assert InvoiceApproval.objects.filter(invoice=w["invoice"], approver=w["b2"]).exists()
    assert disb.batch_state(w["batch"]).status == "declined"
    assert AuditEvent.objects.filter(action="disbursement.declined").exists()
    event = AuditEvent.objects.get(action="decisions.batch_submitted")
    assert event.metadata["recorded"] == 2 and event.metadata["kinds"] == "disbursement,invoice"
    assert "Wait for the audit" not in str(event.metadata)


def test_an_item_its_own_rules_refuse_is_refused_alone(w):
    # b1 proposed the disbursement: approving it in a batch is refused like
    # on its own page; the invoice in the same batch is still recorded.
    out = batch_decisions.record_all(
        [
            batch_decisions.Decision("disbursement", w["batch"].pk, "approve"),
            batch_decisions.Decision(
                "invoice", w["invoice"].pk, "approve", seen=str(w["invoice"].category_id)
            ),
        ],
        fresh=True,
        actor=w["b1"],
    )
    assert [o.ok for o in out] == [False, True]
    assert "different board member" in out[0].message
    assert disb.batch_state(w["batch"]).status == "awaiting"


def test_the_manager_cannot_decide_through_the_batch(w, client):
    out = batch_decisions.record_all(
        [batch_decisions.Decision("invoice", w["invoice"].pk, "approve")],
        fresh=True,
        actor=w["manager"],
    )
    assert not out[0].ok and not InvoiceApproval.objects.exists()
    client.force_login(w["manager"])
    assert client.get(reverse("decisions")).status_code in (403, 404)


def test_an_objection_needs_a_reason_and_approve_only_kinds_refuse_one():
    batch_decisions._load()
    with pytest.raises(batch_decisions.BatchError, match="reason"):
        batch_decisions.clean([batch_decisions.Decision("invoice", 1, "object", "")])
    with pytest.raises(batch_decisions.BatchError, match="only be approved"):
        batch_decisions.clean([batch_decisions.Decision("capital_project", 1, "object", "x")])
    assert {
        "invoice",
        "disbursement",
        "reimbursement",
        "payment_plan",
        "vendor_activation",
        "capital_project",
        "board_consent",
    } <= set(batch_decisions.KINDS)


def test_the_dashboard_board_zone_links_to_the_decisions(client, w):
    board_owner = make_member(board=True, lots=[LotFactory(street_address="5 Charlie Way")])
    client.force_login(board_owner)
    page = client.get(reverse("home")).content.decode()
    # 0.108: the Board zone is its hub, whose link reads the same.
    assert reverse("decisions") in page and 'data-testid="dash-decisions-link"' in page
    client.force_login(w["b2"])  # a board member without a home: the staff panel
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="dash-decisions"' in page
    client.force_login(w["owner"])
    assert 'data-testid="dash-decisions"' not in client.get(reverse("home")).content.decode()
