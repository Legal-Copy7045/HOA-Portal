"""Spending controls before an invoice is approved (0.55, invoice UX): the
invoice file, the budget line, contract totals, missing contract invoices,
work order estimates (the spending authorization; no purchase orders)."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import BoardSeat, Person, Role
from community.tests.factories import LotFactory, make_member
from core import approval_rules as ar
from core import my_items
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.approval_before import before_0870
from ledger.models import Budget, BudgetLine
from operations import services, spending
from operations.demo_files import attach_sample_invoice, sample_pdf
from operations.models import (
    Contract,
    ContractApproval,
    ExpenseCategory,
    Vendor,
    WorkOrder,
    WorkOrderEstimate,
    WorkOrderEstimateApproval,
)

pytestmark = pytest.mark.django_db
DAY = datetime.date(2026, 6, 15)


@pytest.fixture
def w():
    data = {
        "manager": make_member(roles=[Role.MANAGER]),
        "b1": make_member(board=True),
        "b2": make_member(board=True),
        "b3": make_member(board=True),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory()]),
        "vendor": Vendor.objects.create(name="Green Lawns (demo)"),
        "cat": ExpenseCategory.objects.create(code="5200", name="Landscaping"),
    }
    return data


def _budget(w, annual_cents, year=2026):
    budget = Budget.objects.create(fiscal_year=year)
    BudgetLine.objects.create(
        budget=budget, kind="expense", name="Landscaping", category=w["cat"],
        annual_cents=annual_cents,
    )  # fmt: skip
    Budget.objects.filter(pk=budget.pk).update(status="adopted", adopted_on=DAY)
    return budget


def _invoice(w, cents, number, *, day=DAY, file=True, submit=True, **kw):
    inv = services.create_invoice(
        vendor=w["vendor"],
        number=number,
        invoice_date=day,
        amount_cents=cents,
        category=w["cat"],
        actor=w["manager"],
        **kw,
    )
    if file:
        attach_sample_invoice(inv, w["manager"])
    if submit:
        inv = services.INVOICE.apply(inv, "submit", actor=w["manager"])
    inv.refresh_from_db()
    return inv


def _contract(w, *, cap=40000, total=100000, schedule="monthly", starts=datetime.date(2026, 1, 1)):
    contract = services.create_contract(
        vendor=w["vendor"], title="Mowing", category=w["cat"], schedule=schedule,
        amount_cap_cents=cap, total_cap_cents=total, starts_on=starts,
        citation="Board resolution 2026-02", actor=w["manager"],
    )  # fmt: skip
    return services.approve_contract(contract, note="Minutes of Jan 12", actor=w["b1"])


# --- The invoice file ---------------------------------------------------------------------


def test_approve_is_refused_without_the_invoice_file(w, client):
    inv = _invoice(w, 10000, "1", file=False)
    with pytest.raises(services.OperationsError, match="Attach the invoice file"):
        services.approve(inv, actor=w["b1"])
    client.force_login(w["b1"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert 'data-testid="approve-needs-file"' in page
    assert reverse("invoice_action", args=[inv.pk, "approve"]) not in page
    # The page's form cannot get round it either.
    client.post(reverse("invoice_action", args=[inv.pk, "approve"]), {"note": "ok"})
    inv.refresh_from_db()
    assert inv.state == "pending_approval"
    attach_sample_invoice(inv, w["manager"])
    assert services.approve(inv, actor=w["b1"]).state == "approved"


@override_settings(DOCUMENT_REQUIRE_CLEAN_SCAN=True)
def test_a_file_that_has_not_passed_the_scan_does_not_count(w):
    inv = _invoice(w, 10000, "1")  # unscanned in tests: not clean
    with pytest.raises(services.OperationsError, match="malware scan"):
        services.approve(inv, actor=w["b1"])


def test_batch_decisions_leave_out_invoices_without_a_file(w):
    bare = _invoice(w, 10000, "1", file=False)
    filed = _invoice(w, 10000, "2")
    items = {i.url: i for i in my_items.items_for(w["b1"]) if i.area == "Invoices"}
    assert items[reverse("invoice_detail", args=[bare.pk])].decision == ()
    assert "no invoice file" in items[reverse("invoice_detail", args=[bare.pk])].detail
    assert items[reverse("invoice_detail", args=[filed.pk])].decision == ("invoice", filed.pk)


# --- The budget line ----------------------------------------------------------------------


def test_budget_panel_shows_the_year_spent_this_invoice_and_left(w, client):
    _budget(w, 100000)
    earlier = _invoice(w, 30000, "1")
    services.approve(earlier, actor=w["b1"])  # approved, unpaid: counts as spent
    _invoice(w, 99999, "2", day=datetime.date(2025, 6, 1), submit=False)  # another year
    _invoice(w, 5000, "3", submit=False)  # a draft: not spent
    inv = _invoice(w, 20000, "4")
    view = spending.budget_view(inv)
    assert view["found"] and view["fiscal_year"] == 2026
    assert (view["budget_cents"], view["spent_cents"], view["this_cents"]) == (
        100000, 30000, 20000,
    )  # fmt: skip
    assert view["left_cents"] == 50000 and not view["over"]
    client.force_login(w["b2"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert 'data-testid="budget-panel"' in page and "$500.00" in page


def test_the_spent_so_far_note_wraps_inside_the_card(w, client):
    """Nightly walk 2026-12-17: the "from the books" note sat in a no-wrap figure cell
    and spilled out of the card."""
    from pathlib import Path

    _budget(w, 100000)
    inv = _invoice(w, 20000, "4")
    client.force_login(w["b2"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert '<span class="muted num-note">(from the books' in page
    css = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()
    assert ".num .num-note { display: block; white-space: normal; }" in css


def test_over_budget_needs_a_note_and_is_audited(w, client):
    _budget(w, 25000)
    inv = _invoice(w, 30000, "1")
    view = spending.approval_view(inv)
    assert view["budget"]["over"] and view["budget"]["over_by_cents"] == 5000
    with pytest.raises(services.OperationsError, match="Over budget"):
        services.approve(inv, actor=w["b1"])
    client.force_login(w["b1"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert 'data-testid="approval-warning"' in page
    # One note for Approve and Reject (0.68.0): the label says it is needed
    # either way, and the service refuses an approval without it.
    assert "Why you approve it anyway, or why you reject it" in page
    inv = services.approve(inv, note="Storm cleanup, board agreed", actor=w["b1"])
    assert inv.state == "approved"
    event = AuditEvent.objects.filter(action="invoice.approval_given").last()
    assert event.metadata["warnings"] == "over_budget"


def test_budget_follows_the_fiscal_year_start(w):
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 7
    profile.save()
    _budget(w, 50000, year=2025)  # FY2025: Jul 2025 - Jun 2026
    inv = _invoice(w, 1000, "1")
    assert spending.budget_view(inv)["fiscal_year"] == 2025
    later = _invoice(w, 1000, "2", day=datetime.date(2026, 7, 1))
    view = spending.budget_view(later)
    assert view["fiscal_year"] == 2026 and not view["found"] and not view["adopted"]


def test_no_budget_line_is_said_plainly(w, client):
    other = ExpenseCategory.objects.create(code="5900", name="Misc")
    _budget(w, 1000)
    inv = services.create_invoice(
        vendor=w["vendor"], number="9", invoice_date=DAY, amount_cents=5000, category=other,
        actor=w["manager"],
    )  # fmt: skip
    assert not spending.budget_view(inv)["found"]
    assert spending.approval_view(inv)["warnings"] == []
    client.force_login(w["b1"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert "No budget line is coded to Misc" in page


# --- Contracts ----------------------------------------------------------------------------


def test_contract_total_is_entered_approved_and_fixed(w):
    contract = _contract(w)
    assert contract.state == "active" and contract.total_cap_cents == 100000
    assert ContractApproval.objects.get(contract=contract).total_cap_cents == 100000
    with pytest.raises(IntegrityError), transaction.atomic():
        Contract.objects.filter(pk=contract.pk).update(total_cap_cents=900000)
    with pytest.raises(services.OperationsError, match="total cannot be less"):
        services.create_contract(
            vendor=w["vendor"], title="X", category=w["cat"], schedule="monthly",
            amount_cap_cents=50000, total_cap_cents=10000, starts_on=DAY, citation="R",
            actor=w["manager"],
        )  # fmt: skip


def test_contract_spend_warns_at_80_and_100_and_stops_preapproval(w, client):
    contract = _contract(w, cap=40000, total=100000)
    for n, month in (("1", 1), ("2", 2)):
        inv = _invoice(w, 40000, n, day=datetime.date(2026, month, 5), contract=contract)
        assert inv.state == "approved"  # pre-approved under the contract
    view = spending.contract_view(contract)
    assert (view["spent_cents"], view["percent"], view["level"]) == (80000, 80, "near")
    # The third would take it to $1,200 of $1,000: not pre-approved.
    third = _invoice(w, 40000, "3", day=datetime.date(2026, 3, 5), contract=contract)
    assert third.state == "pending_approval" and third.contract_period == ""
    check = spending.approval_view(third)
    assert check["contract"]["over"] and check["warning_keys"] == ["over_contract"]
    with pytest.raises(services.OperationsError, match="contract's total"):
        services.approve(third, actor=w["b2"])
    client.force_login(w["b2"])
    page = client.get(reverse("contract_detail", args=[contract.pk])).content.decode()
    assert 'data-testid="contract-spend"' in page and "80%" in page
    page = client.get(reverse("invoice_detail", args=[third.pk])).content.decode()
    assert 'data-testid="contract-panel"' in page and "Over the contract" in page
    # Exactly the total: allowed with no note, "reached".
    services.INVOICE.apply(third, "void", actor=w["manager"], note="Wrong amount")
    fourth = _invoice(w, 20000, "4", day=datetime.date(2026, 3, 6), contract=contract)
    assert fourth.state == "approved"
    assert spending.contract_view(contract)["level"] == "reached"
    titles = [i.title for i in spending.my_items(w["manager"], datetime.date(2026, 3, 10))]
    assert "Mowing: 100% of its total spent" in titles
    assert spending.my_items(w["owner"], datetime.date(2026, 3, 10)) == []
    assert spending.my_items(w["auditor"], datetime.date(2026, 3, 10)) == []


def test_contracts_without_a_total_track_spend_only(w):
    contract = _contract(w, total=None)
    _invoice(w, 30000, "1", day=datetime.date(2026, 1, 5), contract=contract)
    view = spending.contract_view(contract)
    assert view["spent_cents"] == 30000 and not view["has_total"] and view["level"] == ""


def test_missing_contract_invoice_is_a_my_item(w):
    contract = _contract(w, starts=datetime.date(2026, 1, 1))
    _invoice(w, 30000, "1", day=datetime.date(2026, 1, 31), contract=contract)
    # Monthly: 30 days + 15 grace = flagged from 45 days after the last invoice.
    assert spending.missing_invoices(datetime.date(2026, 3, 16)) == []
    rows = spending.missing_invoices(datetime.date(2026, 3, 17))
    assert [(c.pk, days) for c, _since, days in rows] == [(contract.pk, 45)]
    for who in ("manager", "b1"):
        titles = [i.title for i in spending.my_items(w[who], datetime.date(2026, 3, 17))]
        assert "No invoice from Green Lawns (demo) for Mowing in 45 days" in titles
    assert spending.my_items(w["owner"], datetime.date(2026, 3, 17)) == []
    # A void invoice does not count as received.
    late = _invoice(w, 30000, "2", day=datetime.date(2026, 3, 1), contract=contract)
    assert spending.missing_invoices(datetime.date(2026, 3, 17)) == []
    services.void_approved(late, note="Duplicate", actor=w["b2"])
    assert len(spending.missing_invoices(datetime.date(2026, 3, 17))) == 1
    # The grace is a rule.
    community.set_rule(
        key="contract.missing_invoice_grace_days", value="30", citation="Board policy 3",
        actor=SYSTEM,  # loosening needs a second board member (D168 addendum); trusted set-up
    )  # fmt: skip
    assert spending.missing_invoices(datetime.date(2026, 3, 17)) == []
    # An ended contract is not chased.
    services.end_contract(contract, ends_on=datetime.date(2026, 2, 28), actor=w["manager"])
    assert spending.missing_invoices(datetime.date(2026, 6, 1)) == []


# --- Work order estimates -----------------------------------------------------------------


def _work_order(w):
    return services.create_work_order(
        title="Fix the pond pump", vendor=w["vendor"], actor=w["manager"]
    )


def test_estimate_is_recorded_with_the_quote_and_approved_by_another_board_member(w):
    wo = _work_order(w)
    with pytest.raises(spending.SpendingError, match="quote"):
        spending.record_estimate(wo, amount_cents=50000, quote=None, actor=w["manager"])
    with pytest.raises(PermissionDenied):
        spending.record_estimate(wo, amount_cents=1, quote=sample_pdf(), actor=w["owner"])
    estimate = spending.record_estimate(
        wo, amount_cents=50000, quote=sample_pdf("quote.pdf"), actor=w["manager"]
    )
    assert spending.has_clean_quote(wo)
    # The manager never decides.
    with pytest.raises(PermissionDenied):
        spending.approve_estimate(estimate, actor=w["manager"])
    spending.approve_estimate(estimate, note="Fine", actor=w["b1"])
    assert spending.approved_estimate(wo) == estimate
    with pytest.raises(spending.SpendingError, match="already approved"):
        spending.approve_estimate(estimate, actor=w["b1"])
    assert AuditEvent.objects.filter(action="work_order.estimate_approved").exists()
    # Append-only.
    with pytest.raises(AppendOnlyError):
        WorkOrderEstimate.objects.filter(pk=estimate.pk).update(amount_cents=1)
    with pytest.raises(AppendOnlyError):
        WorkOrderEstimateApproval.objects.filter(estimate=estimate).delete()


def test_an_approved_estimate_keeps_the_work_with_its_vendor(w):
    wo = _work_order(w)
    other = services.save_vendor(name="Another Pump Co (demo)", actor=w["b1"])
    services.set_work_order_vendor(wo, other, actor=w["manager"])
    services.set_work_order_vendor(wo, w["vendor"], actor=w["manager"])
    estimate = spending.record_estimate(
        wo, amount_cents=50000, quote=sample_pdf(), actor=w["manager"]
    )
    spending.approve_estimate(estimate, actor=w["b1"])
    with pytest.raises(services.OperationsError, match="approved this vendor's estimate"):
        services.set_work_order_vendor(wo, other, actor=w["manager"])
    wo.refresh_from_db()
    assert wo.vendor == w["vendor"]
    services.set_work_order_vendor(wo, w["vendor"], actor=w["manager"])  # the same one is fine


def test_a_quote_needs_the_work_orders_vendor(w):
    wo = services.create_work_order(title="No vendor yet (test)", actor=w["manager"])
    with pytest.raises(spending.SpendingError, match="vendor first"):
        spending.record_estimate(wo, amount_cents=50000, quote=sample_pdf(), actor=w["manager"])


def test_a_quote_is_never_approved_for_another_vendor(w):
    wo = _work_order(w)
    other = services.save_vendor(name="Another Pump Co (demo)", actor=w["b1"])
    estimate = spending.record_estimate(
        wo, amount_cents=50000, quote=sample_pdf(), actor=w["manager"]
    )
    services.set_work_order_vendor(wo, other, actor=w["manager"])
    estimate.refresh_from_db()
    # Neither the page nor My items offers an Approve the service refuses.
    assert "vendor changed" in spending.estimate_block_reason(estimate, w["b1"])
    with pytest.raises(spending.SpendingError, match="vendor changed"):
        spending.approve_estimate(estimate, actor=w["b1"])
    assert spending.approved_estimate(wo) is None


def test_the_board_member_who_entered_an_estimate_does_not_approve_it(w, monkeypatch):
    before_0870(monkeypatch, "workorder.estimate")
    wo = _work_order(w)
    estimate = spending.record_estimate(wo, amount_cents=50000, quote=sample_pdf(), actor=w["b1"])
    assert spending.estimate_block_reason(estimate, w["b1"])
    with pytest.raises(spending.SpendingError, match="another board member"):
        spending.approve_estimate(estimate, actor=w["b1"])
    spending.approve_estimate(estimate, actor=w["b2"])


def test_a_conflicted_board_member_does_not_approve_the_estimate(w):
    from operations.onboarding_models import VendorConflict

    wo = _work_order(w)
    estimate = spending.record_estimate(
        wo, amount_cents=50000, quote=sample_pdf(), actor=w["manager"]
    )
    with system_access("test: the conflicted person"):
        person = Person.objects.get(user=w["b1"])
    VendorConflict.objects.create(vendor=w["vendor"], person=person, recorded_by=w["b2"])
    with pytest.raises(spending.SpendingError, match="conflict"):
        spending.approve_estimate(estimate, actor=w["b1"])
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    spending.approve_estimate(estimate, actor=w["b2"])


def test_a_revised_quote_needs_its_own_approval(w):
    wo = _work_order(w)
    first = spending.record_estimate(wo, amount_cents=50000, quote=sample_pdf(), actor=w["manager"])
    spending.approve_estimate(first, actor=w["b1"])
    second = spending.record_estimate(
        wo, amount_cents=70000, quote=sample_pdf("q2.pdf"), actor=w["manager"]
    )
    with pytest.raises(spending.SpendingError, match="newer estimate"):
        spending.approve_estimate(first, actor=w["b2"])
    view = spending.estimate_view(wo)
    assert view["estimate"] == first and view["pending"] == second


def test_invoice_over_the_estimate_by_more_than_the_rule_is_flagged(w, client):
    wo = _work_order(w)
    estimate = spending.record_estimate(
        wo, amount_cents=100000, quote=sample_pdf(), actor=w["manager"]
    )
    spending.approve_estimate(estimate, actor=w["b1"])
    within = _invoice(w, 110000, "1", work_order=wo)  # exactly 10% over: not flagged
    assert not spending.estimate_view(wo, within)["flagged"]
    services.INVOICE.apply(within, "void", actor=w["manager"], note="Re-entered")
    # The invoice needs its usual approvals (two at the rule's amount), each with a note.
    community.set_rule(
        key="invoice.dual_approval_cents", value="50000", citation="Board policy 1",
        actor=w["b1"],
    )  # fmt: skip
    over = _invoice(w, 110001, "2", work_order=wo)
    check = spending.approval_view(over)
    assert check["estimate"]["flagged"] and check["warning_keys"] == ["over_estimate"]
    with pytest.raises(services.OperationsError, match="approved estimate"):
        services.approve(over, actor=w["b2"])
    over = services.approve(over, note="Extra pipe needed", actor=w["b2"])
    assert over.state == "pending_approval"
    with pytest.raises(services.OperationsError, match="different board member"):
        services.approve(over, note="again", actor=w["b2"])
    assert services.approve(over, note="Agreed", actor=w["b3"]).state == "approved"
    client.force_login(w["b1"])
    page = client.get(reverse("work_order_detail", args=[wo.pk])).content.decode()
    assert 'data-testid="estimate-card"' in page and "10% over" in page
    # The percent is a rule.
    community.set_rule(
        key="workorder.estimate_over_percent", value="0", citation="Board policy 4",
        actor=w["b1"],
    )  # fmt: skip
    assert spending.estimate_view(wo)["flagged"]


def test_the_estimate_through_the_pages_and_who_sees_the_quote(w, client):
    wo = _work_order(w)
    client.force_login(w["manager"])
    client.post(
        reverse("work_order_action", args=[wo.pk, "estimate"]),
        {"amount_cents": "750.00", "quote": sample_pdf("quote.pdf"), "note": "Pump"},
    )
    estimate = WorkOrderEstimate.objects.get(work_order=wo)
    assert estimate.amount_cents == 75000
    page = client.get(reverse("work_order_detail", args=[wo.pk])).content.decode()
    assert "Approve the estimate" not in page  # the manager never decides
    quote = spending._quote_files(wo).get()
    file_url = reverse("work_order_file", args=[wo.pk, quote.pk])
    assert client.get(file_url).status_code == 200
    client.post(
        reverse("work_order_action", args=[wo.pk, "approve_estimate"]),
        {"estimate": estimate.pk},
    )
    assert not WorkOrderEstimateApproval.objects.exists()
    client.force_login(w["b2"])
    page = client.get(reverse("work_order_detail", args=[wo.pk])).content.decode()
    assert "Approve the estimate" in page
    client.post(
        reverse("work_order_action", args=[wo.pk, "approve_estimate"]),
        {"estimate": estimate.pk, "note": "OK"},
    )
    assert WorkOrderEstimateApproval.objects.get().approver == w["b2"]
    client.force_login(w["auditor"])
    assert client.get(file_url).status_code == 200
    client.force_login(w["owner"])
    assert client.get(file_url).status_code in (403, 404)
    assert client.get(reverse("work_order_detail", args=[wo.pk])).status_code in (403, 404)
    client.post(
        reverse("work_order_action", args=[wo.pk, "estimate"]),
        {"amount_cents": "1.00", "quote": sample_pdf()},
    )
    assert WorkOrderEstimate.objects.count() == 1


def test_the_contract_form_takes_a_total(w, client):
    client.force_login(w["manager"])
    client.post(
        reverse("contracts"),
        {
            "vendor": w["vendor"].pk, "title": "Pond care", "category": w["cat"].pk,
            "schedule": "monthly", "amount_cap_cents": "300.00", "total_cap_cents": "3,600.00",
            "starts_on": "2026-01-01", "citation": "Minutes 2026-01",
        },
    )  # fmt: skip
    assert Contract.objects.get(title="Pond care").total_cap_cents == 360000


# --- WD-BOARD-032 / WP-BOARD-017 (0.68.0): one approval box -----------------------------------


def test_approval_box_confirms_amount_and_vendor_and_saves_the_fund_with_approve(w, client):
    inv = _invoice(w, 18000, "B-32")
    client.force_login(w["b1"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    box = page.split('data-testid="invoice-approval"')[1].split("</section>")[0]
    assert "$180.00" in box and "Green Lawns (demo)" in box
    assert 'data-testid="approve-books"' in box  # fund and period saved with Approve
    assert reverse("invoice_action", args=[inv.pk, "approve"]) in box
    assert reverse("invoice_action", args=[inv.pk, "reject"]) in box
    assert "Save fund and period" not in page  # no separate save beside Approve
    assert page.index("Invoice file") < page.index('data-testid="invoice-approval"')
    response = client.post(
        reverse("invoice_action", args=[inv.pk, "approve"]),
        {"note": "", "fund": "reserve", "covers_from": "", "covers_months": ""},
    )
    assert response.status_code == 302
    inv.refresh_from_db()
    assert inv.fund == "reserve"
    assert inv.approvals.filter(approver=w["b1"]).exists()
    assert AuditEvent.objects.filter(action="invoice.books_details_set").exists()


def test_a_refused_approval_saves_no_fund_change(w, client):
    """The two-person and entrant rules stay: the manager who entered it
    cannot approve, and a refused Approve leaves the fund as it was."""
    inv = _invoice(w, 18000, "B-33")
    client.force_login(w["manager"])
    client.post(
        reverse("invoice_action", args=[inv.pk, "approve"]),
        {"fund": "reserve", "covers_from": "", "covers_months": ""},
    )
    inv.refresh_from_db()
    assert inv.fund == "operating" and not inv.approvals.exists()
    # An owner is refused before anything is saved.
    client.force_login(w["owner"])
    client.post(
        reverse("invoice_action", args=[inv.pk, "approve"]),
        {"fund": "reserve", "covers_from": "", "covers_months": ""},
    )
    inv.refresh_from_db()
    assert inv.fund == "operating" and not inv.approvals.exists()


def test_reject_from_the_box_still_needs_a_reason(w, client):
    inv = _invoice(w, 18000, "B-34")
    client.force_login(w["b1"])
    client.post(reverse("invoice_action", args=[inv.pk, "reject"]), {"note": ""})
    inv.refresh_from_db()
    assert inv.state == "pending_approval"


def _my_titles(user):
    from core.my_items import items_for

    return [i.title for i in items_for(user)]


def test_a_waiting_estimate_reaches_the_board_in_my_items(w, monkeypatch):
    """2026-12-12 sweep (owner report on write-offs): an estimate waiting for a
    board member's approval was shown only on the work order."""
    before_0870(monkeypatch, "workorder.estimate")
    wo = _work_order(w)
    entered = spending.record_estimate(wo, amount_cents=50000, quote=sample_pdf(), actor=w["b1"])
    title = f"Approve an estimate of $500.00: {wo}"
    assert title not in _my_titles(w["b1"])  # entered it
    for member in ("b2", "b3"):
        assert title in _my_titles(w[member])
    for other in ("manager", "auditor", "owner"):
        assert title not in _my_titles(w[other])
    spending.approve_estimate(entered, actor=w["b2"])
    assert all(title not in _my_titles(w[m]) for m in ("b1", "b2", "b3"))
    # A revised quote waits again; a closed work order does not.
    spending.record_estimate(wo, amount_cents=70000, quote=sample_pdf("q2.pdf"), actor=w["manager"])
    assert f"Approve an estimate of $700.00: {wo}" in _my_titles(w["b1"])
    WorkOrder.objects.filter(pk=wo.pk).update(state="cancelled")
    assert f"Approve an estimate of $700.00: {wo}" not in _my_titles(w["b1"])


def test_the_entrant_of_an_estimate_sees_waiting_not_a_button(w, client, monkeypatch):
    """Owner report 2026-12-12: "Waiting for another board member" instead
    of an Approve button the service refuses; setup mode still allows it."""
    before_0870(monkeypatch, "workorder.estimate")
    from unittest import mock

    from core import setup_mode

    wo = _work_order(w)
    estimate = spending.record_estimate(wo, amount_cents=50000, quote=sample_pdf(), actor=w["b1"])
    assert spending.estimate_block_reason(estimate, w["b1"]).startswith(
        "Waiting for another board member"
    )
    client.force_login(w["b1"])
    page = client.get(reverse("work_order_detail", args=[wo.pk])).content.decode()
    assert "Waiting for another board member" in page
    assert "approve_estimate" not in page
    with mock.patch.object(setup_mode, "on", return_value=True):
        assert spending.estimate_block_reason(estimate, w["b1"]) is None


def test_a_quote_entered_for_the_vendor_shown_is_not_put_on_another(w, client):
    """0.169 review SIR-6258: the vendor changed while the quote was being filled in."""
    wo = _work_order(w)
    client.force_login(w["manager"])
    page = client.get(reverse("work_order_detail", args=[wo.pk])).content.decode()
    assert f'name="vendor_id" value="{w["vendor"].pk}"' in page
    other = services.save_vendor(name="Another Pump Co (demo)", actor=w["b1"])
    services.set_work_order_vendor(wo, other, actor=w["manager"])
    url = reverse("work_order_action", args=[wo.pk, "estimate"])
    sent = {"amount_cents": "500.00", "quote": sample_pdf(), "vendor_id": w["vendor"].pk}
    response = client.post(url, sent, follow=True)
    assert "vendor changed while you filled this in" in response.content.decode()
    assert not WorkOrderEstimate.objects.filter(work_order=wo).exists()
    # Nor on one chosen while the page showed none (SIR-506).
    response = client.post(url, {**sent, "quote": sample_pdf(), "vendor_id": ""}, follow=True)
    assert "vendor changed while you filled this in" in response.content.decode()
    assert not WorkOrderEstimate.objects.filter(work_order=wo).exists()
    client.post(url, {**sent, "quote": sample_pdf(), "vendor_id": other.pk})
    assert WorkOrderEstimate.objects.get(work_order=wo).vendor_id == other.pk


# A vendor's first bill needs a second person (D-SIMPLER, owner 2026-12-25). One board member
# may add a vendor and approve a work-order estimate alone since then, so the first bill is
# where somebody else always looks: whatever its amount, whatever Approval rules says, and
# also through a contract.


@pytest.fixture
def one_approves():
    ar._record("invoice.approve", ar.APPROVERS, ar.ONE, actor=None, how="test")


def _first(w, number, *, by="b1", vendor=None, cents=4000, **kw):
    inv = services.create_invoice(
        vendor=vendor or w["vendor"],
        number=number,
        invoice_date=DAY,
        amount_cents=cents,
        category=w["cat"],
        actor=w[by],
        **kw,
    )
    attach_sample_invoice(inv, w[by])
    inv = services.INVOICE.apply(inv, "submit", actor=w[by])
    inv.refresh_from_db()
    return inv


@pytest.mark.usefixtures("one_approves")
def test_the_first_bill_needs_somebody_else_and_the_next_does_not(w):
    first = _first(w, "A-1")
    assert services.first_bill(first)
    with pytest.raises(services.OperationsError, match="first bill from this vendor"):
        services.approve(first, actor=w["b1"])
    first.refresh_from_db()
    assert first.state == "pending_approval"
    # A second bill waiting beside it changes nothing.
    second = _first(w, "A-2")
    assert services.first_bill(second) and services.first_bill(first)
    assert services.approve(first, actor=w["b2"]).state == "approved"
    assert not services.first_bill(second)
    assert services.approve(second, actor=w["b1"]).state == "approved"
    # Another vendor starts again.
    other = Vendor.objects.create(name="Pond Pros (demo)")
    assert services.first_bill(_first(w, "P-1", vendor=other))


@pytest.mark.usefixtures("one_approves")
def test_a_rejected_first_bill_does_not_count(w):
    first = _first(w, "A-1")
    services.reject(first, note="Wrong amount", actor=w["b2"])
    again = _first(w, "A-1b")
    assert services.first_bill(again)
    with pytest.raises(services.OperationsError, match="first bill"):
        services.approve(again, actor=w["b1"])


@pytest.mark.usefixtures("one_approves")
def test_a_first_bill_one_member_approved_and_another_rejected_does_not_count(w):
    ar._record("invoice.approve", ar.APPROVERS_OVER, ar.TWO, actor=None, how="test")
    first = _first(w, "A-1", by="manager", cents=300_000)
    services.approve(first, actor=w["b2"])
    services.reject(first, note="Never came", actor=w["b1"])
    assert services.first_bill(_first(w, "A-2"))


@pytest.mark.usefixtures("one_approves")
def test_waiting_days_never_finish_a_first_bill(w):
    from core.tests.test_approval_rules import fresh

    ar._record("invoice.approve", ar.APPROVERS, ar.OTHER, actor=None, how="test")
    ar._record("invoice.approve", ar.ESCALATE, 3, actor=None, how="test")
    long_ago = timezone.now() - datetime.timedelta(days=10)
    first = _first(w, "A-1")
    type(first).objects.filter(pk=first.pk).update(created_at=long_ago)
    first.refresh_from_db()
    assert not services.may_approve_own(w["b1"], first)
    with pytest.raises(services.OperationsError):
        services.approve(first, actor=w["b1"], request=fresh(w["b1"]))
    services.approve(first, actor=w["b2"])
    second = _first(w, "A-2")  # not the first: the days apply as before
    type(second).objects.filter(pk=second.pk).update(created_at=long_ago)
    second.refresh_from_db()
    assert services.approve(second, actor=w["b1"], request=fresh(w["b1"])).state == "approved"


@pytest.mark.usefixtures("one_approves")
def test_a_contract_its_only_approver_bills_under_does_not_stand_in(w):
    contract = services.create_contract(
        vendor=w["vendor"],
        title="Mowing",
        category=w["cat"],
        schedule="monthly",
        amount_cap_cents=40000,
        total_cap_cents=100000,
        starts_on=datetime.date(2026, 1, 1),
        citation="Board resolution 2026-02",
        actor=w["b1"],
    )
    contract = services.approve_contract(contract, note="Minutes", actor=w["b2"])
    assert _first(w, "C-1", by="b2", contract=contract).state == "pending_approval"


@pytest.mark.usefixtures("one_approves")
@pytest.mark.parametrize("approver", ["b1", "b2"])
def test_a_contract_one_person_made_does_not_stand_in_for_the_second(w, approver):
    ar._record("contract.approve", ar.APPROVERS, ar.ONE, actor=None, how="test")
    contract = services.create_contract(
        vendor=w["vendor"],
        title="Mowing",
        category=w["cat"],
        schedule="monthly",
        amount_cap_cents=40000,
        total_cap_cents=100000,
        starts_on=datetime.date(2026, 1, 1),
        citation="Board resolution 2026-02",
        actor=w["b1"],
    )
    contract = services.approve_contract(contract, note="Minutes", actor=w[approver])
    bill = _first(w, "C-1", contract=contract)
    # Entered and approved by one person: the bill waits. Approved by another: as before.
    assert bill.state == ("pending_approval" if approver == "b1" else "approved")


@pytest.mark.usefixtures("one_approves")
def test_the_page_says_why_and_offers_no_dead_end(client, w):
    bill = _first(w, "A-1")
    url = reverse("invoice_detail", args=[bill.pk])
    client.force_login(w["b1"])
    page = client.get(url).content.decode()
    assert 'data-testid="first-bill"' in page and "first bill from this vendor" in page
    assert reverse("invoice_action", args=[bill.pk, "approve"]) not in page
    client.force_login(w["b2"])
    page = client.get(url).content.decode()
    assert reverse("invoice_action", args=[bill.pk, "approve"]) in page


@pytest.mark.usefixtures("one_approves")
def test_the_only_board_member_is_not_stuck(w):
    """A board of one still finishes it; setup mode alone does not (D-OWN-BILL)."""
    from core import setup_mode
    from core.tests.test_approval_rules import fresh

    setup_mode.start()
    bill = _first(w, "A-1")
    with pytest.raises(services.OperationsError, match="first bill from this vendor"):
        services.approve(bill, actor=w["b1"], request=fresh(w["b1"]))
    with system_access("test"):
        BoardSeat.objects.exclude(person__user=w["b1"]).update(
            ended_on=timezone.localdate() - datetime.timedelta(days=1), end_reason="resigned"
        )
    assert services.approve(bill, actor=w["b1"], request=fresh(w["b1"])).state == "approved"
