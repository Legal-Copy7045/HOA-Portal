"""The approver changes an invoice's expense line (D-EXPENSE-LINE), and nobody approves a
bill they entered, sent in or submitted (owner 2026-12-24)."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import my_items
from operations import expense_lines, services, standing, vendor_onboarding
from operations.demo_files import attach_sample_invoice
from operations.models import BillReading, ExpenseCategory, ExpenseLineChange, Invoice, Vendor
from operations.services import OperationsError

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
DAY = datetime.date(2026, 6, 10)


@pytest.fixture
def w():
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
        "vendor": Vendor.objects.create(name="Pretend Lawns LLC (test)"),
        "cat": ExpenseCategory.objects.create(code="5200", name="Landscaping"),
        "snow": ExpenseCategory.objects.create(code="5300", name="Snow"),
    }


def bill(w, *, entered="manager", submitted="manager", cents=52_000):
    invoice = services.create_invoice(
        vendor=w["vendor"],
        number="PL-1",
        invoice_date=DAY,
        amount_cents=cents,
        category=w["cat"],
        actor=w[entered],
    )
    attach_sample_invoice(invoice, actor=w["manager"])
    services.INVOICE.apply(invoice, "submit", actor=w[submitted])
    invoice.refresh_from_db()
    return invoice


def test_the_approver_moves_it_to_another_line_and_then_approves(w, client):
    invoice = bill(w)
    client.force_login(w["board"])
    url = f"/finance/invoices/{invoice.pk}/"
    assert 'data-testid="invoice-line"' in client.get(url).content.decode()
    client.post(f"{url}do/line/", {"category": w["snow"].pk})
    invoice.refresh_from_db()
    assert invoice.category == w["snow"] and invoice.state == "pending_approval"
    (change,) = expense_lines.changes(invoice=invoice)
    assert (change.was, change.now, change.changed_by) == (w["cat"], w["snow"], w["board"])
    event = AuditEvent.objects.get(action="expense_line.changed")
    assert event.metadata == {"from_id": w["cat"].pk, "to_id": w["snow"].pk}
    assert "moved it from" in client.get(url).content.decode()
    # An approval is for the line it saw: a page from before the change is refused.
    client.post(f"{url}do/approve/", {"line_seen": w["cat"].pk})
    invoice.refresh_from_db()
    assert invoice.state == "pending_approval"
    client.post(f"{url}do/approve/", {"line_seen": w["snow"].pk})
    invoice.refresh_from_db()
    assert invoice.state == "approved"


def test_who_may_not_change_it(w):
    invoice = bill(w, entered="board")
    with pytest.raises(OperationsError, match=r"You (entered|submitted) this"):
        services.change_expense_line(invoice, w["snow"].pk, actor=w["board"])
    for who in ("manager", "owner"):
        with pytest.raises(PermissionDenied):
            services.change_expense_line(invoice, w["snow"].pk, actor=w[who])
    assert not ExpenseLineChange.objects.exists()


def test_not_a_wrong_line_nor_after_an_approval(w, monkeypatch):
    monkeypatch.setattr(services, "_approvals_by_rule", lambda invoice: 2)
    invoice = bill(w)
    closed = ExpenseCategory.objects.create(code="5999", name="Old", active=False)
    for pk in (closed.pk, None, w["cat"].pk):
        with pytest.raises(OperationsError):
            services.change_expense_line(invoice, pk, actor=w["board"])
    services.approve(invoice, actor=w["board"])
    with pytest.raises(OperationsError, match="already approved"):
        services.change_expense_line(invoice, w["snow"].pk, actor=w["board2"])


def test_the_record_of_a_change_stays(w):
    services.change_expense_line(bill(w), w["snow"].pk, actor=w["board"])
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("DELETE FROM operations_expenselinechange")


@pytest.mark.parametrize(("entered", "submitted"), [("board", "manager"), ("manager", "board")])
def test_nobody_approves_a_bill_they_entered_or_submitted(w, client, entered, submitted):
    invoice = bill(w, entered=entered, submitted=submitted)
    with pytest.raises(OperationsError, match=r"You (entered|submitted) this"):
        services.approve(invoice, actor=w["board"])
    client.force_login(w["board"])
    page = client.get(f"/finance/invoices/{invoice.pk}/").content.decode()
    assert 'data-testid="invoice-approval"' not in page
    services.approve(invoice, actor=w["board2"])
    invoice.refresh_from_db()
    assert invoice.state == "approved"


def test_an_interest_in_the_vendor_bars_approving_moving_and_tolerances(w, monkeypatch):
    invoice = bill(w)
    row = standing.propose(
        "bills_routine",
        limits={"expected_cents": 50_000, "tolerance_percent": 10, "year_cents": 150_000},
        category_id=w["cat"].pk,
        vendor=w["vendor"],
        actor=w["board2"],
    )
    standing.approve(row.pk, actor=w["board"])
    named = w["board"].person.pk
    monkeypatch.setattr(vendor_onboarding, "conflicted_person_ids", lambda *a, **k: {named})
    monkeypatch.setattr(
        vendor_onboarding, "person_conflicted", lambda user, vendor_id: user == w["board"]
    )
    with pytest.raises(OperationsError):
        services.approve(invoice, actor=w["board"])
    with pytest.raises(OperationsError):
        services.change_expense_line(invoice, w["snow"].pk, actor=w["board"])
    with pytest.raises(standing.StandingError):
        standing.set_tolerances(row.pk, {"tolerance_percent": 1}, actor=w["board"])


def test_whoever_sent_the_bill_in_never_approves_it(w, client):
    """One uploads or forwards the bill, another confirms and submits it."""
    invoice = bill(w)
    BillReading.objects.create(state="read", invoice=invoice, created_by=w["board"])
    with pytest.raises(OperationsError, match="You sent in the bill for this invoice"):
        services.approve(invoice, actor=w["board"])
    with pytest.raises(OperationsError, match="You sent in"):
        services.change_expense_line(invoice, w["snow"].pk, actor=w["board"])
    assert not [i for i in my_items.items_for(w["board"]) if i.area == "Invoices"]
    assert [i for i in my_items.items_for(w["board2"]) if i.area == "Invoices"]


def test_my_items_asks_no_submitter(w):
    bill(w, submitted="board")
    assert not [i for i in my_items.items_for(w["board"]) if i.area == "Invoices"]
    assert [i for i in my_items.items_for(w["board2"]) if i.area == "Invoices"]


def test_submitting_never_leaves_too_few_to_approve(w):
    """Two approvals and two board members: the one who submits would be missing."""
    with pytest.raises(OperationsError, match="ask the person who entered it to submit it"):
        bill(w, submitted="board", cents=900_000)
    invoice = Invoice.objects.get()
    assert invoice.state == "draft"
    services.INVOICE.apply(invoice, "submit", actor=w["manager"])
    invoice.refresh_from_db()
    assert invoice.state == "pending_approval"


def test_the_boards_narrowing_covers_the_line_too(w, monkeypatch):
    invoice = bill(w)
    seen = []
    real = services.require
    monkeypatch.setattr(
        services, "require", lambda *a, **k: (seen.append((a[1], k.get("second"))), real(*a, **k))
    )
    services.change_expense_line(invoice, w["snow"].pk, actor=w["board"])
    assert ("invoice.approve", False) in seen
