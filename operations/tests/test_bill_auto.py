"""Clear bills entered and submitted by the portal (D-BILL-AUTO): only when nothing about
one needs a person, and never approved by whoever uploaded it. Made-up bills; the AI's
answers are fakes."""

from __future__ import annotations

import datetime

import pytest

from audit.models import AuditEvent
from documents.models import ScanResult
from operations import bill_auto, bills, services, standing, vendor_onboarding
from operations.models import Contract, Invoice, InvoiceApproval, Vendor
from operations.tests.test_bills import (  # noqa: F401
    ADDRESS,
    DAY,
    LAWNS,
    _invoice,
    answer,
    bill_pdf,
    reader,
    w,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


@pytest.fixture
def on(w, reader):  # noqa: F811
    """The automation on, and one approved bill of the vendor before this one."""
    row = standing.propose("bills_enter", limits={"over_percent": 25}, actor=w["board"])
    standing.approve(row.pk, actor=w["board2"])
    earlier(w)
    return w


def earlier(w, number="PL-150", cents=120_000, **kw):  # noqa: F811
    invoice = _invoice(w, number, cents, **kw)
    InvoiceApproval.objects.create(
        invoice=invoice, approver=w["board2"], decision="approve", amount_cents=cents
    )
    Invoice.objects.filter(pk=invoice.pk).update(state="approved")
    return invoice


def upload(w, **kw):  # noqa: F811
    return bills.upload(bill_pdf(), actor=w["manager"], **kw)


def test_a_clear_bill_is_entered_and_waits_for_approval(on, client):
    reading = upload(on)
    invoice = reading.invoice
    assert reading.held == "" and invoice.state == "pending_approval"
    assert (invoice.vendor, invoice.number, invoice.amount_cents) == (
        on["vendor"],
        "PL-207",
        125_000,
    )
    assert (invoice.category, invoice.fund, invoice.invoice_date) == (on["cat"], "operating", DAY)
    assert invoice.entered_by == on["manager"] and reading.confirmed_by is None
    assert not invoice.approvals.exists()
    assert AuditEvent.objects.get(action="invoice.bill_confirmed").actor is None
    client.force_login(on["board"])
    page = client.get(f"/finance/invoices/{invoice.pk}/").content.decode()
    assert "The portal entered and submitted this bill" in page
    assert "PL-207" in bill_auto.recent()[0][1]


def test_whoever_uploaded_it_never_approves_it(on):
    invoice = bills.upload(bill_pdf(), actor=on["board"]).invoice
    with pytest.raises(services.OperationsError):
        services.approve(invoice, actor=on["board"])
    services.approve(invoice, actor=on["board2"])


def test_off_nothing_is_entered(w, reader):  # noqa: F811
    earlier(w)
    reading = upload(w)
    assert reading.invoice is None and reading.held == ""


def held(on, words):
    reading = upload(on)
    assert reading.invoice is None and words in reading.held
    assert bills.open_bills().filter(pk=reading.pk).exists()
    return reading


@pytest.mark.parametrize(
    ("over", "words"),
    [
        ({"vendor_name": "Pretend Roofers Inc (test)", "pay_to_name": ""}, "vendor list"),
        ({"vendor_name": "Pretend Lawns of Nowhere (test)"}, "vendor list"),
        ({"invoice_number": ""}, "missing"),
        ({"invoice_number": ("PL-207", 40)}, "read clearly"),
        ({"new_charges": ("$1,250.00", 30)}, ""),
        ({"document_kind": "quote"}, ""),
        ({"document_kind": "statement"}, ""),
        ({"already_paid": "yes"}, ""),
        ({"invoice_date": "2026-01-05"}, "date is unusual"),
        ({"period_start": "2026-07-01", "period_end": "2027-06-30"}, "several months"),
        ({"new_charges": "$1,600.00", "amount_due": "$1,600.00"}, "usual bills"),
        ({"bank_details": "yes"}, "bank or payment app details"),
        ({"payment_change": "yes"}, ""),
        ({"pay_to_address": "PO Box 999, Elsewhere, PA 19999"}, "address"),
        ({"pay_to_name": "Somebody Else LLC"}, "different name"),
    ],
)
def test_anything_to_question_waits_for_a_person(on, reader, monkeypatch, over, words):  # noqa: F811
    reader.raw = answer(**over)
    # The file's own words are left out, so only the answer decides here.
    monkeypatch.setattr("operations.bill_reader.own_text", lambda data, kind: ("", True))
    reading = held(on, words)
    assert reading.held


def test_the_check_page_and_the_list_say_why(on, reader, client):  # noqa: F811
    reader.raw = answer(bank_details="yes")
    reading = held(on, "bank or payment app")
    client.force_login(on["manager"])
    for url in ("/finance/invoices/", bills.check_url(reading)):
        assert "bank or payment app details" in client.get(url).content.decode()


def test_an_unscanned_bill_waits_and_is_entered_once_read(on, monkeypatch):
    from documents import attachments

    monkeypatch.setattr(attachments, "scan", lambda f: (ScanResult.ERROR, "away"))
    reading = held(on, "could not be read")
    monkeypatch.setattr("documents.attachments.current_scan", lambda att: ScanResult.CLEAN)
    assert bills.read_again(reading, actor=on["manager"]).invoice.state == "pending_approval"


def test_a_first_bill_needs_a_person_also_under_a_contract(on):
    contract = Contract.objects.create(
        vendor=on["vendor"],
        title="Mowing",
        category=on["cat"],
        amount_cap_cents=130_000,
        schedule="monthly",
        starts_on=datetime.date(2026, 1, 1),
        state="active",
        entered_by=on["manager"],
    )
    was = dict(Invoice.objects.values_list("pk", "state"))
    Invoice.objects.update(state="void")
    held(on, "first bill")
    for pk, state in was.items():
        Invoice.objects.filter(pk=pk).update(state=state)
    bills.open_bills().update(set_aside_at=DAY, set_aside_by=on["manager"])
    assert upload(on).invoice.contract == contract


def test_above_the_contracts_cap_waits(on):
    Contract.objects.create(
        vendor=on["vendor"],
        title="Mowing",
        category=on["cat"],
        amount_cap_cents=100_000,
        schedule="monthly",
        starts_on=datetime.date(2026, 1, 1),
        state="active",
        entered_by=on["manager"],
    )
    held(on, "above the contract's cap")


def test_a_possible_duplicate_or_a_second_upload_waits(on):
    earlier(on, "PL-200", 125_000, day=DAY - datetime.timedelta(days=3))
    held(on, "already entered")


def test_the_same_number_waits(on):
    earlier(on, "PL-207", 90_000)
    held(on, "number is already entered")


def test_two_usual_lines_or_a_reserve_cost_wait(on, monkeypatch):
    from ledger.books import accrual

    monkeypatch.setattr(accrual, "reserve_category_ids", lambda: {on["cat"].pk})
    held(on, "reserve")
    earlier(on, "PL-151", 100_000, category=on["other"])
    bills.open_bills().update(set_aside_at=DAY, set_aside_by=on["manager"])
    held(on, "more than one expense line")


def test_a_vendor_that_isnt_active_or_changed_lately_waits(on, monkeypatch):
    services.save_vendor(
        vendor=on["vendor"], name=LAWNS, address=ADDRESS, email="x@y.example", actor=on["board"]
    )
    held(on, "changed recently")
    monkeypatch.setattr(vendor_onboarding, "invoice_block_reason", lambda v: "blocked")
    bills.open_bills().update(set_aside_at=DAY, set_aside_by=on["manager"])
    held(on, "isn't active")


def test_a_sender_with_a_conflict_of_interest_waits(on, monkeypatch):
    monkeypatch.setattr(
        vendor_onboarding, "person_conflicted", lambda user, vendor_id: user == on["manager"]
    )
    held(on, "conflict of interest")


def test_a_failure_part_way_leaves_nothing_behind(on, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("the books are away")

    monkeypatch.setattr(services.INVOICE, "apply", broken)
    reading = held(on, "went wrong")
    assert Invoice.objects.count() == 1 and reading.confirmed_at is None


def test_with_the_routine_list_on_too_it_is_approved(on):
    from ledger.models import Budget, BudgetLine, BudgetStatus

    budget = Budget.objects.create(fiscal_year=DAY.year)
    BudgetLine.objects.create(
        budget=budget, kind="expense", name="Mowing", annual_cents=9_000_000, category=on["cat"]
    )
    Budget.objects.filter(pk=budget.pk).update(status=BudgetStatus.ADOPTED)
    row = standing.propose(
        "bills_routine",
        limits={"expected_cents": 125_000, "tolerance_cents": 2_000, "year_cents": 1_500_000},
        category_id=on["cat"].pk,
        vendor=on["vendor"],
        actor=on["board"],
    )
    standing.approve(row.pk, actor=on["board2"])
    invoice = upload(on).invoice
    assert invoice.state == "approved" and invoice.routine_approval.approval == row
    assert Vendor.objects.count() == 1


def test_one_turned_off_while_the_bill_waited_enters_nothing(on, monkeypatch):
    from operations import services

    real = services.INVOICE.apply

    def turned_off(invoice, step, **kw):
        real(invoice, step, **kw)
        monkeypatch.setattr(bill_auto.standing, "in_force", lambda *a: None)

    monkeypatch.setattr(services.INVOICE, "apply", turned_off)
    before = Invoice.objects.count()
    held(on, "changed meanwhile")
    assert Invoice.objects.count() == before
