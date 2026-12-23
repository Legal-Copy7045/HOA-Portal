"""What the association owes, by age (accounts payable aging, 0.55.0)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from ledger import payables
from ledger.services import _bucket
from operations import services as ops
from operations.demo_files import attach_sample_invoice
from operations.models import ExpenseCategory, Vendor

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
D = datetime.timedelta


@pytest.fixture
def w():
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    owner = make_member(lots=[LotFactory(street_address="1 Alpha Way")])
    cat = ExpenseCategory.objects.create(code="5200", name="Landscaping")
    lawn = Vendor.objects.create(name="Green Lawns (test)")
    pond = Vendor.objects.create(name="Pond Pros (test)")

    def invoice(vendor, number, cents, due, *, state="approved", fund="operating"):
        inv = ops.create_invoice(
            vendor=vendor,
            number=number,
            invoice_date=due - D(days=30),
            due_date=due,
            amount_cents=cents,
            category=cat,
            fund=fund,
            actor=manager,
        )
        if state in ("pending_approval", "approved"):
            ops.INVOICE.apply(inv, "submit", actor=manager)
        if state == "approved":
            attach_sample_invoice(inv, manager)  # a clean file before approval (D150)
            ops.approve(inv, actor=board)
        inv.refresh_from_db()
        return inv

    current = invoice(lawn, "L-1", 10000, TODAY + D(days=5))
    late = invoice(lawn, "L-2", 20000, TODAY - D(days=45))
    reserve = invoice(pond, "P-1", 50000, TODAY - D(days=100), fund="reserve")
    waiting = invoice(pond, "P-2", 7000, TODAY - D(days=10), state="pending_approval")
    draft = invoice(lawn, "L-3", 900, TODAY - D(days=2), state="draft")
    ops.record_payment(
        late, paid_on=TODAY, method="check", amount_cents=5000, reference="1001", actor=manager
    )
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "auditor": auditor,
        "owner": owner,
        "lawn": lawn,
        "pond": pond,
        "current": current,
        "late": late,
        "reserve": reserve,
        "waiting": waiting,
        "draft": draft,
    }


def test_the_owner_side_buckets_are_reused():
    assert payables._bucket(TODAY, TODAY) == _bucket(0) == "current"
    assert payables._bucket(TODAY - D(days=31), TODAY) == "31_60"
    assert payables._bucket(TODAY - D(days=91), TODAY) == "over_90"


def test_aging_by_vendor_fund_and_group(w):
    data = payables.aging()
    approved, waiting = data["groups"]
    assert approved.key == "approved" and waiting.key == "unapproved"
    assert approved.buckets == {
        "current": 10000,
        "1_30": 0,
        "31_60": 15000,  # 20000 less the 5000 paid
        "61_90": 0,
        "over_90": 50000,
    }
    assert approved.total == 75000
    assert [v.vendor.name for v in approved.vendors] == ["Green Lawns (test)", "Pond Pros (test)"]
    assert approved.vendors[0].total == 25000
    assert approved.by_fund["reserve"]["over_90"] == 50000
    assert approved.by_fund["operating"]["current"] == 10000
    # Entered but not approved: apart, never added into what is owed.
    assert waiting.total == 7900
    assert {line.invoice.number for v in waiting.vendors for line in v.lines} == {"P-2", "L-3"}


def test_aging_as_of_an_earlier_day_ignores_later_payments_and_invoices(w):
    data = payables.aging(TODAY - D(days=1))
    approved = data["groups"][0]
    late = next(line for v in approved.vendors for line in v.lines if line.invoice.number == "L-2")
    assert late.open_cents == 20000


def test_paid_and_voided_invoices_leave_the_aging(w):
    ops.record_payment(
        w["current"],
        paid_on=TODAY,
        method="check",
        amount_cents=10000,
        reference="1002",
        actor=w["manager"],
    )
    numbers = {
        line.invoice.number for v in payables.aging()["groups"][0].vendors for line in v.lines
    }
    assert "L-1" not in numbers


def test_vendor_statement_and_csv(client, w):
    st = payables.vendor_statement(w["lawn"])
    assert st["balance_cents"] == 10000 + 20000 - 5000
    assert st["pending_cents"] == 900
    kinds = [line.kind for line in st["lines"]]
    assert kinds.count("invoice") == 2 and "payment" in kinds and "pending" in kinds
    client.force_login(w["auditor"])
    page = client.get(reverse("vendor_statement", args=[w["lawn"].pk])).content.decode()
    assert "Statement: Green Lawns (test)" in page and "$250.00" in page
    response = client.get(reverse("vendor_statement_csv", args=[w["lawn"].pk]))
    assert response.status_code == 200
    body = response.content.decode()
    assert "Balance owed" in body and "250.00" in body
    event = AuditEvent.objects.get(action="payables.statement_exported")
    assert event.metadata == {"vendor_id": w["lawn"].pk, "rows": len(st["lines"])}


@pytest.mark.parametrize("who", ["board", "manager", "auditor"])
def test_finance_readers_see_the_pages(client, w, who):
    client.force_login(w[who])
    page = client.get(reverse("payables_aging")).content.decode()
    assert "What the association owes" in page and "Pond Pros (test)" in page
    assert "Reserve fund" in page
    assert client.get(reverse("payables_aging") + "?as_of=bad").status_code == 200
    assert client.get(reverse("vendor_statement", args=[w["pond"].pk])).status_code == 200


def test_owners_are_refused(client, w):
    client.force_login(w["owner"])
    assert client.get(reverse("payables_aging")).status_code == 403
    assert client.get(reverse("vendor_statement", args=[w["pond"].pk])).status_code == 403
    assert client.get(reverse("vendor_statement_csv", args=[w["pond"].pk])).status_code == 403


def test_the_report_has_csv_rows_per_invoice(w):
    from reports.registry import REPORTS

    head, rows = REPORTS["ap_aging"].build(TODAY)
    assert head[:5] == ["Group", "Vendor", "Invoice", "Due", "Fund"]
    assert {r[2] for r in rows} == {"L-1", "L-2", "P-1", "P-2", "L-3"}
    assert next(r for r in rows if r[2] == "P-1")[4] == "Reserve fund"


def _numbers(as_of, group=0):
    data = payables.aging(as_of)["groups"][group]
    return {line.invoice.number for v in data.vendors for line in v.lines}


def test_a_bill_voided_later_was_still_owed_that_day(w):
    ops.INVOICE.apply(w["current"], "void_approved", actor=w["board"], note="Entered twice")
    assert "L-1" not in _numbers(TODAY) | _numbers(TODAY, 1)
    assert "L-1" in _numbers(TODAY - D(days=1))


def test_a_bill_approved_into_a_later_month_was_not_approved_yet(w):
    from ledger.books.models import InvoiceAccrual

    accrual = InvoiceAccrual.objects.get(invoice=w["reserve"])
    assert accrual.posted_on == w["reserve"].invoice_date
    assert payables._group_on(w["reserve"], (TODAY, None), TODAY - D(days=1)) == "unapproved"
    assert payables._group_on(w["reserve"], (TODAY, None), TODAY) == "approved"
    # Never in the books: only its state now is known.
    assert payables._group_on(w["draft"], None, TODAY - D(days=9)) == "unapproved"
