"""Startup costs and other expenses members paid themselves (D-ADVANCES,
owner 2026-12-17): an approved claim is the expense (or a prepaid cost)
owed to the member under 2150 until the association pays it back."""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest import mock

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from documents.tests.helpers import pdf
from governance import services as governance
from ledger import chart
from ledger.books import accrual, basis, funds, statements
from ledger.books.models import AccrualKind, Fund, InvoiceAccrual
from ledger.models import AccountingSetup, BankConnection
from operations import reimbursements as rb
from operations import services as ops
from operations.demo_files import attach_sample_invoice
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2026, 11, 29)
START = datetime.date(2026, 9, 30)
OCT31, NOV1, NOV30 = (
    datetime.date(2026, 10, 31),
    datetime.date(2026, 11, 1),
    (datetime.date(2026, 11, 30)),
)
ACC = basis.ACCRUAL
DUE = funds.DUE_TO_MEMBERS_ACCOUNT
AP, PREPAID = funds.PAYABLE_ACCOUNT, funds.PREPAID_ACCOUNT


@pytest.fixture(autouse=True)
def _today():
    with mock.patch("django.utils.timezone.localdate", return_value=TODAY):
        yield


def _books(board):
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.opening_cash_cents = 0
    setup.save()


def _bank(board):
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    return op


@pytest.fixture
def w():
    funds.ensure_default_categories()
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    member = make_member(lots=[LotFactory(street_address="2 Alpha Way")])
    committee = governance.create_committee(name="Grounds", actor=board)
    with system_access("t"):
        person = Person.objects.get(user=member)
    governance.appoint_committee_member(committee, person=person, actor=board)
    _books(board)
    return SimpleNamespace(
        board=board,
        board2=board2,
        manager=manager,
        member=member,
        legal=ExpenseCategory.objects.create(code="5500", name="Legal and filing fees"),
        ins=ExpenseCategory.objects.create(code="5300", name="Insurance"),
    )


def _claim(w, who="board", cents=12500, category=None, day=datetime.date(2026, 10, 5), **kw):
    return rb.submit(
        amount_cents=cents,
        spent_on=day,
        payee="Department of State",
        category=category or w.legal,
        description="Filing fee",
        files=[pdf("receipt.pdf")],
        actor=getattr(w, who),
        startup=kw.pop("startup", True),
        **kw,
    )


def _liabilities(day):
    return dict(statements.balance_sheet(day, ACC)["funds"]["operating"]["liabilities_rows"])


def _balanced(day):
    for b in basis.BASES:
        for f in statements.balance_sheet(day, b)["funds"].values():
            assert f["assets"] - f["liabilities"] == f["fund_balance"], (b, f["label"])


# --- The books --------------------------------------------------------------------------------


def test_approved_startup_cost_is_owed_to_the_member_until_repaid(w):
    claim = _claim(w)
    assert claim.startup is True
    assert AuditEvent.objects.get(action="reimbursement.submitted").metadata["startup"] is True
    rb.approve(claim, actor=w.board2)
    invoice = rb.state(claim)["invoice"]
    row = InvoiceAccrual.objects.get(invoice=invoice)
    assert row.kind == AccrualKind.APPROVED and row.payable_account == DUE
    assert row.posted_on == datetime.date(2026, 10, 5)

    # Expense when incurred (the month it was paid), owed to the member, not
    # to a vendor.
    owed = _liabilities(OCT31)
    assert owed[DUE] == 12500 and AP not in owed
    oct_ = statements.income_statement(datetime.date(2026, 10, 1), OCT31, basis=ACC)
    assert oct_["expense_total"] == 12500
    _balanced(OCT31)

    # The bank account opens; another board member pays the claim back.
    _bank(w.board)
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-1", actor=w.board2)
    assert DUE not in _liabilities(NOV30) or _liabilities(NOV30)[DUE] == 0
    nov = statements.income_statement(NOV1, NOV30, basis=ACC)
    assert nov["expense_total"] == 0  # paying back is not a second expense
    _balanced(NOV30)


def test_vendor_invoices_stay_in_accounts_payable(w):
    vendor = ops.save_vendor(name="Pond Pros", address="1 Water Ln", actor=w.manager)
    inv = ops.create_invoice(
        vendor=vendor,
        number="G-1",
        invoice_date=datetime.date(2026, 10, 10),
        amount_cents=3000,
        category=w.legal,
        actor=w.manager,
    )
    attach_sample_invoice(inv, w.manager)
    ops.INVOICE.apply(inv, "submit", actor=w.manager)
    ops.approve(inv, actor=w.board)
    row = InvoiceAccrual.objects.get(invoice=inv)
    assert row.payable_account == "" and accrual.payable_of(row) == AP
    assert _liabilities(OCT31)[AP] == 3000


def test_prepaid_startup_cost_is_spread_over_its_months(w):
    claim = _claim(
        w,
        cents=12000,
        category=w.ins,
        covers_from=datetime.date(2026, 10, 15),
        covers_months=12,
    )
    assert claim.covers_from == datetime.date(2026, 10, 1) and claim.covers_months == 12
    rb.approve(claim, actor=w.board2)
    row = InvoiceAccrual.objects.get(invoice=rb.state(claim)["invoice"])
    assert row.covers_months == 12 and row.payable_account == DUE
    bs = statements.balance_sheet(OCT31, ACC)["funds"]["operating"]
    assert dict(bs["assets_rows"])[PREPAID] == 11000  # 11 months still ahead
    assert dict(bs["liabilities_rows"])[DUE] == 12000
    _balanced(OCT31)


def test_a_reversed_claim_owes_nothing(w):
    claim = _claim(w)
    rb.approve(claim, actor=w.board2)
    invoice = rb.state(claim)["invoice"]
    rev = accrual.reverse(invoice, actor=SYSTEM)
    assert rev.payable_account == DUE
    assert _liabilities(NOV30).get(DUE, 0) == 0
    _balanced(NOV30)


def test_period_is_checked(w):
    with pytest.raises(rb.ReimbursementError, match="both"):
        _claim(w, covers_months=6)
    with pytest.raises(rb.ReimbursementError, match="1 to 60"):
        _claim(w, covers_from=datetime.date(2026, 10, 1), covers_months=61)


def test_due_to_members_is_a_fixed_chart_account(w):
    chart.sync()
    from ledger.models_chart import ChartAccount

    account = ChartAccount.objects.get(number="2150")
    assert account.name == "Due to board and committee members"
    assert account.fixed and account.kind == "liability"


def test_accrual_to_bank_counts_what_members_are_owed(w):
    _bank(w.board)
    claim = _claim(w)
    rb.approve(claim, actor=w.board2)
    rec = statements.accrual_to_bank(OCT31)["funds"]["operating"]
    assert rec["adds_up"]
    assert dict(rec["lines"])["Less accounts payable"] == -12500


# --- What each person is owed -------------------------------------------------------------------


def test_owed_to_people_and_startup_summary(w):
    a = _claim(w, cents=10000)
    b = _claim(w, cents=5000, startup=False)
    c = _claim(w, who="member", cents=2000)
    waiting = _claim(w, who="member", cents=700)
    for claim in (a, b):
        rb.approve(claim, actor=w.board2)
    rb.approve(c, actor=w.board)
    _bank(w.board)
    rb.pay_by_transfer(c, paid_on=TODAY, reference="TRF-2", actor=w.board2)
    rows = rb.rows(rb.ReimbursementClaim.objects.unscoped("t"))
    owed = rb.owed_to_people(rows)
    assert owed["total_cents"] == 15000
    [person] = owed["people"]
    assert person["cents"] == 15000 and person["claims"] == 2 and person["startup"] == 10000
    s = owed["startup"]
    assert (s["claims"], s["cents"], s["paid_cents"], s["owed_cents"], s["waiting"]) == (
        3,
        12700,
        2000,
        10000,
        1,
    )
    assert waiting.startup


def test_pages(client, w):
    claim = _claim(w)
    rb.approve(claim, actor=w.board2)
    _claim(w, who="member", cents=900)
    # The board sees what each person is owed and can list only startup costs.
    client.force_login(w.board2)
    page = client.get(reverse("reimbursements"))
    assert page.status_code == 200
    html = page.content.decode()
    assert 'data-testid="owed-to-members"' in html and "$125.00" in html
    only = client.get(reverse("reimbursements") + "?startup=1")
    assert only.status_code == 200 and "Startup cost" in only.content.decode()
    detail = client.get(reverse("reimbursement_detail", args=[claim.pk])).content.decode()
    assert 'data-testid="startup-cost"' in detail and "2150 Due to board and committee" in detail
    # A committee member sees only their own claims and owed amount, never
    # the board member's claim (out of scope is 404).
    client.force_login(w.member)
    mine = client.get(reverse("reimbursements")).content.decode()
    assert "$125.00" not in mine
    assert client.get(reverse("reimbursement_detail", args=[claim.pk])).status_code == 404


def test_form_suggests_startup_until_there_is_a_bank_account(client, w):
    client.force_login(w.board)
    page = client.get(reverse("reimbursement_new"))
    assert page.context["form"].fields["startup"].initial is True
    _bank(w.board)
    page = client.get(reverse("reimbursement_new"))
    assert page.context["form"].fields["startup"].initial is False
    response = client.post(
        reverse("reimbursement_new"),
        {
            "amount_cents": "1200.00",
            "spent_on": "2026-10-20",
            "payee": "Insurer",
            "category": w.ins.pk,
            "description": "First year's liability policy",
            "startup": "on",
            "covers_from": "2026-11-01",
            "covers_months": "12",
            "receipts": pdf("r.pdf"),
        },
    )
    assert response.status_code == 302
    claim = rb.ReimbursementClaim.objects.unscoped("t").get(payee="Insurer")
    assert claim.startup and claim.covers_months == 12


def test_a_claim_approved_before_the_books_start_is_owed_from_the_start(w):
    """Release review BUG-001 (0.135.0): no books yet, the claim is approved
    (its accrual dated before the start), then the opening date is set. It is
    owed under 2150 from the first day after the start, expensed then, and
    paying it back clears 2150 with no second expense."""
    setup = AccountingSetup.get()
    setup.opening_cash_on = None
    setup.save()
    claim = _claim(w, day=datetime.date(2026, 8, 20))
    rb.approve(claim, actor=w.board2)
    invoice = rb.state(claim)["invoice"]
    assert InvoiceAccrual.objects.get(invoice=invoice).posted_on == datetime.date(2026, 8, 20)

    _books(w.board)
    assert accrual.payables_of_invoices()[invoice.pk] == ("operating", DUE)
    assert _liabilities(OCT31)[DUE] == 12500
    oct_ = statements.income_statement(datetime.date(2026, 10, 1), OCT31, basis=ACC)
    assert oct_["expense_total"] == 12500
    _balanced(OCT31)

    _bank(w.board)
    rb.pay_by_transfer(claim, paid_on=TODAY, reference="TRF-9", actor=w.board2)
    assert _liabilities(NOV30).get(DUE, 0) == 0
    nov = statements.income_statement(NOV1, NOV30, basis=ACC)
    assert nov["expense_total"] == 0
    _balanced(NOV30)


def test_a_claim_paid_back_before_the_books_start_stays_out_of_the_books(w):
    setup = AccountingSetup.get()
    setup.opening_cash_on = None
    setup.save()
    claim = _claim(w, day=datetime.date(2026, 8, 20))
    rb.approve(claim, actor=w.board2)
    invoice = rb.state(claim)["invoice"]
    _bank(w.board)
    rb.pay_by_transfer(claim, paid_on=datetime.date(2026, 9, 10), reference="TRF-8", actor=w.board2)
    _books(w.board)
    assert invoice.pk not in accrual.payables_of_invoices()
    assert _liabilities(OCT31).get(DUE, 0) == 0


def test_payables_aging_leaves_out_what_members_are_owed(w):
    """Release review BUG-002 / Aikido PR 225: a member's claim is owed
    under 2150, not a vendor's bill, so the aging (and the month-end
    package built from it) leaves it out; vendor invoices stay."""
    from ledger import payables

    claim = _claim(w)
    rb.approve(claim, actor=w.board2)
    vendor = ops.save_vendor(name="Pond Pros", address="1 Water Ln", actor=w.manager)
    inv = ops.create_invoice(
        vendor=vendor,
        number="G-2",
        invoice_date=datetime.date(2026, 10, 10),
        amount_cents=3000,
        category=w.legal,
        actor=w.manager,
    )
    attach_sample_invoice(inv, w.manager)
    ops.INVOICE.apply(inv, "submit", actor=w.manager)
    ops.approve(inv, actor=w.board)
    approved = payables.aging(TODAY)["groups"][0]
    assert [v.vendor.name for v in approved.vendors] == ["Pond Pros"]
    assert approved.total == 3000


def test_member_claims_are_named_as_owed_to_members_not_vendor_bills(w):
    """Aikido PR 225 (queued for the catch-up): the vendor statement, the
    year-end invoices.csv and the approval trail name a member's claim and
    its repayment as such, never as a vendor's invoice and payment."""
    import csv
    import io

    from ledger import payables
    from ledger.books import package

    claim = _claim(w)
    rb.approve(claim, actor=w.board2)
    invoice = rb.state(claim)["invoice"]
    _bank(w.board)
    paid_on = datetime.date(2026, 10, 20)
    rb.pay_by_transfer(claim, paid_on=paid_on, reference="TRF-9", actor=w.board2)
    texts = [line.text for line in payables.vendor_statement(invoice.vendor)["lines"]]
    assert any(t.startswith("Expense claim owed to a board or committee member") for t in texts)
    assert any(t.startswith("Repayment to a member (") for t in texts)
    assert not any(t.startswith(("Invoice ", "Payment (")) for t in texts)

    files, _docs, _skipped = package._invoice_files(START, NOV30, lambda _pk: "someone")
    rows = list(csv.reader(io.StringIO(files["invoices/invoices.csv"].decode())))
    assert rows[0][-1] == "Type"
    assert [r[-1] for r in rows[1:]] == ["Owed to a board or committee member"]
    trail_csv = package._approval_trail(START, NOV30, lambda _pk: "x").decode()
    trail = list(csv.reader(io.StringIO(trail_csv)))
    assert [r[0] for r in trail[1:] if r[0].endswith("repayment")] == ["Member repayment"]
    assert not any(r[0] == "Vendor payment" for r in trail[1:])
