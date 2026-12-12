"""The budget page without scroll bars and the seasonal line form (owner,
2026-11-29): one row per line with the month's actual under its plan, whole
dollars in the cells (cents in the title and every total), quarters summed in
exact cents, a card per line on a phone; the line form's "Left to place",
Spread the rest (the year spread's own cents rule) and a refused save when the
year and the months disagree. Figures and permissions are unchanged."""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from ledger import budget_grid, budget_line_form
from ledger import budget_versions as bv
from ledger import services as ledger
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
FY = 2026
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def w():
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    manager = make_member(roles=[Role.MANAGER])
    owner = make_member(lots=[LotFactory(street_address="2 Bravo Way")])
    lawn = ExpenseCategory.objects.create(code="5100", name="Lawn care")
    budget = ledger.create_budget(fiscal_year=FY, actor=manager)
    inc = ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=1200000,
        income_source="assessments",
        actor=manager,
    )
    line = ledger.add_line(
        budget, kind="expense", name="Lawn Care", annual_cents=500000, category=lawn, actor=manager
    )
    return {
        "board": board,
        "manager": manager,
        "owner": owner,
        "budget": budget,
        "line": line,
        "inc": inc,
    }


# --- The grid ------------------------------------------------------------------------------


def test_month_cells_round_to_whole_dollars_only_for_display():
    assert budget_grid.dollars(41666) == "$417"
    assert budget_grid.dollars(41650) == "$417"
    assert budget_grid.dollars(41649) == "$416"
    assert budget_grid.dollars(198000) == "$1,980"
    assert budget_grid.dollars(-150) == "-$2"
    assert budget_grid.dollars(-40) == "$0"  # never "-$0"


def test_quarters_sum_exact_cents():
    months = [41666] * 11 + [41674]
    assert budget_grid.quarter_sums(months) == [124998, 124998, 124998, 125006]
    assert sum(budget_grid.quarter_sums(months)) == 500000


def _report(planned, actual):
    months = [(FY, m) for m in range(1, 13)]
    row = {
        "line": None,
        "planned": planned,
        "actual": actual,
        "planned_total": sum(planned),
        "actual_total": sum(actual),
        "variance": sum(actual) - sum(planned),
    }
    return {"months": months, "rows": [row]}


def test_lines_put_plan_and_actual_in_one_row_and_quarters_sum_both():
    planned = [41666] * 11 + [41674]
    actual = [10001] * 6 + [0] * 6
    grid = budget_grid.lines(_report(planned, actual), datetime.date(FY, 8, 15))
    (row,) = grid["rows"]
    assert [c["planned"] for c in row["months"]] == planned
    assert [c["actual"] for c in row["months"]] == actual
    # Months reached show their actual (even $0); months to come show the plan alone.
    assert [c["show_actual"] for c in row["months"]] == [True] * 8 + [False] * 4
    assert row["months"][0]["planned_text"] == "$417"
    assert row["months"][0]["planned_exact"] == "$416.66"
    assert row["months"][0]["actual_exact"] == "$100.01"
    assert [q["planned"] for q in row["quarters"]] == [124998, 124998, 124998, 125006]
    assert [q["actual"] for q in row["quarters"]] == [30003, 30003, 0, 0]
    assert [q["show_actual"] for q in row["quarters"]] == [True, True, True, False]
    assert (row["planned_total"], row["actual_total"], row["variance"]) == (500000, 60006, -439994)
    assert [m["short"] for m in grid["month_labels"]][:3] == ["Jan", "Feb", "Mar"]
    assert grid["quarter_labels"][3]["span"] == "Oct\u2013Dec"


def test_quarter_labels_follow_the_fiscal_year():
    months = [(FY, m) for m in range(7, 13)] + [(FY + 1, m) for m in range(1, 7)]
    report = {"months": months, "rows": []}
    labels = budget_grid.lines(report, datetime.date(FY, 8, 1))["quarter_labels"]
    assert labels[0]["span"] == "Jul\u2013Sep" and labels[2]["long"] == f"Jan\u2013Mar {FY + 1}"


def test_need_class_grows_with_the_amounts_and_has_a_css_rule():
    small = budget_grid.need_class(["$417"], [["$5,000.00"], ["-$5,000.00"]])
    big = budget_grid.need_class(["$123,456"], [["$1,481,472.00"], ["-$1,481,472.00"]])
    assert int(small.rsplit("-", 1)[1]) < int(big.rsplit("-", 1)[1])
    assert budget_grid.need_class(["$9,999,999,999"], [["x" * 40]] * 5) == "bg-need-max"
    css = (ROOT / "static/css/site.css").read_text()
    for step in budget_grid.NEED_STEPS:
        assert f".bg-need-{step} .m {{ display: none; }}" in css
    assert ".bg-need-max .m { display: none; }" in css


def test_page_renders_one_row_per_line_cards_and_unchanged_totals(client, w, monkeypatch):
    def fake_actual(line, months):
        return [12345] * 12 if line.kind == "expense" else [0] * 12

    monkeypatch.setattr(ledger, "_actual_for", fake_actual)
    client.force_login(w["board"])
    html = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    report = ledger.budget_vs_actual(w["budget"])
    assert html.count('data-testid="budget-line-row"') == len(report["rows"]) == 2
    assert 'class="dense"' not in html  # the old two-rows-per-line grid is gone
    # Lawn Care: $5,000.00 spread is 416.66 x 11 + 416.74; actual 123.45 a month.
    assert 'title="Planned $416.66, actual $123.45"' in html
    assert '<span class="bg-planned">$417</span>' in html
    assert "$4,166.70" not in html  # no rounding leaks into the totals
    for r in report["rows"]:
        assert f'data-testid="line-budget">{ledger_cents(r["planned_total"])}<' in html
        assert f"</span>{ledger_cents(r['actual_total'])}</span>" in html
        assert f'data-testid="line-variance">{ledger_cents(r["variance"])}<' in html
    assert ledger_cents(148140) in html  # 12 x 123.45 actual for the year
    # Quarters (Q1 of Lawn Care: 3 x 416.66) and the phone cards are in the page.
    assert 'title="Planned $1,249.98, actual $370.35"' in html
    # The phone cards: the project's stack-sm rows, labelled, with By month.
    assert html.count('<table class="stack-sm dense bg-table bg-aligned">') == 2
    assert html.count('data-testid="budget-line-by-month"') == 2 and "By month" in html
    for label in ("Budget", "Actual", "Variance", "Year"):
        assert f'data-label="{label}"' in html
    assert "actual $123.45" in html  # the card's month list keeps cents
    assert 'data-testid="budget-net"' in html and "-$0<" not in html
    assert "Showing quarters; widen the window for months." in html


def ledger_cents(c):
    from core.money import format_cents

    return format_cents(c)


def test_budget_page_authorization_unchanged(client, w):
    url = reverse("budget_detail", args=[w["budget"].pk])
    client.force_login(w["owner"])
    assert client.get(url).status_code in (403, 404)
    for who in ("board", "manager"):
        client.force_login(w[who])
        assert client.get(url).status_code == 200


def test_grids_stack_on_phones_and_never_need_a_scroll_bar():
    # The two grids live in includes shared with the historic budget page
    # (owner, 2026-11-30); both pages show exactly these tables.
    for page in ("budget_detail.html", "historic_budget.html"):
        text = (ROOT / "templates/ledger" / page).read_text()
        assert "<table" not in text, page
        assert '{% include "ledger/_budget_lines_grid.html" %}' in text, page
        assert '{% include "ledger/_budget_balance_grid.html" %}' in text, page
    for part in ("_budget_lines_grid.html", "_budget_balance_grid.html"):
        tables = re.findall(r"<table\b[^>]*>", (ROOT / "templates/ledger" / part).read_text())
        assert tables and all("stack-sm" in t and "bg-table" in t for t in tables), part
    css = (ROOT / "static/css/site.css").read_text()
    assert ".bgrid { container: bgrid / inline-size; }" in css
    hide = "table.stack-sm.bg-table td.m, table.stack-sm.bg-table td.q "
    hide += "{ display: none !important; }"
    assert hide in css
    assert ".bg-table .bg-phone { display: none; }" in css


# --- The line form: Left to place, Spread the rest, mismatch refused -----------------------


def test_placement_states_and_cents():
    boxes = [None] * 6 + [50000] * 4 + [None] * 2
    p = bv.placement(500000, boxes)
    assert (p["state"], p["placed"], p["left"]) == ("left", 200000, 300000)
    assert bv.placement_text(p) == "Placed $2,000.00 of $5,000.00 · $3,000.00 left to place"
    over = bv.placement(199999, boxes)
    assert bv.placement_text(over) == "Placed $2,000.00 of $1,999.99 · $0.01 over"
    assert bv.placement_text(bv.placement(200000, boxes)).endswith("· All placed")
    assert bv.placement_text(bv.placement(None, boxes)) == "Months add up to $2,000.00"
    assert bv.placement(500000, [None] * 12)["state"] == "even"
    assert bv.placement(100, [33, 33, 34] + [None] * 9)["state"] == "placed"


def test_spread_rest_uses_the_year_spread_cents_rule():
    assert bv.spread(500000) == [41666] * 11 + [41674]
    boxes = [None] * 6 + [50000] * 4 + [None] * 2
    months = bv.spread_rest(500001, boxes)
    assert sum(months) == 500001
    assert months[6:10] == [50000] * 4  # typed months kept
    blanks = [months[i] for i in (0, 1, 2, 3, 4, 5, 10, 11)]
    assert blanks == [37500] * 7 + [37501]  # the remainder in the last month filled
    with pytest.raises(bv.BudgetError):
        bv.spread_rest(None, boxes)
    with pytest.raises(bv.BudgetError):
        bv.spread_rest(100000, boxes)  # months already over the year
    with pytest.raises(bv.BudgetError):
        bv.spread_rest(500000, [1] * 12)  # no empty month


def _post(w, action, annual, months):
    data = {"action": action, "line": w["line"].pk, "name": "Lawn Care", "annual": annual}
    for i, v in months.items():
        data[f"m{i}"] = v
    return data


def test_spread_the_rest_button_saves_exact_cents(client, w):
    client.force_login(w["manager"])
    url = reverse("budget_action", args=[w["budget"].pk])
    r = client.post(
        url, _post(w, "spread_rest", "5000.01", {7: "500", 8: "500", 9: "500", 10: "500"})
    )
    assert r.status_code == 302
    w["line"].refresh_from_db()
    assert w["line"].annual_cents == 500001 and sum(w["line"].month_cents) == 500001
    assert w["line"].month_cents[6:10] == [50000] * 4
    assert w["line"].month_cents[11] == 37501 and w["line"].month_cents[0] == 37500


def test_mismatch_is_refused_and_nothing_changes(client, w):
    before = (w["line"].annual_cents, list(w["line"].month_cents or []))
    events = AuditEvent.objects.filter(action="budget.line_changed").count()
    client.force_login(w["manager"])
    url = reverse("budget_action", args=[w["budget"].pk])
    r = client.post(
        url, _post(w, "save_line", "5000.00", {7: "500", 8: "500", 9: "500", 10: "500"})
    )
    html = r.content.decode()
    assert r.status_code == 200  # shown again with what was typed, never a redirect
    assert (
        "The months add up to $2,000.00 but the year says $5,000.00: fill the rest, "
        "use Spread the rest, or clear the year."
    ) in html
    assert 'data-testid="line-error"' in html and 'name="m7" value="500"' in html
    assert "Placed $2,000.00 of $5,000.00 · $3,000.00 left to place" in html
    w["line"].refresh_from_db()
    assert (w["line"].annual_cents, list(w["line"].month_cents or [])) == before
    assert AuditEvent.objects.filter(action="budget.line_changed").count() == events
    with pytest.raises(bv.BudgetError):
        bv.save_line(w["line"], annual_cents=500000, month_cents=[1] * 12, actor=w["manager"])


def test_year_only_months_only_and_matching_both_save_as_before(client, w):
    client.force_login(w["manager"])
    url = reverse("budget_action", args=[w["budget"].pk])
    assert client.post(url, _post(w, "save_line", "1200", {})).status_code == 302
    w["line"].refresh_from_db()
    assert (w["line"].annual_cents, w["line"].month_cents) == (120000, [])
    assert client.post(url, _post(w, "save_line", "", {7: "500", 8: "250.50"})).status_code == 302
    w["line"].refresh_from_db()
    assert w["line"].annual_cents == 75050
    assert w["line"].month_cents == [0] * 6 + [50000, 25050] + [0] * 4
    client.post(url, _post(w, "save_line", "750.50", {7: "500", 8: "250.50"}))
    w["line"].refresh_from_db()
    assert w["line"].annual_cents == 75050
    r = client.post(url, _post(w, "save_line", "", {}))
    assert r.status_code == 200 and "Enter an amount." in r.content.decode()


def test_line_form_labels_months_by_the_fiscal_year_and_buttons_sit_last(client, w):
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 7
    profile.save()
    rows = budget_line_form.rows([w["line"]], ledger.fiscal_months(FY))
    assert [b["label"] for b in rows[0]["boxes"]][:2] == ["Jul", "Aug"]
    assert rows[0]["boxes"][6]["long"] == f"January {FY + 1}"
    client.force_login(w["manager"])
    html = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    form = html[html.index('data-testid="edit-line"') :]
    form = form[: form.index("</form>")]
    assert form.index('name="name"') < form.index('name="m1"') < form.index('value="save_line"')
    assert (
        form.index('value="save_line"')
        < form.index('value="spread_rest"')
        < form.index('value="remove_line"')
    )
    assert "<span>Jul</span>" in form and "No months entered: the year is spread evenly." in form
    assert "js/budget-line.js" in html


def test_line_form_actions_authorization_unchanged(client, w):
    url = reverse("budget_action", args=[w["budget"].pk])
    for who in ("owner",):
        client.force_login(w[who])
        r = client.post(url, _post(w, "spread_rest", "5000", {7: "500"}))
        assert r.status_code == 403
    w["line"].refresh_from_db()
    assert w["line"].month_cents == []
    # An adopted budget is changed only by restatement: Spread the rest is refused.
    bv.ensure_balanced(w["budget"], actor=w["manager"])
    ledger.adopt_budget(w["budget"], actor=w["board"])
    w["line"].refresh_from_db()
    before = list(w["line"].month_cents or [])
    client.force_login(w["board"])
    r = client.post(url, _post(w, "spread_rest", "5000", {7: "500"}), follow=True)
    assert "restatement" in r.content.decode()
    w["line"].refresh_from_db()
    assert list(w["line"].month_cents or []) == before


def test_budget_line_script_is_a_static_file_without_floats():
    js = (ROOT / "static/js/budget-line.js").read_text()
    assert "parseFloat" not in js and "toFixed" not in js
    assert "<script>" not in (ROOT / "templates/ledger/budget_detail.html").read_text()


def test_budget_compare_headers_wrap_so_change_stays_in_view(client, w):
    css = (ROOT / "static/css/site.css").read_text()
    assert "table.budget-compare thead th { white-space: normal; }" in css
    client.force_login(w["board"])
    html = client.get(reverse("budget_compare", args=[w["budget"].pk])).content.decode()
    assert 'class="stack-sm budget-compare"' in html
    client.force_login(w["owner"])
    assert client.get(reverse("budget_compare", args=[w["budget"].pk])).status_code in (403, 404)
