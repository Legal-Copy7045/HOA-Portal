"""Budget and money (owner, 2026-11-30): one owners' page for what were
Budget and reserves and Where our money stands. Every figure of both old
pages is on it for an owner, the board-only figures are not, nothing about
another home, each part follows its own feature, the old address forwards
keeping ?fy=, and the menu label is the page heading. Fictional data only."""

from __future__ import annotations

import re

import pytest
from django.urls import reverse
from django.utils.html import escape

from community import services as community
from community.models import Account, Person
from community.tests.factories import make_member
from core import features
from core.money import format_cents
from core.policy import SYSTEM
from ledger import insights

# The historic-budget world (history 2025-01 to 2026-09, the books from
# October 2026) and its clock.
from ledger.tests import test_historic_budgets as world

_portal_budget = world._portal_budget
today = world.today
w = world.w

pytestmark = pytest.mark.django_db


def _page(client, user, query=""):
    client.force_login(user)
    response = client.get(reverse("owner_budget") + query)
    assert response.status_code == 200
    return response.content.decode()


def _money(cents) -> str:
    return escape(format_cents(cents))


# --- The old address -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query, target",
    [("?fy=2025", "?fy=2025#money"), ("", "#money"), ("?fy=1999", "?fy=1999#money")],
)
def test_the_old_address_forwards_permanently_keeping_the_year(client, w, query, target):
    response = client.get(reverse("money_stands") + query)
    assert response["Location"].startswith(reverse("account_login"))  # signed in only
    client.force_login(w["owner"])
    response = client.get(reverse("money_stands") + query)
    assert response.status_code == 301
    assert response["Location"] == reverse("owner_budget") + target
    # The year is checked again on the page: 1999 falls back to this year.
    page = client.get(response["Location"]).content.decode()
    if query == "?fy=2025":
        assert '<option value="2025" selected>' in page
    else:
        assert '<option value="2026" selected>' in page


def test_the_old_address_keeps_the_year_safely_encoded(client, w):
    client.force_login(w["owner"])
    response = client.get(reverse("money_stands"), {"fy": "2025&next=//evil.example"})
    assert response.status_code == 301
    location = response["Location"]
    assert location.startswith(reverse("owner_budget") + "?fy=")
    assert "//evil.example" not in location.split("?", 1)[1].replace("%2F%2F", "")


# --- Everything both pages showed ------------------------------------------------------------


@pytest.mark.usefixtures("fixed_day")
@pytest.mark.parametrize("query", ["", "?fy=2025"])
def test_every_figure_of_both_old_pages_is_on_the_one_page(client, w, query):
    _portal_budget(2026)
    page = _page(client, w["owner"], query)
    assert "<h1>Budget and money</h1>" in page
    assert page.count('data-testid="year-select"') == 1  # one selector for both parts
    fy = 2025 if query else 2026
    # The budget with actual so far per line (Budget and reserves).
    progress = insights.budget_progress(fy)
    assert 'data-testid="budget-progress"' in page and 'id="budget"' in page
    for group in progress["groups"]:
        for row in group["rows"]:
            assert escape(row["label"]) in page, row["label"]
            assert _money(row["actual"]) in page and _money(row["annual"]) in page
    # Where our money stands: tiles, the operating result's working, the
    # spending by category with fund subtotals, the reserve over time and
    # the year-by-year table.
    # The money part reads the budget table's figures where the table
    # filled months from the portal ledger (0.67.0, WD-HOME-022).
    ctx = insights.align_with_progress(insights.owner_view(fiscal_year=fy), progress)
    assert 'data-testid="money-part"' in page and 'id="money"' in page
    assert _money(ctx["funds"].operating) in page and _money(ctx["funds"].reserve) in page
    working = ctx["working"]
    for key in ("income", "expense", "result"):
        assert _money(working[key]) in page, key
    assert 'data-testid="working-income"' in page
    for group in ctx["spend_groups"]:
        if group["fund"] == "operating":
            # One budget against actual (owner, 2026-12-02): the operating
            # lines are in Budget and actual, which the spending part points to.
            assert 'data-testid="spend-see-budget"' in page
            continue
        assert f'data-testid="spend-subtotal-{group["fund"]}"' in page
        assert _money(group["subtotal"]["actual"]) in page
    for year in ctx["years"]:
        assert _money(year["income"]) in page and _money(year["reserve_end"]) in page
    assert "Money in and money out" in page and "The reserve fund over time" in page
    assert len(re.findall(r'<svg class="chart"', page)) >= 2
    for note in ctx["notes"]:
        assert escape(note) in page


def test_the_reserve_plan_summary_and_percent_funded_stay(client, w):
    from ledger import reserve_plan

    snapshot = reserve_plan.latest_snapshot()
    page = _page(client, w["owner"])
    assert 'id="reserves"' in page
    if snapshot is None:
        assert "No reserve plan adopted yet" in page
    else:
        assert "Percent funded" in page


@pytest.mark.usefixtures("fixed_day")
def test_with_the_finance_summary_the_figures_show_once(client, w):
    features.set_feature("owner_finance_dashboard", True, actor=SYSTEM)
    page = _page(client, w["owner"])
    assert "Operating and reserve" in page and "Budget and actual" in page
    assert 'data-testid="funds-measure"' in page
    # The cash tiles are the money part's; the summary's own pair is left out.
    funds = insights.owner_view()["funds"]
    assert _money(funds.operating) in page and _money(funds.reserve) in page
    assert '<div class="label">Operating fund</div>' not in page
    assert '<div class="label">Operating cash</div>' in page
    features.set_feature("finance_insights", False, actor=SYSTEM)
    page = _page(client, w["owner"])
    assert '<div class="label">Operating fund</div>' in page
    assert 'data-testid="money-part"' not in page


# --- Board-only figures and other homes -------------------------------------------------------


@pytest.mark.parametrize("query", ["", "?fy=2025"])
def test_board_only_figures_are_not_on_the_owners_page(client, w, query):
    for user in (w["owner"], w["board"]):  # the board sees what owners see here
        page = _page(client, user, query)
        assert "paid up" not in page.lower()
        assert "homes behind" not in page.lower()
        assert reverse("historic_lines") not in page  # the board's working links
        assert "Finance insights" not in page.split("<main", 1)[-1]
    board = client.get(reverse("finance_insights") + query).content.decode()
    assert "What owners see" in board
    assert reverse("owner_budget") in board


def test_nothing_about_another_home(client, w):
    other = Person.objects.unscoped("t").get(user=w["owner_b"])
    for query in ("", "?fy=2025"):
        page = _page(client, w["owner"], query)
        assert "2 Bravo Way" not in page and other.display_name not in page
        assert "Home account" not in page


def test_who_may_open_it(client, w):
    account = Account.objects.unscoped("t").get(lot=w["lot_a"], closed_on__isnull=True)
    tenant = make_member()
    community.add_account_contact(
        account, person=Person.objects.unscoped("t").get(user=tenant), kind="tenant", actor=SYSTEM
    )
    client.force_login(tenant)
    assert client.get(reverse("owner_budget")).status_code == 403
    assert client.get(reverse("money_stands")).status_code == 403


# --- Feature switches -------------------------------------------------------------------------


def test_each_part_hides_while_its_feature_is_off(client, w):
    features.set_feature("finance_insights", False, actor=SYSTEM)
    page = _page(client, w["owner"])
    assert 'id="budget"' in page and 'data-testid="money-part"' not in page
    features.set_feature("finance_insights", True, actor=SYSTEM)
    features.set_feature("owner_budget", False, actor=SYSTEM)
    features.set_feature("reserves", False, actor=SYSTEM)
    page = _page(client, w["owner"])
    assert 'id="budget"' not in page and 'id="reserves"' not in page
    assert 'data-testid="money-part"' in page
    client.force_login(w["owner"])
    assert client.get(reverse("money_stands")).status_code == 301
    features.set_feature("finance_insights", False, actor=SYSTEM)
    assert client.get(reverse("owner_budget")).status_code == 404
    assert client.get(reverse("money_stands")).status_code == 404


# --- Menu ------------------------------------------------------------------------------------


def _labels(user, client):
    client.force_login(user)
    nav = client.get(reverse("home")).context["nav"]
    return [i["label"] for s in nav["sections"] for i in s["items"]]


def test_menu_label_is_the_heading_and_one_entry(client, w):
    labels = _labels(w["owner"], client)
    client.force_login(w["owner"])
    current = [
        i["label"]
        for s in client.get(reverse("owner_budget")).context["nav"]["sections"]
        for i in s["items"]
        if i["current"]
    ]
    assert current == ["Budget and money"]
    assert labels.count("Budget and money") == 1
    assert "Budget and reserves" not in labels and "Where our money stands" not in labels
    assert "<h1>Budget and money</h1>" in _page(client, w["owner"])
