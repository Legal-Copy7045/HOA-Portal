"""Finance review fixes, second train (2026-12-16): F7 closed months never
change, F8 statements by fund, F9 wording, F10 refunds reduce the expense,
F13 the year-end allowance, F14 owner balances per account, F15 investments
held at the books' start."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.utils import timezone

from community import services as community
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger
from ledger.books import statements

pytestmark = pytest.mark.django_db


# --- F14: owner balances per ownership account ----------------------------------------------


def test_balance_sheet_keeps_seller_credit_and_buyer_debt_apart():
    """A seller's credit left on the old account and the buyer's unpaid
    charge on the same home are an asset and a liability, never netted."""
    today = timezone.localdate()
    lot = LotFactory(street_address="9 Sale Street")
    make_member(email="seller-f14@example.com", lots=[lot])
    board = make_member(board=True)
    ledger.record_payment(
        lot=lot,
        amount_cents=5000,
        received_on=today - datetime.timedelta(days=10),
        reference="F14",
        actor=board,
    )
    buyer = make_member(email="buyer-f14@example.com")
    with system_access("test"):
        buyer_person = Person.objects.get(user=buyer)
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(
            lot,
            new_owners=[buyer_person],
            transfer_date=today - datetime.timedelta(days=2),
            actor=SYSTEM,
        )
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=5000,
        description="Gate repair",
        posted_on=today,
        actor=SYSTEM,
    )
    owed, held, homes = statements._owner_split(today)
    assert held == 5000
    assert owed == 5000
    assert homes == 1
    assert statements.owner_credit_held(today) == 5000


# --- F15: investments held at the books' start ----------------------------------------------


def test_investment_bought_before_the_books_start_opens_as_an_asset():
    """A CD bought before the books' start is an asset from the start, so
    the balance sheet's reserve assets match the Finance overview and a
    later redemption never leaves a negative investment."""
    from ledger import investments
    from ledger.books import funds
    from ledger.books.models import Fund
    from ledger.models import AccountingSetup, BankConnection

    today = timezone.localdate()
    start = today - datetime.timedelta(days=40)
    funds.ensure_default_categories()
    board = make_member(board=True)
    board2 = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = start
    setup.opening_cash_cents = 0
    setup.save()
    rs = BankConnection.objects.create(
        provider="file", display_name="Reserve savings", account_last_four="0202", created_by=board
    )
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=100_000, actor=SYSTEM)
    holding = investments.record_purchase(
        kind="cd",
        institution="Example Bank",
        last_four="1234",
        fund=Fund.RESERVE,
        purchased_on=start - datetime.timedelta(days=200),
        principal_cents=500_000,
        rate_bp=400,
        matures_on=today + datetime.timedelta(days=100),
        interest_paid="maturity",
        connection=rs,
        actor=board,
    )
    investments.decide_purchase(holding, approve=True, actor=board2)
    sheet = statements.balance_sheet(today, "modified_cash")
    reserve = dict(sheet["funds"][Fund.RESERVE]["assets_rows"])
    account = investments.asset_account(Fund.RESERVE)
    assert reserve[account] == 500_000
    assert sheet["funds"][Fund.RESERVE]["fund_balance"] == 600_000
    assert investments.total(Fund.RESERVE, today) == reserve[account]
    # Aikido / 0.122 review BUG-002: renamed in the chart, the opening holding
    # follows the account like the rest of the journal (one line, not two).
    from ledger import chart

    acct = chart.resolve(account)
    chart.sync()
    acct = chart.resolve(account)
    renamed = chart.update(
        acct, number=acct.number, name="Reserve CDs", fund=acct.fund, actor=board
    )
    sheet = statements.balance_sheet(today, "modified_cash")
    reserve = dict(sheet["funds"][Fund.RESERVE]["assets_rows"])
    assert reserve.get(renamed.label) == 500_000 and account not in reserve


# --- F7: closed months never change ---------------------------------------------------------

from ledger.tests.test_books import OCT, RUN_DAY, _cat, _line, _october, _rules  # noqa: E402


@pytest.fixture
def w():
    """test_books' world: books from Sep 30, 2026, an operating and a
    reserve account, two homes."""
    from community.models import Role
    from community.tests.factories import LONG_AGO, owned_lot
    from ledger.books import funds
    from ledger.books.models import Fund
    from ledger.models import AccountingSetup, BankConnection

    funds.ensure_default_categories()
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    lot = LotFactory(street_address="1 Alpha Way")
    lot_b = owned_lot(street_address="2 Bravo Way")
    make_member(since=LONG_AGO, lots=[lot])
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2026, 9, 30)
    setup.opening_cash_cents = 100000
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    rs = BankConnection.objects.create(provider="file", display_name="Reserve", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=100000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=500000, actor=SYSTEM)
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "lot": lot,
        "lot_b": lot_b,
        "op": op,
        "rs": rs,
    }


NOV = "2026-11"
OTHER_NEW = "4260 Other owner charges B"


def _closed_october(w):
    from ledger.books import close

    _rules(w)
    ledger.post_charge(
        lot=w["lot_b"],
        kind="other_charge",
        amount_cents=2500,
        description="Gate repair",
        posted_on=datetime.date(2026, 10, 10),
        actor=SYSTEM,
    )
    _october(w)
    assert close.run(today=RUN_DAY)["closed"] == [OCT]


def _save_mapping(w, text):
    from ledger import accounting
    from ledger.models import AccountingSetup

    setup = AccountingSetup.get()
    return accounting.save_setup(
        gl_accounts=text,
        opening_cash_cents=setup.opening_cash_cents,
        opening_cash_on=setup.opening_cash_on,
        actor=w["board"],
    )


def _accounts_in(start, end):
    from ledger.books import journal

    return {x.account for x in journal.journal(start, end)}


def test_close_keeps_the_months_figures(w):
    from ledger.books import closed_figures
    from ledger.books.models import ClosedFigures, PeriodClose

    _closed_october(w)
    kept = ClosedFigures.objects.get(close=PeriodClose.objects.get(period=OCT))
    assert not kept.backfilled
    assert kept.figures["modified_cash"]["operating|6100 Bank fees"] == 1500
    assert set(kept.figures) == {"accrual", "modified_cash"}
    assert closed_figures.drift() == []


def test_income_account_changed_after_a_close_applies_from_the_first_open_day(w):
    from ledger.books import close, closed_figures
    from ledger.books.models import GLMappingChange
    from ledger.models import AccountingSetup

    _closed_october(w)
    old = AccountingSetup.get().accounts()["other_charge"]
    _save_mapping(w, f"other_charge = {OTHER_NEW}")
    change = GLMappingChange.objects.get()
    assert (change.key, change.old_account, change.new_account) == ("other_charge", old, OTHER_NEW)
    assert change.effective_from == datetime.date(2026, 11, 1)
    ledger.post_charge(
        lot=w["lot_b"],
        kind="other_charge",
        amount_cents=700,
        description="Key fob",
        posted_on=datetime.date(2026, 11, 3),
        actor=SYSTEM,
    )
    october = _accounts_in(datetime.date(2026, 10, 1), datetime.date(2026, 10, 31))
    november = _accounts_in(datetime.date(2026, 11, 1), datetime.date(2026, 11, 30))
    assert old in october and OTHER_NEW not in october
    assert OTHER_NEW in november and old not in november
    assert closed_figures.drift() == []
    check = next(c for c in close.evaluate_month(NOV).checks if c.key == "closed_unchanged")
    assert check.status == "pass"
    # The tax worksheet still counts the October charge as members' income.
    assert {old, OTHER_NEW} <= closed_figures.accounts_of(
        "other_charge", AccountingSetup.get().accounts()
    )
    # Aikido 2026-12-17: the budget comparison counts the old account too.
    assert closed_figures.earlier_accounts([OTHER_NEW], AccountingSetup.get().accounts()) == {old}
    from ledger.models import IncomeSource

    assert {old, OTHER_NEW} <= set(statements.income_accounts()[IncomeSource.OTHER])


def test_balance_sheet_account_cannot_change_once_a_month_is_closed(w):
    from ledger.accounting import AccountingError
    from ledger.books.models import GLMappingChange
    from ledger.models import AccountingSetup

    _closed_october(w)
    before = AccountingSetup.get().accounts()["receivable"]
    with pytest.raises(AccountingError, match="balance sheet account"):
        _save_mapping(w, "receivable = 1210 Owner receivables B")
    assert AccountingSetup.get().accounts()["receivable"] == before
    assert not GLMappingChange.objects.exists()
    # 0.122 review BUG-001: an unnumbered label has no first digit to go by;
    # the key's standard account (1200) still makes it a balance sheet account.
    with pytest.raises(AccountingError, match="balance sheet account"):
        _save_mapping(w, "receivable = Owner balances B")
    assert not GLMappingChange.objects.exists()


def test_a_change_that_moves_a_closed_month_blocks_the_next_close(w):
    from ledger.books import close
    from ledger.models import AccountingSetup

    _closed_october(w)
    setup = AccountingSetup.get()
    old = setup.accounts()["other_charge"]
    # Written around save_setup (as a bug or a direct database edit would).
    setup.gl_accounts = (setup.gl_accounts or "") + f"\nother_charge = {OTHER_NEW}"
    setup.save()
    assert setup.accounts()["other_charge"] == OTHER_NEW
    check = next(c for c in close.evaluate_month(NOV).checks if c.key == "closed_unchanged")
    assert check.status == "fail" and check.blocking
    (item,) = check.items
    assert item.key.startswith(f"drift:{OCT}:") and old in item.title and OTHER_NEW in item.title
    assert item.amount_cents == 2500 and item.money


def test_renaming_an_account_in_the_chart_is_not_a_change(w):
    from ledger import chart
    from ledger.books import closed_figures

    _closed_october(w)
    account = chart.resolve("6100 Bank fees")
    chart.claim("6100 Bank and card fees", previous=account.label, actor=w["board"])
    assert chart.canonical("6100 Bank fees") == "6100 Bank and card fees"
    assert closed_figures.drift() == []


# --- F8: statements by fund -----------------------------------------------------------------


def test_fund_statement_has_a_column_per_fund_and_rolls_forward(w):
    from core.tests.pdftext import paragraph_text

    _rules(w)
    _october(w)
    from ledger.books import coding

    coding.apply_rules()
    fs = statements.fund_statement(datetime.date(2026, 10, 1), datetime.date(2026, 10, 31))
    assert fs["funds"] == ["Operating fund", "Reserve fund"]
    income = {r["account"]: r for r in fs["income_rows"]}
    assert income["4500 Interest income"]["funds"] == [0, 125]
    expense = {r["account"]: r for r in fs["expense_rows"]}
    assert expense["6100 Bank fees"]["funds"] == [1500, 0]
    assert fs["excess"]["funds"] == [-1500, 125]
    assert fs["transfers"]["funds"] == [-50000, 50000] and fs["transfers"]["total"] == 0
    assert fs["opening"]["funds"] == [100000, 500000]
    assert fs["closing"]["funds"] == [100000 - 1500 - 50000, 500000 + 125 + 50000]
    assert fs["adds_up"]
    # A period that takes in the books' start shows the balances brought in.
    wide = statements.fund_statement(datetime.date(2026, 9, 1), datetime.date(2026, 10, 31))
    assert wide["opening"]["funds"] == [0, 0]
    assert wide["other_rows"][0]["funds"] == [100000, 500000]
    assert wide["adds_up"]
    s = statements.statement_set(statements.period_for(month=OCT))
    text = " ".join(
        paragraph_text(t) for style, t in statements.pdf_paragraphs(s) if style != "letterhead"
    )
    assert statements.EXCESS_LABEL in text and "Net income" not in text
    assert "Fund balances, end of period" in text
    csv = statements.csv_bytes(s).decode()
    assert statements.EXCESS_LABEL in csv and "Net income" not in csv


def test_statements_page_shows_fund_columns(client, w):
    from django.urls import reverse

    _rules(w)
    _october(w)
    client.force_login(w["board"])
    html = client.get(reverse("financial_statements"), {"month": OCT}).content.decode()
    assert 'data-testid="fund-statement"' in html
    assert "Excess (deficiency) of revenues over expenses" in html
    assert "Net income" not in html


# --- F9: wording ----------------------------------------------------------------------------


def test_setup_groups_put_credits_with_income_and_bad_debt_with_costs():
    from ledger import accounting
    from ledger.models import AccountingSetup

    groups = {
        g["heading"]: [r["key"] for r in g["rows"]]
        for g in accounting.setup_groups(AccountingSetup.get())
    }
    assert groups["Money owed to the association"] == ["receivable"]
    assert {"credit", "bad_debt_recovered"} <= set(groups["Money coming in"])
    assert groups["Costs"] == ["bad_debt"]
    assert accounting.standard_accounts()["surplus_fund"] == "3100 Surplus credited to owners"
    assert accounting.GL_LABELS["surplus_fund"] == "Surplus credited to owners"


def test_migration_renames_the_standard_surplus_account():
    import importlib

    from django.apps import apps

    from ledger import chart
    from ledger.models import AccountingSetup, ChartAccount

    migration = importlib.import_module("ledger.migrations.0079_finance_fix2")
    account = ChartAccount.objects.create(
        number="3100", name="Reserve and surplus fund", kind="equity"
    )
    setup = AccountingSetup.get()
    setup.gl_accounts = "surplus_fund = 3100 Reserve and surplus fund"
    setup.save()
    migration.rename_surplus_account(apps, None)
    account.refresh_from_db()
    assert account.name == "Surplus credited to owners"
    assert AccountingSetup.get().accounts()["surplus_fund"] == "3100 Surplus credited to owners"
    assert chart.canonical("3100 Reserve and surplus fund") == "3100 Surplus credited to owners"


# --- F10: a vendor refund reduces the expense -----------------------------------------------


def test_vendor_refund_goes_back_to_the_expense(w):
    from ledger.books import coding
    from ledger.books.funds import BooksError

    line = _line(w["op"], datetime.date(2026, 10, 20), 4000, "INSURER REFUND")
    accounts = coding.refund_accounts()
    assert "5300 Insurance" in accounts and not any(a.startswith("4") for a in accounts)
    with pytest.raises(BooksError, match="Choose the expense"):
        coding.code_line(line, _cat("refunds_received"), actor=w["board"])
    with pytest.raises(BooksError, match="from the list"):
        coding.code_line(
            line, _cat("refunds_received"), refund_of="4900 Other income", actor=w["board"]
        )
    entry = coding.code_line(
        line, _cat("refunds_received"), refund_of="5300 Insurance", actor=w["board"]
    )
    assert entry.category_account == "5300 Insurance"
    # Aikido 2026-12-17: the line carries the expense kind (an unnumbered
    # expense account would otherwise read as income from the category's hint).
    from ledger import accounting

    refund = [
        x
        for x in accounting.journal_lines(datetime.date(2026, 10, 1), datetime.date(2026, 10, 31))
        if x.ref == f"B{line.pk}" and x.account == "5300 Insurance"
    ]
    assert refund and all(x.kind == "expense" for x in refund)
    stmt = statements.income_statement(datetime.date(2026, 10, 1), datetime.date(2026, 10, 31))
    expense = {r["account"]: r["total"] for r in stmt["expense_rows"]}
    assert expense["5300 Insurance"] == -4000
    assert not any(r["account"].startswith("4800") for r in stmt["income_rows"])
    with pytest.raises(BooksError, match="never coded by a rule"):
        coding.save_rule(
            name="Refunds", contains="REFUND", category=_cat("refunds_received"), actor=w["board"]
        )


def test_adjustment_needs_a_note(w):
    from ledger.books import coding
    from ledger.books.funds import BooksError

    line = _line(w["op"], datetime.date(2026, 10, 21), -300, "BANK ERROR")
    with pytest.raises(BooksError, match="what the adjustment is for"):
        coding.code_line(line, _cat("adjustments"), actor=w["board"])
    entry = coding.code_line(
        line, _cat("adjustments"), memo="Bank's error, corrected next month", actor=w["board"]
    )
    assert entry.memo.startswith("Bank's error")


# --- F13: the year-end allowance --------------------------------------------------------------


def test_allowance_is_suggested_and_proposed_as_an_adjusting_entry():
    from community.tests.factories import owned_lot
    from ledger.books import adjustments, allowance, close, funds
    from ledger.books.models import Fund
    from ledger.models import AccountingSetup, BankConnection

    funds.ensure_default_categories()
    board = make_member(board=True)
    board2 = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2025, 6, 30)
    setup.opening_cash_cents = 0
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    lot = owned_lot(street_address="7 Late Lane")
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=30000,
        description="Repair charged back",
        posted_on=datetime.date(2025, 8, 1),
        actor=SYSTEM,
    )
    s = allowance.suggestion(2025)
    assert (s["suggested"], s["held"], s["change"]) == (30000, 0, 30000)
    # Aikido 2026-12-17: someone who can't enter journal entries is refused
    # before the allowance account is added to the chart.
    from django.core.exceptions import PermissionDenied

    from ledger import chart

    with pytest.raises(PermissionDenied):
        allowance.propose(2025, actor=make_member())
    assert chart.resolve(allowance.ACCOUNT) is None
    year = close.evaluate_year(2025)
    check = next(c for c in year.checks if c.key == "allowance")
    assert not check.blocking and check.status == "warn"
    # Aikido 2026-12-17: offered on the year's last month too, while that month
    # is open, so the entry can still be dated the year's last day.
    month = close.evaluate_month("2025-12")
    in_month = next(c for c in month.checks if c.key == "allowance")
    assert in_month.items and in_month.items[0].obj["can_propose"]
    assert not any(c.key == "allowance" for c in close.evaluate_month("2025-11").checks)
    entry = allowance.propose(2025, actor=board)
    assert entry.entry_on == datetime.date(2025, 12, 31) and entry.basis == "accrual"
    lines = {x.account: (x.debit_cents, x.credit_cents) for x in entry.lines.all()}
    assert lines[allowance.ACCOUNT] == (0, 30000)
    assert lines[AccountingSetup.get().accounts()["bad_debt"]] == (30000, 0)
    adjustments.approve(entry, actor=board2)
    assert allowance.held(datetime.date(2025, 12, 31)) == 30000
    assert allowance.suggestion(2025)["change"] == 0
    with pytest.raises(allowance.AllowanceError):
        allowance.propose(2025, actor=board)


def test_allowance_after_the_last_month_closed_is_not_proposed(monkeypatch):
    """Aikido 2026-12-17: once the year's last month is closed, the entry can't
    be dated in it, so no proposal is offered or entered; the item says to
    record the change in the first open month."""
    from community.tests.factories import owned_lot
    from ledger.books import allowance, close, funds, periods
    from ledger.models import AccountingSetup

    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2025, 6, 30)
    setup.opening_cash_cents = 0
    setup.save()
    lot = owned_lot(street_address="8 Late Lane")
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=20000,
        description="Repair charged back",
        posted_on=datetime.date(2025, 8, 1),
        actor=SYSTEM,
    )
    monkeypatch.setattr(periods, "is_closed", lambda day: day <= datetime.date(2025, 12, 31))
    check = next(c for c in close.evaluate_year(2025).checks if c.key == "allowance")
    item = check.items[0]
    assert not item.obj["can_propose"] and "first open month" in item.title
    with pytest.raises(allowance.AllowanceError, match="first open month"):
        allowance.propose(2025, actor=board)


def _drift_october(w):
    from ledger.models import AccountingSetup

    _closed_october(w)
    setup = AccountingSetup.get()
    setup.gl_accounts = (setup.gl_accounts or "") + f"\nother_charge = {OTHER_NEW}"
    setup.save()


def test_an_agreed_note_on_a_closed_months_difference_carries_forward(w):
    """0.122.0 review BUG-003: a note agreed on a closed month's difference
    stands at later closes while the amount is unchanged; a new amount asks
    again."""
    from ledger.books import close

    _drift_october(w)

    def drift_item(month):
        check = next(c for c in close.evaluate_month(month).checks if c.key == "closed_unchanged")
        (item,) = check.items
        return item

    item = drift_item(NOV)
    assert not item.accepted
    note = close.record_note(
        period=NOV,
        check_key="closed_unchanged",
        item=item.key,
        reason="Gate repair moved to its own account; agreed with the treasurer",
        amount_cents=item.amount_cents,
        actor=w["board"],
    )
    if note.needs_agreement:
        close.agree(note, actor=w["board2"])
    assert drift_item(NOV).accepted
    later = drift_item("2026-12")
    assert later.accepted and later.note.pk == note.pk
    # A different amount is a new difference: asked again.
    assert close._carried("closed_unchanged", item.key, item.amount_cents + 900, "2026-12") is None
    assert close._carried("closed_unchanged", item.key, item.amount_cents, NOV) is None


def test_a_different_change_of_the_same_amount_is_asked_again(w):
    """0.126.0 Aikido review: an agreed note carries forward only to the same
    difference (the same funds and accounts moved by the same amounts), not
    to another change whose largest amount happens to match."""
    from ledger.books import close, closed_figures

    _drift_october(w)
    (d,) = closed_figures.drift()
    item = next(c for c in close.evaluate_month(NOV).checks if c.key == "closed_unchanged").items[0]
    note = close.record_note(
        period=NOV,
        check_key="closed_unchanged",
        item=item.key,
        reason="Gate repair moved to its own account; agreed with the treasurer",
        amount_cents=item.amount_cents,
        actor=w["board"],
    )
    if note.needs_agreement:
        close.agree(note, actor=w["board2"])
    other = {
        "close": d["close"],
        "basis": d["basis"],
        "moved": {
            "operating" + closed_figures.KEY_SEP + "4999 Other": max(d["moved"].values(), key=abs)
        },
    }
    with mock.patch.object(closed_figures, "drift", return_value=[other]):
        check = close._explain(closed_figures.drift_check(), {}, "2026-12")
    (changed,) = check.items
    assert changed.amount_cents == item.amount_cents and changed.key != item.key
    assert changed.note is None and not changed.accepted


def test_a_note_made_before_the_key_named_what_moved_still_stands_that_month(w):
    """Notes recorded before 0.126.0 named the month only; in their own month
    they still explain the difference while the amount is the same."""
    from ledger.books import close

    _drift_october(w)

    def drift_item():
        check = next(c for c in close.evaluate_month(NOV).checks if c.key == "closed_unchanged")
        (item,) = check.items
        return item

    item = drift_item()
    note = close.record_note(
        period=NOV,
        check_key="closed_unchanged",
        item=f"drift:{OCT}",
        reason="Gate repair moved to its own account; agreed with the treasurer",
        amount_cents=item.amount_cents,
        actor=w["board"],
    )
    if note.needs_agreement:
        close.agree(note, actor=w["board2"])
    explained = drift_item()
    assert explained.note.pk == note.pk and explained.accepted
    # Such a note does not carry forward: the next month asks again.
    assert (
        not next(c for c in close.evaluate_month("2026-12").checks if c.key == "closed_unchanged")
        .items[0]
        .accepted
    )


def test_the_check_never_writes_and_the_next_close_keeps_older_months(w):
    """0.122.0 review BUG-004 / SEC-001: looking at the close page writes
    nothing; months closed before the figures were kept get them at the next
    close, once; the check reads the journal once per request."""
    from core import request_cache
    from ledger.books import close, closed_figures
    from ledger.books.models import ClosedFigures

    _closed_october(w)
    with mock.patch.object(closed_figures, "ClosedFigures", wraps=ClosedFigures) as cf:
        closed_figures.drift()
        cf.objects.create.assert_not_called()
    calls = []
    real = closed_figures._figures_by_month
    with mock.patch.object(
        closed_figures, "_figures_by_month", side_effect=lambda c: calls.append(1) or real(c)
    ):
        token = request_cache._store.set({})  # as RequestCacheMiddleware on a page read
        try:
            closed_figures.drift()
            closed_figures.drift()
            close.evaluate_month(NOV)
        finally:
            request_cache._store.reset(token)
    assert len(calls) == 1
    assert closed_figures.backfill() == 0  # October's figures were kept when it closed


def test_two_closes_at_once_take_turns_keeping_older_months(w):
    """0.126.0 Aikido review: the backfill holds a lock while it looks for
    months without kept figures and adds them, so two month closes at once
    never add the same month twice."""
    from core import locks
    from ledger.books import closed_figures
    from ledger.books.models import ClosedFigures

    _closed_october(w)
    taken = []
    real = locks.lock

    def spy(model, *keys, **kw):
        taken.append((model, keys))
        return real(model, *keys, **kw)

    with mock.patch.object(locks, "lock", spy):
        assert closed_figures.backfill() == 0
    assert ClosedFigures.objects.count() == 1
    assert taken == [(ClosedFigures, ("backfill",))]
