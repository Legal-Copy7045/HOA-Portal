"""One Category for the line's Type (owner, 2026-11-30: "If you're recording
income, don't show the expense drop down; same for expense, don't show income
source. Just one category for the right type (not kind)."). Every form that
adds or edits a budget line has a Type (the model's ``kind``) and one
Category select; the server takes only the list matching the Type and refuses
the other; static/js/budget-line.js shows only the Type's list."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from ledger import budget_line_form
from ledger import budget_versions as bv
from ledger import services as ledger
from ledger.models import BudgetLine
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
    snow = ExpenseCategory.objects.create(code="5200", name="Snow removal")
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
        "lawn": lawn,
        "snow": snow,
    }


def _add(client, w, kind, category, name="New line"):
    return client.post(
        reverse("budget_detail", args=[w["budget"].pk]),
        {"kind": kind, "name": name, "annual_cents": "1200", "category": category},
    )


def _form(html, testid):
    start = html.index(f'data-testid="{testid}"')
    return html[start : html.index("</form>", start)]


# --- Adding a line ------------------------------------------------------------------------


def test_income_line_saves_with_its_source(client, w):
    client.force_login(w["manager"])
    r = _add(client, w, "income", "income:resale_fees", "Resale fees")
    assert r.status_code == 302
    line = BudgetLine.objects.get(name="Resale fees")
    assert line.kind == "income" and line.income_source == "resale_fees"
    assert line.category is None and line.annual_cents == 120000


def test_expense_line_saves_with_its_category(client, w):
    client.force_login(w["manager"])
    r = _add(client, w, "expense", f"expense:{w['snow'].pk}", "Snow")
    assert r.status_code == 302
    line = BudgetLine.objects.get(name="Snow")
    assert line.kind == "expense" and line.category == w["snow"] and line.income_source == ""


@pytest.mark.parametrize(
    ("kind", "category", "message"),
    [
        ("income", "expense:{snow}", "Income lines need an income source."),
        ("expense", "income:assessments", "Expense lines need an expense category."),
        ("income", "", "Income lines need an income source."),
        ("expense", "", "Expense lines need an expense category."),
        ("expense", "expense:999999", "Expense lines need an expense category."),
        ("income", "income:made_up", "Income lines need an income source."),
        ("expense", "{snow}", "Expense lines need an expense category."),
    ],
)
def test_a_category_from_the_wrong_list_is_refused_on_the_category_field(
    client, w, kind, category, message
):
    client.force_login(w["manager"])
    before = BudgetLine.objects.count()
    r = _add(client, w, kind, category.format(snow=w["snow"].pk))
    assert r.status_code == 200  # shown again with what was typed
    assert BudgetLine.objects.count() == before
    form = r.context["form"]
    assert form.errors["category"] == [message]
    assert message in _form(r.content.decode(), "add-line")


def test_a_retired_category_is_refused_for_a_new_line(client, w):
    w["snow"].active = False
    w["snow"].save()
    client.force_login(w["manager"])
    r = _add(client, w, "expense", f"expense:{w['snow'].pk}")
    assert r.status_code == 200 and not BudgetLine.objects.filter(name="New line").exists()


def test_add_form_shows_type_and_one_category(client, w):
    client.force_login(w["manager"])
    html = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    form = _form(html, "add-line")
    labels = re.findall(r"<label[^>]*>([^<]*)", form)
    assert labels.count("Type") == 1 and labels.count("Category") == 1
    assert "Kind" not in labels and "Income source" not in labels
    assert "Income lines" not in form and "Expense lines" not in form
    assert form.count("<select") == 2 and 'name="income_source"' not in form
    # Type comes first; both lists sit in the one select under their own
    # headings (no script), the default type's list first.
    assert form.index('name="kind"') < form.index('name="category"')
    assert 'data-budget-category="kind"' in form
    assert form.index('label="Expense categories"') < form.index('label="Income sources"')
    assert f'value="expense:{w["snow"].pk}"' in form and 'value="income:assessments"' in form


def test_a_refused_income_line_shows_the_income_list_first(client, w):
    client.force_login(w["manager"])
    form = _form(_add(client, w, "income", "").content.decode(), "add-line")
    assert form.index('label="Income sources"') < form.index('label="Expense categories"')


# --- Editing a line (the draft's line form with the month boxes) ---------------------------


def _edit(w, line, **extra):
    data = {"action": "save_line", "line": line.pk, "name": line.name, "annual": "5000"}
    data.update(extra)
    return data


def test_edit_form_opens_with_the_lines_type_and_category(client, w):
    client.force_login(w["manager"])
    html = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    forms = re.findall(r'data-testid="edit-line".*?</form>', html, re.S)
    by_line = {re.search(r'name="line" value="(\d+)"', f).group(1): f for f in forms}
    exp, inc = by_line[str(w["line"].pk)], by_line[str(w["inc"].pk)]
    for form in (exp, inc):
        labels = re.findall(r"<label[^>]*>([^<]*)", form)
        assert labels.count("Type") == 1 and labels.count("Category") == 1
        assert 'data-budget-category="kind"' in form
    assert '<option value="expense" selected>' in exp
    assert f'<option value="expense:{w["lawn"].pk}" selected>' in exp
    assert exp.index('label="Expense categories"') < exp.index('label="Income sources"')
    assert '<option value="income" selected>' in inc
    assert '<option value="income:assessments" selected>' in inc
    assert inc.index('label="Income sources"') < inc.index('label="Expense categories"')


def test_edit_changes_type_and_category_from_the_matching_list(client, w):
    client.force_login(w["manager"])
    url = reverse("budget_action", args=[w["budget"].pk])
    r = client.post(url, _edit(w, w["line"], kind="expense", category=f"expense:{w['snow'].pk}"))
    assert r.status_code == 302
    w["line"].refresh_from_db()
    assert w["line"].category == w["snow"]
    r = client.post(url, _edit(w, w["line"], kind="income", category="income:other"))
    assert r.status_code == 302
    w["line"].refresh_from_db()
    got = (w["line"].kind, w["line"].income_source, w["line"].category)
    assert got == ("income", "other", None)
    event = AuditEvent.objects.filter(action="budget.line_changed").latest("pk")
    assert event.metadata["kind"] == "income"


def test_edit_refuses_a_category_from_the_wrong_list_and_saves_nothing(client, w):
    client.force_login(w["manager"])
    url = reverse("budget_action", args=[w["budget"].pk])
    events = AuditEvent.objects.filter(action="budget.line_changed").count()
    r = client.post(url, _edit(w, w["line"], kind="income", category=f"expense:{w['lawn'].pk}"))
    assert r.status_code == 200
    html = r.content.decode()
    assert "Income lines need an income source." in html
    w["line"].refresh_from_db()
    assert w["line"].kind == "expense" and w["line"].category == w["lawn"]
    assert w["line"].annual_cents == 500000
    assert AuditEvent.objects.filter(action="budget.line_changed").count() == events
    # Shown again as typed: the income type and its list first.
    form = next(
        f
        for f in re.findall(r'data-testid="edit-line".*?</form>', html, re.S)
        if f'name="line" value="{w["line"].pk}"' in f
    )
    assert '<option value="income" selected>' in form
    assert form.index('label="Income sources"') < form.index('label="Expense categories"')


def test_edit_without_a_type_keeps_the_type_as_before(client, w):
    client.force_login(w["manager"])
    r = client.post(reverse("budget_action", args=[w["budget"].pk]), _edit(w, w["line"]))
    assert r.status_code == 302
    w["line"].refresh_from_db()
    assert w["line"].kind == "expense" and w["line"].category == w["lawn"]


def test_edit_keeps_a_retired_category_of_its_own(client, w):
    w["lawn"].active = False
    w["lawn"].save()
    client.force_login(w["manager"])
    url = reverse("budget_action", args=[w["budget"].pk])
    r = client.post(url, _edit(w, w["line"], kind="expense", category=f"expense:{w['lawn'].pk}"))
    assert r.status_code == 302
    w["line"].refresh_from_db()
    assert w["line"].category == w["lawn"] and w["line"].annual_cents == 500000


def test_reserve_contribution_line_has_no_type_or_category_to_change(client, w):
    reserve = ledger.add_line(
        w["budget"],
        kind="expense",
        name="Reserve",
        annual_cents=100,
        role="reserve",
        actor=w["manager"],
    )
    (row,) = budget_line_form.rows([reserve], ledger.fiscal_months(FY))
    assert row["typed"] is False
    client.force_login(w["manager"])
    url = reverse("budget_action", args=[w["budget"].pk])
    client.post(url, _edit(w, reserve, kind="income", category="income:other"))
    reserve.refresh_from_db()
    assert reserve.kind == "expense" and reserve.role == "reserve"


def test_save_line_service_checks_the_type_and_permission(w):
    with pytest.raises(bv.BudgetError, match=r"Expense lines need an expense category\."):
        bv.save_line(w["inc"], kind="expense", category=None, actor=w["manager"])
    with pytest.raises(bv.BudgetError, match=r"Income lines need an income source\."):
        bv.save_line(w["line"], kind="income", income_source="", actor=w["manager"])
    with pytest.raises(PermissionDenied):
        bv.save_line(w["line"], kind="income", income_source="other", actor=w["owner"])
    w["line"].refresh_from_db()
    assert w["line"].kind == "expense"


# --- Script and authorization ----------------------------------------------------------------


def test_category_script_is_a_static_file_referenced_without_inline_script(client, w):
    js = (ROOT / "static/js/budget-line.js").read_text()
    assert "data-budget-category" in js and "replaceChildren" in js
    template = (ROOT / "templates/ledger/budget_detail.html").read_text()
    assert "<script>" not in template and "onchange" not in template
    client.force_login(w["manager"])
    html = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    assert "js/budget-line.js" in html


def test_adding_and_editing_lines_authorization_unchanged(client, w):
    detail = reverse("budget_detail", args=[w["budget"].pk])
    action = reverse("budget_action", args=[w["budget"].pk])
    client.force_login(w["owner"])
    assert _add(client, w, "income", "income:other").status_code in (403, 404)
    r = client.post(action, _edit(w, w["line"], kind="income", category="income:other"))
    assert r.status_code in (403, 404)
    assert client.get(detail).status_code in (403, 404)
    assert not BudgetLine.objects.filter(name="New line").exists()
    w["line"].refresh_from_db()
    assert w["line"].kind == "expense"
    # The board drafts too; an adopted budget changes only by restatement.
    client.force_login(w["board"])
    assert _add(client, w, "income", "income:other", "Board line").status_code == 302
    bv.ensure_balanced(w["budget"], actor=w["manager"])
    ledger.adopt_budget(w["budget"], actor=w["board"])
    r = _add(client, w, "income", "income:other", "After adoption")
    assert not BudgetLine.objects.filter(name="After adoption").exists()
    assert "restate" in r.content.decode()
    r = client.post(action, _edit(w, w["line"], kind="income", category="income:other"))
    w["line"].refresh_from_db()
    assert w["line"].kind == "expense"
