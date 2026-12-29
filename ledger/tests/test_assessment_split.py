"""Where each home's monthly assessment goes (owner 2026-12-12).

The budget page said adoption would schedule $8.00 a month; the board pack's
"Assessment effect" said $11.72 (all income over the homes and months). One
calculation, ``budget_prep.assessment_split``, now feeds the budget page, the
board pack, the owners' budget page and the budget notices: the amount per
home and its split into operating costs, reserve contribution and rounding,
which add up to it exactly. When a draft needs less than today's amount the
board chooses: "keep today's amount, the difference to the reserve" is ticked
by default (board only, audited); unticked, the amount follows the need.
Capital contributions that go to the reserve fund never lower the operating
share. A draft far below last year's actual spending is flagged.
"""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from governance import packet_sections
from ledger import budget_grid, budget_prep, dues
from ledger import budget_versions as bv
from ledger import services as ledger
from ledger.models import AssessmentRate, IncomeSource
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 11, 30, 15, tzinfo=datetime.UTC)
CITE = "Declaration §8.1 (test)"
HOMES = 4
MONTHS = HOMES * 12


@pytest.fixture
def clock():
    with time_machine.travel(NOW, tick=False) as traveller:
        yield traveller


@pytest.fixture
def w(clock):
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in range(1, HOMES + 1)]
    owners = [make_member(lots=[lot]) for lot in lots]
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    community.set_rule(key="dues.monthly_cents", value="10000", citation=CITE, actor=SYSTEM)
    return {"lots": lots, "owners": owners, "board": board, "board2": board2, "manager": manager}


def _cat(code, name):
    return ExpenseCategory.objects.get_or_create(code=code, defaults={"name": name})[0]


def _owner_budget(w, *, capital=0):
    """The owner's draft in miniature: operating expenses $5,800, a $384 reserve
    line and $1,960 of other income, the assessment income line at the need
    (balanced). Here 4 homes: need $4,224 / 48 = $88.00 against $100 today."""
    actor = w["manager"]
    budget = ledger.create_budget(fiscal_year=2027, actor=actor)
    add = ledger.add_line
    add(
        budget,
        kind="expense",
        name="Insurance",
        annual_cents=100000,
        category=_cat("5300", "Ins"),
        actor=actor,
    )
    add(
        budget,
        kind="expense",
        name="Landscaping",
        annual_cents=400000,
        category=_cat("5200", "Land"),
        actor=actor,
    )
    add(
        budget,
        kind="expense",
        name="Management",
        annual_cents=80000,
        category=_cat("5500", "Mgmt"),
        actor=actor,
    )
    add(
        budget,
        kind="expense",
        name="Reserve contribution",
        annual_cents=38400,
        role="reserve",
        actor=actor,
    )
    add(
        budget,
        kind="income",
        name="Other income",
        annual_cents=196000,
        income_source="other",
        actor=actor,
    )
    if capital:
        add(
            budget,
            kind="income",
            name="Capital contributions",
            annual_cents=capital,
            income_source="capital",
            actor=actor,
        )
    add(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=422400,
        income_source="assessments",
        actor=actor,
    )
    assert bv.summary(budget)["balanced"]
    return budget


# --- The one calculation ---------------------------------------------------------------


def _parts_add_up(s):
    assert s["operating_month_cents"] + s["reserve_month_cents"] == s["monthly_cents"]
    assert s["operating_year_cents"] + s["reserve_year_cents"] == s["monthly_year_cents"]
    assert s["monthly_year_cents"] == s["monthly_cents"] * s["homes"] * 12


def test_the_need_counts_all_the_budgets_other_income_and_the_parts_add_up(w):
    budget = _owner_budget(w)
    bv.set_keep_current(budget, False, actor=w["board"])
    s = budget_prep.assessment_split(budget)
    # Owner 2026-12-15: the reserve contribution is the rest, never part of
    # the need: (5,800 - 1,960) / 48 = $80.00, what adoption would schedule.
    assert s["monthly_cents"] == 8000 == dues.budget_amount(budget)
    assert not s["kept"]
    assert s["operating_month_cents"] == 8000
    assert s["reserve_month_cents"] == 0
    _parts_add_up(s)
    assert dues.preview_for_budget(budget)["amount_cents"] == 8000
    assert bv.summary(budget)["balanced"] and not s["needs_sync"]
    assert not any(bv.is_rest_line(x) for x in budget.lines.all())


def test_keeping_todays_amount_is_the_default_and_only_the_reserve_moves(w):
    budget = _owner_budget(w)
    assert budget.keep_current_assessment is True
    s = budget_prep.assessment_split(budget)
    assert s["kept"] and s["needed_monthly_cents"] == 8000
    assert s["monthly_cents"] == 10000 == dues.budget_amount(budget)
    assert s["operating_month_cents"] == 8000
    assert s["reserve_month_cents"] == 2000
    assert s["kept_year_cents"] == 96000  # (100 - 80) x 48
    assert s["reserve_year_cents"] == 96000
    _parts_add_up(s)
    # The draft's assessment line still says $88 and the reserve is not yet
    # one line holding the rest: Balance to Zero puts it right.
    assert s["needs_sync"]
    bv.balance_to_zero(budget, actor=w["manager"])
    lines = list(budget.lines.all())
    assert next(x for x in lines if x.income_source == "assessments").annual_cents == 480000
    # Owner 2026-12-15: ONE reserve contribution line, the rest.
    reserve = [x for x in lines if bv.is_rest_line(x)]
    assert len(reserve) == 1 and reserve[0].annual_cents == 96000
    assert reserve[0].name == "Reserve contribution"
    assert bv.summary(budget)["balanced"]
    assert budget_prep.assessment_split(budget)["reserve_month_cents"] == 2000
    # Unticking only moves the reserve contribution; still balanced.
    bv.set_keep_current(budget, False, actor=w["board"])
    lines = list(budget.lines.all())
    assert next(x for x in lines if x.income_source == "assessments").annual_cents == 384000
    assert not any(bv.is_rest_line(x) for x in lines)
    assert bv.summary(budget)["balanced"]
    bv.set_keep_current(budget, True, actor=w["board"])
    assert bv.summary(budget)["balanced"]
    assert next(x for x in budget.lines.all() if bv.is_rest_line(x)).annual_cents == 96000
    # Nothing is scheduled while today's amount is kept.
    assert dues.preview_for_budget(budget) is None


def test_the_owners_figures_for_44_homes(clock):
    """Owner's check: $5,800 of operating expenses, no other income, 44 homes,
    $40 today: $10.99 operating (rounded up, always covered) and $29.01 the
    reserve contribution; $15,320 a year to the reserve; balances to zero."""
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    for n in range(44):
        LotFactory(street_address=f"{n + 1} Oak Lane")
    board = make_member(board=True)
    community.set_rule(key="dues.monthly_cents", value="4000", citation=CITE, actor=SYSTEM)
    budget = ledger.create_budget(fiscal_year=2027, actor=board)
    ledger.add_line(
        budget,
        kind="expense",
        name="Insurance",
        annual_cents=100000,
        category=_cat("5300", "Ins"),
        actor=board,
    )
    ledger.add_line(
        budget,
        kind="expense",
        name="Landscaping",
        annual_cents=400000,
        category=_cat("5200", "Land"),
        actor=board,
    )
    ledger.add_line(
        budget,
        kind="expense",
        name="Management",
        annual_cents=80000,
        category=_cat("5500", "Mgmt"),
        actor=board,
    )
    bv.balance_to_zero(budget, actor=board)
    s = budget_prep.assessment_split(budget)
    assert s["monthly_cents"] == 4000
    assert s["operating_month_cents"] == 1099
    assert s["reserve_month_cents"] == 2901
    assert s["operating_year_cents"] == 580000
    assert s["reserve_year_cents"] == 1532000
    _parts_add_up(s)
    summary = bv.summary(budget)
    assert summary["income_total"] == 2112000 and summary["reserve_total"] == 1532000
    assert summary["balanced"]


def test_rounding_up_goes_to_the_reserve_and_the_parts_still_add_up(w):
    budget = _owner_budget(w)
    bv.set_keep_current(budget, False, actor=w["board"])
    line = budget.lines.get(name="Insurance")
    bv.save_line(line, annual_cents=100100, actor=w["manager"])  # need $80.03 -> $81
    s = budget_prep.assessment_split(budget)
    assert s["monthly_cents"] == 8100
    assert s["operating_month_cents"] == 8003  # ceil(384,100 / 48)
    assert s["reserve_month_cents"] == 97
    _parts_add_up(s)
    # Unticked again: the amount falls to the need and the rounding goes to
    # the reserve contribution, still balanced to zero.
    bv.set_keep_current(budget, True, actor=w["board"])
    bv.set_keep_current(budget, False, actor=w["board"])
    rest = next(x for x in budget.lines.all() if bv.is_rest_line(x))
    assert rest.annual_cents == 388800 + 196000 - 580100
    assert bv.summary(budget)["balanced"]


def test_the_reserve_plan_is_compared(w, monkeypatch):
    budget = _owner_budget(w)

    class Plan:
        needed_contribution_cents = 200000
        adopted_on = datetime.date(2026, 6, 1)

    from ledger import reserve_plan

    monkeypatch.setattr(reserve_plan, "latest_snapshot", lambda: Plan())
    s = budget_prep.assessment_split(budget)
    assert s["reserve_plan_cents"] == 200000
    assert s["reserve_short_cents"] == 200000 - 96000
    bv.set_keep_current(budget, False, actor=w["board"])
    assert budget_prep.assessment_split(budget)["reserve_short_cents"] == 200000


# --- Capital contributions ---------------------------------------------------------------


def test_reserve_bound_capital_contributions_never_lower_the_operating_share(w):
    budget = _owner_budget(w, capital=96000)
    bv.set_keep_current(budget, False, actor=w["board"])
    s = budget_prep.assessment_split(budget)
    assert s["capital_cents"] == 96000
    assert s["monthly_cents"] == 8000  # unchanged by the capital contributions
    assert s["other_income_cents"] == 196000
    # Reserve fund income, apart from the operating budget's balance.
    summary = bv.summary(budget)
    assert summary["reserve_income_total"] == 96000
    assert summary["balanced"]


def test_an_old_operating_setting_never_lowers_the_operating_share(w):
    # D-CAPRES: capital contributions always go to the reserve fund, even where
    # an older setting said operating.
    from community.models import GoverningRule

    GoverningRule.objects.update_or_create(
        key="resale.capital_contribution_fund", defaults={"value": "operating"}
    )
    budget = _owner_budget(w, capital=96000)
    bv.set_keep_current(budget, False, actor=w["board"])
    s = budget_prep.assessment_split(budget)
    assert s["monthly_cents"] == 8000
    assert bv.summary(budget)["reserve_income_total"] == 96000


def test_the_historic_capital_account_becomes_a_capital_line():
    from ledger.models import AccountingSetup

    accounts = AccountingSetup.get().accounts()
    assert budget_prep._income_source(accounts["capital_contrib"], accounts) == IncomeSource.CAPITAL


# --- Adoption ----------------------------------------------------------------------------


def test_adoption_keeping_todays_amount_adopts_a_balanced_budget(w):
    budget = _owner_budget(w)
    # Not until Balance to Zero has put the kept amount into the lines.
    with pytest.raises(ledger.LedgerError, match="Balance to Zero"):
        ledger.adopt_budget(budget, actor=w["board"])
    bv.balance_to_zero(budget, actor=w["manager"])
    ledger.adopt_budget(budget, actor=w["board"])
    budget.refresh_from_db()
    income = budget.lines.get(income_source="assessments")
    assert income.annual_cents == 10000 * MONTHS
    assert budget.lines.filter(role="reserve").count() == 1
    reserve = sum(x.annual_cents for x in budget.lines.filter(role="reserve"))
    assert reserve == 96000
    assert bv.summary(budget)["balanced"]
    assert budget.versions.get(number=1).reserve_cents == 96000
    assert AssessmentRate.objects.get(budget=budget).amount_cents == 10000
    assert dues.next_change() is None and dues.amount_for(2027, 1) == 10000
    event = AuditEvent.objects.filter(action="budget.reserve_synced").latest("pk")
    assert event.metadata["reserve_rest_cents"] == 96000 and event.metadata["kept"] is True
    s = budget_prep.assessment_split(budget)
    assert (s["monthly_cents"], s["operating_month_cents"], s["reserve_month_cents"]) == (
        10000,
        8000,
        2000,
    )


def test_adoption_with_the_box_unticked_lowers_the_amount(w):
    budget = _owner_budget(w)
    bv.set_keep_current(budget, False, actor=w["board"])
    ledger.adopt_budget(budget, actor=w["board"])
    assert AssessmentRate.objects.get(budget=budget).amount_cents == 8000
    assert not budget.lines.filter(role="reserve").exists()


def test_the_choice_is_part_of_what_the_board_adopts(w):
    budget = _owner_budget(w)
    bv.balance_to_zero(budget, actor=w["manager"])
    ticked = bv.fingerprint(budget)
    bv.set_keep_current(budget, False, actor=w["board"])
    budget.refresh_from_db()
    assert bv.fingerprint(budget) != ticked
    with pytest.raises(ledger.LedgerError):
        ledger.adopt_budget(budget, actor=w["board"], expected_fingerprint=ticked)


# --- Who chooses ---------------------------------------------------------------------------


def test_only_the_board_sets_the_box_and_it_is_audited(w, client):
    budget = _owner_budget(w)
    with pytest.raises(PermissionDenied):
        bv.set_keep_current(budget, False, actor=w["manager"])
    with pytest.raises(PermissionDenied):
        bv.set_keep_current(budget, False, actor=w["owners"][0])
    bv.set_keep_current(budget, False, actor=w["board"])
    budget.refresh_from_db()
    assert budget.keep_current_assessment is False
    event = AuditEvent.objects.get(action="budget.keep_assessment_set")
    assert event.metadata == {"keep": False}
    # Through the page: the manager is refused, the board ticks it again.
    url = reverse("budget_action", args=[budget.pk])
    client.force_login(w["manager"])
    client.post(url, {"action": "keep_current", "keep": "1"})
    budget.refresh_from_db()
    assert budget.keep_current_assessment is False
    client.force_login(w["board"])
    client.post(url, {"action": "keep_current", "keep": "1"})
    budget.refresh_from_db()
    assert budget.keep_current_assessment is True


def test_an_adopted_budgets_box_cannot_change(w):
    budget = _owner_budget(w)
    bv.balance_to_zero(budget, actor=w["manager"])
    ledger.adopt_budget(budget, actor=w["board"])
    with pytest.raises(bv.BudgetError):
        bv.set_keep_current(budget, False, actor=w["board"])


# --- Pages, pack and notices ----------------------------------------------------------------


def test_the_budget_page_shows_the_split_and_the_box(w, client):
    budget = _owner_budget(w)
    client.force_login(w["board"])
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'data-testid="assessment-split"' in page
    # Owner 2026-12-15: "Propose assessment amount" replaces the box, at the
    # top of the workbook; whoever drafts proposes, the board adopts.
    assert 'data-testid="keep-current"' not in page
    assert 'data-testid="propose-amount"' in page and 'value="100.00"' in page
    assert "$100.00" in page and "$80.00" in page and "$20.00" in page
    assert "proposes keeping" in page
    client.force_login(w["manager"])
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'data-testid="assessment-split"' in page
    assert 'data-testid="propose-amount"' in page


def test_the_board_pack_uses_the_same_figures(w):
    budget = _owner_budget(w)
    split = budget_prep.assessment_split(budget)
    rows = packet_sections.assessment_effect_rows(split)
    text = " ".join(" ".join(str(x) for x in r[1:]) if len(r) > 2 else str(r[1]) for r in rows)
    assert "Income per home" not in text
    assert "$100.00" in text and "$80.00" in text and "$20.00" in text
    assert "keeps today's $100.00" in text
    assert "rounded up to the cent" in text


def test_the_notice_says_where_the_money_goes(w):
    budget = _owner_budget(w)
    _subject, body, _facts = ledger.budget_notice_wording(budget, "proposed")
    assert "$80.00 pays for running the community" in body
    assert "$20.00 goes into the reserve fund" in body
    bv.balance_to_zero(budget, actor=w["manager"])
    ledger.adopt_budget(budget, actor=w["board"])
    _subject, body, _facts = ledger.budget_notice_wording(budget, "adopted")
    assert "Where each home's $100.00 a month goes" in body


def test_owners_see_the_split_of_the_budget_they_can_see(w, client):
    budget = _owner_budget(w)
    owner = w["owners"][0]
    client.force_login(owner)
    page = client.get(reverse("owner_budget")).content.decode()
    assert 'data-testid="assessment-split"' not in page  # a draft not sent out
    bv.balance_to_zero(budget, actor=w["manager"])
    ledger.adopt_budget(budget, actor=w["board"])
    page = client.get(reverse("owner_budget")).content.decode()
    assert 'data-testid="assessment-split"' in page
    assert "$20.00" in page and 'data-testid="keep-current"' not in page


def test_owners_never_see_a_split_of_an_amount_they_do_not_pay(w, client):
    budget = _owner_budget(w)
    bv.balance_to_zero(budget, actor=w["manager"])
    ledger.adopt_budget(budget, actor=w["board"])
    # Scene: a different amount scheduled for January (as a system step; a
    # person changes it only by restating the budget).
    dues.schedule_from_rule(
        amount_cents=12000,
        effective_month=datetime.date(2027, 1, 1),
        citation=CITE,
        actor=SYSTEM,
    )
    assert dues.amount_for(2027, 1) == 12000
    client.force_login(w["owners"][0])
    page = client.get(reverse("owner_budget")).content.decode()
    assert 'data-testid="assessment-split"' not in page


def test_spending_far_below_last_years_actuals_is_flagged(w, monkeypatch, client):
    budget = _owner_budget(w)
    from ledger import insights

    def progress(year):
        return {"full_year": year == 2025, "totals": {"expense": {"actual": 1660000}}}

    monkeypatch.setattr(insights, "budget_progress", progress)
    found = budget_prep.spending_check(budget)
    assert found == {"year": 2025, "actual_cents": 1660000, "budgeted_cents": 580000}
    client.force_login(w["board"])
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'data-testid="split-spending-low"' in page


def test_the_budget_table_lists_income_first_and_the_reserve_last(w):
    budget = _owner_budget(w)
    report = ledger.budget_vs_actual(budget)
    grid = budget_grid.lines(report, datetime.date(2026, 11, 30))
    kinds = [(r["line"].kind, bool(r["line"].role)) for r in grid["rows"]]
    assert kinds[:2] == [("income", False), ("income", False)]
    assert kinds[-1] == ("expense", True)
    bal = budget_grid.balance(bv.summary(budget), report["months"], align=grid)
    assert bal["need"] == grid["need"] and bal["started"] == grid["started"]


def test_a_draft_lines_capital_tag_from_before_is_migrated():
    import importlib

    module = importlib.import_module("ledger.migrations.0072_budget_keep_assessment_capital")
    assert module.CAPITAL.search("4600 Capital contributions")
    assert module.CAPITAL.search("Capital contribution (working capital)")
    assert not module.CAPITAL.search("Other income")


def test_the_box_takes_its_row_lock_in_its_own_transaction(w, monkeypatch):
    """0.101.0 review BUG-001: select_for_update outside a transaction is a
    server error in production (no ATOMIC_REQUESTS); the test's own transaction
    hides that, so check the lock runs one atomic block deeper than the caller."""
    from django.db import connection

    from ledger.models import Budget

    budget = _owner_budget(w)
    outside = len(connection.atomic_blocks)
    seen = []
    real = Budget.objects.select_for_update

    def spy(*args, **kwargs):
        seen.append(len(connection.atomic_blocks))
        return real(*args, **kwargs)

    monkeypatch.setattr(Budget.objects, "select_for_update", spy)
    bv.set_keep_current(budget, False, actor=w["board"])
    assert seen and seen[0] > outside


def _capital_move():
    import importlib

    return importlib.import_module("community.migrations.0050_capital_fund_history")


@pytest.mark.django_db
def test_the_capital_fund_move_gets_a_history_row_once():
    """0.102.0 review BUG-001: ledger 0072 moved the capital contribution fund
    to reserve without a history row; community 0050 records it, once."""
    from django.apps import apps

    from community.models import GoverningRule

    move = _capital_move()
    rule, _ = GoverningRule.objects.get_or_create(key=move.KEY, defaults={"value": "operating"})
    GoverningRule.objects.filter(pk=rule.pk).update(value="operating")
    rule.refresh_from_db()
    rule.save()  # a history row naming "operating"
    old = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    GoverningRule.objects.filter(pk=rule.pk).update(
        value="reserve", notes=move.MARK + ": always reserve.", updated_at=old
    )
    before = rule.history.count()

    move.record_reserve_move(apps, None)
    rule.refresh_from_db()
    latest = rule.history.order_by("-history_date", "-history_id").first()
    assert rule.history.count() == before + 1
    assert latest.value == "reserve" and latest.history_type == "~"
    assert latest.history_change_reason == move.REASON
    assert rule.updated_at > old and rule.updated_by is None

    move.record_reserve_move(apps, None)
    assert rule.history.count() == before + 1


@pytest.mark.django_db
def test_a_fund_the_board_chose_itself_is_left_alone():
    from django.apps import apps

    from community.models import GoverningRule

    move = _capital_move()
    rule, _ = GoverningRule.objects.get_or_create(key=move.KEY, defaults={"value": "reserve"})
    GoverningRule.objects.filter(pk=rule.pk).update(value="reserve", notes="Board resolution")
    before = rule.history.count()
    move.record_reserve_move(apps, None)
    assert rule.history.count() == before
