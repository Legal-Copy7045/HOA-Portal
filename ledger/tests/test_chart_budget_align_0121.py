"""The budget's categories are the chart of accounts, and the reserve
contribution is a transfer between the funds, never an expense (owner
2026-12-16: "the CoA page is showing this, I think you need to configure
where it goes and make it part of the standard CoA. Also, the budget gives me
these categories, but they don't align with the categories and sub
categories in the CoA - I'd expect them to be the same")."""

from __future__ import annotations

import datetime
import importlib

import pytest
import time_machine
from django.apps import apps as django_apps
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from ledger import budget_line_form, chart, reserve_due
from ledger import services as ledger
from ledger.books import funds, statements
from ledger.models import BudgetLine, LineRole
from ledger.models_chart import ChartAccount
from ledger.tests import test_reserve_due as rd
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
migration = importlib.import_module("ledger.migrations.0078_reserve_contribution_accounts")

w, books, contribution = rd.w, rd.books, rd.contribution


@pytest.fixture
def people():
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    return {
        "board": make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")]),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory(street_address="2 Bravo Way")]),
    }


# --- The reserve contribution's accounts are standard ---------------------------------------


def test_due_to_and_due_from_are_standard_numbered_accounts():
    funds.ensure_default_categories()
    chart.sync()
    due_to = ChartAccount.objects.get(number="2960")
    due_from = ChartAccount.objects.get(number="1960")
    assert (due_to.name, due_to.kind, due_to.fund, due_to.fixed) == (
        "Due to the reserve fund",
        "liability",
        "operating",
        True,
    )
    assert (due_from.name, due_from.kind, due_from.fund, due_from.fixed) == (
        "Due from the operating fund",
        "asset",
        "reserve",
        True,
    )
    assert due_to.label == reserve_due.DUE_TO_ACCOUNT
    assert due_from.label == reserve_due.DUE_FROM_ACCOUNT
    assert chart.needs_number() == []


def test_the_old_reserve_expense_line_never_needs_a_number_on_a_new_chart():
    """An install that still has the old RESERVE expense line (switched off)
    finds it as 3900 Transfers between funds, never an expense to merge."""
    ExpenseCategory.objects.create(code="RESERVE", name="Reserve contribution", active=False)
    chart.sync()
    assert chart.needs_number() == []
    assert chart.canonical("RESERVE Reserve contribution") == funds.TRANSFER_ACCOUNT


def _legacy_install():
    """An install from before 0.121: its chart built, the RESERVE expense line
    made by "Start next year's budget", listed under Needs a number."""
    funds.ensure_default_categories()
    chart.sync()
    legacy = ExpenseCategory.objects.create(code="RESERVE", name="Reserve contribution")
    ChartAccount.objects.create(
        number=None,
        name="Reserve contribution",
        kind="expense",
        found_as=legacy.code + " " + legacy.name,
    )
    return legacy


def test_the_migration_fixes_an_existing_install(people):
    legacy = _legacy_install()
    assert [n["account"].found_as for n in chart.needs_number()] == ["RESERVE Reserve contribution"]
    budget = ledger.create_budget(fiscal_year=2027, actor=people["board"])
    ledger.add_line(
        budget,
        kind="expense",
        name="Reserve",
        annual_cents=120_000,
        category=legacy,
        actor=people["board"],
    )
    migration.forwards(django_apps, None)
    legacy.refresh_from_db()
    assert not legacy.active
    assert chart.needs_number() == []
    assert chart.canonical("RESERVE Reserve contribution") == funds.TRANSFER_ACCOUNT
    line = BudgetLine.objects.get(budget=budget, annual_cents=120_000)
    assert line.category is None and line.role == LineRole.RESERVE_CONTRIBUTION
    # Run again: nothing changes.
    migration.forwards(django_apps, None)
    assert BudgetLine.objects.filter(budget=budget, role=LineRole.RESERVE_CONTRIBUTION).count() == 1


def test_the_migration_keeps_the_old_line_when_an_invoice_used_it(people):
    from operations.models import Invoice, Vendor

    legacy = _legacy_install()
    vendor = Vendor.objects.create(name="Vendor A")
    Invoice.objects.create(
        vendor=vendor,
        number="1",
        invoice_date=datetime.date(2026, 3, 1),
        amount_cents=100,
        category=legacy,
        entered_by=people["board"],
    )
    migration.forwards(django_apps, None)
    # A real expense coded to it: left for the board to give a number.
    assert [n["account"].found_as for n in chart.needs_number()] == ["RESERVE Reserve contribution"]


def test_merge_choices_never_offer_the_reserve_contribution_an_expense(people):
    _legacy_install()
    migration.forwards(django_apps, None)
    page = _client(people["board"]).get(reverse("chart_of_accounts")).content.decode()
    assert "Needs a number" not in page
    # Listed only among the merged accounts, as 3900's.
    at = page.index("RESERVE Reserve contribution")
    assert "merged into 3900 Transfers between funds" in page[at : at + 200]


def test_preparing_next_years_budget_makes_no_reserve_expense_line(people):
    from ledger import budget_prep

    board = people["board"]
    cat = ExpenseCategory.objects.create(code="5100", name="Grounds")
    budget = ledger.create_budget(fiscal_year=2026, actor=board)
    ledger.add_line(
        budget, kind="expense", name="Grounds", annual_cents=100_000, category=cat, actor=board
    )
    nxt = budget_prep.prepare_next(budget, basis="budget", actor=board)
    assert not ExpenseCategory.objects.filter(code="RESERVE").exists()
    assert all(x.category_id or x.role or x.kind == "income" for x in nxt.lines.all())


# --- The budget picks its categories from the chart --------------------------------------------


def _client(user):
    from django.test import Client

    c = Client()
    c.force_login(user)
    return c


def test_the_picker_lists_the_charts_expense_accounts_under_their_headings(people):
    funds.ensure_default_categories()
    ExpenseCategory.objects.create(code="5100", name="Grounds")
    chart.sync()
    heading = ChartAccount.objects.get(number="5000")
    postage = ChartAccount.objects.create(
        number="5250", name="Postage", kind="expense", parent=heading
    )
    ChartAccount.objects.create(number="7100", name="Roof replacement", kind="expense")
    groups = dict(budget_line_form.category_groups())
    assert "5000 Operating expenses" in groups
    labels = [label for _v, label in groups["5000 Operating expenses"]]
    assert "5100 Grounds" in labels and "5250 Postage" in labels
    every = [label for opts in groups.values() for _v, label in opts]
    assert "5000 Operating expenses" not in every  # a heading is not a line
    assert not any("Reserve contribution" in x for x in every)
    assert not any(x.startswith("7100") for x in every)  # reserve expenditures
    assert any(label.startswith("Assessments · 4000") for _v, label in groups["Income"])
    assert postage.pk


def test_picking_an_account_makes_it_an_expense_line_for_the_manager(client, people):
    funds.ensure_default_categories()
    chart.sync()
    heading = ChartAccount.objects.get(number="5000")
    postage = ChartAccount.objects.create(
        number="5250", name="Postage", kind="expense", parent=heading
    )
    budget = ledger.create_budget(fiscal_year=2027, actor=people["manager"])
    client.force_login(people["manager"])
    r = client.post(
        reverse("budget_detail", args=[budget.pk]),
        {
            "kind": "expense",
            "name": "Stamps",
            "annual_cents": "300",
            "category": f"expense:a{postage.pk}",
        },
    )
    assert r.status_code == 302
    line = BudgetLine.objects.get(budget=budget, name="Stamps")
    assert (line.category.code, line.category.name) == ("5250", "Postage")
    assert chart.resolve("5250 Postage").pk == postage.pk  # no second account
    assert AuditEvent.objects.filter(action="category.created").exists()
    # Picked again: the same expense line.
    again = chart.expense_line_for(postage, actor=people["manager"])
    assert again.pk == line.category.pk


def test_an_owner_cannot_make_an_expense_line(people):
    chart.sync()
    account = ChartAccount.objects.create(number="5250", name="Postage", kind="expense")
    with pytest.raises(PermissionDenied):
        chart.expense_line_for(account, actor=people["owner"])


def test_an_account_not_offered_is_refused(people):
    chart.sync()
    roof = ChartAccount.objects.create(number="7100", name="Roof", kind="expense")
    with pytest.raises(chart.ChartError):
        chart.expense_line_for(roof, actor=people["board"])


def test_a_forged_expense_line_outside_the_list_is_refused(people):
    """PR 187 review: an expense line whose account the list does not offer
    (a reserve expenditure) is refused even when its value is typed in."""
    funds.ensure_default_categories()
    chart.sync()
    roof = ExpenseCategory.objects.create(code="7100", name="Roof replacement")
    chart.sync()
    with pytest.raises(ledger.LedgerError):
        budget_line_form.resolve("expense", f"expense:{roof.pk}", actor=people["board"])
    # Kept when it is the line's own category already.
    assert budget_line_form.resolve("expense", f"expense:{roof.pk}", keep=roof)[0] == roof


def test_a_refused_line_makes_no_expense_line(client, people):
    """PR 187 review: picking a chart account on a line that is then
    refused (here: no name) leaves no new expense line or audit behind."""
    funds.ensure_default_categories()
    chart.sync()
    heading = ChartAccount.objects.get(number="5000")
    postage = ChartAccount.objects.create(
        number="5250", name="Postage", kind="expense", parent=heading
    )
    budget = ledger.create_budget(fiscal_year=2027, actor=people["manager"])
    client.force_login(people["manager"])
    r = client.post(
        reverse("budget_detail", args=[budget.pk]),
        {
            "kind": "expense",
            "name": "",
            "annual_cents": "300",
            "category": f"expense:a{postage.pk}",
        },
    )
    assert r.status_code == 200
    assert not ExpenseCategory.objects.filter(code="5250").exists()
    assert not AuditEvent.objects.filter(action="category.created").exists()


def test_renaming_an_expense_line_back_renames_its_account(people):
    from operations import services as ops

    cat = ops.save_category(code="5400", name="Pond care", actor=people["board"])
    ops.update_category(cat, name="Pond and fountain", active=True, actor=people["board"])
    ops.update_category(cat, name="Pond care", active=True, actor=people["board"])
    assert ChartAccount.objects.get(number="5400").name == "Pond care"


# --- The balance sheet ----------------------------------------------------------------------------


def test_due_to_reserve_shows_in_each_fund_and_cancels_in_all_funds(contribution):
    rd._sync(datetime.date(2027, 11, 5))
    with time_machine.travel(datetime.datetime(2027, 11, 5, 15, tzinfo=datetime.UTC)):
        bs = statements.balance_sheet(datetime.date(2027, 11, 5))
    op = dict(bs["funds"]["operating"]["liabilities_rows"])
    rs = dict(bs["funds"]["reserve"]["assets_rows"])
    assert op[funds.DUE_TO_RESERVE_ACCOUNT] == 200_000
    assert rs[funds.DUE_FROM_OPERATING_ACCOUNT] == 200_000
    assert bs["between_funds_assets"] == bs["between_funds_liabilities"] == 200_000
    gross_assets = sum(f["assets"] for f in bs["funds"].values())
    gross_liabilities = sum(f["liabilities"] for f in bs["funds"].values())
    assert bs["total_assets"] == gross_assets - 200_000
    assert bs["total_liabilities"] == gross_liabilities - 200_000
    assert bs["total_assets"] - bs["total_liabilities"] == bs["total_fund_balance"]


def test_the_statements_page_shows_the_all_funds_totals(client, w, contribution):
    rd._sync(datetime.date(2027, 11, 5))
    with time_machine.travel(datetime.datetime(2027, 11, 5, 15, tzinfo=datetime.UTC)):
        client.force_login(w["board"][0])
        r = client.get(reverse("financial_statements") + "?year=2027")
    assert r.status_code == 200, r.get("Location")
    page = r.content.decode()
    assert 'data-testid="all-funds"' in page
    assert 'data-testid="between-funds"' in page
    assert "Less 2960 Due to the reserve fund" in page
