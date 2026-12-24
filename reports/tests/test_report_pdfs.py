"""PDF reports beside the CSV exports (D122)."""

import csv
import datetime
import io
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import report_pdf
from core.policy import SYSTEM
from ledger import services as ledger
from operations import services as ops
from operations.demo_files import attach_sample_invoice
from operations.models import ExpenseCategory, Vendor
from reports.registry import REPORTS, cents

pytestmark = pytest.mark.django_db

_TJ = re.compile(rb"\((.*?)(?<!\\)\) Tj")


def pdf_text(content: bytes) -> str:
    """Every line of text in a portal-made PDF (uncompressed literal strings)."""
    return "\n".join(
        m.decode("latin-1").replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")
        for m in _TJ.findall(content)
    )


def pages(content: bytes) -> int:
    return len(re.findall(rb"/Type /Page ", content))


@pytest.fixture
def data():
    board = make_member(board=True)
    lot = LotFactory()
    make_member(lots=[lot])
    ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=2500, description="Gate", actor=SYSTEM
    )
    manager = make_member(roles=[Role.MANAGER])
    vendor = Vendor.objects.create(name="Pond Pros (demo)")
    category = ExpenseCategory.objects.create(code="5100", name="Pond maintenance")
    today = timezone.localdate()
    inv = ops.create_invoice(
        vendor=vendor,
        number="1001",
        invoice_date=today,
        amount_cents=30000,
        category=category,
        actor=manager,
    )
    attach_sample_invoice(inv, manager)
    inv = ops.INVOICE.apply(inv, "submit", actor=manager)
    inv = ops.approve(inv, actor=board)
    ops.record_payment(
        inv, paid_on=today, method="check", amount_cents=10000, reference="1042", actor=manager
    )
    budget = ledger.create_budget(fiscal_year=today.year, actor=board)
    ledger.add_line(
        budget, kind="income", name="Assessments", income_source="assessments",
        annual_cents=4_400_000, actor=board,
    )  # fmt: skip
    ledger.add_line(
        budget, kind="expense", name="Ponds", annual_cents=1_200_000, category=category, actor=board
    )
    return {"board": board, "lot": lot}


def get_pdf(client, key, user, **extra):
    client.force_login(user)
    return client.get(reverse("report_run", args=[key]), {"format": "pdf", **extra})


def get_csv_rows(client, key, user, **extra):
    client.force_login(user)
    response = client.get(reverse("report_run", args=[key]), {"format": "csv", **extra})
    return list(csv.reader(io.StringIO(response.content.decode())))


@pytest.mark.parametrize("key", sorted(REPORTS))
def test_every_report_renders_a_pdf(client, data, key):
    response = get_pdf(client, key, data["board"])
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"].endswith('.pdf"')
    body = response.content
    assert body.startswith(b"%PDF")
    n = pages(body)
    assert n >= 1
    text = pdf_text(body)
    assert "Oak Creek Farms Homeowners Association" in text
    assert REPORTS[key].title in text
    assert "Summary" in text
    assert "Generated from the portal on" in text
    assert f"Page 1 of {n}" in text
    assert f"Page {n} of {n}" in text
    assert "Generated " in text and " by " in text


@pytest.mark.parametrize("key", sorted(REPORTS))
def test_financial_reports_have_a_signature_line(client, data, key):
    text = pdf_text(get_pdf(client, key, data["board"]).content)
    assert ("Prepared by" in text) == REPORTS[key].pdf.financial
    assert ("Reviewed by" in text) == REPORTS[key].pdf.financial
    for key_ in ("budget", "ar_aging", "paid_by_vendor"):
        assert REPORTS[key_].pdf.financial


def test_parameters_are_printed(client, data):
    text = pdf_text(
        get_pdf(client, "arc", data["board"], start="2026-02-01", end="2026-03-31").content
    )
    assert "Period: Feb 1, 2026 to Mar 31, 2026" in text
    text = pdf_text(get_pdf(client, "ar_aging", data["board"], as_of="2026-06-30").content)
    assert "As of Jun 30, 2026" in text
    text = pdf_text(get_pdf(client, "budget", data["board"], fiscal_year="2026").content)
    assert "Fiscal year 2026" in text


def test_ar_aging_summary_equals_the_csv(client, data):
    rows = get_csv_rows(client, "ar_aging", data["board"])
    body = rows[1:]
    total = sum(cents(r[8]) for r in body)
    text = pdf_text(get_pdf(client, "ar_aging", data["board"]).content)
    assert "Homes with a balance" in text
    assert f"\n{len(body)}\n" in f"\n{text}\n"
    assert total == 2500
    assert text.count("$25.00") >= 3  # summary net balance, row, total


def test_open_invoices_and_paid_by_vendor_totals_equal_the_csv(client, data):
    rows = get_csv_rows(client, "open_invoices", data["board"])[1:]
    assert len(rows) == 1
    text = pdf_text(get_pdf(client, "open_invoices", data["board"]).content)
    assert "Open invoices" in text
    assert "Remaining to pay" in text
    assert "$200.00" in text  # 300.00 less 100.00 paid, summary, subtotal and total
    assert "Pond Pros (demo) (1)" in text  # grouped by vendor
    assert sum(cents(r[7]) for r in rows) == 20000
    paid = get_csv_rows(client, "paid_by_vendor", data["board"])[1:]
    text = pdf_text(get_pdf(client, "paid_by_vendor", data["board"]).content)
    assert sum(cents(r[5]) for r in paid) == 10000
    assert "Total paid" in text
    assert text.count("$100.00") >= 3


def test_budget_summary_equals_the_csv(client, data):
    rows = get_csv_rows(client, "budget", data["board"])[1:]
    income = sum(cents(r[2]) for r in rows if r[1] == "Income")
    expense = sum(cents(r[2]) for r in rows if r[1] == "Expense")
    assert (income, expense) == (4_400_000, 1_200_000)
    text = pdf_text(get_pdf(client, "budget", data["board"]).content)
    for label, value in (
        ("Total income", "$44,000.00"),
        ("Total expenses", "$12,000.00"),
        ("Income less expenses", "$32,000.00"),
    ):
        assert label in text
        assert value in text
    assert "Reserve contribution (annual)" in text
    assert "Monthly assessment per home" in text
    assert "Income (1)" in text  # grouped by kind
    assert "Expense (1)" in text


def test_default_summary_is_the_row_count():
    from reports.pdf import summary_items

    class Plain:
        pdf = type(REPORTS["arc"].pdf)()

    assert summary_items(Plain, ["a"], [[1], [2]], {}) == [("Rows", "2")]


def test_long_tables_repeat_their_header_and_page_numbers():
    doc = report_pdf.ReportDoc(
        title="Long",
        org="Oak Creek Farms",
        generated_on=datetime.date(2026, 1, 5),
        generated_by="A B",
    )
    cols = [report_pdf.Col("Item"), report_pdf.Col("Amount", right=True)]
    rows = [report_pdf.Row([f"Item {n} " + "very long text " * 8, "$1.00"]) for n in range(120)]
    rows.append(report_pdf.Row(["Total", "$120.00"], "total"))
    doc.table(cols, rows)
    out = doc.render()
    n = pages(out)
    text = pdf_text(out)
    assert n > 2
    assert text.count("Amount") == n  # the header on every page
    assert f"Page {n} of {n}" in text
    assert "Page 1 of" in text
    assert "Jan 5, 2026" in text


def test_wide_reports_are_landscape(client, data):
    body = get_pdf(client, "ar_aging", data["board"]).content
    assert b"/MediaBox [0 0 792 612]" in body
    assert b"/MediaBox [0 0 612 792]" in get_pdf(client, "arc", data["board"]).content


def test_text_that_could_break_a_pdf_is_escaped(client, data):
    lot = LotFactory(street_address=") Tj (evil) Tj \\")
    ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=100, description="x", actor=SYSTEM
    )
    body = get_pdf(client, "ar_aging", data["board"]).content
    assert body.startswith(b"%PDF")
    assert b"\\) Tj \\(evil\\) Tj" in body


@pytest.mark.parametrize(
    ("roles", "status"),
    [
        ([Role.AUDITOR], 200),
        ([Role.MANAGER], 200),
        ([Role.ARC_REVIEWER], 403),
        ([Role.SYSADMIN], 403),
    ],
)
@pytest.mark.parametrize("key", sorted(REPORTS))
def test_pdf_authorization_is_the_csv_authorization(client, key, roles, status):
    user = make_member(roles=roles)
    assert get_pdf(client, key, user).status_code == status
    client.force_login(user)
    csv_response = client.get(reverse("report_run", args=[key]), {"format": "csv"})
    assert csv_response.status_code == status


@pytest.mark.parametrize("key", sorted(REPORTS))
def test_owners_and_anonymous_get_no_pdf(client, key):
    assert get_pdf(client, key, make_member(lots=[LotFactory()])).status_code == 403
    client.logout()
    response = client.get(reverse("report_run", args=[key]), {"format": "pdf"})
    assert response.status_code == 302
    assert "login" in response["Location"] or "signin" in response["Location"]


def test_download_is_audited(client, data):
    get_pdf(client, "ar_aging", data["board"])
    event = AuditEvent.objects.filter(action="report.pdf_exported").get()
    assert event.metadata == {"report": "ar_aging", "rows": 1}
    assert event.actor_id == data["board"].pk
    assert not AuditEvent.objects.filter(action="report.exported").exists()


def test_the_cover_date_is_the_communitys_day(monkeypatch):
    """0.48.0: the cover's "Generated" date and printed times follow the
    community's time zone (D125), not UTC or the server."""
    import time_machine

    from community import site_time

    monkeypatch.setattr(site_time, "name", lambda: "Asia/Tokyo")
    # 23:30 on 31 March in New York is already 1 April in Tokyo.
    late = datetime.datetime(2027, 4, 1, 3, 30, tzinfo=datetime.UTC)
    with time_machine.travel(late, tick=False):
        assert report_pdf.community_today() == datetime.date(2027, 4, 1)
        doc = report_pdf.ReportDoc(title="T", org="Oak Creek Farms")
        assert "Generated Apr 1, 2027" in pdf_text(doc.render())
    assert report_pdf.cell_text(late) == "Apr 1, 2027"
    monkeypatch.setattr(site_time, "name", lambda: "America/New_York")
    assert report_pdf.cell_text(late) == "Mar 31, 2027"


def test_open_invoices_as_of_a_past_date_counts_only_payments_made_by_then(data):
    """CodeRabbit sweep (scoping): an invoice paid in full after the date is
    still open on it, and a later payment is not subtracted."""
    from operations.models import Invoice

    report = REPORTS["open_invoices"]
    today = timezone.localdate()
    inv = Invoice.objects.get(number="1001")
    past = today - datetime.timedelta(days=5)
    Invoice.objects.filter(pk=inv.pk).update(invoice_date=past - datetime.timedelta(days=5))
    manager = make_member(roles=[Role.MANAGER])
    ops.record_payment(
        inv, paid_on=today, method="check", amount_cents=20000, reference="1043", actor=manager
    )
    inv.refresh_from_db()
    assert inv.state == "paid"
    _head, rows = report.build(as_of=past)
    (row,) = [r for r in rows if r[1] == "1001"]
    assert row[6] == report_money(0) and row[7] == report_money(30000)
    assert row[4] == "Paid after this date"
    _head, rows = report.build(as_of=today)
    assert not [r for r in rows if r[1] == "1001"]


@pytest.mark.parametrize("action,words", [("reject", "Rejected"), ("void", "Voided")])
def test_an_invoice_closed_after_the_date_was_open_on_it(data, action, words):
    """#411 SIR-506: voided or rejected later, it still counted on the date."""
    from core.models import WorkflowEvent
    from operations.models import Invoice

    report = REPORTS["open_invoices"]
    today = timezone.localdate()
    past = today - datetime.timedelta(days=5)
    board = make_member(board=True)
    inv = ops.create_invoice(
        vendor=Invoice.objects.get(number="1001").vendor,
        number="2002",
        invoice_date=past - datetime.timedelta(days=5),
        amount_cents=12_300,
        category=Invoice.objects.get(number="1001").category,
        actor=make_member(roles=[Role.MANAGER]),
    )
    ops.INVOICE.apply(inv, "submit", actor=SYSTEM)
    ops.INVOICE.apply(inv, "reject", actor=board, note="Not ours")
    if action == "void":
        ops.INVOICE.apply(inv, "void", actor=SYSTEM, note="Tidy up")
    _head, rows = report.build(as_of=past)
    (row,) = [r for r in rows if r[1] == "2002"]
    assert row[4] == f"{words} after this date" and row[7] == report_money(12_300)
    _head, rows = report.build(as_of=today)
    assert not [r for r in rows if r[1] == "2002"]
    assert WorkflowEvent.objects.filter(workflow="invoice", object_id=str(inv.pk)).exists()


def test_an_invoice_paid_by_the_date_is_not_open_after_its_check_is_voided_later(data):
    """Stand-in SIR-505: it reads as paid on a date before the void, and as
    open again from the void on."""
    from operations.models import Invoice, InvoicePayment

    report = REPORTS["open_invoices"]
    today = timezone.localdate()
    paid_on = today - datetime.timedelta(days=5)
    inv = Invoice.objects.get(number="1001")
    Invoice.objects.filter(pk=inv.pk).update(invoice_date=paid_on, state="approved")
    manager = make_member(roles=[Role.MANAGER])
    # Paid in full five days ago; today that check (and the sample payment
    # dated today) is reversed.
    for on, amount in ((paid_on, 30000), (today, -40000)):
        InvoicePayment.objects.create(
            invoice=inv, paid_on=on, method="check", amount_cents=amount, recorded_by=manager
        )
    _head, rows = report.build(as_of=today - datetime.timedelta(days=1))
    assert not [r for r in rows if r[1] == "1001"]
    _head, rows = report.build(as_of=today)
    (row,) = [r for r in rows if r[1] == "1001"]
    assert row[7] == report_money(30000)


def report_money(c):
    from reports.registry import money

    return money(c)
