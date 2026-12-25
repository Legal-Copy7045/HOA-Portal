"""Finance insights (D130): the historic layer and the live books joined at
go-live month by month, every figure the sum of its rows in cents, the
budget for the time of year, one-off income apart, server-rendered SVG with
no outside request, nothing per home on the owners' page, and who may see
which page. Fictional data only."""

from __future__ import annotations

import datetime
import re

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils.html import escape

from community import services as community
from community.models import Account, Person, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from ledger import charts, insights
from ledger.books import coding, funds
from ledger.books.models import Fund, GLCategory, LineSign
from ledger.models import AccountingSetup, BankConnection, BankTransaction
from ledger.tests import historic_helpers as h

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2026, 11, 15)
GO_LIVE = datetime.date(2026, 10, 1)
Q3 = ("2026-07", "2026-08", "2026-09")


def _bank(conn, day, cents, text, n=[0]):  # noqa: B006 - a counter for unique ids
    n[0] += 1
    return BankTransaction.objects.create(
        connection=conn,
        bank_id=f"ins{n[0]}",
        posted_on=day,
        amount_cents=cents,
        description=text,
        source="csv",
    )


@pytest.fixture
def w():
    from operations.models import ExpenseCategory

    ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Lawn care"})
    ExpenseCategory.objects.get_or_create(code="5200", defaults={"name": "Snow removal"})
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
    for text, sign, key in (
        ("INTEREST", LineSign.IN, "interest_income"),
        ("SERVICE CHARGE", LineSign.OUT, "bank_fees"),
        ("TRANSFER TO SAVINGS", LineSign.OUT, "transfer"),
        ("TRANSFER FROM CHECKING", LineSign.IN, "transfer"),
    ):
        coding.save_rule(
            name=text,
            contains=text,
            sign=sign,
            category=GLCategory.objects.get(key=key),
            actor=board,
            apply_now=False,
        )
    _bank(rs, datetime.date(2026, 10, 5), 125, "INTEREST PAYMENT")
    _bank(op, datetime.date(2026, 10, 6), -1500, "MONTHLY SERVICE CHARGE")
    _bank(op, datetime.date(2026, 10, 15), -50000, "TRANSFER TO SAVINGS")
    _bank(rs, datetime.date(2026, 10, 15), 50000, "TRANSFER FROM CHECKING")
    coding.apply_rules()
    tables = h.quarter(Q3)
    tables["budgets"] = [
        h.budget_row(2026, None, "operating", "expense", "lawn-care", "12000.00"),
        h.budget_row(2026, 10, "operating", "expense", "snow-removal", "600.00"),
    ]
    tables["collections"] = [
        h.collection(m, "44", "44", str(40 + i), "150.00", "450.00", "3", "600.00")
        for i, m in enumerate(Q3)
    ]
    h.import_package(tables, "2026-07", "2026-09", SYSTEM)
    return {"board": board, "owner": owner, "owner_b": owner_b, "lot_a": lot_a, "tables": tables}


def test_months_join_the_historic_layer_and_the_books_at_go_live(w):
    assert insights.go_live() == GO_LIVE
    series = insights.months(datetime.date(2026, 7, 1), datetime.date(2026, 10, 1))
    assert [m.source for m in series] == ["historic", "historic", "historic", "live"]
    assert [m.month.month for m in series] == [7, 8, 9, 10]
    oct_ = series[-1]
    assert dict(oct_.income) == {"4500 Interest income": 125}
    assert dict(oct_.expense) == {"6100 Bank fees": 1500}
    assert oct_.to_reserve == 50000
    assert oct_.closing == {"operating": 100000 - 1500 - 50000, "reserve": 500000 + 125 + 50000}
    assert oct_.collections["homes_total"] == 2 and oct_.collections["homes_paid"] == 2


def test_historic_figures_are_the_sums_of_their_rows(w):
    from ledger.historic import package as pk

    series = insights.months(datetime.date(2026, 7, 1), datetime.date(2026, 9, 1))
    for m in series:
        key = f"{m.month:%Y-%m}"
        rows = [r for r in w["tables"]["lines"] if r[1] == key]
        income = sum(pk.parse_cents(r[6]) for r in rows if r[3] == "income")
        expense = sum(pk.parse_cents(r[6]) for r in rows if r[3] == "expense")
        assert m.total_income == income and m.total_expense == expense
        assert dict(m.expense) == {"5100 Lawn care": expense}
        balances = {r[2]: pk.parse_cents(r[4]) for r in w["tables"]["balances"] if r[1] == key}
        assert m.closing == balances
        assert m.to_reserve == 50000


def test_a_historic_month_after_go_live_gives_way_to_the_books(w):
    later = h.quarter(("2026-10",))
    h.import_package(later, "2026-10", "2026-10", SYSTEM)
    series = insights.months(datetime.date(2026, 10, 1), datetime.date(2026, 10, 1))
    assert [m.source for m in series] == ["live"]


def test_owner_view_figures(w):
    ctx = insights.owner_view(TODAY)
    assert ctx["fiscal_year"] == 2026 and ctx["months_done"] == 10
    series = ctx["reserve_months"]
    expected = sum(
        m.income_fund["operating"] - m.expense_fund["operating"] - m.to_reserve for m in series
    )
    assert ctx["surplus"] == expected == 3 * (660000 - 100000 - 50000) + (0 - 1500 - 50000)
    lawn = next(r for r in ctx["spend"] if r["label"] == "5100 Lawn care")
    assert lawn["actual"] == 300000 and lawn["annual"] == 1200000
    assert lawn["budget_ytd"] == 1000000  # ten months of an even spread
    assert lawn["status"] == "On track for the time of year"
    fees = next(r for r in ctx["spend"] if r["label"] == "6100 Bank fees")
    assert fees["status"] == "Not in the budget"
    snow = next(r for r in ctx["spend"] if r["label"] == "5200 Snow removal")
    assert snow["budget_ytd"] == 60000 and snow["actual"] == 0
    # How many homes are paid up is the board's alone (owner, 2026-11-29).
    assert ctx["collections"] is None
    assert not any("paid up" in n for n in ctx["notes"])
    board = insights.board_view(TODAY)
    assert board["collections"]["homes_total"] == 2  # the live books' last month
    assert ctx["budget_source"] == "historic"
    assert any("unaudited" in n for n in ctx["notes"])
    assert ctx["years"][0]["fiscal_year"] == 2026 and ctx["years"][0]["source"] == "both"
    assert ctx["years"][0]["income"] == sum(m.total_income for m in series)


def test_monthly_budget_rows_count_in_their_own_month(w):
    plan = insights.budget(2026)
    assert plan["source"] == "historic"
    snow = plan["expense"]["5200 Snow removal"]
    assert snow[9] == 60000 and sum(snow) == 60000  # October only
    lawn = plan["expense"]["5100 Lawn care"]
    assert lawn == [100000] * 12


def test_the_live_budget_wins_over_the_historic_one(w):
    from ledger.models import Budget, BudgetLine, BudgetStatus
    from operations.models import ExpenseCategory

    # Lines go on a draft (an adopted budget changes only by restatement, D115);
    # then it is marked adopted, as the ledger's own tests do.
    budget = Budget.objects.create(fiscal_year=2026, status=BudgetStatus.DRAFT)
    BudgetLine.objects.create(
        budget=budget,
        kind="expense",
        name="Lawn care",
        category=ExpenseCategory.objects.get(code="5100"),
        annual_cents=2400000,
    )
    Budget.objects.filter(pk=budget.pk).update(status=BudgetStatus.ADOPTED)
    plan = insights.budget(2026)
    assert plan["source"] == "live"
    assert sum(plan["expense"]["5100 Lawn care"]) == 2400000


def test_board_view_trends(w):
    ctx = insights.board_view(TODAY)
    assert [r["percent"] for r in ctx["collection_rows"]] == [
        40 * 100 // 44,
        41 * 100 // 44,
        42 * 100 // 44,
        100,
    ]
    forecast = ctx["reserve_forecast"]
    reserves = [m.closing["reserve"] for m in ctx["reserve_months"]]
    assert forecast["per_month"] == (reserves[-1] - reserves[0]) // (len(reserves) - 1)
    assert forecast["months_left"] == 2  # November and December
    assert forecast["year_end"] == reserves[-1] + 2 * forecast["per_month"]
    assert ctx["reserve_minimum"] is None
    runway = ctx["runway"]
    last6 = ctx["reserve_months"][-6:]
    assert runway["avg_spending"] == sum(m.expense_fund["operating"] for m in last6) // len(last6)
    per_home = ctx["cost_per_home"][0]
    year = ctx["years"][0]
    assert per_home["per_home_month"] == year["spending"] // (ctx["homes"] * year["months"])
    assert ctx["anomalies"] == []


def test_one_off_income_is_shown_apart(w):
    with pytest.raises(PermissionDenied):
        insights.set_one_off("4500 Interest income", True, actor=make_member(roles=[Role.MANAGER]))
    insights.set_one_off("4500 Interest income", True, actor=w["board"])
    ctx = insights.board_view(TODAY)
    assert [r["label"] for r in ctx["yoy"]["one_off"]] == ["4500 Interest income"]
    assert "4500 Interest income" not in [r["label"] for r in ctx["yoy"]["income"]]
    insights.set_one_off("4500 Interest income", False, actor=w["board"])
    assert insights.one_off_accounts() == set()


def test_year_over_year_is_one_table_so_the_year_columns_line_up(client, w):
    """Owner 2026-12-12: Spending, Regular income and One-off income were separate tables, so the
    year columns sat at different places in each. One table, one header row, a group per section;
    on a phone each amount is labelled with its year."""
    insights.set_one_off("4500 Interest income", True, actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("finance_insights")).content.decode()
    start = page.index('data-testid="yoy-table"')
    table = page[start : page.index("</table>", start)]
    assert table.count("<thead>") == 1
    for kind, title in (
        ("expense", "Spending"),
        ("income", "Regular income"),
        ("one_off", "One-off income"),
    ):
        assert f'data-testid="yoy-{kind}"' in table and f">{title}</th>" in table
    ctx = insights.board_view(TODAY)
    year = ctx["year_list"][0]
    assert f'data-label="{year}"' in table and 'data-label="1"' not in table
    assert 'id="yoy-h"' in page and page.count('<table class="dense stack-sm yoy-table"') == 1
    insights.set_one_off("4500 Interest income", False, actor=w["board"])


def test_owner_page_shows_totals_only(client, w):
    client.force_login(w["owner"])
    response = client.get(reverse("owner_budget"))
    assert response.status_code == 200
    page = response.content.decode()
    assert "Where our money stands" in page
    assert "unaudited, from management company reports" in page
    # Nothing about another home: its address and its owner's name.
    assert "2 Bravo Way" not in page
    other = Person.objects.unscoped("t").get(user=w["owner_b"])
    assert other.display_name not in page
    assert "Home account" not in page
    assert "paid up" not in page.lower()  # the board's to know (owner, 2026-11-29)


def test_charts_are_inline_svg_with_no_outside_request(client, w):
    client.force_login(w["board"])
    for name in ("owner_budget", "finance_insights"):
        page = client.get(reverse(name)).content.decode()
        svgs = re.findall(r"<svg class=\"chart\".*?</svg>", page, flags=re.S)
        assert svgs, name
        for svg in svgs:
            assert "<script" not in svg and "style=" not in svg
            assert not re.search(r"(href|src)=", svg)
            assert re.findall(r"https?://[^\"' ]+", svg) == ["http://www.w3.org/2000/svg"]
            assert "<title id=" in svg and "<desc id=" in svg and 'role="img"' in svg


def test_portal_months_use_the_official_basis_so_accrual_history_matches(client, w):
    # The fixture's history is a version 2 package on the accrual basis; the
    # portal's books are on the official basis (D138: accrual by default),
    # so historic and portal months show the same basis and nothing is mixed.
    assert insights.portal_basis() == "accrual"
    series = insights.months(datetime.date(2026, 7, 1), datetime.date(2026, 10, 1))
    assert [m.basis for m in series] == ["accrual"] * 4
    ctx = insights.board_view(TODAY)
    note = ctx["sources"]
    assert note["historic_basis"] == "accrual basis"
    assert note["live_basis"] == "accrual basis" and not note["mixed"]
    assert ctx["basis_line"] == (
        "Basis: historic figures: accrual basis; the portal's books: accrual basis."
    )
    year = ctx["years"][-1]
    assert not year["mixed_basis"] and year["basis"] == "accrual basis"
    client.force_login(w["board"])
    for name in ("owner_budget", "finance_insights"):
        page = client.get(reverse(name)).content.decode()
        assert escape(ctx["basis_line"]) in page, name
        assert "bases differ" not in page, name


def test_every_month_carries_its_basis_and_the_pages_show_each_side(client, w, monkeypatch):
    # The official basis for the portal's year set to modified cash (a board
    # change, D138): the accrual history then differs and the pages say so.
    monkeypatch.setattr("ledger.books.basis.official_for", lambda day: "modified_cash")
    assert insights.portal_basis() == "modified_cash"
    series = insights.months(datetime.date(2026, 7, 1), datetime.date(2026, 10, 1))
    assert [m.basis for m in series] == ["accrual", "accrual", "accrual", "modified_cash"]
    ctx = insights.board_view(TODAY)
    note = ctx["sources"]
    assert note["historic_basis"] == "accrual basis"
    assert note["live_basis"] == "modified cash basis" and note["mixed"]
    assert ctx["basis_line"] == (
        "Basis: historic figures: accrual basis; the portal's books: modified cash basis. "
        "The bases differ, so these figures do not compare directly."
    )
    year = ctx["years"][-1]
    assert year["mixed_basis"] and "accrual basis (3 months)" in year["basis"]
    assert "modified cash basis (1 month)" in year["basis"]
    assert {r["basis"] for r in ctx["collection_rows"]} == {
        "Accrual basis",
        "Modified cash basis",
    }
    client.force_login(w["board"])
    for name in ("owner_budget", "finance_insights"):
        page = client.get(reverse(name)).content.decode()
        assert escape(ctx["basis_line"]) in page, name
        assert "bases differ" in page, name
        svg = re.findall(r"<desc id=[^>]*>(.*?)</desc>", page, flags=re.S)
        assert any("accrual basis" in d and "modified cash basis" in d for d in svg), name
    # The year table names each year's basis.
    page = client.get(reverse("finance_insights")).content.decode()
    assert "Basis by year:" in page


def test_a_version_1_history_is_labelled_basis_not_stated(w):
    from ledger.historic.models import HistoricMonthBasis

    assert HistoricMonthBasis.objects.count() == 3
    # Months imported from a v1 package (no basis row): "not stated".
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("ledger.historic.services.month_bases", lambda: {})
        series = insights.months(datetime.date(2026, 7, 1), datetime.date(2026, 10, 1))
        note = insights.source_note(series)
    assert [m.basis for m in series][:3] == ["not_stated"] * 3
    assert note["historic_basis"] == "basis not stated" and note["not_stated"]
    assert "Some months do not state their basis" in insights.basis_line(note)


def test_chart_labels_are_escaped():
    svg = charts.line_chart(
        ["<b>Jan</b>", "Feb"],
        [("<script>x</script>", "c-line", [100, 200])],
        title="<i>t</i>",
        desc="d",
    )
    assert "<b>" not in svg and "<script>" not in svg and "&lt;i&gt;" in svg
    bars = charts.budget_bars(
        [{"label": "<img>", "actual": 5, "budget_ytd": 4, "annual": 10}], title="t", desc="d"
    )
    assert "<img>" not in bars


def test_who_sees_which_page(client, w):
    account = Account.objects.unscoped("t").get(lot=w["lot_a"], closed_on__isnull=True)
    people = {}
    for kind in ("authorized", "view_only", "tenant"):
        user = make_member()
        community.add_account_contact(
            account, person=Person.objects.unscoped("t").get(user=user), kind=kind, actor=SYSTEM
        )
        people[kind] = user
    people["owner"] = w["owner"]
    people["board"] = w["board"]
    people["manager"] = make_member(roles=[Role.MANAGER])
    people["auditor"] = make_member(roles=[Role.AUDITOR])
    owner_page = {
        "owner": 200,
        "authorized": 200,
        "view_only": 200,
        "tenant": 403,
        "board": 200,
        "manager": 200,
        "auditor": 200,
    }
    board_page = {**dict.fromkeys(("owner", "authorized", "view_only", "tenant"), 403)}
    board_page.update(board=200, manager=200, auditor=200)
    for who, user in people.items():
        client.force_login(user)
        assert client.get(reverse("owner_budget")).status_code == owner_page[who], who
        assert client.get(reverse("finance_insights")).status_code == board_page[who], who
    client.force_login(people["manager"])
    response = client.post(
        reverse("finance_insights_flag"), {"account": "4500 Interest income", "one_off": "1"}
    )
    assert response.status_code == 403


def test_the_board_flags_an_income_account_on_the_page(client, w):
    client.force_login(w["board"])
    client.post(
        reverse("finance_insights_flag"), {"account": "4500 Interest income", "one_off": "1"}
    )
    assert insights.one_off_accounts() == {"4500 Interest income"}
    client.post(reverse("finance_insights_flag"), {"account": "Not an account", "one_off": "1"})
    assert insights.one_off_accounts() == {"4500 Interest income"}


def test_the_feature_switched_off_hides_the_money_part_and_the_board_page(client, w):
    from core.models import FeatureSetting

    FeatureSetting.objects.create(key="finance_insights", enabled=False)
    client.force_login(w["board"])
    # Budget and money stays (its budget part is on); the money part goes.
    page = client.get(reverse("owner_budget")).content.decode()
    assert 'data-testid="money-part"' not in page and "<h1>Budget and money</h1>" in page
    assert client.get(reverse("finance_insights")).status_code == 404


def test_without_any_data_the_pages_still_open(client, db):
    board = make_member(board=True)
    client.force_login(board)
    assert client.get(reverse("owner_budget")).status_code == 200
    assert client.get(reverse("finance_insights")).status_code == 200


def test_the_demo_history_is_three_years_that_meet_the_books_at_go_live(db):
    from ledger import demo_historic
    from ledger.historic import package as pk
    from ledger.historic import services
    from ledger.historic.models import HistoricUpload

    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2024, 12, 31)
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Op (demo)", created_by=board)
    rs = BankConnection.objects.create(provider="file", display_name="Rs (demo)", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=2500000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=4000000, actor=SYSTEM)
    result = demo_historic.seed()
    assert result["period"] == "2022-01 to 2024-12"
    assert demo_historic.seed() == {"skipped": True}
    view = services.preview(HistoricUpload.objects.get())
    assert view.package.ok and not view.unmapped
    assert all(c["ok"] for c in view.checks), [c for c in view.checks if not c["ok"]]
    assert view.go_live["ok"] is True
    series = insights.months(datetime.date(2022, 1, 1), datetime.date(2024, 12, 1))
    assert len(series) == 36 and {m.source for m in series} == {"historic"}
    assert series[-1].closing == {"operating": 2500000, "reserve": 4000000}
    assert min(v for m in series for v in m.closing.values()) >= 0
    assert insights.one_off_accounts() == {"4910 Other owner charges"}
    rows = view.package.all_rows()
    assert not any(pk.looks_personal(r.values.get("description", "")) for r in rows)


def test_insights_render_with_a_negative_net(client, w):
    """Credits and reversals are negative amounts on their own category
    (owner decision 2026-11-29, D139): a category whose net is below zero is
    shown as such on both pages and in their charts, never hidden."""
    from ledger.historic import services as historic

    credits = {
        "lines": [
            h.line(
                "2026-08",
                "operating",
                "expense",
                "snow-removal",
                "-2050.00",
                description="Snow removal charge partly backed out",
            ),
            h.line("2026-09", "operating", "income", "other", "-24.73"),
        ]
    }
    # Miscellaneous income gets its own chart line, apart from assessments.
    assessments = historic.mapping()[("income", "assessments")]
    other_line = next(a for a in historic.chart_accounts()["income"] if a != assessments)
    historic.save_mapping(side="income", code="other", account=other_line, actor=SYSTEM)
    h.import_package(credits, "2026-08", "2026-09", SYSTEM)
    maps = historic.mapping()
    snow = historic.account_for({"kind": "expense", "category_code": "snow-removal"}, maps)
    other = historic.account_for({"kind": "income", "category_code": "other"}, maps)
    ctx = insights.board_view(TODAY)
    rows = {r["label"]: r for r in ctx["seasonal_expense"]}
    assert rows[snow]["actual"] == -205000
    assert any(r["label"] == other and r["actual"] == -2473 for r in ctx["seasonal_income"])
    yoy = {r["label"]: r["values"] for r in ctx["yoy"]["expense"]}
    assert -205000 in yoy[snow]
    assert 'class="zero"' in str(ctx["chart_spend"])
    assert escape(charts.short_money(-205000)) in str(ctx["chart_spend"])
    client.force_login(w["board"])
    for name in ("owner_budget", "finance_insights"):
        response = client.get(reverse(name))
        assert response.status_code == 200, name
        assert "-$2,050.00" in response.content.decode(), name


_RECT = re.compile(r'<rect class="c-out"[^>]* y="([\d.]+)"[^>]* height="([\d.]+)"')


def _rects(svg: str) -> list[tuple[float, float]]:
    return [(float(y), float(height)) for y, height in _RECT.findall(svg)]


def test_charts_draw_a_negative_bar_below_zero():
    svg = str(
        charts.paired_bars(
            ["Jul", "Aug"],
            [("Money out", "c-out", [100000, -50000])],
            title="t",
            desc="d",
        )
    )
    zero = float(re.search(r'<line class="zero" x1="[\d.]+" y1="([\d.]+)"', svg).group(1))
    (up_y, up_h), (down_y, down_h) = _rects(svg)[:2]  # the last is the legend key
    assert up_h > 0 and abs(up_y + up_h - zero) < 0.2
    assert down_h > 0 and abs(down_y - zero) < 0.2
    assert "-$500" in svg
    bars = str(
        charts.budget_bars(
            [
                {"label": "Snow removal", "actual": -205000, "budget_ytd": 0, "annual": 0},
                {"label": "Lawn care", "actual": 200000, "budget_ytd": 250000, "annual": 600000},
            ],
            title="t",
            desc="d",
        )
    )
    zero_x = float(re.search(r'<line class="zero" x1="([\d.]+)"', bars).group(1))
    widths = re.findall(r'<rect class="c-out" x="([\d.]+)" y="[\d.]+" width="([\d.]+)"', bars)
    # The first is the legend key.
    (neg_x, neg_w), (pos_x, pos_w) = [(float(x), float(wd)) for x, wd in widths[1:]]
    assert neg_w > 0 and abs(neg_x + neg_w - zero_x) < 0.2
    assert pos_w > 0 and abs(pos_x - zero_x) < 0.2
    assert "-$2.0k" in bars


def test_an_import_after_the_books_start_never_hides_their_first_months(w, monkeypatch):
    h.import_package(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    assert insights.first_month_with_data() == datetime.date(2026, 7, 1)
    monkeypatch.setattr(insights, "go_live", lambda: datetime.date(2026, 1, 1))
    assert insights.first_month_with_data() == datetime.date(2026, 1, 1)
    monkeypatch.setattr(insights, "go_live", lambda: None)
    assert insights.first_month_with_data() == datetime.date(2026, 7, 1)
