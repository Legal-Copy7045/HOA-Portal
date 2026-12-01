"""The accrual reporting basis (D138): approved vendor invoices are expenses
against accounts payable, payments clear payables, voids reverse, prepaid
invoices are spread over their months; both bases come from the same
records and the modified cash view keeps today's results exactly; the
official basis per fiscal year, changed by two board members from the next
year only; pages, downloads and the setup wizard state the basis."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.db import InternalError, ProgrammingError, connection, transaction
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa, security_level, setup_mode
from core.append_only import AppendOnlyError
from core.models import SoloApproval
from core.policy import SYSTEM
from core.tests.pdftext import paragraph_text
from ledger import services as ledger
from ledger.books import accrual, basis, close, funds, periods, statements
from ledger.books.models import (
    AccrualKind,
    Fund,
    InvoiceAccrual,
    PeriodKind,
    ReportingBasisChange,
)
from ledger.models import AccountingSetup, BankBalance, BankConnection
from operations import services as ops
from operations.demo_files import attach_sample_invoice
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2026, 11, 29)
START = datetime.date(2026, 9, 30)
OCT1, OCT31 = datetime.date(2026, 10, 1), datetime.date(2026, 10, 31)
NOV1, NOV30 = datetime.date(2026, 11, 1), datetime.date(2026, 11, 30)
ACC, CASH = basis.ACCRUAL, basis.MODIFIED_CASH
AP, PREPAID = funds.PAYABLE_ACCOUNT, funds.PREPAID_ACCOUNT


@pytest.fixture(autouse=True)
def _today():
    with mock.patch("django.utils.timezone.localdate", return_value=TODAY):
        yield


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """Invoices of $500 or more need two approvals (the High level)."""


def fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def stale(user):
    return SimpleNamespace(user=user, session={}, META={}, path="/")


@pytest.fixture
def w():
    funds.ensure_default_categories()
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    lot = LotFactory(street_address="1 Alpha Way")
    owner = make_member(lots=[lot])
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.opening_cash_cents = 1000000
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    rs = BankConnection.objects.create(provider="file", display_name="Reserve", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=1000000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=500000, actor=SYSTEM)
    cat = ExpenseCategory.objects.create(code="5100", name="Grounds")
    ins = ExpenseCategory.objects.create(code="5300", name="Insurance")
    vendor = ops.save_vendor(name="Pond Pros", address="1 Water Ln", actor=manager)
    return SimpleNamespace(
        board=board,
        board2=board2,
        manager=manager,
        auditor=auditor,
        owner=owner,
        lot=lot,
        op=op,
        rs=rs,
        cat=cat,
        ins=ins,
        vendor=vendor,
    )


def _invoice(w, number, cents, day, *, category=None, approve=True, **books):
    inv = ops.create_invoice(
        vendor=w.vendor,
        number=number,
        invoice_date=day,
        amount_cents=cents,
        category=category or w.cat,
        actor=w.manager,
        **books,
    )
    attach_sample_invoice(inv, w.manager)
    if approve:
        ops.INVOICE.apply(inv, "submit", actor=w.manager)
        ops.approve(inv, actor=w.board)
        inv.refresh_from_db()
        if inv.state != "approved":
            ops.approve(inv, actor=w.board2)
            inv.refresh_from_db()
    return inv


def _pay(w, inv, cents, day):
    return ops.record_payment(
        inv, paid_on=day, method="check", amount_cents=cents, reference="101", actor=w.manager
    )


def _bs(day, b):
    return statements.balance_sheet(day, b)["funds"]


def _rows(f, key):
    return dict(f[key])


def _balanced(day):
    for b in basis.BASES:
        for f in statements.balance_sheet(day, b)["funds"].values():
            assert f["assets"] - f["liabilities"] == f["fund_balance"], (b, f["label"])


# --- Approval, payment, both bases --------------------------------------------------------------


def test_approval_is_an_expense_against_payables_and_payment_clears_them(w):
    inv = _invoice(w, "G-1", 30000, datetime.date(2026, 10, 10))
    row = InvoiceAccrual.objects.get(invoice=inv)
    assert row.kind == AccrualKind.APPROVED and row.posted_on == datetime.date(2026, 10, 10)
    assert row.expense_account == "5100 Grounds" and row.fund == Fund.OPERATING
    assert AuditEvent.objects.filter(action="books.invoice_accrued").exists()

    op_acc = _bs(OCT31, ACC)["operating"]
    assert _rows(op_acc, "liabilities_rows")[AP] == 30000
    oct_acc = statements.income_statement(OCT1, OCT31, basis=ACC)
    assert oct_acc["expense_total"] == 30000
    # The modified cash view: nothing until it is paid.
    assert statements.income_statement(OCT1, OCT31, basis=CASH)["expense_total"] == 0
    assert AP not in _rows(_bs(OCT31, CASH)["operating"], "liabilities_rows")
    _balanced(OCT31)

    _pay(w, inv, 30000, datetime.date(2026, 11, 5))
    nov_acc = statements.income_statement(NOV1, NOV30, basis=ACC)
    nov_cash = statements.income_statement(NOV1, NOV30, basis=CASH)
    assert nov_acc["expense_total"] == 0 and nov_cash["expense_total"] == 30000
    assert _rows(_bs(NOV30, ACC)["operating"], "liabilities_rows").get(AP, 0) == 0
    # Fully paid: the funds agree on both bases, and nothing is counted twice.
    assert (
        _bs(NOV30, ACC)["operating"]["fund_balance"]
        == _bs(NOV30, CASH)["operating"]["fund_balance"]
    )
    year_acc = statements.income_statement(datetime.date(2026, 1, 1), NOV30, basis=ACC)
    year_cash = statements.income_statement(datetime.date(2026, 1, 1), NOV30, basis=CASH)
    assert year_acc["expense_total"] == year_cash["expense_total"] == 30000
    _balanced(NOV30)


def test_cash_view_is_exactly_as_before_on_the_same_records(w):
    """The same fixture before and after the accrual rows exist: every
    modified cash statement is identical."""
    with mock.patch.object(ledger, "accrue_invoice", lambda *a, **k: None):
        paid = _invoice(w, "G-2", 42000, datetime.date(2026, 10, 3))
        unpaid = _invoice(w, "G-3", 12000, datetime.date(2026, 10, 20))
        prepaid = _invoice(
            w,
            "I-1",
            120000,
            datetime.date(2026, 10, 1),
            category=w.ins,
            covers_from=datetime.date(2026, 10, 1),
            covers_months=12,
        )
        _pay(w, paid, 42000, datetime.date(2026, 10, 15))
        _pay(w, prepaid, 120000, datetime.date(2026, 10, 2))
    ledger.post_charge(
        lot=w.lot,
        kind="other_charge",
        amount_cents=5000,
        description="Key fob",
        posted_on=datetime.date(2026, 10, 5),
        actor=SYSTEM,
    )
    assert not InvoiceAccrual.objects.exists()
    periods_ = [statements.period_for(month="2026-10"), statements.period_for(year=2026)]
    before = [statements.csv_rows(statements.statement_set(p, CASH)) for p in periods_]
    before_annual = statements.annual_accounting(2026, CASH)
    # Golden figures of the cash view: expenses when paid.
    assert statements.income_statement(OCT1, OCT31, basis=CASH)["expense_total"] == 162000

    for inv in (paid, unpaid, prepaid):
        accrual.accrue(inv, actor=w.board)
    after = [statements.csv_rows(statements.statement_set(p, CASH)) for p in periods_]
    assert after == before
    assert statements.annual_accounting(2026, CASH) == before_annual
    # The accrual view of the same records differs as it should.
    oct_acc = statements.income_statement(OCT1, OCT31, basis=ACC)
    assert oct_acc["expense_total"] == 42000 + 12000 + 10000  # a twelfth of the insurance
    op = _bs(OCT31, ACC)["operating"]
    assert _rows(op, "liabilities_rows")[AP] == 12000
    assert _rows(op, "assets_rows")[PREPAID] == 110000
    _balanced(OCT31)


def test_an_invoice_without_an_accrual_is_an_expense_when_paid_on_both_bases(w):
    with mock.patch.object(ledger, "accrue_invoice", lambda *a, **k: None):
        inv = _invoice(w, "OLD-1", 9000, datetime.date(2026, 10, 3))
    _pay(w, inv, 9000, datetime.date(2026, 11, 2))
    for b in basis.BASES:
        assert statements.income_statement(NOV1, NOV30, basis=b)["expense_total"] == 9000
        assert statements.income_statement(OCT1, OCT31, basis=b)["expense_total"] == 0


def test_an_invoice_is_accrued_once(w):
    inv = _invoice(w, "G-4", 1000, datetime.date(2026, 11, 2))
    accrual.accrue(inv)  # idempotent
    assert InvoiceAccrual.objects.filter(invoice=inv).count() == 1


# --- Prepaid spreading -----------------------------------------------------------------------


def test_spread_is_even_in_cents_with_the_remainder_last():
    assert accrual.spread(100001, 3) == [33333, 33333, 33335]
    assert accrual.spread(100, 7) == [14, 14, 14, 14, 14, 14, 16]
    assert sum(accrual.spread(123457, 12)) == 123457
    assert accrual.spread(5, 1) == [5]


def test_prepaid_invoice_is_spread_over_its_months(w):
    inv = _invoice(
        w,
        "I-2",
        100001,
        NOV1,
        category=w.ins,
        covers_from=datetime.date(2026, 11, 15),
        covers_months=3,
    )
    row = InvoiceAccrual.objects.get(invoice=inv)
    assert row.covers_from == NOV1 and row.covers_months == 3
    assert accrual.schedule(row) == [
        (NOV1, 33333),
        (datetime.date(2026, 12, 1), 33333),
        (datetime.date(2027, 1, 1), 33335),
    ]
    op = _bs(NOV30, ACC)["operating"]
    assert _rows(op, "assets_rows")[PREPAID] == 66668
    assert _rows(op, "liabilities_rows")[AP] == 100001
    assert statements.income_statement(NOV1, NOV30, basis=ACC)["expense_total"] == 33333
    jan = statements.income_statement(
        datetime.date(2027, 1, 1), datetime.date(2027, 1, 31), basis=ACC
    )
    assert jan["expense_total"] == 33335
    assert (
        _rows(_bs(datetime.date(2027, 1, 31), ACC)["operating"], "assets_rows").get(PREPAID, 0) == 0
    )
    # On the cash view it is an expense when paid.
    _pay(w, inv, 100001, datetime.date(2026, 11, 10))
    assert statements.income_statement(NOV1, NOV30, basis=CASH)["expense_total"] == 100001
    assert statements.income_statement(NOV1, NOV30, basis=ACC)["expense_total"] == 33333
    _balanced(NOV30)
    # Reproducible: computed from the append-only row, the same every time.
    assert statements.income_statement(NOV1, NOV30, basis=ACC) == statements.income_statement(
        NOV1, NOV30, basis=ACC
    )


def test_months_already_past_are_caught_up_on_the_approval_date(w):
    inv = _invoice(
        w,
        "I-3",
        3000,
        datetime.date(2026, 11, 20),
        category=w.ins,
        covers_from=datetime.date(2026, 10, 1),
        covers_months=3,
    )
    row = InvoiceAccrual.objects.get(invoice=inv)
    assert [d for d, _c in accrual.schedule(row)] == [
        datetime.date(2026, 11, 20),
        datetime.date(2026, 11, 20),
        datetime.date(2026, 12, 1),
    ]
    assert statements.income_statement(OCT1, OCT31, basis=ACC)["expense_total"] == 0


# --- Voids and append-only -------------------------------------------------------------------


def test_voiding_an_approved_invoice_posts_a_reversal(w):
    inv = _invoice(w, "G-5", 20000, datetime.date(2026, 11, 3))
    original = InvoiceAccrual.objects.get(invoice=inv)
    ops.INVOICE.apply(inv, "void_approved", actor=w.board, note="Billed twice")
    inv.refresh_from_db()
    assert inv.state == "void"
    rev = InvoiceAccrual.objects.get(invoice=inv, kind=AccrualKind.REVERSED)
    assert rev.reverses_id == original.pk and rev.posted_on == TODAY
    assert InvoiceAccrual.objects.get(pk=original.pk).posted_on == original.posted_on
    assert statements.income_statement(NOV1, NOV30, basis=ACC)["expense_total"] == 0
    assert _rows(_bs(NOV30, ACC)["operating"], "liabilities_rows").get(AP, 0) == 0
    assert AuditEvent.objects.filter(action="books.invoice_accrual_reversed").exists()
    # Voiding again is refused; nothing is reversed twice.
    assert accrual.reverse(inv) is None
    _balanced(NOV30)


def test_void_of_an_approved_invoice_is_board_only_and_never_once_paid(w):
    inv = _invoice(w, "G-6", 20000, datetime.date(2026, 11, 3))
    with pytest.raises(PermissionDenied):
        ops.INVOICE.apply(inv, "void_approved", actor=w.manager, note="x")
    _pay(w, inv, 5000, datetime.date(2026, 11, 4))
    with pytest.raises(ops.WorkflowError, match="void the payment first"):
        ops.INVOICE.apply(inv, "void_approved", actor=w.board, note="x")
    assert not InvoiceAccrual.objects.filter(kind=AccrualKind.REVERSED).exists()


def test_reversing_a_prepaid_invoice_reverses_what_is_left(w):
    inv = _invoice(w, "I-4", 3000, OCT1, category=w.ins, covers_from=OCT1, covers_months=3)
    ops.INVOICE.apply(inv, "void_approved", actor=w.board, note="Policy cancelled")
    # October and November shares were spent before the void (Nov 29); December not.
    assert statements.income_statement(OCT1, OCT31, basis=ACC)["expense_total"] == 1000
    nov = statements.income_statement(NOV1, NOV30, basis=ACC)
    assert nov["expense_total"] == 1000 - 2000  # November's share, less the reversal of both
    op = _bs(NOV30, ACC)["operating"]
    assert _rows(op, "assets_rows").get(PREPAID, 0) == 0
    assert _rows(op, "liabilities_rows").get(AP, 0) == 0
    dec = statements.income_statement(
        datetime.date(2026, 12, 1), datetime.date(2026, 12, 31), basis=ACC
    )
    assert dec["expense_total"] == 0
    _balanced(NOV30)


def test_accrual_rows_are_append_only(w):
    inv = _invoice(w, "G-7", 1000, NOV1)
    row = InvoiceAccrual.objects.get(invoice=inv)
    row.amount_cents = 1
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        InvoiceAccrual.objects.filter(pk=row.pk).update(amount_cents=1)
    with pytest.raises(AppendOnlyError):
        row.delete()
    sql = "UPDATE ledger_invoiceaccrual SET amount_cents = 1 WHERE id = %s"
    with (
        pytest.raises((InternalError, ProgrammingError)),
        transaction.atomic(),
        connection.cursor() as cur,
    ):
        cur.execute(sql, [row.pk])
    with (
        pytest.raises((InternalError, ProgrammingError)),
        transaction.atomic(),
        connection.cursor() as cur,
    ):
        cur.execute("DELETE FROM ledger_invoiceaccrual WHERE id = %s", [row.pk])


# --- Closed months ---------------------------------------------------------------------------


def _close(key):
    periods.close_period(kind=PeriodKind.MONTH, key=key, summary={}, how="manual", actor=SYSTEM)


def test_an_approval_dated_in_a_closed_month_posts_in_the_open_month(w):
    _close("2026-10")
    inv = _invoice(w, "G-8", 7000, datetime.date(2026, 10, 20))
    row = InvoiceAccrual.objects.get(invoice=inv)
    assert row.posted_on == TODAY and row.incurred_on == datetime.date(2026, 10, 20)
    assert "October 2026 is closed" in row.reference
    # The closed month's statements are untouched.
    assert statements.income_statement(OCT1, OCT31, basis=ACC)["expense_total"] == 0
    assert statements.income_statement(NOV1, NOV30, basis=ACC)["expense_total"] == 7000
    # The trigger refuses a row dated in the closed month whatever the caller.
    with pytest.raises(Exception, match="books closed"), transaction.atomic():
        InvoiceAccrual.objects.create(
            invoice=inv,
            kind=AccrualKind.REVERSED,
            posted_on=datetime.date(2026, 10, 25),
            incurred_on=datetime.date(2026, 10, 20),
            amount_cents=7000,
            expense_account="5100 Grounds",
            fund="operating",
            reverses=row,
        )


# --- Funds ---------------------------------------------------------------------------------


def test_fund_and_period_are_set_before_approval_and_fixed_after(w):
    inv = _invoice(w, "R-1", 25000, NOV1, approve=False)
    ops.set_books_details(inv, fund="reserve", actor=w.manager)
    inv.refresh_from_db()
    assert inv.fund == "reserve"
    with pytest.raises(ops.OperationsError, match="both its first month"):
        ops.set_books_details(inv, fund="reserve", covers_months=3, actor=w.manager)
    with pytest.raises(ops.OperationsError, match="1 to 60"):
        ops.set_books_details(
            inv, fund="reserve", covers_from=NOV1, covers_months=61, actor=w.manager
        )
    with pytest.raises(PermissionDenied):
        ops.set_books_details(inv, fund="operating", actor=w.owner)
    ops.INVOICE.apply(inv, "submit", actor=w.manager)
    ops.approve(inv, actor=w.board)
    inv.refresh_from_db()
    with pytest.raises(ops.OperationsError, match="fixed once the invoice is approved"):
        ops.set_books_details(inv, fund="operating", actor=w.manager)
    assert InvoiceAccrual.objects.get(invoice=inv).fund == "reserve"
    rs = _bs(NOV30, ACC)["reserve"]
    assert _rows(rs, "liabilities_rows")[AP] == 25000
    # Paid from the operating account: due to and from the funds, both balance.
    _pay(w, inv, 25000, datetime.date(2026, 11, 6))
    assert _rows(_bs(NOV30, ACC)["reserve"], "liabilities_rows").get(AP, 0) == 0
    _balanced(NOV30)


def test_fund_and_period_cannot_change_once_a_first_approval_is_recorded(w):
    """BUG-002: an approval is for the fund and period it saw; once one is
    recorded they are refused, even while the invoice still awaits another."""
    from community import services as community

    community.set_rule(
        key="invoice.dual_approval_cents", value="10000", citation="Board policy", actor=SYSTEM
    )
    inv = _invoice(w, "R-2", 25000, NOV1, approve=False)
    ops.INVOICE.apply(inv, "submit", actor=w.manager)
    ops.set_books_details(inv, fund="reserve", actor=w.manager)  # before any approval: allowed
    ops.approve(inv, actor=w.board)
    inv.refresh_from_db()
    assert inv.state == "pending_approval"
    with pytest.raises(ops.OperationsError, match="already approved this invoice"):
        ops.set_books_details(
            inv, fund="operating", covers_from=NOV1, covers_months=24, actor=w.manager
        )
    inv.refresh_from_db()
    assert (inv.fund, inv.covers_months) == ("reserve", None)
    ops.approve(inv, actor=w.board2)
    assert InvoiceAccrual.objects.get(invoice=inv).fund == "reserve"


# --- The reconciling lines -------------------------------------------------------------------


def test_accrual_balance_sheet_has_reconciling_lines_to_the_bank(w):
    inv = _invoice(w, "G-9", 30000, datetime.date(2026, 11, 2))
    pre = _invoice(w, "I-5", 1200, NOV1, category=w.ins, covers_from=NOV1, covers_months=12)
    _pay(w, pre, 1200, datetime.date(2026, 11, 3))  # an uncleared check
    ledger.post_charge(
        lot=w.lot,
        kind="other_charge",
        amount_cents=4000,
        description="Key fob",
        posted_on=datetime.date(2026, 11, 2),
        actor=SYSTEM,
    )
    BankBalance.objects.create(
        connection=w.op, as_of=NOV30, balance_cents=1000000, source="entered"
    )
    BankBalance.objects.create(connection=w.rs, as_of=NOV30, balance_cents=500000, source="entered")
    s = statements.statement_set(statements.period_for(month="2026-11"), ACC)
    rec = s["reconciling"]["funds"]
    for f in rec.values():
        assert f["adds_up"], f
    op = dict(rec["operating"]["lines"])
    assert op["Bank balances at the period end"] == 1000000
    assert op["Uncleared items (deposits and payments not yet at the bank)"] == -1200
    assert op["Owner receivables (homes that owe)"] == 4000
    assert op["Less accounts payable"] == -30000
    assert op["Prepaid expenses"] == 1100
    assert (
        statements.statement_set(statements.period_for(month="2026-11"), CASH)["reconciling"]
        is None
    )
    assert inv.pk


# --- The official basis ------------------------------------------------------------------------


def test_accrual_is_the_default_official_basis_and_the_other_is_supplementary(w):
    assert basis.official_basis(2026) == ACC and basis.official_basis(2027) == ACC
    period = statements.period_for(year=2026)
    s = statements.statement_set(period)
    assert s["basis_key"] == ACC and not s["supplementary"]
    assert "accrual" in s["basis"] and basis.SUPPLEMENTARY not in s["basis"]
    cash = statements.statement_set(period, CASH)
    assert cash["supplementary"] and basis.SUPPLEMENTARY in cash["basis"]
    rows = statements.csv_rows(cash)
    assert rows[1] == ["Basis", "Modified cash basis", "supplementary"]
    assert any(basis.SUPPLEMENTARY in " ".join(r) for r in rows)
    lines = " ".join(paragraph_text(t) for _k, t in statements.pdf_paragraphs(cash))
    assert basis.SUPPLEMENTARY in lines
    # The tax worksheet states its basis and sends the method question to the preparer.
    t = s["tax"]
    assert t["basis"] == ACC and "confirm with your preparer" in t["basis_note"]


def test_annual_accounting_budget_and_owner_figures_use_the_official_basis(w):
    _invoice(w, "G-10", 8000, datetime.date(2026, 11, 2))  # approved, unpaid
    assert statements.annual_accounting(2026)["basis"] == ACC
    assert statements.annual_accounting(2026)["expenditures_cents"] == 8000
    assert statements.annual_accounting(2026, CASH)["expenditures_cents"] == 0
    assert statements.budget_vs_actual(2026)["basis"] == ACC
    positions = close.fund_positions(NOV30)
    cash_positions = close.fund_positions(NOV30, CASH)
    assert positions["operating"]["cash"] == cash_positions["operating"]["cash"]
    assert positions["operating"]["balance"] == cash_positions["operating"]["balance"] - 8000


def test_a_closed_year_keeps_the_basis_it_closed_on(w):
    periods.close_period(kind=PeriodKind.YEAR, key="FY2025", summary={}, how="manual", actor=SYSTEM)
    # Closed before D138: its statements were on modified cash and stay so.
    assert basis.official_basis(2025) == CASH
    assert basis.official_basis(2026) == ACC


def _propose(actor, year=2027, b=CASH, request=None):
    return basis.propose(
        fiscal_year=year,
        basis=b,
        citation="Board resolution 2026-12",
        actor=actor,
        request=request or fresh(actor),
    )


@pytest.mark.parametrize("level", security_level.LEVELS)
def test_changing_the_basis_needs_two_board_members_at_every_level(w, level):
    if security_level.current() != level:
        security_level.set_initial(level)
    change = _propose(w.board)
    assert basis.official_basis(2027) == ACC  # not until a second board member agrees
    with pytest.raises(basis.BasisError, match="different board member"):
        basis.decide(change, agree=True, actor=w.board, request=fresh(w.board))
    with pytest.raises(basis.BasisError, match="fresh check"):
        basis.decide(change, agree=True, actor=w.board2, request=stale(w.board2))
    basis.decide(change, agree=True, actor=w.board2, request=fresh(w.board2))
    assert basis.official_basis(2027) == CASH
    assert basis.official_basis(2026) == ACC  # the year under way never changes
    assert AuditEvent.objects.filter(action="books.basis_changed").count() == 1
    assert "Changing the official reporting basis" in " ".join(security_level.ALWAYS_TWO)


def test_the_basis_changes_only_from_the_next_fiscal_year(w):
    for year, words in ((2026, "under way"), (2025, "under way"), (2028, "next fiscal year")):
        with pytest.raises(basis.BasisError, match=words):
            _propose(w.board, year)
    periods.close_period(
        kind=PeriodKind.YEAR, key="FY2025", summary={"basis": ACC}, how="manual", actor=SYSTEM
    )
    with pytest.raises(basis.BasisError, match="closed"):
        _propose(w.board, 2025)
    with pytest.raises(basis.BasisError, match="already on the accrual"):
        _propose(w.board, 2027, ACC)
    with pytest.raises(basis.BasisError, match="fresh check"):
        _propose(w.board, request=stale(w.board))
    with pytest.raises(basis.BasisError, match="citation"):
        basis.propose(
            fiscal_year=2027, basis=CASH, citation="", actor=w.board, request=fresh(w.board)
        )
    assert not ReportingBasisChange.objects.exists()


def test_an_agreement_after_the_year_started_is_refused(w):
    change = _propose(w.board)
    later = datetime.date(2027, 1, 2)
    with (
        mock.patch("django.utils.timezone.localdate", return_value=later),
        pytest.raises(basis.BasisError, match="under way"),
    ):
        basis.decide(change, agree=True, actor=w.board2, request=fresh(w.board2))


def test_decline_and_withdraw_and_one_waiting_at_a_time(w):
    change = _propose(w.board)
    with pytest.raises(basis.BasisError, match="already waiting"):
        _propose(w.board2)
    with pytest.raises(basis.BasisError, match="why"):
        basis.decide(change, agree=False, actor=w.board2)
    basis.decide(change, agree=False, actor=w.board)  # the proposer withdraws it
    assert basis.official_basis(2027) == ACC
    assert AuditEvent.objects.filter(action="books.basis_change_declined").exists()


def test_only_the_board_changes_the_basis(w):
    for who in (w.manager, w.auditor, w.owner):
        with pytest.raises(PermissionDenied):
            _propose(who)


def test_in_setup_mode_one_board_member_with_a_fresh_factor_completes_it(w):
    setup_mode.start(reason="fresh install")
    change = _propose(w.board)
    assert change.decision.agreed and basis.official_basis(2027) == CASH
    assert SoloApproval.objects.filter(action="books.basis_change").exists()


def test_a_waiting_change_is_a_my_item_for_the_other_board_members(w):
    _propose(w.board)
    assert basis.board_items(w.board2) and not basis.board_items(w.board)
    assert not basis.board_items(w.manager)


# --- Pages ---------------------------------------------------------------------------------


def test_statements_page_has_a_basis_choice_and_downloads_state_it(client, w):
    _invoice(w, "G-11", 8000, datetime.date(2026, 11, 2))
    client.force_login(w.auditor)
    page = client.get(reverse("financial_statements") + "?month=2026-11").content.decode()
    assert 'data-testid="basis-choice"' in page and "Accrual basis (official)" in page
    assert 'data-testid="accrual-to-bank"' in page and "basis-supplementary" not in page
    page = client.get(
        reverse("financial_statements") + "?month=2026-11&basis=modified_cash"
    ).content.decode()
    assert "Supplementary — not the association&#x27;s reporting basis" in page or (
        "Supplementary — not the association's reporting basis" in page
    )
    csv_ = client.get(reverse("financial_statements_csv") + "?month=2026-11&basis=modified_cash")
    assert "supplementary" in csv_["Content-Disposition"]
    assert "Supplementary — not the association" in csv_.content.decode()
    assert client.get(reverse("financial_statements_pdf") + "?year=2026").status_code == 200
    ev = AuditEvent.objects.filter(action="books.statements_exported").order_by("-id").first()
    assert ev.metadata["basis"] == ACC


def test_basis_page_permissions_and_flow(client, w):
    client.force_login(w.owner)
    assert client.get(reverse("books_basis")).status_code in (403, 404)
    client.force_login(w.manager)
    assert client.get(reverse("books_basis")).status_code == 200
    r = client.post(
        reverse("books_basis"),
        {"action": "propose", "fiscal_year": "2027", "basis": CASH, "citation": "Res 1"},
    )
    assert r.status_code == 403
    client.force_login(w.board)
    page = client.get(reverse("books_basis")).content.decode()
    assert 'data-testid="basis-years"' in page and 'data-testid="basis-propose"' in page
    # Without a fresh second factor nothing is proposed.
    client.post(
        reverse("books_basis"),
        {"action": "propose", "fiscal_year": "2027", "basis": CASH, "citation": "Res 1"},
    )
    assert not ReportingBasisChange.objects.exists()
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()
    client.post(
        reverse("books_basis"),
        {"action": "propose", "fiscal_year": "2027", "basis": CASH, "citation": "Res 1"},
    )
    assert ReportingBasisChange.objects.count() == 1


def test_invoice_page_shows_the_books_and_sets_the_period(client, w):
    inv = _invoice(w, "I-6", 1200, NOV1, approve=False)
    client.force_login(w.manager)
    r = client.post(
        reverse("invoice_action", args=[inv.pk, "books"]),
        {"fund": "operating", "covers_from": "2026-11", "covers_months": "12"},
    )
    assert r.status_code == 302
    inv.refresh_from_db()
    assert inv.covers_from == NOV1 and inv.covers_months == 12
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert 'data-testid="invoice-books"' in page and "covers 12 months" in page
    ev = AuditEvent.objects.filter(action="invoice.books_details_set").first()
    assert ev.metadata == {"fund": "operating", "months": 12}
    # An owner never reaches invoices.
    client.force_login(w.owner)
    assert client.get(reverse("invoice_detail", args=[inv.pk])).status_code in (403, 404)


def test_the_tax_worksheet_states_its_basis(w):
    from ledger.books import tax

    w1120 = tax.form_1120h(2026)
    assert w1120["basis"] == ACC and "confirm with your preparer" in w1120["basis_note"]
    data = tax.worksheet_csv(2026, actor=w.board).decode()
    assert "accrual basis" in data and "Form 3115" in data
    ev = AuditEvent.objects.filter(action="tax.exported").get()
    assert ev.metadata["basis"] == ACC


# --- Voiding an approved invoice: own matters and the board's notice (owner, 2026-11-29) ------


def test_voiding_an_approved_invoice_tells_the_board(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    inv = _invoice(w, "G-20", 20000, datetime.date(2026, 11, 3))
    with django_capture_on_commit_callbacks(execute=True):
        ops.void_approved(inv, note="Billed twice", actor=w.board)
    inv.refresh_from_db()
    assert inv.state == "void"
    assert InvoiceAccrual.objects.filter(invoice=inv, kind=AccrualKind.REVERSED).exists()
    sent = [m for m in mailoutbox if "Approved invoice voided" in m.subject]
    assert sent and {m.to[0] for m in sent} >= {w.board2.email}
    body = sent[0].body
    assert "G-20" in body and "Pond Pros" in body and "$200.00" in body and "Billed twice" in body


def test_the_manager_cannot_void_an_approved_invoice(w):
    inv = _invoice(w, "G-21", 20000, datetime.date(2026, 11, 3))
    with pytest.raises(PermissionDenied):
        ops.void_approved(inv, note="x", actor=w.manager)
    inv.refresh_from_db()
    assert inv.state == "approved"


def test_a_board_member_cannot_void_an_invoice_they_entered(w):
    inv = ops.create_invoice(
        vendor=w.vendor,
        number="G-22",
        invoice_date=datetime.date(2026, 11, 3),
        amount_cents=20000,
        category=w.cat,
        actor=w.board,
    )
    attach_sample_invoice(inv, w.board)
    ops.INVOICE.apply(inv, "submit", actor=w.board)
    ops.approve(inv, actor=w.board2)
    inv.refresh_from_db()
    with pytest.raises(ops.OperationsError, match="You entered this invoice"):
        ops.void_approved(inv, note="x", actor=w.board)
    assert AuditEvent.objects.filter(
        action="policy.own_matter_refused", metadata__action="void_approved"
    ).exists()
    # The workflow refuses it too, and the page shows the step disabled.
    with pytest.raises(ops.WorkflowError):
        ops.INVOICE.apply(inv, "void_approved", actor=w.board, note="x")
    assert "void_approved" in {t.action for t, _r in ops.INVOICE.blocked(inv, w.board)}
    ops.void_approved(inv, note="Entered twice", actor=w.board2)


def test_a_board_member_linked_to_the_vendor_cannot_void_its_invoice(w):
    from community.models import Person
    from operations.vendor_onboarding import link_conflict

    inv = _invoice(w, "G-23", 20000, datetime.date(2026, 11, 3))
    person = Person.objects.unscoped("test").get(user=w.board2)
    link_conflict(w.vendor, person, actor=w.board)
    with pytest.raises(ops.OperationsError, match="conflict-of-interest"):
        ops.void_approved(inv, note="x", actor=w.board2)
    inv.refresh_from_db()
    assert inv.state == "approved"


# --- The fund hint --------------------------------------------------------------------------


def test_a_reserve_category_or_vendor_suggests_the_reserve_fund_without_changing_it(client, w):
    roof = ExpenseCategory.objects.create(code="7100", name="Reserve - roof replacement")
    inv = _invoice(w, "R-2", 9000, NOV1, category=roof, approve=False)
    hint = accrual.fund_hint(fund=inv.fund, category_id=roof.pk, vendor_id=w.vendor.pk)
    assert "Reserve fund" in hint and "Operating fund" in hint
    assert accrual.fund_hint(fund="reserve", category_id=roof.pk, vendor_id=None) == ""
    client.force_login(w.manager)
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert 'data-testid="fund-hint"' in page
    form = client.get(reverse("invoices")).content.decode()
    assert 'data-testid="fund-hint-categories"' in form and "roof replacement" in form
    inv.refresh_from_db()
    assert inv.fund == "operating"  # never changed for the person
    # A vendor whose approved invoices are mostly reserve.
    assert accrual.fund_hint(fund="operating", category_id=w.cat.pk, vendor_id=w.vendor.pk) == ""
    _invoice(w, "R-3", 1000, NOV1, fund="reserve")
    _invoice(w, "R-4", 1000, NOV1, fund="reserve")
    hint = accrual.fund_hint(fund="operating", category_id=w.cat.pk, vendor_id=w.vendor.pk)
    assert "usually in the reserve fund" in hint
