"""Routine bills (D-ROUTINE-BILLS): approved by the board's list only when inside all of
it; every reason a person must look sends the bill to the board."""

from __future__ import annotations

import datetime

import pytest

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from documents.attachments import attach
from ledger.models import Budget, BudgetLine, BudgetStatus
from operations import bills, routine_bills, services, standing, vendor_onboarding
from operations.demo_files import attach_sample_invoice, text_pdf
from operations.models import Contract, ExpenseCategory, Invoice, RoutineBillApproval, Vendor

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
DAY = datetime.date(2026, 6, 10)


@pytest.fixture
def w():
    cat = ExpenseCategory.objects.create(code="5200", name="Landscaping")
    budget = Budget.objects.create(fiscal_year=2026)
    BudgetLine.objects.create(
        budget=budget, kind="expense", name="Mowing", annual_cents=1_200_000, category=cat
    )
    Budget.objects.filter(pk=budget.pk).update(status=BudgetStatus.ADOPTED)
    out = {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "vendor": Vendor.objects.create(name="Pretend Lawns LLC (test)"),
        "cat": cat,
    }
    row = standing.propose(
        "bills_routine",
        limits={"expected_cents": 50_000, "tolerance_percent": 10, "year_cents": 150_000},
        category_id=cat.pk,
        vendor=out["vendor"],
        actor=out["board"],
    )
    standing.approve(row.pk, actor=out["board2"])
    out["row"] = row
    return out


def submit(w, *, number="PL-1", cents=52_000, day=DAY, file=True, by=None, **over):
    invoice = services.create_invoice(
        vendor=over.pop("vendor", w["vendor"]),
        number=number,
        invoice_date=day,
        amount_cents=cents,
        category=over.pop("category", w["cat"]),
        actor=over.pop("actor", w["manager"]),
        **over,
    )
    if file:
        attach(invoice, text_pdf("bill.pdf", [f"Invoice {number}"]), actor=w["manager"])
    services.INVOICE.apply(invoice, "submit", actor=by or w["manager"])
    invoice.refresh_from_db()
    return invoice


def test_a_bill_inside_the_boards_list_is_approved(w, client):
    invoice = submit(w)
    assert invoice.state == "approved" and invoice.required_approvals == 0
    assert RoutineBillApproval.objects.get().approval == w["row"]
    event = AuditEvent.objects.get(action="invoice.routine_approved")
    assert event.actor is None and event.metadata["approval_id"] == w["row"].pk
    assert not invoice.payments.exists()  # a person still pays it
    client.force_login(w["board"])
    page = client.get(f"/finance/invoices/{invoice.pk}/").content.decode()
    assert "under the board's" in page
    assert invoice.number in routine_bills.recent()[0][1]


@pytest.mark.parametrize("cents", [45_000, 50_000, 55_000])
def test_the_edges_of_the_tolerance_are_inside(w, cents):
    assert submit(w, cents=cents).state == "approved"


def held(w, words, client=None, **over):
    invoice = submit(w, **over)
    assert invoice.state == "pending_approval"
    assert words in routine_bills.shown(invoice)["why"]
    return invoice


@pytest.mark.parametrize("cents", [44_999, 55_001])
def test_outside_the_tolerance_a_person_approves(w, cents, client):
    invoice = held(w, "is expected, from $450.00 to $550.00", cents=cents)
    client.force_login(w["board"])
    page = client.get(f"/finance/invoices/{invoice.pk}/").content.decode()
    assert "this one needs a person" in page
    services.approve(invoice, actor=w["board"])
    invoice.refresh_from_db()
    assert invoice.state == "approved" and not RoutineBillApproval.objects.exists()


def test_a_tolerance_set_lower_counts(w):
    # Neither office is held here, so any board member may set it.
    standing.set_tolerances(w["row"].pk, {"tolerance_percent": 2}, actor=w["board"])
    held(w, "from $490.00 to $510.00")


def test_the_years_limit_counts_every_bill_of_the_vendor(w):
    for n, month in enumerate((4, 5), start=1):
        bill = submit(w, number=f"PL-{n}", day=DAY.replace(month=month))
        assert bill.state == "approved", routine_bills.shown(bill)
    held(w, "over the year's limit of $1,500.00", number="PL-3")
    # The year before doesn't count.
    old = Invoice.objects.get(number="PL-1")
    Invoice.objects.filter(pk=old.pk).update(invoice_date=datetime.date(2025, 12, 31))
    last = submit(w, number="PL-4", cents=48_000)
    assert last.state == "approved", routine_bills.shown(last)


def test_prices_creeping_up_reach_a_person(w):
    """The expected amount never moves by itself."""
    standing.stop(w["row"].pk, actor=w["board"])
    row = standing.propose(
        "bills_routine",
        limits={"expected_cents": 50_000, "tolerance_percent": 10, "year_cents": 900_000},
        category_id=w["cat"].pk,
        vendor=w["vendor"],
        actor=w["board"],
    )
    standing.approve(row.pk, actor=w["board2"])
    for n, cents in enumerate((49_000, 50_100, 50_200, 50_300)):
        assert submit(w, number=f"PL-{n}", cents=cents).state == "approved"
    fifth = held(w, "the last 3 bills were above $500.00 too", number="PL-5", cents=50_400)
    services.approve(fifth, actor=w["board"])
    # A person looked, so the count starts again; a bill at the expected amount does that too.
    assert submit(w, number="PL-6", cents=50_500).state == "approved"


def test_another_line_fund_or_date_needs_a_person(w):
    other = ExpenseCategory.objects.create(code="5300", name="Snow")
    held(w, "another expense line", category=other)
    held(w, "another expense line", number="PL-2", fund="reserve", cents=51_000)
    held(w, "date is unusual", number="PL-3", cents=50_500, day=datetime.date(2026, 1, 5))
    held(w, "date is unusual", number="PL-4", cents=49_500, day=datetime.date(2026, 7, 5))


def test_no_file_needs_a_person(w):
    held(w, "no checked file", file=False)


def test_a_possible_duplicate_needs_a_person(w):
    assert submit(w).state == "approved"
    held(w, "duplicate", number="PL-2", day=DAY - datetime.timedelta(days=5))


def test_over_the_budget_or_with_no_budget_needs_a_person(w):
    BudgetLine.objects.update(annual_cents=40_000)
    held(w, "warning")
    BudgetLine.objects.update(category=None)
    held(w, "no adopted budget", number="PL-2", cents=47_000)


def test_a_vendor_changed_lately_or_a_warning_at_entry_needs_a_person(w, monkeypatch):
    services.save_vendor(
        vendor=w["vendor"],
        name=w["vendor"].name,
        email="new@lawns.example",
        actor=w["manager"],
    )
    held(w, "record was changed")
    monkeypatch.setattr(bills, "_vendor_changed", lambda vendor: [])
    invoice = services.create_invoice(
        vendor=w["vendor"],
        number="PL-9",
        invoice_date=DAY,
        amount_cents=47_000,
        category=w["cat"],
        actor=w["manager"],
    )
    attach_sample_invoice(invoice, actor=w["manager"])
    bills.note_warnings(invoice, {"duplicate"}, actor=w["manager"])
    services.INVOICE.apply(invoice, "submit", actor=w["manager"])
    invoice.refresh_from_db()
    assert invoice.state == "pending_approval"


def test_an_inactive_vendor_or_a_bill_under_a_contract_needs_a_person(w):
    contract = Contract.objects.create(
        vendor=w["vendor"],
        title="Mowing",
        category=w["cat"],
        amount_cap_cents=10_000,
        schedule="monthly",
        starts_on=datetime.date(2026, 1, 1),
        state="active",
        entered_by=w["manager"],
    )
    held(w, "under a contract", contract=contract)
    Vendor.objects.filter(pk=w["vendor"].pk).update(active=False)
    held(w, "isn't active", number="PL-2")


@pytest.mark.parametrize("who", ["board", "board2"])
def test_a_conflict_of_interest_of_whoever_set_it_up_needs_a_person(w, monkeypatch, who):
    named = w[who].pk
    monkeypatch.setattr(
        vendor_onboarding, "person_conflicted", lambda user, vendor_id: user.pk == named
    )
    held(w, "conflict of interest")


def alone(w):
    """The list set up by one member, as in setup mode."""
    standing.stop(w["row"].pk, actor=w["board"])
    row = standing.StandingApproval.objects.create(
        kind="bills_routine",
        vendor=w["vendor"],
        category=w["cat"],
        limits=w["row"].limits,
        proposed_by=w["board"],
    )
    row.steps.create(step="approved", how="alone", by=w["board"])


def test_a_list_one_member_set_never_approves_that_members_own_bill(w, monkeypatch):
    """Segregation of duties (owner 2026-12-24), as when approving by hand."""
    alone(w)
    held(w, "more approvals", actor=w["board"])
    held(w, "more approvals", number="PL-4", cents=50_100, by=w["board"])  # they only submit it
    assert submit(w, number="PL-2", cents=51_000).state == "approved"  # the manager's
    # The only board member could approve it alone by hand too.
    monkeypatch.setattr(services, "may_approve_own", lambda user, invoice: True)
    assert submit(w, number="PL-3", cents=50_500, actor=w["board"]).state == "approved"


def test_two_people_still_count_after_a_limit_was_lowered(w, monkeypatch):
    standing.propose(
        "bills_routine",
        limits={**w["row"].limits, "year_cents": 140_000},
        category_id=w["cat"].pk,
        vendor=w["vendor"],
        actor=w["board"],
    )
    monkeypatch.setattr(services, "_approvals_by_rule", lambda invoice: 2)
    assert submit(w).state == "approved"
    held(w, "more approvals", number="PL-2", cents=50_500, actor=w["board"])


def test_an_amount_not_read_on_the_bill_needs_a_person(w, monkeypatch):
    view = {"bill": None, "amount_differs": True, "notes": []}
    monkeypatch.setattr(bills, "bill_view", lambda invoice: view)
    held(w, "isn't the one read")


def test_it_never_carries_more_approvals_than_the_board_gave(w, monkeypatch):
    monkeypatch.setattr(services, "_approvals_by_rule", lambda invoice: 3)
    held(w, "more approvals")


def test_off_or_another_vendor_changes_nothing(w):
    other = Vendor.objects.create(name="Pretend Snow (test)")
    invoice = submit(w, vendor=other)
    assert invoice.state == "pending_approval" and routine_bills.shown(invoice) is None
    standing.stop(w["row"].pk, actor=w["board"])
    assert submit(w).state == "pending_approval"
