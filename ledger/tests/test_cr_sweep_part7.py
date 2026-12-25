"""CodeRabbit's whole-repository sweep, part 7: the books, budgets and the forecast.
Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Account
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import budget_prep, budget_versions, cashflow, money
from ledger import services as ledger
from ledger.books import (
    adjustments,
    audit_export,
    close,
    coding,
    funds,
    journal,
    opening,
    periods,
    statements,
)
from ledger.books.adjustments import LineInput
from ledger.books.funds import BooksError
from ledger.books.models import Fund, GLEntry, LineSign, PeriodClose, PeriodKind
from ledger.models import BudgetLine, IncomeSource, LedgerEntry, LineKind
from ledger.tests.test_books import (  # noqa: F401
    OCT,
    OCT_END,
    START,
    _cat,
    _close_october,
    _line,
    _october,
    _rules,
    w,
)
from operations.models import Contract, ExpenseCategory, Invoice, InvoicePayment, Vendor

pytestmark = pytest.mark.django_db

D = datetime.date


def _close(key, kind=PeriodKind.MONTH):
    return periods.close_period(kind=kind, key=key, summary={}, how="manual", actor=SYSTEM)


def _fails(*_a, **_k):
    raise RuntimeError("audit log away")


# --- Periods and the books' lock -------------------------------------------------------------


@pytest.mark.parametrize("later", [("2026-11", PeriodKind.MONTH), ("FY2026", PeriodKind.YEAR)])
def test_a_reopen_asked_before_a_later_close_is_not_approved_after_it(w, later):  # noqa: F811
    october = _close(OCT)
    req = periods.request_reopen(october, reason="A missing invoice", actor=w["board"])
    with mock.patch("django.utils.timezone.localdate", return_value=D(2027, 1, 5)):
        _close(*later)
        with pytest.raises(periods.PeriodError):
            periods.decide_reopen(req, approve=True, actor=w["board2"])
        assert periods.is_closed(D(2026, 10, 1))
        periods.decide_reopen(req, approve=False, note="November closed", actor=w["board2"])


def test_a_month_is_checked_and_closed_under_the_books_lock(w, monkeypatch):  # noqa: F811
    order = []
    lock, evaluate = periods.lock_books, close.evaluate_month
    monkeypatch.setattr(periods, "lock_books", lambda: (order.append("lock"), lock())[1])
    monkeypatch.setattr(
        close, "evaluate_month", lambda key: (order.append("checks"), evaluate(key))[1]
    )
    with pytest.raises(BooksError, match="must be resolved"):
        close.close_month(OCT, actor=w["board"])
    assert order[:2] == ["lock", "checks"] and not PeriodClose.objects.exists()


def test_the_books_keep_no_change_without_its_audit_event(w):  # noqa: F811
    line = _line(w["op"], D(2026, 10, 6), -1500, "MONTHLY SERVICE CHARGE")
    with mock.patch.object(coding, "record_event", _fails), pytest.raises(RuntimeError):
        coding.code_line(line, _cat("bank_fees"), actor=w["board"])
    assert not GLEntry.objects.exists()
    entry = coding.code_line(line, _cat("bank_fees"), actor=w["board"])
    with mock.patch.object(coding, "record_event", _fails), pytest.raises(RuntimeError):
        coding.uncode(entry, reason="Wrong line", actor=w["board"])
    assert GLEntry.objects.count() == 1
    with mock.patch.object(periods, "record_event", _fails), pytest.raises(RuntimeError):
        _close(OCT)
    assert not PeriodClose.objects.exists()


def test_a_bank_accounts_chart_account_stays_once_a_month_is_closed(w):  # noqa: F811
    from ledger import chart

    other = chart.add(
        number="1015", name="Second checking", kind="asset", fund="operating", actor=w["board"]
    )
    _close(OCT)
    with pytest.raises(BooksError, match="cannot change"):
        funds.save_account(
            w["op"],
            fund=Fund.OPERATING,
            is_primary=True,
            opening_balance_cents=100000,
            gl_account=other.label,
            actor=w["board"],
        )


def test_the_second_opening_of_two_reads_the_first_ones_start(w, monkeypatch):  # noqa: F811
    """The start is read under the lock, so another date is refused, not written over."""
    with pytest.raises(BooksError, match="books' start date"):
        opening.record(
            w["op"],
            as_of=D(2026, 10, 31),
            balance_cents=5,
            actor=SYSTEM,
            evidence_required=False,
        )
    assert funds.books_start() == START
    order = []
    lock, start = periods.lock_books, funds.books_start
    monkeypatch.setattr(periods, "lock_books", lambda: (order.append("lock"), lock())[1])
    monkeypatch.setattr(funds, "books_start", lambda: (order.append("start"), start())[1])
    opening.record(
        w["op"], as_of=START, balance_cents=100000, actor=SYSTEM, evidence_required=False
    )
    assert order[0] == "lock"


# --- Figures ---------------------------------------------------------------------------------


def test_the_audit_package_has_the_openings_when_the_books_start_in_its_range(w):  # noqa: F811
    files = audit_export._gl_files(D(2026, 9, 1), OCT_END)
    text = "\n".join(v.decode() for v in files.values())
    assert "1000.00" in text and "5000.00" in text  # operating and reserve
    # A range after the start carries them in its opening balances, once.
    later = audit_export._gl_files(D(2026, 10, 1), OCT_END)
    assert "5000.00" in "\n".join(v.decode() for v in later.values())


def test_reserve_activity_shows_what_was_brought_in_when_the_books_started(w):  # noqa: F811
    year = statements.reserve_activity(D(2026, 1, 1), OCT_END)
    assert (year["opening"], year["brought_in"], year["closing"]) == (0, 500000, 500000)
    assert year["adds_up"]
    month = statements.reserve_activity(D(2026, 10, 1), OCT_END)
    assert (month["opening"], month["brought_in"]) == (500000, 0) and month["adds_up"]


def test_an_unmatched_return_leaves_the_account_its_deposit_reached(w):  # noqa: F811
    entry = mock.Mock(pk=7, reverses_id=3)
    locate = journal.cash_locator()
    locate.deposit_of[3] = 11
    locate.matched["deposit", 11] = w["rs"].pk
    assert locate.entry_connection(entry) == w["rs"].pk
    assert locate.entry(entry) == locate.item("deposit", 11)
    # On no deposit: the primary account, as before.
    assert locate.entry_connection(mock.Mock(pk=8, reverses_id=4)) == w["op"].pk


def _budget(w, *lines, year=2026):  # noqa: F811
    budget = ledger.create_budget(fiscal_year=year, actor=w["board"])
    return budget, [ledger.add_line(budget, actor=w["board"], **x) for x in lines]


def test_reserve_repairs_is_spending_not_the_contribution(w):  # noqa: F811
    repairs = ExpenseCategory.objects.create(code="5700", name="Reserve repairs")
    older = ExpenseCategory.objects.create(code="5710", name="Reserve contribution (old)")
    assert not statements._older_contribution(repairs)
    assert statements._older_contribution(older)
    assert statements._older_contribution(ExpenseCategory(code="5720", name="Transfer to reserves"))
    assert not statements._older_contribution(None)


def test_two_budget_lines_of_one_name_are_both_in_the_variances(w):  # noqa: F811
    from ledger.books import month_end

    a = ExpenseCategory.objects.create(code="5110", name="Mowing")
    b = ExpenseCategory.objects.create(code="5120", name="Plowing")
    budget, _x = _budget(
        w,
        {"kind": "expense", "name": "Grounds", "annual_cents": 120000, "category": a},
        {"kind": "expense", "name": "Grounds", "annual_cents": 240000, "category": b},
    )
    budget_versions.balance_to_zero(budget, actor=w["board"])
    ledger.adopt_budget(budget, actor=w["board"])
    totals = month_end._line_totals(2026, OCT_END, "modified_cash")
    assert [t[0] for t in totals.values()].count("Grounds") == 2


# --- Budgets ---------------------------------------------------------------------------------


def test_actuals_come_from_the_books_and_from_invoices_only_before_them(w):  # noqa: F811
    fees = ExpenseCategory.objects.create(code="6200", name="Bank fees")
    cat = _cat("bank_fees")
    ExpenseCategory.objects.filter(pk=fees.pk).update(
        code=cat.account.split(" ", 1)[0], name=cat.account.split(" ", 1)[1]
    )
    vendor = Vendor.objects.create(name="Old Vendor (test)")
    for day, cents in ((D(2026, 8, 10), 700), (D(2026, 10, 10), 40000)):
        Invoice.objects.create(
            vendor=vendor,
            number=f"V-{day:%m}",
            invoice_date=day,
            amount_cents=cents,
            category=fees,
            state="paid",
            entered_by=w["board"],
        )
    line = _line(w["op"], D(2026, 10, 6), -1500, "MONTHLY SERVICE CHARGE")
    coding.code_line(line, cat, actor=w["board"])
    # August's invoice (before the books) and the coded bank line, never October's
    # invoice again: the books have what October cost.
    booked = budget_prep._books_from(2026)[1][cat.account]
    assert booked >= 1500
    assert budget_prep.expense_actuals(2026)[fees.pk] == 700 + booked


@pytest.mark.parametrize("basis", ["accrual", "modified_cash"])
def test_a_bill_that_straddles_the_books_start_counts_once(w, monkeypatch, basis):  # noqa: F811
    from ledger.books import accrual
    from ledger.books import basis as bases

    monkeypatch.setattr(bases, "official_basis", lambda _year: basis)
    vendor = Vendor.objects.create(name="Old Vendor (test)")
    invoice = _invoice(w, vendor, "S-1", 40000, due=D(2026, 9, 20))
    with mock.patch("django.utils.timezone.localdate", return_value=D(2026, 10, 5)):
        accrual.accrue(invoice)
    InvoicePayment.objects.create(
        invoice=invoice,
        amount_cents=40000,
        paid_on=D(2026, 10, 10),
        method="check",
        recorded_by=w["board"],
    )
    Invoice.objects.filter(pk=invoice.pk).update(state="paid")
    assert budget_prep.expense_actuals(2026)[invoice.category_id] == 40000


def test_a_merged_account_has_one_actual_and_its_old_line_keeps_it(w):  # noqa: F811
    from ledger import chart

    mowing = ExpenseCategory.objects.create(code="5110", name="Mowing")
    grounds = ExpenseCategory.objects.create(code="5190", name="All grounds")
    budget, _x = _budget(
        w, {"kind": "expense", "name": "Mowing", "annual_cents": 100000, "category": mowing}
    )
    vendor = Vendor.objects.create(name="Old Vendor (test)")
    invoice = _invoice(w, vendor, "M-1", 95000, due=D(2026, 8, 20))
    Invoice.objects.filter(pk=invoice.pk).update(state="paid")
    chart.sync()
    chart.merge(chart.resolve("5110 Mowing"), chart.resolve("5190 All grounds"), actor=w["board"])
    assert budget_prep.expense_actuals(2026) == {grounds.pk: 95000}
    draft = budget_prep.prepare_next(budget, basis="higher", actor=w["board"])
    spending = draft.lines.filter(kind=LineKind.EXPENSE, role="")
    assert [(x.name, x.annual_cents) for x in spending] == [("Mowing", 100000)]
    (row,) = [r for r in budget_prep.comparison(draft)["rows"] if r["line"].name == "Mowing"]
    assert (row["prior_cents"], row["actual_cents"]) == (100000, 95000)


def test_spending_on_an_account_with_no_expense_line_gets_one(w):  # noqa: F811
    """0.170 review SIR-6352: bank fees coded all year were in no draft."""
    cat = ExpenseCategory.objects.create(code="5110", name="Mowing")
    budget, _x = _budget(
        w, {"kind": "expense", "name": "Mowing", "annual_cents": 100000, "category": cat}
    )
    fees = _cat("bank_fees")
    line = _line(w["op"], D(2026, 10, 6), -1500, "MONTHLY SERVICE CHARGE")
    coding.code_line(line, fees, actor=w["board"])
    number, name = fees.account.split(" ", 1)
    ExpenseCategory.objects.filter(code=number).delete()
    draft = budget_prep.prepare_next(budget, basis="higher", actor=w["board"])
    row = draft.lines.get(kind=LineKind.EXPENSE, name=name)
    assert row.annual_cents == budget_prep._books_from(2026)[1][fees.account] >= 1500
    assert row.category.code == number
    (seen,) = [r for r in budget_prep.comparison(draft)["rows"] if r["line"].pk == row.pk]
    assert seen["actual_cents"] == row.annual_cents


def test_a_balance_carried_over_is_no_income(w):  # noqa: F811
    """0.170 review SIR-6353."""
    from ledger.opening_import import REF_PREFIX

    charge = {"lot": w["lot"], "kind": "other_charge", "posted_on": START, "actor": SYSTEM}
    before = budget_prep.income_actuals(2026)[IncomeSource.OTHER]
    ledger.post_charge(
        **charge, amount_cents=90000, description="Carried (test)", reference=f"{REF_PREFIX}7"
    )
    assert budget_prep.income_actuals(2026)[IncomeSource.OTHER] == before
    ledger.post_charge(**charge, amount_cents=700, description="Key (test)")
    assert budget_prep.income_actuals(2026)[IncomeSource.OTHER] == before + 700


def test_an_expense_refunded_more_than_it_spent_does_not_stop_the_draft(w):  # noqa: F811
    cat = ExpenseCategory.objects.create(code="5110", name="Mowing")
    other = ExpenseCategory.objects.create(code="5120", name="Plowing")
    budget, _x = _budget(
        w, {"kind": "expense", "name": "Mowing", "annual_cents": 100000, "category": cat}
    )
    with mock.patch.object(
        budget_prep, "expense_actuals", return_value={cat.pk: -600, other.pk: -5}
    ):
        draft = budget_prep.prepare_next(budget, basis="actual", actor=w["board"])
    assert [x.annual_cents for x in draft.lines.filter(kind=LineKind.EXPENSE, role="")] == [0]


def test_the_reserves_own_interest_is_no_operating_income(w):  # noqa: F811
    for account, cents in (("rs", 125), ("op", 40)):
        line = _line(w[account], D(2026, 10, 5), cents, "INTEREST PAYMENT")
        coding.code_line(line, _cat("interest_income"), actor=w["board"])
    assert budget_prep.income_actuals(2026)[IncomeSource.OTHER] == 40


def test_a_removed_budget_line_is_never_saved_back(w):  # noqa: F811
    cat = ExpenseCategory.objects.create(code="5110", name="Mowing")
    _x, (line,) = _budget(
        w, {"kind": "expense", "name": "Mowing", "annual_cents": 120000, "category": cat}
    )
    stale = BudgetLine.objects.get(pk=line.pk)
    budget_versions.remove_line(line, actor=w["board"])
    for again in (
        lambda: budget_versions.save_line(stale, name="Mowing", annual_cents=1, actor=w["board"]),
        lambda: budget_versions.remove_line(stale, actor=w["board"]),
    ):
        with pytest.raises(ledger.LedgerError, match="removed"):
            again()
    assert not BudgetLine.objects.filter(pk=stale.pk).exists()


def test_saving_a_line_removed_meanwhile_says_so(w, client):  # noqa: F811
    cat = ExpenseCategory.objects.create(code="5110", name="Mowing")
    budget, (line,) = _budget(
        w, {"kind": "expense", "name": "Mowing", "annual_cents": 120000, "category": cat}
    )

    def gone(line, **kwargs):  # removed between the page's read and the save
        BudgetLine.objects.filter(pk=line.pk).delete()
        raise budget_versions.BudgetError("This line was removed from the budget meanwhile.")

    client.force_login(w["board"])
    with mock.patch.object(budget_versions, "save_line", side_effect=gone):
        page = client.post(
            reverse("budget_action", args=[budget.pk]),
            {"action": "save_line", "line": line.pk, "name": "Mowing", "annual": "1"},
            follow=True,
        )
    assert "removed from the budget meanwhile" in page.content.decode()


def test_the_setup_page_takes_the_books_lock_before_the_charts(w):  # noqa: F811
    from ledger import accounting, chart
    from ledger.models import AccountingSetup

    order = []
    books, claim = periods.lock_books, chart.claim
    with (
        mock.patch.object(periods, "lock_books", lambda: order.append("books") or books()),
        mock.patch.object(chart, "claim", lambda *a, **k: order.append("chart") or claim(*a, **k)),
    ):
        setup = AccountingSetup.get()
        accounting.save_setup(
            gl_accounts=setup.gl_accounts,
            opening_cash_cents=setup.opening_cash_cents,
            opening_cash_on=setup.opening_cash_on,
            actor=w["board"],
        )
    assert order[0] == "books" and "chart" in order


def test_an_older_setup_page_never_undoes_the_books_start(w, client):  # noqa: F811
    """0.170.0 review SIR-502: a start recorded meanwhile stays."""
    from ledger import accounting
    from ledger.models import AccountingSetup

    AccountingSetup.objects.update(opening_cash_on=None, opening_cash_cents=0)
    client.force_login(w["board"])
    page = client.get(reverse("accounting") + "?tab=setup").content.decode()
    assert 'name="start_seen" value="|0"' in page
    AccountingSetup.objects.update(opening_cash_on=START, opening_cash_cents=500)
    old = {"section": "setup", "start_seen": "|0", "opening_cash": "", "opening_cash_on": ""}
    page = client.post(reverse("accounting"), old).content.decode()
    assert "changed after this page was opened" in page
    setup = AccountingSetup.get()
    assert (setup.opening_cash_on, setup.opening_cash_cents) == (START, 500)
    # Drawn again with the old values, it keeps the old mark: pressed again, or after a
    # mistyped amount, it is refused all the same (SIR-601, SIR-651).
    for again in (old, old | {"opening_cash": "abc"}, old):
        assert 'name="start_seen" value="|0"' in page
        page = client.post(reverse("accounting"), again).content.decode()
        setup = AccountingSetup.get()
        assert (setup.opening_cash_on, setup.opening_cash_cents) == (START, 500)
    accounting.save_setup(
        gl_accounts=setup.gl_accounts,
        opening_cash_cents=500,
        opening_cash_on=START,
        actor=w["board"],
        start_seen=accounting.start_mark(setup),
    )


def test_a_charge_reversed_after_the_books_start_counts_nothing(w):  # noqa: F811
    """0.170.0 review BUG-001: the books held the reversal, and the charge was left out."""
    before = budget_prep.income_actuals(2026)[IncomeSource.OTHER]
    with system_access("t"):
        fee = LedgerEntry.objects.create(
            lot=w["lot"],
            posted_on=START - datetime.timedelta(days=60),
            kind="late_fee",
            amount_cents=10000,
            description="Late fee (test)",
        )
    late = budget_prep.income_actuals(2026)
    assert sum(late.values()) > before
    with mock.patch("django.utils.timezone.localdate", return_value=D(2026, 10, 20)):
        ledger.reverse_entry(fee, actor=w["board"], reason="Charged in error")
    after = budget_prep.income_actuals(2026)
    assert sum(late.values()) - sum(after.values()) == 10000


def test_a_capital_contribution_before_the_books_start_is_actual_income(w):  # noqa: F811
    """0.170.0 review BUG-003."""
    with system_access("t"):
        LedgerEntry.objects.create(
            lot=w["lot"],
            posted_on=START - datetime.timedelta(days=60),
            kind="capital_contrib",
            amount_cents=20000,
            description="Capital contribution (test)",
        )
    assert budget_prep.income_actuals(2026)[IncomeSource.CAPITAL] == 20000


def test_special_assessments_have_actual_income(w):  # noqa: F811
    with system_access("t"):
        LedgerEntry.objects.create(
            lot=w["lot"],
            posted_on=D(2026, 8, 5),
            kind="special_assess",
            amount_cents=30000,
            description="Pond (test)",
        )
    assert budget_prep.income_actuals(2026)[IncomeSource.SPECIAL] == 30000


def test_lines_that_share_a_category_share_its_actual():
    lines = [BudgetLine(pk=n, annual_cents=c, category_id=1) for n, c in ((1, 50000), (2, 50000))]

    def picked(actual, basis="actual", lines=lines):
        return budget_prep._picked(lines, {1: actual}, basis, lambda x: x.category_id)

    assert picked(100000) == {1: 50000, 2: 50000}
    assert picked(150001) == {1: 75000, 2: 75001}
    assert picked(80000, "higher") == {1: 50000, 2: 50000}
    zero = [BudgetLine(pk=n, annual_cents=0, category_id=1) for n in (1, 2, 3)]
    assert sum(picked(100, lines=zero).values()) == 100


def test_no_line_changes_once_the_budget_is_adopted(w):  # noqa: F811
    cat = ExpenseCategory.objects.create(code="5110", name="Mowing")
    budget, (line,) = _budget(
        w, {"kind": "expense", "name": "Mowing", "annual_cents": 120000, "category": cat}
    )
    stale = BudgetLine.objects.select_related("budget").get(pk=line.pk)
    assert stale.budget.status == "draft"
    budget_versions.balance_to_zero(budget, actor=w["board"])
    ledger.adopt_budget(budget, actor=w["board"])
    # Read before the adoption: its status is read again under the budget's lock.
    with pytest.raises(ledger.LedgerError):
        budget_versions.save_line(stale, name="Mowing", annual_cents=1, actor=w["board"])
    with pytest.raises(ledger.LedgerError):
        budget_versions.remove_line(stale, actor=w["board"])
    assert BudgetLine.objects.get(pk=line.pk).annual_cents == 120000


def test_an_assessment_line_never_goes_below_zero(w):  # noqa: F811
    budget, _x = _budget(
        w,
        {
            "kind": "income",
            "name": "Assessments",
            "annual_cents": 100000,
            "income_source": "assessments",
        },
        {
            "kind": "income",
            "name": "More assessments",
            "annual_cents": 900000,
            "income_source": "assessments",
        },
        year=2027,
    )
    budget_versions.set_proposed_amount(budget, 1000, actor=w["board"])
    lines = budget.lines.filter(kind=LineKind.INCOME, income_source="assessments")
    target = budget_versions._sync_plan(budget, budget_versions.lines_of(budget))["target"]
    assert target > 0 and [x.annual_cents for x in lines] == [target]
    # One an older release left negative, not the first by name, is folded too (SIR-508).
    lines.update(name="Dues", annual_cents=target + 100)
    BudgetLine.objects.create(
        budget=budget,
        kind=LineKind.INCOME,
        name="Older",
        income_source=IncomeSource.ASSESSMENTS,
        annual_cents=-100,
    )
    assert budget_versions.needs_sync(budget)
    budget_versions.sync_assessment(budget, actor=w["board"])
    assert not budget_versions.needs_sync(budget)
    assert [x.annual_cents for x in lines.all()] == [target]


# --- The forecast ----------------------------------------------------------------------------


def _invoice(w, vendor, number, cents, *, fund="operating", due, **kw):  # noqa: F811
    cat, _new = ExpenseCategory.objects.get_or_create(code="5110", defaults={"name": "Mowing"})
    return Invoice.objects.create(
        vendor=vendor,
        number=number,
        invoice_date=due,
        due_date=due,
        amount_cents=cents,
        category=cat,
        fund=fund,
        state="approved",
        entered_by=w["board"],
        **kw,
    )


def _months(n=3):
    first = cashflow.add_months(timezone.localdate().replace(day=1), 1)
    return [cashflow.add_months(first, i) for i in range(n)]


def test_unpaid_invoices_leave_the_fund_that_pays_them_less_what_was_paid(w):  # noqa: F811
    vendor = Vendor.objects.create(name="Pond Pros (test)")
    months = _months()
    part = _invoice(w, vendor, "A-1", 100000, due=months[1])
    InvoicePayment.objects.create(
        invoice=part,
        amount_cents=60000,
        paid_on=timezone.localdate(),
        method="check",
        recorded_by=w["board"],
    )
    _invoice(w, vendor, "A-2", 70000, fund="reserve", due=months[0])
    unpaid = cashflow.unpaid_invoices(months, timezone.localdate())
    assert unpaid == {"operating": [0, 40000, 0], "reserve": [70000, 0, 0]}
    # Dated ahead, a payment is not in the opening cash yet: it goes out in the month
    # it is dated, not the month its invoice was due. One paid by now owes nothing.
    ahead = (months[1] - timezone.localdate()).days
    for number, days in (("A-3", ahead), ("A-4", 0)):
        inv = _invoice(w, vendor, number, 5000, due=months[2])
        InvoicePayment.objects.create(
            invoice=inv,
            amount_cents=5000,
            paid_on=timezone.localdate() + datetime.timedelta(days=days),
            method="check",
            recorded_by=w["board"],
        )
        Invoice.objects.filter(pk=inv.pk).update(state="paid")
    unpaid = cashflow.unpaid_invoices(months, timezone.localdate())
    assert unpaid == {"operating": [0, 45000, 0], "reserve": [70000, 0, 0]}


def test_the_reserves_invoices_come_out_of_its_plan_not_on_top():
    months = [D(2027, m, 1) for m in (1, 2, 3)]
    out = cashflow._reserve_out
    assert out(months, [0, 0, 100000], [70000, 0, 0]) == [70000, 0, 30000]
    assert out(months, [0, 0, 50000], [70000, 0, 0]) == [70000, 0, 0]
    assert out(months, [50000, 0, 50001], [1, 0, 0]) == [50000, 0, 50001]
    assert out(months, [0, 0, 0], [0, 5, 0]) == [0, 5, 0]


def test_a_contract_period_already_invoiced_is_counted_once(w):  # noqa: F811
    vendor = Vendor.objects.create(name="Lawn Co (test)")
    months = _months()
    contract = Contract.objects.create(
        vendor=vendor,
        title="Mowing",
        starts_on=months[0],
        ends_on=cashflow.add_months(months[-1], 1),
        amount_cap_cents=100000,
        category=ExpenseCategory.objects.create(code="mow", name="Mowing (test)"),
        schedule="monthly",
        citation="Resolution (test)",
        state="active",
        entered_by=w["board"],
    )
    before = cashflow._operating_out(months, [0, 0, 0])
    assert before[0] == 100000
    _invoice(w, vendor, "C-1", 100000, due=months[0], contract=contract)
    after = cashflow._operating_out(
        months, cashflow.unpaid_invoices(months, timezone.localdate())["operating"]
    )
    assert after == before
    # An extra takes off only itself, one accepted as the month's takes it all (SIR-6303).
    _invoice(w, vendor, "C-2", 30000, due=months[1], contract=contract)
    _invoice(
        w, vendor, "C-3", 90000, due=months[2], contract=contract,
        contract_period=contract.period_for(months[2]),
    )  # fmt: skip
    after = cashflow._operating_out(months, [0, 0, 0])
    assert after[1:] == [max(70000, before[1] - 100000), max(0, before[2] - 100000)]


def test_the_forecast_opens_with_the_books_today(w):  # noqa: F811
    _close_october(w)
    assert money.position().closed
    today = timezone.localdate()
    before = cashflow.opening_balances(today)
    line = _line(w["op"], today, -2500, "PAID TODAY")
    coding.code_line(line, _cat("bank_fees"), actor=w["board"])
    after = cashflow.opening_balances(today)
    assert not after.closed and before.operating - after.operating == 2500
    assert money.position(today).operating != after.operating  # the closed month's own


# --- Owners' accounts, reminders, the allowance ------------------------------------------------


def test_a_charge_moved_from_a_closed_month_stays_with_its_own_date(w):  # noqa: F811
    lot, on = w["lot"], D(2026, 10, 10)
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=5000,
        description="October key (test)",
        posted_on=on,
        actor=SYSTEM,
    )
    _close(OCT)
    first, second = make_member(), make_member()
    with mock.patch("community.tasks.notify_board.defer"):
        for buyer, day in ((first, D(2026, 10, 5)), (second, D(2026, 11, 1))):
            community.transfer_lot(lot, new_owners=[buyer.person], transfer_date=day, actor=SYSTEM)
    with system_access("t"):
        theirs = Account.objects.get(lot=lot, opened_on=D(2026, 10, 5))
        later = Account.objects.get(lot=lot, closed_on__isnull=True)
    # The copy is dated today (October is closed); it is still the first buyer's.
    assert ledger.balance(lot.pk, account=theirs.pk) == 5000
    assert ledger.balance(lot.pk, account=later.pk) == 0


def test_a_reminder_the_mail_service_refused_is_tried_again(w):  # noqa: F811
    from comms import delivery
    from comms.models import EmailProviderState
    from ledger import collection_policy as cp
    from ledger.models import CourtesyReminder

    today = timezone.localdate()

    def refused(*_a, **_k):
        delivery.note_send_failure("550")
        return 0

    with mock.patch("django.core.mail.EmailMessage.send", refused):
        assert not cp.send_courtesy_email(w["lot"], {"a@example.test"}, 5000, today)
    with system_access("t"):
        assert not CourtesyReminder.objects.exists()
    # The failure itself stays on record (SIR-6301).
    assert EmailProviderState.objects.get().last_send_failure == "550"

    def one_of_two(message, **_k):
        return int(message.to == ["a@example.test"])

    # Only the copies taken are counted (SIR-505).
    with mock.patch("django.core.mail.EmailMessage.send", one_of_two):
        both = {"a@example.test", "b@example.test"}
        assert cp.send_courtesy_email(w["lot"], both, 5000, today) == 1
    with pytest.raises(cp.CollectionPolicyError, match="already went"):
        cp.send_courtesy_email(w["lot"], {"a@example.test"}, 5000, today)


def test_the_years_allowance_is_proposed_once(monkeypatch, w):  # noqa: F811
    from ledger.books import allowance

    monkeypatch.setattr(
        allowance,
        "suggestion",
        lambda year: {"suggested": 30000, "held": 0, "change": 30000, "as_of": OCT_END},
    )
    entry = allowance.propose(2026, actor=w["board"])
    assert allowance.waiting(2026) == entry and allowance.waiting(2025) is None
    with pytest.raises(allowance.AllowanceError, match="already proposed"):
        allowance.propose(2026, actor=w["board2"])
    adjustments.approve(entry, actor=w["board2"])
    assert allowance.waiting(2026) is None


def test_an_approved_adjusting_entry_holds_the_books_start(w):  # noqa: F811
    from ledger.books import start_history

    entry = adjustments.enter(
        entry_on=D(2026, 10, 15),
        reason="Insurance paid ahead",
        lines=[
            LineInput(funds.PREPAID_ACCOUNT, Fund.OPERATING, debit_cents=2500, memo="Prepaid"),
            LineInput("6950 Adjustments", Fund.OPERATING, credit_cents=2500),
        ],
        actor=w["board"],
    )
    before = start_history._posted_between(START, OCT_END)
    adjustments.approve(entry, actor=w["board2"])
    assert start_history._posted_between(START, OCT_END) == before + 1


def test_a_rule_is_kept_only_with_its_audit_event(w):  # noqa: F811
    from ledger.models import CodingRule

    with mock.patch.object(coding, "record_event", _fails), pytest.raises(RuntimeError):
        coding.save_rule(
            name="Fee",
            contains="FEE",
            sign=LineSign.OUT,
            category=_cat("bank_fees"),
            actor=w["board"],
            apply_now=False,
        )
    assert not CodingRule.objects.exists()
    assert not AuditEvent.objects.filter(action="books.rule_saved").exists()
