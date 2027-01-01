"""The owner's budget and reserve requests of 0.49.0 (D115): monthly lines
with totals, Balance to Zero (reserve contribution, assessment or special
assessment), drafts editable by the board and the manager, adoption and
restatement by board resolution only (append-only versions), the cash-flow
forecast reading the months, a reserve plan without components, the
board's minimum reserve and the year-end credits through the normal
disbursement approvals, and the accounting setup's expense lines."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from ledger import budget_versions as bv
from ledger import reserve_minimum
from ledger import services as ledger
from ledger.models import (
    Budget,
    BudgetLine,
    BudgetVersion,
    LineRole,
    ReserveExcess,
    ReserveMinimum,
    ReservePlanSettings,
)
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
FY = 2027


@pytest.fixture
def w():
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    owner = make_member(lots=[LotFactory(street_address="2 Bravo Way")])
    snow = ExpenseCategory.objects.create(code="5300", name="Snow removal")
    grounds = ExpenseCategory.objects.create(code="5100", name="Grounds")
    budget = ledger.create_budget(fiscal_year=FY, actor=manager)
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "owner": owner,
        "snow": snow,
        "grounds": grounds,
        "budget": budget,
    }


def _propose(w, income):
    """Owner 2026-12-15: model the draft on the monthly amount that collects
    ``income`` a year (rounded up to the cent); the reserve is the rest."""
    from ledger import budget_prep

    homes = budget_prep.homes()
    bv.set_proposed_amount(w["budget"], -(-income // (homes * 12)), actor=w["manager"])


def _lines(w, income=1200000, grounds=600000, snow=None, propose=True):
    b = w["budget"]
    inc = ledger.add_line(
        b,
        kind="income",
        name="Assessments",
        annual_cents=income,
        income_source="assessments",
        actor=w["manager"],
    )
    g = ledger.add_line(
        b,
        kind="expense",
        name="Grounds",
        annual_cents=grounds,
        category=w["grounds"],
        actor=w["manager"],
    )
    months = snow or [100000, 80000, 50000, 0, 0, 0, 0, 0, 0, 0, 40000, 90000]
    s = ledger.add_line(
        b,
        kind="expense",
        name="Snow removal",
        annual_cents=None,
        month_cents=months,
        category=w["snow"],
        actor=w["manager"],
    )
    if propose:
        _propose(w, income)
        inc.refresh_from_db()
    return inc, g, s


def test_monthly_lines_and_totals(w):
    _inc, g, s = _lines(w)
    assert s.annual_cents == 360000 and s.monthly_cents()[6] == 0  # no snow in July
    assert g.monthly_cents() == [50000] * 12
    odd = ledger.add_line(
        w["budget"],
        kind="expense",
        name="Odd",
        annual_cents=1001,
        category=w["grounds"],
        actor=w["manager"],
    )
    assert odd.monthly_cents() == [83] * 11 + [88]  # remainder in the last month
    assert sum(odd.monthly_cents()) == 1001
    summary = bv.summary(w["budget"])
    assert summary["expense"][0] == 50000 + 100000 + 83
    assert summary["expense_total"] == 600000 + 360000 + 1001
    with pytest.raises(bv.BudgetError):
        bv.clean_amounts(None, [1] * 11)
    with pytest.raises(bv.BudgetError):
        bv.clean_amounts(None, [-1] + [0] * 11)


def test_save_line_by_month_or_spread(w):
    _inc, g, _s = _lines(w)
    bv.save_line(g, month_cents=[10000] * 6 + [90000] * 6, actor=w["manager"])
    g.refresh_from_db()
    assert g.annual_cents == 600000 and g.monthly_cents()[7] == 90000
    bv.save_line(g, annual_cents=120000, actor=w["manager"])
    g.refresh_from_db()
    assert g.month_cents == [] and g.monthly_cents() == [10000] * 12
    assert AuditEvent.objects.filter(action="budget.line_changed").count() == 2


def test_balance_to_zero_surplus_becomes_reserve_contribution(w):
    # Owner 2026-12-15: the amount proposed collects 12,000; expenses 9,600:
    # the 2,400 left over is the reserve contribution, at once.
    _lines(w)
    s = bv.summary(w["budget"])
    assert s["balanced"] and s["reserve_total"] == 240000 and s["net_total"] == 0
    line = BudgetLine.objects.get(role=LineRole.RESERVE_CONTRIBUTION)
    assert line.category_id is None and line.annual_cents == 240000
    with pytest.raises(bv.BudgetError, match="already balances"):
        bv.balance_to_zero(w["budget"], actor=w["manager"])


def test_the_proposed_amount_models_the_draft_with_one_reserve_line(w):
    # Owner 2026-12-15: "Propose assessment amount"; the reserve contribution
    # is the rest, one line; never below what the operating costs need.
    from ledger import budget_prep

    inc, _g, _s = _lines(w)
    homes = budget_prep.homes()
    with pytest.raises(bv.BudgetError, match="at least"):
        bv.set_proposed_amount(w["budget"], 100, actor=w["manager"])
    with pytest.raises(PermissionDenied):
        bv.set_proposed_amount(w["budget"], 60000, actor=w["owner"])
    bv.set_proposed_amount(w["budget"], 60000, actor=w["manager"])
    inc.refresh_from_db()
    assert inc.annual_cents == 60000 * homes * 12
    reserve = BudgetLine.objects.get(role=LineRole.RESERVE_CONTRIBUTION)
    assert reserve.name == "Reserve contribution"
    assert reserve.annual_cents == 60000 * homes * 12 - 960000
    assert bv.summary(w["budget"])["balanced"] and not bv.needs_sync(w["budget"])
    event = AuditEvent.objects.filter(action="budget.assessment_proposed").latest("id")
    assert event.metadata["amount_cents"] == 60000
    # A reserve line typed by hand is folded into the one line.
    ledger.add_line(
        w["budget"],
        kind="expense",
        name="Extra reserve",
        annual_cents=5000,
        role="reserve",
        actor=w["manager"],
    )
    assert bv.needs_sync(w["budget"])
    bv.balance_to_zero(w["budget"], actor=w["manager"])
    assert BudgetLine.objects.filter(role=LineRole.RESERVE_CONTRIBUTION).count() == 1
    assert bv.summary(w["budget"])["balanced"]
    # It is the rest of the assessment: never typed.
    with pytest.raises(bv.BudgetError, match="rest of the assessment"):
        bv.save_line(
            BudgetLine.objects.get(role=LineRole.RESERVE_CONTRIBUTION),
            annual_cents=1,
            actor=w["manager"],
        )
    # Blank goes back to the default: here the need (no amount in effect).
    bv.set_proposed_amount(w["budget"], None, actor=w["manager"])
    assert budget_prep.per_home(w["budget"])["monthly_cents"] == 40000


def test_balance_to_zero_shortfall_follows_the_need(w):
    # Owner 2026-12-15: the amount always covers the operating costs (the
    # need, rounded up); a typed assessment line short of it is raised.
    inc, _g, _s = _lines(w, income=900000, propose=False)
    bv.balance_to_zero(w["budget"], shortfall="assessment", actor=w["manager"])
    inc.refresh_from_db()
    assert inc.annual_cents == 960000 and bv.summary(w["budget"])["net_total"] == 0


def test_balance_to_zero_special_assessment_line(w):
    _lines(w, income=900000, propose=False)
    bv.balance_to_zero(w["budget"], shortfall="special", actor=w["board"])
    line = BudgetLine.objects.get(income_source="special")
    assert line.annual_cents == 60000 and bv.summary(w["budget"])["balanced"]


def test_manager_drafts_but_cannot_adopt_or_restate_owner_cannot_edit(w):
    _lines(w)
    with pytest.raises(PermissionDenied):
        ledger.adopt_budget(w["budget"], actor=w["manager"])
    for fn in (
        lambda: ledger.create_budget(fiscal_year=FY + 1, actor=w["owner"]),
        lambda: bv.balance_to_zero(w["budget"], actor=w["owner"]),
        lambda: bv.save_line(w["budget"].lines.first(), annual_cents=1, actor=w["owner"]),
    ):
        with pytest.raises(PermissionDenied):
            fn()
    bv.ensure_balanced(w["budget"], actor=w["manager"])
    ledger.adopt_budget(w["budget"], actor=w["board"])
    with pytest.raises(PermissionDenied):
        bv.restate(
            w["budget"],
            annual={},
            resolution_ref="R",
            effective_on=datetime.date(FY, 6, 1),
            reason="x",
            actor=w["manager"],
        )


@pytest.mark.usefixtures("fixed_day")
def test_adoption_keeps_version_one_and_locks_lines(w):
    _lines(w)
    bv.ensure_balanced(w["budget"], actor=w["manager"])
    ledger.adopt_budget(w["budget"], actor=w["board"])
    v = BudgetVersion.objects.get()
    assert v.number == 1 and v.kind == "adopted" and v.reserve_cents == 240000
    assert v.income_cents == 1200000 and len(v.lines) == 4
    # FY2027 is next year: the reserve plan keeps this year's figure until
    # FY2027 starts (0.48.0, BUG-013), then the daily sync gives it the budget's.
    assert ReservePlanSettings.get().annual_contribution_cents == 0
    assert bv.reserve_contribution(FY) == 240000
    import time_machine

    with time_machine.travel(datetime.datetime(FY, 1, 2, 12, tzinfo=datetime.UTC), tick=False):
        assert bv.sync_reserve_plan() is True
        assert bv.sync_reserve_plan() is False  # once
    assert ReservePlanSettings.get().annual_contribution_cents == 240000
    line = w["budget"].lines.first()
    line.annual_cents = 1
    with pytest.raises(PermissionError):
        line.save()
    with pytest.raises(bv.BudgetError):
        bv.save_line(line, annual_cents=5, actor=w["board"])
    with pytest.raises(AppendOnlyError):
        BudgetVersion.objects.filter(pk=v.pk).update(reason="x")
    with pytest.raises(AppendOnlyError):
        v.delete()


def test_restatement_keeps_past_months_and_records_a_version(w):
    _inc, g, _s = _lines(w)
    bv.ensure_balanced(w["budget"], actor=w["manager"])
    ledger.adopt_budget(w["budget"], actor=w["board"])
    reserve = w["budget"].lines.get(role=LineRole.RESERVE_CONTRIBUTION)
    # 0.48.0: a restatement must balance too; the reserve contribution is
    # the rest (owner 2026-12-15), so costs it cannot cover are refused.
    with pytest.raises(bv.BudgetError, match="does not cover the operating costs"):
        bv.restate(
            w["budget"],
            annual={g.pk: 99_000_000},
            resolution_ref="Resolution 2027-09",
            effective_on=datetime.date(FY, 7, 15),
            reason="New mowing contract",
            actor=w["board2"],
        )
    g.refresh_from_db()
    assert g.annual_cents == 600000  # nothing kept from the refused restatement
    with pytest.raises(bv.BudgetError, match="resolution"):
        bv.restate(
            w["budget"],
            annual={g.pk: 720000},
            effective_on=datetime.date(FY, 7, 15),
            reason="x",
            actor=w["board"],
        )
    v2 = bv.restate(
        w["budget"],
        annual={g.pk: 720000, reserve.pk: 120000},
        resolution_ref="Resolution 2027-09",
        effective_on=datetime.date(FY, 7, 15),
        reason="New mowing contract",
        actor=w["board2"],
    )
    g.refresh_from_db()
    months = g.monthly_cents()
    assert months[:6] == [50000] * 6  # Jan-Jun as adopted
    assert sum(months[6:]) == 720000 - 300000 and g.annual_cents == 720000
    assert months[6:] == [70000] * 6
    assert v2.number == 2 and v2.kind == "restated" and v2.resolution_ref == "Resolution 2027-09"
    rows = {r["name"]: r for r in bv.compare(BudgetVersion.objects.get(number=1), v2)}
    assert rows["Grounds"]["change"] == 120000 and rows["Snow removal"]["change"] == 0
    assert AuditEvent.objects.get(action="budget.restated").metadata["version"] == 2
    # Less than the months already past is refused.
    with pytest.raises(bv.BudgetError, match="earlier effective date"):
        bv.restate(
            w["budget"],
            annual={g.pk: 100000},
            resolution_ref="R2",
            effective_on=datetime.date(FY, 12, 1),
            reason="x",
            actor=w["board"],
        )
    with pytest.raises(bv.BudgetError, match="fiscal year"):
        bv.restate(
            w["budget"],
            annual={g.pk: 800000, reserve.pk: 40000},
            resolution_ref="R2",
            effective_on=datetime.date(FY + 1, 1, 1),
            reason="x",
            actor=w["board"],
        )


def test_cashflow_reads_the_budget_months(w):
    _lines(w)
    bv.ensure_balanced(w["budget"], actor=w["manager"])
    ledger.adopt_budget(w["budget"], actor=w["board"])
    months = [datetime.date(FY, 1, 1), datetime.date(FY, 7, 1)]
    assert bv.monthly_operating_expense(months) == [150000, 50000]
    from ledger import cashflow

    assert cashflow._operating_out(months, [0, 0]) == [150000, 50000]


def test_budget_pages(client, w):
    _lines(w, propose=False)
    b = w["budget"]
    client.force_login(w["manager"])
    page = client.get(reverse("budget_detail", args=[b.pk])).content.decode()
    assert "Balance to Zero" in page and "Send for board approval" not in page
    r = client.post(reverse("budget_action", args=[b.pk]), {"action": "balance"})
    assert r.status_code == 302 and bv.summary(b)["balanced"]
    # Owner 2026-12-15: "Propose assessment amount" at the top of the workbook.
    page = client.get(reverse("budget_detail", args=[b.pk])).content.decode()
    assert page.index('data-testid="monthly-assessment"') < page.index(
        'data-testid="budget-balance"'
    )
    assert 'data-testid="propose-amount"' in page
    r = client.post(
        reverse("budget_action", args=[b.pk]), {"action": "propose_amount", "amount": "500.00"}
    )
    assert (
        r.status_code == 302
        and b.lines.get(role=LineRole.RESERVE_CONTRIBUTION).annual_cents == 240000
    )
    client.force_login(w["owner"])
    assert (
        client.post(reverse("budget_action", args=[b.pk]), {"action": "balance"}).status_code == 403
    )
    client.force_login(w["board"])
    page = client.get(reverse("budget_detail", args=[b.pk])).content.decode()
    assert "Send for board approval" in page and "Adopt budget" not in page
    b.refresh_from_db()
    ledger.adopt_budget(b, actor=w["board"])
    page = client.get(reverse("budget_detail", args=[b.pk])).content.decode()
    assert "Restate budget" in page
    g = b.lines.get(name="Grounds")
    reserve = b.lines.get(role=LineRole.RESERVE_CONTRIBUTION)
    r = client.post(
        reverse("budget_action", args=[b.pk]),
        {
            "action": "restate",
            f"annual_{g.pk}": "7200",
            f"annual_{reserve.pk}": "1200",  # 0.48.0: still balanced to zero
            "resolution_ref": "R-1",
            "effective_on": f"{FY}-07-01",
            "reason": "mowing",
        },
    )
    assert r.status_code == 302 and BudgetVersion.objects.count() == 2
    assert client.get(reverse("budget_versions", args=[b.pk])).status_code == 200


# --- Reserve -----------------------------------------------------------------------------


def test_reserve_plan_adopts_without_components(w):
    from ledger import reserve_plan

    snap = reserve_plan.adopt(actor=w["board"])
    assert snap.components == []


def test_minimum_is_a_board_decision_with_a_resolution(w):
    with pytest.raises(PermissionDenied):
        reserve_minimum.adopt(amount_cents=100000, resolution_ref="R", actor=w["manager"])
    with pytest.raises(reserve_minimum.ReserveMinimumError, match="resolution"):
        reserve_minimum.adopt(amount_cents=100000, actor=w["board"])
    m = reserve_minimum.adopt(
        amount_cents=100000, resolution_ref="Resolution 2027-04", actor=w["board"]
    )
    assert reserve_minimum.current() == m
    with pytest.raises(AppendOnlyError):
        ReserveMinimum.objects.filter(pk=m.pk).update(amount_cents=1)


def _year_end(w, balance_cents):
    from ledger import reserve_plan

    reserve_plan.save_settings(
        starting_balance_cents=balance_cents,
        balance_as_of=datetime.date(2026, 12, 31),
        annual_contribution_cents=0,
        inflation_bp=300,
        interest_bp=100,
        horizon_years=30,
        actor=w["board"],
    )
    reserve_minimum.adopt(
        amount_cents=100000,
        resolution_ref="Resolution 2026-04",
        effective_on=datetime.date(2026, 1, 1),
        actor=w["board"],
    )
    return reserve_minimum.find_year_end(datetime.date(2027, 1, 5))


def test_year_end_reserve_above_the_target_is_never_credited(w):
    # 0.109.0 (D-NOVEMBER, owner 2026-12-14): "there is never a dispersement to
    # the HO from Reserve, it's locked to the community."
    assert _year_end(w, 125000) is None
    assert ReserveExcess.objects.count() == 0
    from core.my_items import items_for

    assert not any("reserve above the minimum" in i.title for i in items_for(w["board2"]))


def test_a_recorded_reserve_excess_cannot_be_proposed(w):
    _year_end(w, 125000)
    excess = ReserveExcess.objects.create(
        fiscal_year=2026,
        year_end=datetime.date(2026, 12, 31),
        balance_cents=125000,
        minimum_cents=100000,
        excess_cents=25000,
        minimum=ReserveMinimum.objects.first(),
        source="typed",
    )
    with pytest.raises(reserve_minimum.ReserveMinimumError, match="no longer credited"):
        reserve_minimum.propose(excess, actor=w["manager"])
    assert reserve_minimum.waiting() == [excess]  # shown nowhere: board_items is empty
    assert reserve_minimum.board_items(w["board"]) == []


def test_reserve_page_and_overview_show_the_minimum(client, w):
    from core import features

    features.set_feature("reserves", True, actor=SYSTEM)
    _year_end(w, 125000)
    client.force_login(w["board"])
    page = client.get(reverse("reserve_plan")).content.decode()
    assert "Reserve target" in page and "at the target" in page
    assert 'data-testid="operating-minimum"' in page
    page = client.get(reverse("finance_overview")).content.decode()
    assert "Reserve against its target" in page
    client.force_login(w["owner"])
    r = client.post(
        reverse("reserve_minimum_action"), {"action": "adopt", "amount": "1", "resolution_ref": "x"}
    )
    assert r.status_code in (403, 404)


# --- Accounting setup: expense lines (D115) ----------------------------------------------


def test_accounting_setup_creates_and_edits_expense_lines(client, w):
    client.force_login(w["board"])
    r = client.post(reverse("accounting_lines"), {"code": "5400", "name": "Pond care"})
    assert r.status_code == 302
    cat = ExpenseCategory.objects.get(code="5400")
    client.post(reverse("accounting_lines"), {"category": cat.pk, "name": "Pond and fountain"})
    cat.refresh_from_db()
    assert cat.name == "Pond and fountain" and not cat.active
    # One list: the budget page shows it too.
    client.post(
        reverse("accounting_lines"), {"category": cat.pk, "name": "Pond care", "active": "1"}
    )
    page = client.get(reverse("budget_detail", args=[w["budget"].pk])).content.decode()
    assert "Pond care" in page  # the budget's line form lists it
    # 0.54.0: the one Chart of accounts replaces the read-only list.
    assert reverse("chart_of_accounts") in client.get(reverse("budgets")).content.decode()
    assert client.get(reverse("accounting_lines"))["Location"] == reverse("chart_of_accounts")
    client.force_login(w["manager"])
    assert (
        client.post(reverse("accounting_lines"), {"code": "5500", "name": "x"}).status_code == 403
    )
    client.force_login(w["owner"])
    assert client.get(reverse("accounting_lines")).status_code == 403


def test_today_helper(w):
    assert bv.today() == timezone.localdate()
    assert Budget.objects.count() == 1


def test_budgets_page_has_a_tile_per_year(client, w):
    """Owner, 0.49.0: the current and next year's budgets apart, each with its
    status, totals, assessment per home and its own actions; older years
    folded; Start next year only into an empty slot."""
    from ledger.books.periods import fiscal_year_of

    cur = fiscal_year_of(timezone.localdate())
    w["budget"].lines.all().delete()  # the fixture's draft (FY2027) is not this test's
    Budget.objects.filter(pk=w["budget"].pk).update(fiscal_year=cur + 1)
    w["budget"].refresh_from_db()
    _lines(w)  # next year's draft
    this = ledger.create_budget(fiscal_year=cur, actor=w["board"])
    ledger.add_line(
        this,
        kind="income",
        name="Assessments",
        annual_cents=100,
        income_source="assessments",
        actor=w["board"],
    )
    bv.ensure_balanced(this, actor=w["board"])
    ledger.adopt_budget(this, actor=w["board"])
    ledger.create_budget(fiscal_year=cur - 3, actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("budgets")).content.decode()
    assert f"Current year \N{EN DASH} FY{cur}" in page and "Adopted" in page
    assert f"Next year \N{EN DASH} FY{cur + 1}" in page and "Draft" in page
    assert 'data-testid="past-budgets"' in page and "Other year" in page
    assert "Expense categories" not in page and "per home a month" in page
    assert "Open and edit the draft" in page and ">Restate<" in page
    assert ">Send for board approval<" in page
    assert "Start next year" not in page  # the next-year slot is taken
    client.force_login(w["manager"])
    page = client.get(reverse("budgets")).content.decode()
    assert "Open and edit the draft" in page and ">Adopt<" not in page


def test_owner_accounts_show_the_balance_not_a_word(client, w):
    from community.models import Lot

    lot = Lot.objects.unscoped("t").get(street_address="2 Bravo Way")
    client.force_login(w["board"])
    page = client.get(reverse("ledger_home")).content.decode()
    assert "Paid up" not in page and "$0.00" in page
    ledger.post_credit(lot=lot, amount_cents=4000, description="Refund due", actor=w["board"])
    assert "$40.00 credit" in client.get(reverse("ledger_home")).content.decode()
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert "$40.00 credit" in page and "Paid up" not in page


def test_budget_tiles_share_one_structure(client, w):
    """Owner, 2026-11-29: every tile has a title row, a body and an action row;
    the draft's buttons run edit, approval, compare; an empty tile has the
    empty-state block."""
    import re

    from ledger.books.periods import fiscal_year_of

    cur = fiscal_year_of(timezone.localdate())
    w["budget"].lines.all().delete()
    Budget.objects.filter(pk=w["budget"].pk).update(fiscal_year=cur + 1)
    w["budget"].refresh_from_db()
    _lines(w)  # next year's draft; the current year has no budget
    client.force_login(w["board"])
    page = client.get(reverse("budgets")).content.decode()
    tiles = page.split('data-testid="budget-tile"')[1:]
    assert len(tiles) == 2
    assert all('data-testid="budget-actions"' in t and "bt-title" in t for t in tiles)
    empty, draft = tiles
    assert 'data-testid="budget-empty"' in empty and "No budget for FY" in empty
    assert "Start an empty" in empty or "Start FY" in empty
    assert 'data-testid="budget-empty"' not in draft
    actions = draft.split('data-testid="budget-actions"')[1]
    order = [
        actions.index(x) for x in ("Open and edit the draft", "Send for board approval", "Compare")
    ]
    assert order == sorted(order)
    assert re.search(r'class="btn"[^>]*>Open and edit the draft', actions)
    assert 'class="secondary">Send for board approval' in actions
