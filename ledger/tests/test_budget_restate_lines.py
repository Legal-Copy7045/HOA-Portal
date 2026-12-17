"""A restatement adds lines (owner, 2026-11-30: "To restate a budget I need
to be able to add lines"). The restate form has an "Add a line" section with
Type, one Category from the Type's list, Name and Annual amount; three blank
rows work without script and blank rows are ignored. New lines start in the
effective month, the restated budget still balances to zero, the version
records them and its comparison marks them new. Board only (budget.adopt),
and the board resolution is still required."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from ledger import budget_versions as bv
from ledger import services as ledger
from ledger.models import BudgetLine, BudgetVersion, LineRole
from ledger.tests.budget_helpers import propose_collecting
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
FY = 2027


@pytest.fixture
def w():
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    manager = make_member(roles=[Role.MANAGER])
    owner = make_member(lots=[LotFactory(street_address="2 Bravo Way")])
    grounds = ExpenseCategory.objects.create(code="5100", name="Grounds")
    pond = ExpenseCategory.objects.create(code="5400", name="Pond care")
    budget = ledger.create_budget(fiscal_year=FY, actor=manager)
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=1200000,
        income_source="assessments",
        actor=manager,
    )
    g = ledger.add_line(
        budget, kind="expense", name="Grounds", annual_cents=600000, category=grounds, actor=manager
    )
    propose_collecting(budget, 1200000, actor=manager)
    bv.ensure_balanced(budget, actor=manager)
    ledger.adopt_budget(budget, actor=board)
    reserve = budget.lines.get(role=LineRole.RESERVE_CONTRIBUTION)
    return {
        "board": board,
        "manager": manager,
        "owner": owner,
        "budget": budget,
        "grounds": g,
        "pond": pond,
        "reserve": reserve,
    }


def _post(w, rows=(), **extra):
    data = {
        "action": "restate",
        f"annual_{w['grounds'].pk}": "7200",
        f"annual_{w['reserve'].pk}": str((w["reserve"].annual_cents - 120000) // 100),
        "resolution_ref": "Resolution 2027-11",
        "effective_on": f"{FY}-07-15",
        "reason": "New mowing contract and pond care",
    }
    for n, row in enumerate(rows, 1):
        for key, value in row.items():
            data[f"new{n}_{key}"] = value
    data.update(extra)
    return data


def _rows(w):
    return [
        {
            "kind": "expense",
            "category": f"expense:{w['pond'].pk}",
            "name": "Pond care",
            "annual": "600",
        },
        {"kind": "income", "category": "income:other", "name": "Pavilion rentals", "annual": "600"},
        {"kind": "expense", "category": "", "name": "", "annual": ""},  # blank: ignored
    ]


def test_restatement_with_a_changed_line_and_two_new_lines(client, w):
    client.force_login(w["board"])
    url = reverse("budget_action", args=[w["budget"].pk])
    r = client.post(url, _post(w, _rows(w)), follow=True)
    html = r.content.decode()
    assert "Budget restated: a new version is recorded." in html
    assert "Lines added: Pond care, Pavilion rentals." in html
    pond = BudgetLine.objects.get(name="Pond care")
    rentals = BudgetLine.objects.get(name="Pavilion rentals")
    assert (pond.kind, pond.category, pond.income_source) == ("expense", w["pond"], "")
    assert (rentals.kind, rentals.category, rentals.income_source) == ("income", None, "other")
    # New lines start in the effective month (July): nothing before it.
    for line in (pond, rentals):
        assert line.monthly_cents()[:6] == [0] * 6
        assert line.monthly_cents()[6:] == [10000] * 6 and line.annual_cents == 60000
    w["grounds"].refresh_from_db()
    assert w["grounds"].monthly_cents()[:6] == [50000] * 6 and w["grounds"].annual_cents == 720000
    assert bv.summary(w["budget"])["balanced"]
    v2 = BudgetVersion.objects.get(budget=w["budget"], number=2)
    assert v2.kind == "restated" and v2.resolution_ref == "Resolution 2027-11"
    assert {x["name"] for x in v2.lines} >= {"Pond care", "Pavilion rentals"}
    assert BudgetLine.objects.filter(budget=w["budget"]).count() == 5  # the blank row ignored
    event = AuditEvent.objects.get(action="budget.restated")
    assert event.metadata["lines"] == 4 and event.metadata["version"] == 2
    # Both lines on the budget page; the comparison marks them new.
    detail = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    assert "Pond care" in detail and "Pavilion rentals" in detail
    rows = {x["name"]: x for x in bv.compare(BudgetVersion.objects.get(number=1), v2)}
    assert rows["Pond care"]["added"] and rows["Pavilion rentals"]["added"]
    assert not rows["Grounds"]["added"] and rows["Grounds"]["change"] == 120000
    versions = client.get(reverse("budget_versions", args=[w["budget"].pk])).content.decode()
    assert versions.count('data-testid="version-line-added"') == 2


def test_a_new_line_with_a_category_from_the_wrong_list_is_refused(client, w):
    client.force_login(w["board"])
    url = reverse("budget_action", args=[w["budget"].pk])
    rows = _rows(w)
    rows[1]["category"] = f"expense:{w['pond'].pk}"  # income line, expense category
    r = client.post(url, _post(w, rows))
    assert r.status_code == 200
    html = r.content.decode()
    assert "Income lines need an income source." in html
    assert "Check the new lines: nothing has been restated." in html
    # Kept what was typed.
    assert 'value="Pavilion rentals"' in html and 'value="Pond care"' in html
    assert 'value="Resolution 2027-11"' in html and "New mowing contract and pond care" in html
    assert 'data-testid="restate-lines"' in html
    assert not BudgetLine.objects.filter(name__in=["Pond care", "Pavilion rentals"]).exists()
    assert BudgetVersion.objects.filter(budget=w["budget"]).count() == 1
    w["grounds"].refresh_from_db()
    assert w["grounds"].annual_cents == 600000


def test_the_service_refuses_a_new_line_without_its_types_category(w):
    for spec, message in (
        ({"kind": "expense", "name": "X", "annual_cents": 100}, "expense category"),
        ({"kind": "income", "name": "X", "annual_cents": 100}, "income source"),
        ({"kind": "other", "name": "X", "annual_cents": 100}, "type"),
    ):
        with pytest.raises(bv.BudgetError, match=message):
            bv.restate(
                w["budget"],
                annual={},
                new_lines=[spec],
                resolution_ref="R",
                effective_on=datetime.date(FY, 7, 1),
                reason="x",
                actor=w["board"],
            )
    assert not BudgetLine.objects.filter(name="X").exists()


def test_blank_rows_alone_change_nothing_and_are_ignored(client, w):
    client.force_login(w["board"])
    url = reverse("budget_action", args=[w["budget"].pk])
    blank = [{"kind": "income", "category": "", "name": "", "annual": ""}] * 3
    data = _post(w, blank)
    del data[f"annual_{w['grounds'].pk}"], data[f"annual_{w['reserve'].pk}"]
    r = client.post(url, data)
    assert r.status_code == 200 and "Nothing changed" in r.content.decode()
    assert BudgetVersion.objects.filter(budget=w["budget"]).count() == 1


def test_a_new_line_comes_out_of_the_reserve_contribution(client, w):
    # Owner 2026-12-15: the reserve contribution is the rest, so a new cost
    # nothing raises to pay for comes out of it and the budget still balances.
    client.force_login(w["board"])
    url = reverse("budget_action", args=[w["budget"].pk])
    reserve = w["budget"].lines.get(role="reserve")
    before = reserve.annual_cents
    data = _post(w, _rows(w)[:1])  # pond care added, nothing raised to pay for it
    data.pop(f"annual_{w['grounds'].pk}", None)
    data.pop(f"annual_{w['reserve'].pk}", None)
    client.post(url, data)
    pond = BudgetLine.objects.get(name="Pond care")
    reserve.refresh_from_db()
    assert reserve.annual_cents == before - pond.annual_cents
    assert bv.summary(w["budget"])["balanced"]


def test_the_board_resolution_is_still_required(client, w):
    client.force_login(w["board"])
    url = reverse("budget_action", args=[w["budget"].pk])
    r = client.post(url, _post(w, _rows(w), resolution_ref=""))
    assert r.status_code == 200 and "board resolution" in r.content.decode()
    assert not BudgetLine.objects.filter(name="Pond care").exists()


def test_restate_form_shows_three_add_a_line_rows_with_type_and_one_category(client, w):
    client.force_login(w["board"])
    html = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    start = html.index('data-testid="restate-new-lines"')
    box = html[start : html.index("</fieldset>", start)]
    assert box.count("data-new-line>") == 3
    assert box.count(">Type</label>") == 3 and box.count(">Category</label>") == 3
    assert 'data-budget-category="new1_kind"' in box and "data-add-new-line hidden" in box
    assert "js/budget-line.js" in html
    js = Path(__file__).resolve().parents[2] / "static/js/budget-line.js"
    assert "data-add-new-line" in js.read_text()


def test_only_board_members_with_budget_adopt_restate(client, w):
    url = reverse("budget_action", args=[w["budget"].pk])
    for who in ("manager", "owner"):
        client.force_login(w[who])
        r = client.post(url, _post(w, _rows(w)))
        assert r.status_code == 403
    assert not BudgetLine.objects.filter(name="Pond care").exists()
    assert BudgetVersion.objects.filter(budget=w["budget"]).count() == 1
    client.force_login(w["manager"])
    html = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    assert 'data-testid="restate-budget"' not in html


def test_a_refused_restatement_shown_again_makes_no_expense_line(client, w):
    """Full check 2026-12-17 BUG-001: a refused restatement whose new row
    picks a chart account not yet an expense line comes back with the row as
    typed, but makes no expense line and no audit event when it is shown."""
    from ledger import chart
    from ledger.books import funds
    from ledger.models_chart import ChartAccount

    funds.ensure_default_categories()
    chart.sync()
    heading = ChartAccount.objects.get(number="5000")
    postage = ChartAccount.objects.create(
        number="5250", name="Postage", kind="expense", parent=heading
    )
    client.force_login(w["board"])
    rows = [
        {
            "kind": "expense",
            "category": f"expense:a{postage.pk}",
            "name": "Postage",
            "annual": "300",
        },
        {
            "kind": "income",
            "category": f"expense:{w['pond'].pk}",
            "name": "Rentals",
            "annual": "300",
        },
    ]
    r = client.post(reverse("budget_action", args=[w["budget"].pk]), _post(w, rows))
    assert r.status_code == 200
    html = r.content.decode()
    assert "Income lines need an income source." in html
    assert 'value="Postage"' in html
    assert not ExpenseCategory.objects.filter(code="5250").exists()
    assert not AuditEvent.objects.filter(action="category.created").exists()
    assert BudgetVersion.objects.filter(budget=w["budget"]).count() == 1
