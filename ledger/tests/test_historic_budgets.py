"""Historic budgets on the Budgets page and the owners' year selector (owner,
2026-11-30: "The imported history should update the budget data" and
"Homeowners should be able to change which year they're looking at"), and
actual so far beside each line of the owners' Budget page.

A historic budget is read from the imported history every time (planned
from budgets.csv mapped to the chart, actual from the signed lines, D139),
never written as a portal Budget, and cannot be edited, adopted or
versioned; a portal budget for the same year wins. Owners see association
totals by category only, never a home and never how many homes are paid up.
Fictional data only."""

from __future__ import annotations

import datetime
import re

import pytest
import time_machine
from django.urls import reverse

from community import services as community
from community.models import Account, Person, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from ledger import insights
from ledger.books import coding, funds
from ledger.books.models import Fund, GLCategory, LineSign
from ledger.historic import budgets as historic_budgets
from ledger.historic import services
from ledger.historic.models import HistoricCorrection
from ledger.models import (
    AccountingSetup,
    BankConnection,
    BankTransaction,
    Budget,
    BudgetLine,
    BudgetStatus,
)
from ledger.tests import historic_helpers as h

pytestmark = pytest.mark.django_db

TODAY = datetime.datetime(2026, 11, 15, 12, tzinfo=datetime.UTC)
MONTHS = [f"2025-{m:02d}" for m in range(1, 13)] + ["2026-07", "2026-08", "2026-09"]
LAWN = "5100 Lawn care"
SNOW = "5200 Snow removal"
FEES = "6100 Bank fees"


@pytest.fixture(autouse=True)
def today():
    with time_machine.travel(TODAY, tick=False):
        yield


def _bank(conn, day, cents, text, n=[0]):  # noqa: B006 - a counter for unique ids
    n[0] += 1
    return BankTransaction.objects.create(
        connection=conn,
        bank_id=f"hb{n[0]}",
        posted_on=day,
        amount_cents=cents,
        description=text,
        source="csv",
    )


def _tables(lawn_budget="12000.00"):
    tables = h.quarter(MONTHS)
    # A credit on its own category (D139 item 7): it lowers lawn care.
    tables["lines"].append(
        h.line("2025-03", "operating", "expense", "lawn-care", "-200.00", n=2, description="Credit")
    )
    tables["lines"].append(h.line("2026-08", "operating", "expense", "snow-removal", "500.00"))
    # Spending from the reserve fund: not an operating expense.
    tables["lines"].append(h.line("2026-08", "reserve", "expense", "pond-repair", "900.00"))
    # Reserve income (an initiation fee): never operating income.
    tables["lines"].append(h.line("2026-08", "reserve", "income", "initiation-fees", "5100.00"))
    tables["budgets"] = [
        h.budget_row(2025, None, "operating", "expense", "lawn-care", lawn_budget),
        h.budget_row(2025, None, "operating", "income", "assessments", "79200.00"),
        h.budget_row(2025, None, "operating", "transfer_out", "reserve-transfer", "6000.00"),
        h.budget_row(2025, None, "reserve", "transfer_in", "reserve-transfer", "6000.00"),
        h.budget_row(2026, None, "operating", "expense", "lawn-care", "12000.00"),
        h.budget_row(2026, 10, "operating", "expense", "snow-removal", "600.00"),
    ]
    tables["collections"] = [
        h.collection(m, "44", "44", "41", "150.00", "450.00", "3", "600.00") for m in MONTHS
    ]
    return tables


@pytest.fixture
def w():
    from operations.models import ExpenseCategory

    for code, name in (("5100", "Lawn care"), ("5200", "Snow removal"), ("6100", "Bank fees")):
        ExpenseCategory.objects.get_or_create(code=code, defaults={"name": name})
    funds.ensure_default_categories()
    board = make_member(board=True)
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    owner = make_member(lots=[lot_a])
    owner_b = make_member(lots=[lot_b])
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
    coding.save_rule(
        name="SERVICE CHARGE",
        contains="SERVICE CHARGE",
        sign=LineSign.OUT,
        category=GLCategory.objects.get(key="bank_fees"),
        actor=board,
        apply_now=False,
    )
    _bank(op, datetime.date(2026, 10, 6), -1500, "MONTHLY SERVICE CHARGE")
    coding.apply_rules()
    assessment = setup.accounts()["assessment"]
    for side, code, account in (
        ("income", "assessments", assessment),
        ("expense", "lawn-care", LAWN),
        ("expense", "snow-removal", SNOW),
    ):
        services.save_mapping(side=side, code=code, account=account, actor=SYSTEM)
    # Initiation fees on a chart line of their own (reserve income).
    other_income = next(a for a in services.chart_accounts()["income"] if a != assessment)
    services.save_mapping(side="income", code="initiation-fees", account=other_income, actor=SYSTEM)
    pond = next(a for a in services.chart_accounts()["expense"] if a not in (LAWN, SNOW, FEES))
    services.save_mapping(side="expense", code="pond-repair", account=pond, actor=SYSTEM)
    h.import_package(_tables(), "2025-01", "2026-09", SYSTEM)
    return {
        "board": board,
        "owner": owner,
        "owner_b": owner_b,
        "lot_a": lot_a,
        "assessment": assessment,
    }


def _row(report, name):
    return next(r for r in report["rows"] if r["line"].name == name)


def _portal_budget(fy=2026, lines=((LAWN[:4], 1200000), ("6100", 24000), ("5200", 12000))):
    from operations.models import ExpenseCategory

    budget = Budget.objects.create(fiscal_year=fy, status=BudgetStatus.DRAFT)
    for code, cents in lines:
        category = ExpenseCategory.objects.get(code=code)
        BudgetLine.objects.create(
            budget=budget, kind="expense", name=category.name, category=category, annual_cents=cents
        )
    Budget.objects.filter(pk=budget.pk).update(status=BudgetStatus.ADOPTED)
    budget.refresh_from_db()
    return budget


# --- Historic budgets on the Budgets page ------------------------------------------------------


def test_historic_budget_planned_and_actual(w):
    assert historic_budgets.years() == [2025, 2026]
    report = historic_budgets.report(2025)
    lawn = _row(report, LAWN)
    assert lawn["planned"] == [100000] * 12
    # Twelve months of $1,000 less the $200 credit (signed, D139).
    assert lawn["actual_total"] == 12 * 100000 - 20000
    assert lawn["actual"][2] == 100000 - 20000
    assert lawn["variance"] == -20000
    income = _row(report, w["assessment"])
    assert income["planned_total"] == income["actual_total"] == 12 * 660000
    # The transfer is counted once, from the reserve side.
    reserve = _row(report, historic_budgets.RESERVE_NAME)
    assert reserve["planned_total"] == 600000 and reserve["actual_total"] == 12 * 50000
    s = report["summary"]
    assert s["income_total"] == 7920000 and s["expense_total"] == 1200000
    assert s["reserve_total"] == 600000 and s["net_total"] == 7920000 - 1200000 - 600000
    # A monthly row lands in its own month; actuals only within the year.
    snow = _row(historic_budgets.report(2026), SNOW)
    assert snow["planned"][9] == 60000 and snow["planned_total"] == 60000
    assert snow["actual_total"] == 50000
    assert historic_budgets.report(2024) is None


def test_budgets_page_shows_historic_tiles_and_the_detail_grid(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("budgets")).content.decode()
    assert 'data-testid="historic-budgets"' in page
    assert "Historic budget FY2025" in page and "Historic budget FY2026" in page
    assert "From imported history, unaudited" in page
    response = client.get(reverse("historic_budget", args=[2025]))
    assert response.status_code == 200
    page = response.content.decode()
    assert "Historic budget FY2025" in page and "unaudited" in page
    assert 'data-testid="budget-grid"' in page and 'data-testid="budget-balance"' in page
    assert page.count('data-testid="budget-line-row"') == 3
    assert "$11,800.00" in page  # lawn care's actual for the year
    assert client.get(reverse("historic_budget", args=[2024])).status_code == 404


def test_a_historic_budget_cannot_be_edited_adopted_or_versioned(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("historic_budget", args=[2025])).content.decode()
    content = page[page.index("<main") :] if "<main" in page else page
    for text in ("Send for board approval", "Restate", "Versions", "Add a line", "Edit lines"):
        assert text not in content, text
    assert 'action="' not in content.split("historic-readonly", 1)[1]
    # No write path: a POST is refused and nothing becomes a portal Budget.
    assert client.post(reverse("historic_budget", args=[2025])).status_code == 405
    client.get(reverse("budgets"))
    assert Budget.objects.count() == 0


def test_the_portal_budget_wins_with_a_note(client, w):
    budget = _portal_budget(2026)
    client.force_login(w["board"])
    page = client.get(reverse("budgets")).content.decode()
    assert "Historic budget FY2026" not in page and "Historic budget FY2025" in page
    assert "Historic figures for this year are also available" in page
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert "Historic figures for this year are also available" in page
    assert reverse("historic_budget", args=[2026]) in page
    # The historic view stays available and points back to the portal one.
    page = client.get(reverse("historic_budget", args=[2026])).content.decode()
    assert reverse("budget_detail", args=[budget.pk]) in page


def test_reimporting_a_corrected_package_updates_the_view(w):
    board2 = make_member(board=True)
    before = _row(historic_budgets.report(2025), LAWN)["planned_total"]
    record = h.upload(_tables(lawn_budget="15000.00"), "2025-01", "2026-09", SYSTEM)
    view = services.preview(record)
    services.commit(record, expect=view.fingerprint(), actor=SYSTEM)
    correction = HistoricCorrection.objects.get()
    # Waiting: the view keeps the figure on record.
    assert _row(historic_budgets.report(2025), LAWN)["planned_total"] == before == 1200000
    services.decide(correction, accept=True, reason="Budget reissued", actor=board2)
    assert _row(historic_budgets.report(2025), LAWN)["planned_total"] == 1500000
    assert insights.budget(2025)["expense"][LAWN] == [125000] * 12


def test_who_sees_historic_budgets(client, w):
    url = reverse("historic_budget", args=[2025])
    expect = {
        "board": 200,
        "manager": 200,
        "auditor": 200,
        "owner": 403,
    }
    people = {
        "board": w["board"],
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": w["owner"],
    }
    for who, user in people.items():
        client.force_login(user)
        assert client.get(url).status_code == expect[who], who
    client.force_login(people["manager"])
    assert "Historic budget FY2025" in client.get(reverse("budgets")).content.decode()


def test_the_historic_feature_switched_off_hides_the_tiles_and_the_view(client, w):
    from core.models import FeatureSetting

    FeatureSetting.objects.create(key="historic_import", enabled=False)
    client.force_login(w["board"])
    assert "Historic budget FY2025" not in client.get(reverse("budgets")).content.decode()
    assert client.get(reverse("historic_budget", args=[2025])).status_code == 404


# --- The owners' year selector ---------------------------------------------------------------


def test_the_years_listed_and_the_fallback(w):
    _portal_budget(2026)
    assert insights.current_year() == 2026
    assert insights.available_years() == [2026, 2025]
    assert insights.choose_year("2025") == 2025
    for bad in ("", None, "2031", "2019", "x", "2025; drop", "-1", "2027"):
        assert insights.choose_year(bad) == 2026, bad
    labels = [c["label"] for c in insights.year_choices(2025)]
    assert labels == ["FY2026 (this year)", "FY2025 (unaudited history)"]


def test_a_past_year_shows_that_years_figures(w):
    ctx = insights.owner_view(fiscal_year=2025)
    assert ctx["past"] and ctx["fiscal_year"] == 2025 and ctx["months_done"] == 12
    assert ctx["year_source"] == "historic"
    assert [m.month.month for m in ctx["recent"]] == list(range(1, 13))
    assert sum(m.total_income for m in ctx["recent"]) == 12 * 660000
    assert sum(m.total_expense for m in ctx["recent"]) == 12 * 100000 - 20000
    lawn = next(r for r in ctx["spend"] if r["label"] == LAWN)
    assert lawn["budget_ytd"] == lawn["annual"] == 1200000  # the full year
    assert lawn["actual"] == 1180000
    # The reserve at the year's end (December 2025's bank balance).
    assert ctx["funds"].reserve == 2000000 + 12 * 50000
    assert ctx["funds"].as_of == datetime.date(2025, 12, 31)
    assert ctx["funds_source"] == "historic"
    assert ctx["collections"] is None
    assert not any("paid up" in n for n in ctx["notes"])
    assert any(n.startswith("Spending in 2025 was") for n in ctx["notes"])
    now = insights.owner_view()
    assert not now["past"] and now["fiscal_year"] == 2026 and now["months_done"] == 10


def test_the_money_part_with_the_selector(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("owner_budget")).content.decode()
    assert 'data-testid="year-select"' in page and 'name="fy"' in page
    assert '<option value="2026" selected>FY2026 (this year)</option>' in page
    page = client.get(reverse("owner_budget") + "?fy=2025").content.decode()
    assert '<option value="2025" selected>' in page
    assert "Showing FY2025, the whole year" in page
    assert 'data-testid="year-unaudited"' in page and "Unaudited" in page
    assert "Spending by category, 2025, the whole year" in page
    assert "End of FY2025 (December 2025), unaudited" in page
    # An unknown year falls back to the current one.
    page = client.get(reverse("owner_budget") + "?fy=1999").content.decode()
    assert '<option value="2026" selected>' in page and "Showing FY" not in page
    # Totals only: no other home, and never how many homes are paid up.
    for fy in ("", "2025"):
        page = client.get(reverse("owner_budget") + f"?fy={fy}").content.decode()
        assert "2 Bravo Way" not in page
        other = Person.objects.unscoped("t").get(user=w["owner_b"])
        assert other.display_name not in page
        assert "paid up" not in page.lower()


def test_the_board_page_has_the_selector(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("finance_insights") + "?fy=2025").content.decode()
    assert 'data-testid="year-select"' in page and "Showing FY2025" in page
    assert "41 of 44" in page  # the board still sees collections
    ctx = insights.board_view(fiscal_year=2025)
    assert ctx["reserve_forecast"] is None and ctx["fiscal_year"] == 2025


def test_who_sees_the_owner_pages_is_unchanged(client, w):
    account = Account.objects.unscoped("t").get(lot=w["lot_a"], closed_on__isnull=True)
    people = {"owner": w["owner"], "board": w["board"]}
    for kind in ("authorized", "view_only", "tenant"):
        user = make_member()
        community.add_account_contact(
            account, person=Person.objects.unscoped("t").get(user=user), kind=kind, actor=SYSTEM
        )
        people[kind] = user
    expect = {"owner": 200, "authorized": 200, "view_only": 200, "tenant": 403, "board": 200}
    for who, user in people.items():
        client.force_login(user)
        response = client.get(reverse("owner_budget") + "?fy=2025")
        assert response.status_code == expect[who], who
        # The old address forwards (Budget and money, owner 2026-11-30).
        old = client.get(reverse("money_stands") + "?fy=2025")
        assert old.status_code == (301 if expect[who] == 200 else 403), who
        assert client.get(reverse("finance_insights") + "?fy=2025").status_code == (
            200 if who == "board" else 403
        ), who


# --- Actual so far on the owners' Budget page --------------------------------------------------


def test_progress_from_the_books_history_and_mixed_months(w):
    _portal_budget(2026)
    p = insights.budget_progress(2026)
    assert p["source"] == "live" and p["months_done"] == 10 and not p["full_year"]
    assert p["through"] == datetime.date(2026, 10, 1)
    rows = {r["label"]: r for r in p["expense"]}
    # From the books (October, after go-live).
    fees = rows["Bank fees"]
    assert fees["actual"] == 1500 and fees["annual"] == 24000
    assert fees["budget_ytd"] == sum(BudgetLine.objects.get(name="Bank fees").monthly_cents()[:10])
    # From the history (July to September, before go-live).
    assert rows["Lawn care"]["actual"] == 3 * 100000
    assert rows["Snow removal"]["actual"] == 50000
    # Mixed months: both sources and the unaudited mark.
    assert p["sources"]["historic"] and p["sources"]["live"]
    assert p["totals"]["expense"]["actual"] == sum(r["actual"] for r in p["expense"])
    assert p["totals"]["expense"]["annual"] == 1200000 + 24000 + 12000


def test_progress_status_words(w):
    _portal_budget(2026)
    rows = {r["label"]: r for r in insights.budget_progress(2026)["expense"]}
    assert rows["Lawn care"]["status"] == "On track for the time of year"
    assert rows["Snow removal"]["status"] == "Above the budget for the time of year"
    assert rows["Snow removal"]["over"]
    # The same words and rule as the insights' category rows.
    assert insights.status_for("expense", 0, 0, 0) == "Not in the budget"
    assert insights.status_for("income", 80, 100, 120) == "Below the budget for the time of year"
    assert insights.status_for("income", 96, 100, 120) == "On track for the time of year"
    assert insights.status_for("expense", 105, 100, 120) == "On track for the time of year"
    assert insights.status_for("expense", 106, 100, 120) == "Above the budget for the time of year"


def test_progress_for_a_past_year_is_the_full_year_from_history(w):
    p = insights.budget_progress(2025)
    assert p["source"] == "historic" and p["full_year"] and p["months_done"] == 12
    lawn = next(r for r in p["expense"] if r["label"] == LAWN)
    assert lawn["budget_ytd"] == lawn["annual"] == 1200000 and lawn["actual"] == 1180000
    income = p["totals"]["income"]
    assert income["annual"] == income["actual"] == 7920000
    assert p["reserve"][0]["actual"] == 600000
    assert p["sources"]["historic"] and not p["sources"]["live"]


def test_owner_budget_page_shows_actual_so_far_and_the_selector(client, w):
    _portal_budget(2026)
    client.force_login(w["owner"])
    page = client.get(reverse("owner_budget")).content.decode()
    assert 'data-testid="budget-progress"' in page and 'data-testid="year-select"' in page
    assert "Through October 2026." in page
    assert "Actual so far" in page and "Budget for the year" in page
    # The compared column is a plain signed difference: no commentary, no good/bad colors.
    assert "Above the budget for the time of year" not in page and "On track" not in page
    assert re.search(r'data-testid="variance">[+\u2212$][\d,.$]*<', page)
    assert 'data-testid="progress-total-expense"' in page
    # Where the figures come from, once for the page (owner, 2026-12-02).
    assert 'data-testid="page-sources"' in page and 'data-testid="progress-unaudited"' not in page
    assert 'class="stack-sm cols-aligned" data-testid="progress-expense"' in page
    page = client.get(reverse("owner_budget") + "?fy=2025").content.decode()
    assert "FY2025 budget from the imported history" in page
    assert "Through December 2025 (the whole year)." in page
    assert "$11,800.00" in page
    assert "paid up" not in page.lower() and "2 Bravo Way" not in page
    page = client.get(reverse("owner_budget") + "?fy=abc").content.decode()
    assert "Through October 2026." in page


def test_owner_finance_summary_for_a_past_year(client, w):
    from core.models import FeatureSetting

    FeatureSetting.objects.create(key="owner_finance_dashboard", enabled=True)
    client.force_login(w["owner"])
    page = client.get(reverse("owner_budget") + "?fy=2025").content.decode()
    assert 'data-testid="year-select"' in page
    assert "At the end of FY2025 (December 2025)" in page and "unaudited" in page
    assert "Budget and actual, 2025" in page and 'data-testid="budget-progress"' in page
    assert "$26,000.00" in page  # the reserve at the year's end
    assert "paid up" not in page.lower()


# --- The operating tile shows its working ------------------------------------------------------


def test_the_working_adds_up_to_the_tile(client, w):
    ctx = insights.board_view()
    work = ctx["working"]
    # July to September from the history, October from the books.
    assert work["income"] == 3 * 660000
    assert work["expense"] == 3 * 100000 + 50000 + 1500  # the reserve's pond repair is not in it
    assert work["to_reserve"] == 3 * 50000
    assert work["result"] == work["income"] - work["expense"] - work["to_reserve"] == ctx["surplus"]
    assert work["label"] == "Operating after transfers to the reserve"
    assert work["word"] == "Surplus" and work["historic"] and work["live"]
    client.force_login(w["board"])
    page = client.get(reverse("finance_insights")).content.decode()
    assert 'data-testid="surplus-working"' in page
    assert "Operating surplus after reserve transfers" in page
    assert "less moved to the reserve" in page
    lines = reverse("historic_lines")
    # One Sources line under the sum (owner, 2026-12-02), not a pair per amount.
    sources = page.split('data-testid="working-sources"', 1)[1].split("</p>", 1)[0]
    assert f"{lines}?fy=2026&amp;fund=operating" in sources
    assert reverse("financial_statements") in sources
    # The link opens the lines that make the figure.
    rows = client.get(lines + "?fy=2026&fund=operating&kind=income")
    assert rows.status_code == 200 and "$19,800.00" in rows.content.decode()
    page = client.get(lines + "?fy=2026&fund=reserve&kind=transfer").content.decode()
    assert "$1,500.00" in page  # three transfers in of $500
    # Anything unexpected in the filters is ignored, never an error.
    assert client.get(lines + "?fy=x&fund=<b>&kind=drop").status_code == 200


def test_transfers_in_both_directions():
    day = datetime.date(2026, 1, 1)
    out_ = insights.Month(day, insights.HISTORIC)
    out_.income_fund["operating"] = 1000
    out_.expense_fund["operating"] = 300
    out_.to_reserve = 200
    back = insights.Month(datetime.date(2026, 2, 1), insights.LIVE)
    back.expense_fund["operating"] = 100
    back.to_reserve = -500
    work = insights.surplus_working([out_, back])
    assert work["to_reserve"] == -300 and work["from_reserve"] and work["to_reserve_abs"] == 300
    assert work["result"] == 1000 - 400 + 300 == 900
    assert work["label"] == "Operating after transfers to the reserve"
    only = insights.surplus_working([out_])
    assert not only["from_reserve"] and only["result"] == 500
    none = insights.Month(day, insights.LIVE)
    none.expense_fund["operating"] = 50
    flat = insights.surplus_working([none])
    assert flat["label"] == "Operating" and flat["word"] == "Deficit" and flat["result"] == -50


def test_the_category_table_reconciles_to_the_expenses_line(client, w):
    ctx = insights.board_view()
    operating = next(g for g in ctx["expense_groups"] if g["fund"] == "operating")
    table = sum(r["actual"] for r in operating["rows"])
    assert table + ctx["other_operating_expense"] == ctx["working"]["expense"]
    assert ctx["other_operating_expense"] == 0
    # The owners' category table counts the same operating spending.
    owner = insights.owner_view()
    assert sum(r["actual"] for r in owner["spend"]) == owner["working"]["expense"]
    assert not any("not mapped" in r["label"] or r["actual"] == 90000 for r in owner["spend"])
    client.force_login(w["board"])
    page = client.get(reverse("finance_insights")).content.decode()
    assert 'data-testid="operating-expense-total"' in page
    assert "Other operating expenses (not in the budget table)" not in page


def test_the_working_for_owners_is_totals_only(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("owner_budget")).content.decode()
    assert 'data-testid="surplus-working"' in page
    assert "Operating income" in page and "less operating expenses" in page
    assert "less moved to the reserve" in page and '<dt class="total">Surplus</dt>' in page
    assert reverse("historic_lines") not in page
    assert reverse("financial_statements") not in page
    assert "paid up" not in page.lower() and "2 Bravo Way" not in page
    assert client.get(reverse("historic_lines") + "?fy=2026").status_code == 403


# --- Category tables grouped by fund ------------------------------------------------------------


def _groups(groups):
    return {g["fund"]: g for g in groups}


def test_rows_land_in_their_fund_group_and_subtotals_add_up(client, w):
    ctx = insights.board_view()
    maps = services.mapping()
    initiation = services.account_for({"kind": "income", "category_code": "initiation-fees"}, maps)
    pond = services.account_for({"kind": "expense", "category_code": "pond-repair"}, maps)
    income = _groups(ctx["income_groups"])
    expense = _groups(ctx["expense_groups"])
    assert list(income) == ["operating", "reserve"] and list(expense) == ["operating", "reserve"]
    assert {r["label"]: r["actual"] for r in income["reserve"]["rows"]} == {initiation: 510000}
    assert initiation not in {r["label"] for r in income["operating"]["rows"]}
    assert {r["label"]: r["actual"] for r in expense["reserve"]["rows"]} == {pond: 90000}
    assert pond not in {r["label"] for r in expense["operating"]["rows"]}
    # Reserve rows are not compared with the operating budget.
    assert all(r["status"] == "Not in the budget" for r in expense["reserve"]["rows"])
    for g in ctx["income_groups"] + ctx["expense_groups"]:
        rows = g["rows"] + g["one_off_rows"]
        assert g["subtotal"]["actual"] == sum(r["actual"] for r in rows)
        assert g["subtotal"]["annual"] == sum(r["annual"] for r in g["rows"])
    # The tile's working equals the Operating group's subtotals.
    assert ctx["working"]["income"] == income["operating"]["subtotal"]["actual"]
    assert ctx["working"]["expense"] == expense["operating"]["subtotal"]["actual"]
    client.force_login(w["board"])
    page = client.get(reverse("finance_insights")).content.decode()
    op_at = page.index('data-testid="income-group-operating"')
    res_at = page.index('data-testid="income-group-reserve"')
    assert op_at < page.index(initiation, res_at) and res_at > op_at
    assert 'data-testid="income-subtotal-reserve"' in page and "$5,100.00" in page


def test_one_off_income_stays_in_its_fund_subtotal(w):
    assessment = w["assessment"]
    insights.set_one_off(assessment, True, actor=w["board"])
    ctx = insights.board_view()
    op = _groups(ctx["income_groups"])["operating"]
    assert [r["label"] for r in op["one_off_rows"]] == [assessment]
    assert assessment not in {r["label"] for r in op["rows"]}
    assert op["subtotal"]["actual"] == ctx["working"]["income"] == 3 * 660000


def test_owners_see_spending_grouped_by_fund_as_totals(client, w):
    ctx = insights.owner_view()
    groups = _groups(ctx["spend_groups"])
    assert groups["operating"]["subtotal"]["actual"] == ctx["working"]["expense"]
    assert groups["reserve"]["subtotal"]["actual"] == 90000
    client.force_login(w["owner"])
    page = client.get(reverse("owner_budget")).content.decode()
    # The operating lines are in Budget and actual (one view, owner 2026-12-02).
    assert 'data-testid="spend-group-operating"' not in page
    assert 'data-testid="spend-see-budget"' in page
    assert 'data-testid="spend-group-reserve"' in page
    assert "paid up" not in page.lower() and reverse("historic_lines") not in page
