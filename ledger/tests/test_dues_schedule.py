"""The monthly assessment per home, effective-dated (D149; owner decision
2026-11-30, finance review M1 and P8).

Adopting a budget schedules its per-home amount from the budget's first
month, citing the adoption resolution; posting, Upcoming charges, autopay,
statements and the resale certificate read the amount in effect for the
month; the board sees and cancels a scheduled change before it starts (one
board member, the rule-change pattern; a new append-only row); a typed
change on Community settings starts next month unless the board picks this
month; a restatement that changes the need schedules from its effective
month; Upcoming charges include special assessment and payment plan
installments; the existing single amount is carried over on upgrade."""

from __future__ import annotations

import datetime
import importlib

import pytest
import time_machine
from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import CommunityProfile, GoverningRule, Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from governance.models import Resolution
from ledger import budget_prep, dues, payment_plans
from ledger import budget_versions as bv
from ledger import services as ledger
from ledger import special_assessments as sa_service
from ledger.models import (
    AssessmentRate,
    AssessmentRateCancel,
    EntryKind,
    LedgerEntry,
    RateSource,
)
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 11, 30, 15, tzinfo=datetime.UTC)
CITE = "Declaration §8.1 (test)"
D = datetime.timedelta


@pytest.fixture
def clock():
    with time_machine.travel(NOW, tick=False) as traveller:
        yield traveller


@pytest.fixture
def w(clock):
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in (1, 2, 3)]
    owners = [make_member(lots=[lot]) for lot in lots]
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    community.set_rule(key="dues.monthly_cents", value="4500", citation=CITE, actor=SYSTEM)
    return {"lots": lots, "owners": owners, "board": board, "board2": board2, "manager": manager}


def _budget(w, year=2027, grounds=600000):
    cat = ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Grounds"})[0]
    budget = ledger.create_budget(fiscal_year=year, actor=w["manager"])
    income = ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=grounds * 2,
        income_source="assessments",
        actor=w["manager"],
    )
    line = ledger.add_line(
        budget,
        kind="expense",
        name="Grounds",
        annual_cents=grounds,
        category=cat,
        actor=w["manager"],
    )
    # Owner 2026-12-15: the draft is modeled on a proposed monthly amount, the
    # reserve contribution the rest: here what the typed lines collect
    # ($12,000 over 3 homes and 12 months, rounded up to the cent).
    bv.set_proposed_amount(budget, -(-grounds * 2 // 36), actor=w["manager"])
    bv.ensure_balanced(budget, actor=w["manager"])
    income.refresh_from_db()
    return budget, income, line


def _resolution(w, number="2026-12"):
    return Resolution.objects.create(
        number=number,
        kind="resolution",
        title="Adopt the FY2027 budget",
        text="Resolved, that the board adopts the FY2027 budget.",
        adopted_on=datetime.date(2026, 11, 30),
        recorded_by=w["board"],
    )


def _assessments(period):
    with system_access("t"):
        return sorted(
            LedgerEntry.objects.filter(kind=EntryKind.ASSESSMENT, period=period).values_list(
                "amount_cents", flat=True
            )
        )


# --- Adoption ----------------------------------------------------------------------------


def test_adoption_schedules_the_per_home_amount_from_january_with_the_resolution(w):
    budget, _income, _line = _budget(w)
    expected = budget_prep.per_home(budget)["monthly_cents"]
    assert expected != 4500
    assert dues.preview_for_budget(budget)["month"] == datetime.date(2027, 1, 1)
    ledger.adopt_budget(budget, actor=w["board"], resolution=_resolution(w))
    rate = AssessmentRate.objects.get(budget=budget)
    assert rate.source == RateSource.BUDGET
    assert rate.effective_month == datetime.date(2027, 1, 1)
    assert rate.amount_cents == expected
    assert rate.citation == "Budget FY2027, resolution 2026-12"
    assert dues.amount_for(2026, 12) == 4500
    assert dues.amount_with_citation(2027, 1) == (expected, "Budget FY2027, resolution 2026-12")
    event = AuditEvent.objects.get(action="ledger.assessment_scheduled", metadata__source="budget")
    assert event.metadata["amount_cents"] == expected and event.metadata["source"] == "budget"
    # The board sees it as the next change.
    assert dues.next_change()["amount_cents"] == expected


def test_adoption_through_the_board_agenda_cites_the_resolution(w):
    from governance import agenda_sources

    budget, _income, _line = _budget(w)
    agenda_sources._adopt_budget(budget, _resolution(w, "2026-14"), w["board"], None)
    rate = AssessmentRate.objects.get(budget=budget)
    assert rate.citation == "Budget FY2027, resolution 2026-14"


def test_december_posts_the_old_amount_and_january_the_new(w, clock):
    budget, _income, _line = _budget(w)
    ledger.adopt_budget(budget, actor=w["board"])
    new = AssessmentRate.objects.get(budget=budget).amount_cents
    ledger.post_monthly_assessments(year=2026, month=12, actor=w["board"])
    ledger.post_monthly_assessments(year=2027, month=1, actor=w["board"])
    assert _assessments("2026-12") == [4500] * 3
    assert _assessments("2027-01") == [new] * 3


def test_a_budget_adopted_after_its_first_month_starts_next_month(w):
    budget, _income, _line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    rate = AssessmentRate.objects.get(budget=budget)
    assert rate.effective_month == datetime.date(2026, 12, 1)
    assert dues.amount_for(2026, 11) == 4500


def test_adopting_a_budget_with_the_same_amount_is_no_change(w):
    budget, _income, _line = _budget(w)
    same = budget_prep.per_home(budget)["monthly_cents"]
    community.set_rule(key="dues.monthly_cents", value=str(same), citation=CITE, actor=SYSTEM)
    ledger.adopt_budget(budget, actor=w["board"])
    # On the schedule for the year's first month (#715), and no change to tell anyone.
    assert AssessmentRate.objects.get(budget=budget).amount_cents == same
    assert dues.next_change() is None


def test_budget_page_says_what_adoption_schedules_and_what_it_scheduled(client, w):
    budget, _income, _line = _budget(w)
    client.force_login(w["board"])
    url = reverse("budget_detail", args=[budget.pk])
    page = client.get(url).content.decode()
    assert 'data-testid="dues-preview-budget"' in page and "January 2027" in page
    ledger.adopt_budget(budget, actor=w["board"], resolution=_resolution(w))
    page = client.get(url).content.decode()
    assert 'data-testid="dues-scheduled-budget"' in page
    assert "resolution 2026-12" in page


def test_the_adopted_notice_names_the_new_amount_and_its_month(w):
    budget, _income, _line = _budget(w)
    ledger.adopt_budget(budget, actor=w["board"])
    new = AssessmentRate.objects.get(budget=budget).amount_cents
    values = ledger.budget_notice_values(budget, "adopted")["values"]
    assert values["monthly_amount"].startswith(f"${new // 100:,}.{new % 100:02d} from January 2027")


# --- Cancel and typed changes (owner 2026-12-15: only by adopting or restating a budget) ----


def test_a_scheduled_budget_amount_is_never_cancelled_on_its_own(w):
    budget, _income, _line = _budget(w)
    ledger.adopt_budget(budget, actor=w["board"])
    rate = AssessmentRate.objects.get(budget=budget)
    for who in ("manager", "owner"):
        actor = w["manager"] if who == "manager" else w["owners"][0]
        with pytest.raises(PermissionDenied):
            dues.cancel(rate, reason="no", actor=actor)
    with pytest.raises(dues.DuesError, match="Restate budget"):
        dues.cancel(rate, reason="Board decision", resolution_ref="2026-15", actor=w["board2"])
    assert not AssessmentRateCancel.objects.exists()
    assert dues.amount_for(2027, 1) == rate.amount_cents


def test_the_board_cancels_a_held_change_before_it_starts(w):
    rate = _held_rate(w)
    with pytest.raises(dues.DuesError):
        dues.cancel(rate, reason="  ", actor=w["board2"])
    dues.cancel(rate, reason="The board keeps $45.00", actor=w["board2"])
    assert dues.held() == [] and dues.amount_for(2027, 1) == 4500
    assert AuditEvent.objects.filter(action="ledger.assessment_schedule_cancelled").exists()
    with pytest.raises(dues.DuesError):
        dues.cancel(rate, reason="again", actor=w["board"])
    # Append-only: the cancellation is a new row; nothing is edited.
    with pytest.raises(AppendOnlyError):
        rate.save()
    with pytest.raises(AppendOnlyError):
        AssessmentRateCancel.objects.get(rate=rate).delete()


def test_a_held_change_that_has_started_cannot_be_cancelled(w, clock):
    rate = _held_rate(w)
    clock.move_to(datetime.datetime(2027, 1, 3, 15, tzinfo=datetime.UTC))
    with pytest.raises(dues.DuesError):
        dues.cancel(rate, reason="too late", actor=w["board"])


def test_community_settings_shows_the_schedule_and_points_to_restating(client, w):
    budget, _income, _line = _budget(w)
    ledger.adopt_budget(budget, actor=w["board"], resolution=_resolution(w))
    current = ledger.create_budget(fiscal_year=2026, actor=w["manager"])
    from ledger.models import Budget

    Budget.objects.filter(pk=current.pk).update(status="adopted")
    client.force_login(w["board"])
    page = client.get(reverse("community_settings")).content.decode()
    assert 'data-testid="dues-scheduled"' in page
    assert "a month from January 2027" in page and "resolution 2026-12" in page
    assert 'data-testid="dues-restate-link"' in page
    assert reverse("budget_detail", args=[current.pk]) + "#restate" in page
    assert "Restate the FY2026 budget" in page
    # No form changes the amount or cancels the budget's change here.
    assert 'value="dues.monthly_cents"' not in page
    rate = AssessmentRate.objects.get(budget=budget)
    assert reverse("dues_schedule_cancel", args=[rate.pk]) not in page


def test_owners_and_the_manager_cannot_cancel(client, w):
    rate = _held_rate(w)
    url = reverse("dues_schedule_cancel", args=[rate.pk])
    for user in (w["owners"][0], w["manager"]):
        client.force_login(user)
        assert client.post(url, {"reason": "x"}).status_code == 403
    assert not AssessmentRateCancel.objects.exists()
    client.force_login(w["board"])
    missing = reverse("dues_schedule_cancel", args=[rate.pk + 999])
    assert client.post(missing, {"reason": "x"}).status_code == 404


def test_a_typed_change_is_refused_once_an_amount_is_set(client, w):
    client.force_login(w["board"])
    for extra in ({}, {"resolution_ref": "2026-11"}, {"starts": "this"}):
        client.post(
            reverse("community_rule_save"),
            {"key": "dues.monthly_cents", "value": "50.00", "citation": "Minutes", **extra},
        )
    assert dues.amount_for(2026, 11) == 4500 and dues.amount_for(2026, 12) == 4500
    assert not AssessmentRate.objects.filter(amount_cents=5000).exists()
    with pytest.raises(dues.DuesError, match="Restate budget"):
        dues.schedule_from_rule(
            amount_cents=5000, citation=CITE, resolution=_resolution(w), actor=w["board"]
        )
    with pytest.raises(PermissionDenied):
        dues.schedule_from_rule(amount_cents=5000, citation=CITE, actor=w["manager"])


def test_a_month_gone_by_is_refused(w):
    with pytest.raises(dues.DuesError):
        dues.schedule_from_rule(
            amount_cents=4500,
            citation=CITE,
            effective_month=datetime.date(2026, 10, 1),
            actor=w["board"],
        )


# --- Restatement ----------------------------------------------------------------------------


@pytest.fixture
def june(clock):
    clock.move_to(datetime.datetime(2026, 6, 10, 15, tzinfo=datetime.UTC))


def test_a_restatement_that_raises_the_costs_keeps_the_amount(june, w):
    # Owner 2026-12-15: the amount changes only when the board names it; the
    # reserve contribution, the rest, takes up the higher costs.
    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    base = dues.amount_for(2026, 7)
    reserve = next(x for x in bv.lines_of(budget) if bv.is_rest_line(x))
    bv.restate(
        budget,
        annual={line.pk: line.annual_cents + 72000},
        resolution_ref="Resolution 2026-07",
        effective_on=datetime.date(2026, 7, 15),
        reason="New mowing contract",
        actor=w["board"],
    )
    assert not AssessmentRate.objects.filter(source=RateSource.RESTATED).exists()
    assert dues.amount_for(2026, 7) == base
    assert bv.summary(budget)["balanced"]
    before = reserve.monthly_cents()
    reserve.refresh_from_db()
    assert reserve.monthly_cents()[:6] == before[:6]  # months before keep theirs
    assert reserve.annual_cents == sum(before) - 72000


def test_a_restatement_that_names_an_amount_schedules_it_from_its_month(june, w):
    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    base = dues.amount_for(2026, 7)
    bv.restate(
        budget,
        annual={line.pk: line.annual_cents + 72000},
        monthly_cents=base + 4000,
        resolution_ref="Resolution 2026-07",
        effective_on=datetime.date(2026, 7, 15),
        reason="New mowing contract",
        actor=w["board"],
    )
    rate = AssessmentRate.objects.filter(source=RateSource.RESTATED).get()
    assert rate.effective_month == datetime.date(2026, 7, 1)
    assert rate.amount_cents == base + 4000
    assert rate.citation == "Budget FY2026, Resolution 2026-07"
    assert dues.amount_for(2026, 6) == 4500  # June unchanged
    assert dues.amount_for(2026, 7) == base + 4000
    assert bv.summary(budget)["balanced"]


def test_a_restatement_that_keeps_the_need_schedules_nothing(june, w):
    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    reserve = budget.lines.get(role="reserve")
    before = AssessmentRate.objects.count()
    bv.restate(
        budget,
        annual={line.pk: line.annual_cents + 12000, reserve.pk: reserve.annual_cents - 12000},
        resolution_ref="Resolution 2026-08",
        effective_on=datetime.date(2026, 7, 1),
        reason="Moved money",
        actor=w["board"],
    )
    assert AssessmentRate.objects.count() == before


# --- Upcoming charges -----------------------------------------------------------------------


def test_upcoming_charges_use_each_months_amount(w):
    budget, _income, _line = _budget(w)
    ledger.adopt_budget(budget, actor=w["board"])
    new = AssessmentRate.objects.get(budget=budget).amount_cents
    rows = ledger.upcoming_charges(0, lot_id=w["lots"][0].pk)
    assert [(r.due_on, r.amount_cents) for r in rows] == [
        (datetime.date(2026, 12, 1), 4500),
        (datetime.date(2027, 1, 1), new),
        (datetime.date(2027, 2, 1), new),
    ]


def test_upcoming_charges_include_special_and_plan_installments(client, w):
    today = datetime.date(2026, 11, 30)
    sa_service.levy(
        title="Pond dredging",
        purpose="Dredge the pond",
        total_cents=30000,
        due_dates=[datetime.date(2026, 12, 30), datetime.date(2027, 6, 30)],
        resolution_ref="Resolution 2026-20",
        actor=w["board"],
    )
    lot = w["lots"][0]
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=30000,
        description="Arrears",
        posted_on=today - D(days=90),
        actor=SYSTEM,  # free-form charges only by the system or a charge-back (D146)
    )
    case = ledger.open_case(lot=lot, actor=w["board"])
    plan = payment_plans.prepare(
        case,
        installments=[(today + D(days=5), 10000), (today + D(days=35), 20000)],
        start_on=today,
        actor=w["manager"],
    )
    payment_plans.approve(plan, actor=w["board"])
    rows = ledger.upcoming_charges(30000, lot_id=lot.pk, installments=True)
    kinds = [(r.due_on, r.kind, r.amount_cents) for r in rows]
    assert (datetime.date(2026, 12, 30), "special", 5000) in kinds
    assert (datetime.date(2026, 12, 5), "plan", 10000) in kinds
    assert (datetime.date(2027, 1, 4), "plan", 20000) in kinds
    # The June installment is beyond the three months of dues, and listed
    # all the same (owner 2026-12-07, B082: a levy shows in full).
    assert (datetime.date(2027, 6, 30), "special", 5000) in kinds
    assert [r.due_on for r in rows] == sorted(r.due_on for r in rows)
    # Statements and letters keep dues only (the default).
    assert {r.kind for r in ledger.upcoming_charges(0, lot_id=lot.pk)} == {"dues"}
    # The owner's My account lists them; another owner's home shows none of it.
    client.force_login(w["owners"][0])
    page = client.get(reverse("my_account")).content.decode()
    assert "Pond dredging" in page and "Payment plan installment 1 of 2" in page
    client.force_login(w["owners"][1])
    page = client.get(reverse("my_account")).content.decode()
    assert "Payment plan installment" not in page


def test_credit_covers_installments_in_date_order(w):
    sa_service.levy(
        title="Pond dredging",
        purpose="Dredge the pond",
        total_cents=15000,
        due_dates=[datetime.date(2026, 12, 15)],
        resolution_ref="Resolution 2026-20",
        actor=w["board"],
    )
    rows = ledger.upcoming_charges(-9600, lot_id=w["lots"][0].pk, installments=True)
    assert [(r.kind, r.covered_by_credit) for r in rows[:3]] == [
        ("dues", True),
        ("special", True),
        ("dues", False),
    ]


# --- Autopay, resale certificate, help ---------------------------------------------------------


def test_autopay_amounts_use_the_scheduled_amount(w):
    from payments import autopay

    budget, _income, _line = _budget(w)
    ledger.adopt_budget(budget, actor=w["board"])
    new = AssessmentRate.objects.get(budget=budget).amount_cents
    assert autopay._monthly_cents() == 4500
    assert autopay._monthly_cents("2027-01") == new
    # Twelve months from this month: November and December at the old amount.
    assert autopay.yearly_cents() == 2 * 4500 + 10 * new
    assert autopay.yearly_cents("2027-01") == 12 * new
    text = autopay.authorization_text("monthly", None, "us_bank_account")
    assert "from January 2027" in text


def test_owner_help_names_the_scheduled_change(w):
    from community.help import _paying

    budget, _income, _line = _budget(w)
    ledger.adopt_budget(budget, actor=w["board"], resolution=_resolution(w))
    words = " ".join(p for s in _paying() for p in s.paras)
    assert "$45.00 a month" in words and "From January 2027" in words


# --- Upgrade --------------------------------------------------------------------------------


def test_the_migration_carries_todays_amount(clock):
    GoverningRule.objects.create(key="dues.monthly_cents", value="4500", citation=CITE)
    migration = importlib.import_module("ledger.migrations.0048_dues_assessment_rates")
    migration.carry_today(apps, None)
    rate = AssessmentRate.objects.get()
    assert (rate.amount_cents, rate.source, rate.citation) == (4500, "carried", CITE)
    assert rate.effective_month == datetime.date(2000, 1, 1)
    assert dues.amount_for(2026, 11) == 4500
    # A change scheduled afterwards starts next month; this month keeps today's amount.
    community.set_rule(
        key="dues.monthly_cents",
        value="5000",
        citation=CITE,
        actor=SYSTEM,
        effective_month=dues.default_effective(),
    )
    assert dues.amount_for(2026, 11) == 4500 and dues.amount_for(2026, 12) == 5000


def test_without_any_amount_the_first_typed_one_starts_this_month(clock):
    assert dues.default_effective() == datetime.date(2026, 11, 1)
    assert dues.current_amount() is None


# --- The Declaration's cap on the yearly increase (financial controls, 0.55.0) ----------


def _cap(bp: str):
    community.set_rule(
        key="assessment.max_increase_bp", value=bp, citation="Declaration §8.4 (test)", actor=SYSTEM
    )


def test_a_typed_change_above_the_cap_is_refused_and_audited(w):
    from community.services import CommunityError

    _cap("1000")  # 10% a year
    month = datetime.date(2027, 1, 1)
    with pytest.raises(CommunityError, match="above the 10% a year"):
        community.set_rule(
            key="dues.monthly_cents",
            value="5000",  # $45.00 -> $50.00 is 11%
            citation=CITE,
            actor=SYSTEM,
            effective_month=month,
        )
    assert dues.amount_for(2027, 1) == 4500
    assert GoverningRule.objects.get(key="dues.monthly_cents").value == "4500"
    assert not AssessmentRate.objects.filter(source=RateSource.RULE, amount_cents=5000).exists()
    # Within the cap it is scheduled as before.
    community.set_rule(
        key="dues.monthly_cents",
        value="4950",
        citation=CITE,
        actor=SYSTEM,
        effective_month=month,
    )
    assert dues.amount_for(2027, 1) == 4950


def test_a_refused_typed_increase_names_the_cap_in_the_audit(w):
    from ledger.dues import DuesError

    _cap("500")
    with pytest.raises(DuesError):
        dues.schedule_from_rule(
            amount_cents=6000,
            citation=CITE,
            effective_month=datetime.date(2027, 1, 1),
            actor=SYSTEM,
        )
    event = AuditEvent.objects.filter(action="ledger.assessment_increase_over_cap_refused").get()
    assert event.outcome == "denied"
    assert event.metadata["old_cents"] == 4500 and event.metadata["amount_cents"] == 6000
    assert event.metadata["cap_bp"] == 500 and event.metadata["source"] == RateSource.RULE


def test_a_restatement_above_the_cap_restates_nothing(june, w):
    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    _cap("500")  # 5%: the $40 rise below is more
    versions_before = budget.versions.count() if hasattr(budget, "versions") else None
    with pytest.raises(bv.BudgetError, match="above the 5% a year"):
        bv.restate(
            budget,
            annual={line.pk: line.annual_cents + 72000},
            monthly_cents=dues.amount_for(2026, 7) + 4000,
            resolution_ref="Resolution 2026-07",
            effective_on=datetime.date(2026, 7, 15),
            reason="New mowing contract",
            actor=w["board"],
        )
    assert not AssessmentRate.objects.filter(source=RateSource.RESTATED).exists()
    if versions_before is not None:
        assert budget.versions.count() == versions_before


def test_the_budget_cap_compares_with_the_amount_scheduled_for_its_first_month(w):
    from ledger import dues_cap

    community.set_rule(
        key="dues.monthly_cents",
        value="4700",
        citation=CITE,
        actor=SYSTEM,
        effective_month=datetime.date(2027, 1, 1),
    )
    budget, _income, _line = _budget(w)
    # Measured from the lowest amount of the twelve months before its first
    # month (BUG-002, 0.55.0 full check): $45.00, not the scheduled $47.00.
    assert dues_cap.budget_check(budget).old_cents == 4500
    # And against the amount adoption schedules, rounded to the step (BUG-003).
    assert dues_cap.budget_check(budget).new_cents == dues.budget_amount(budget)


def test_stacked_typed_increases_count_together_against_the_yearly_cap(w):
    # BUG-002 (0.55.0 full check): 45 -> 49.50 -> 54.45 each passed a 10% cap.
    from ledger.dues import DuesError

    _cap("1000")
    dues.schedule_from_rule(
        amount_cents=4950,
        citation=CITE,
        effective_month=datetime.date(2027, 1, 1),
        actor=SYSTEM,
    )
    with pytest.raises(DuesError, match="above the 10% a year"):
        dues.schedule_from_rule(
            amount_cents=5445,
            citation=CITE,
            effective_month=datetime.date(2027, 2, 1),
            actor=SYSTEM,
        )
    with pytest.raises(DuesError, match="above the 10% a year"):
        dues.schedule_from_rule(
            amount_cents=5445,
            citation=CITE,
            effective_month=datetime.date(2027, 1, 1),
            actor=SYSTEM,
        )
    # A year after the last change the next one is measured from it again.
    dues.schedule_from_rule(
        amount_cents=5445,
        citation=CITE,
        effective_month=datetime.date(2028, 1, 1),
        actor=SYSTEM,
    )


def _approving_vote(w, title):
    from governance.models import Ballot, Vote, VoteOption

    vote = Vote.objects.create(
        title=title,
        status="closed",
        created_by=w["board"],
        kind="formal",
        quorum_percent=50,
        pass_percent=50,
        eligible_lots=len(w["lots"]),
    )
    yes = VoteOption.objects.create(vote=vote, label="Yes", position=0)
    VoteOption.objects.create(vote=vote, label="No", position=1)
    for user, lot in zip(w["owners"], w["lots"], strict=True):
        Ballot.objects.create(vote=vote, option=yes, person=user.person, lot=lot, cast_by=user)
    return vote


def test_a_restatement_above_the_cap_goes_ahead_with_the_owners_vote(june, w):
    # Owner 2026-11-30: a restated budget over the cap may go to an owners'
    # vote, as an adopted budget may.
    import re

    from ledger.models_controls import AssessmentIncreaseApproval

    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    _cap("500")
    kwargs = {
        "annual": {line.pk: line.annual_cents + 72000},
        "monthly_cents": dues.amount_for(2026, 7) + 4000,
        "resolution_ref": "Resolution 2026-07",
        "effective_on": datetime.date(2026, 7, 15),
        "reason": "New mowing contract",
        "actor": w["board"],
    }
    with pytest.raises(bv.BudgetError) as refused:
        bv.restate(budget, **kwargs)
    new_amount = re.search(r"to (\$[\d,.]+)", str(refused.value)).group(1)
    wrong = _approving_vote(w, "Raise the monthly assessment to $1.00")
    with pytest.raises(bv.BudgetError, match="names the new monthly"):
        bv.restate(budget, increase_vote=wrong, **kwargs)
    vote = _approving_vote(w, f"Raise the monthly assessment to {new_amount}")
    bv.restate(budget, increase_vote=vote, **kwargs)
    assert AssessmentRate.objects.filter(source=RateSource.RESTATED).exists()
    approval = AssessmentIncreaseApproval.objects.get(budget=budget, vote=vote)
    assert approval.recorded_by == w["board"]
    assert AuditEvent.objects.filter(action="budget.increase_vote_linked").exists()


# --- Only by adopting or restating a budget (owner 2026-12-15) ------------------------------


def test_the_same_amount_needs_no_restatement(w):
    # Fixing a citation on Community settings changes nothing owners pay.
    dues.schedule_from_rule(amount_cents=4500, citation="Declaration § 8.1", actor=w["board"])
    assert dues.amount_for(2026, 12) == 4500


def test_a_restatement_sets_the_monthly_amount_and_rebalances(june, w):
    budget, income, _line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    before = dues.amount_for(2026, 7)
    bv.restate(
        budget,
        annual={},
        monthly_cents=before + 1000,
        resolution=_resolution(w, "2026-30"),
        effective_on=datetime.date(2026, 7, 1),
        reason="Raise the reserve contribution",
        actor=w["board"],
    )
    rate = AssessmentRate.objects.get(source=RateSource.RESTATED)
    assert (rate.amount_cents, rate.effective_month) == (before + 1000, datetime.date(2026, 7, 1))
    assert rate.resolution.number == "2026-30"
    assert dues.amount_for(2026, 6) == 4500 and dues.amount_for(2026, 7) == before + 1000
    assert bv.summary(budget)["balanced"]
    income.refresh_from_db()
    months = income.monthly_cents()
    assert months[6:] == [(before + 1000) * 3] * 6
    reserve = next(x for x in bv.lines_of(budget) if bv.is_rest_line(x))
    assert reserve.monthly_cents()[6] - reserve.monthly_cents()[5] >= 1000 * 3 - 1


def test_a_restated_amount_below_the_costs_is_refused(june, w):
    budget, _income, _line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    with pytest.raises(bv.BudgetError, match="does not cover the operating costs"):
        bv.restate(
            budget,
            annual={},
            monthly_cents=100,
            resolution_ref="2026-31",
            effective_on=datetime.date(2026, 7, 1),
            reason="Too low",
            actor=w["board"],
        )
    assert not AssessmentRate.objects.filter(source=RateSource.RESTATED).exists()


def test_restate_budget_on_the_page_takes_the_monthly_amount(client, june, w):
    budget, _income, _line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    before = dues.amount_for(2026, 7)
    client.force_login(w["board"])
    page = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'data-testid="restate-monthly"' in page
    client.post(
        reverse("budget_action", args=[budget.pk]),
        {
            "action": "restate",
            "monthly_amount": f"{(before + 500) / 100:.2f}",
            "resolution_ref": "2026-32",
            "effective_on": "2026-07-01",
            "reason": "Board resolution",
        },
    )
    assert dues.amount_for(2026, 7) == before + 500


def _held_rate(w, cents=800):
    """A change typed before 0.115 without a resolution, held by migration
    ledger 0077 (owner 2026-12-15)."""
    from ledger.models import AssessmentRateHold

    rate = AssessmentRate.objects.create(
        amount_cents=cents,
        effective_month=datetime.date(2027, 1, 1),
        source=RateSource.RULE,
        citation="Typed on Community settings",
        created_by=w["board"],
    )
    AssessmentRateHold.objects.create(rate=rate)
    return rate


def test_a_held_change_never_applies(w):
    rate = _held_rate(w)
    assert dues.amount_for(2027, 1) == 4500
    assert [h["rate"] for h in dues.held()] == [rate]
    assert dues.scheduled() == []


def test_a_held_change_can_be_cancelled_and_shows_on_both_pages(client, w):
    rate = _held_rate(w)
    budget, _income, _line = _budget(w)
    client.force_login(w["board"])
    for url in (reverse("community_settings"), reverse("budget_detail", args=[budget.pk])):
        page = client.get(url).content.decode()
        assert 'data-testid="dues-held"' in page and "Held: $8.00 a month" in page
    client.post(
        reverse("dues_schedule_cancel", args=[rate.pk]),
        {"reason": "The board keeps $45.00", "budget": budget.pk},
    )
    assert AssessmentRateCancel.objects.filter(rate=rate).exists()
    assert dues.amount_for(2027, 1) != 800 and dues.held() == []


def test_the_migration_holds_only_unresolved_typed_changes_still_to_come(w):
    import importlib

    from django.apps import apps as django_apps

    from ledger.models import AssessmentRateHold

    typed = AssessmentRate.objects.create(
        amount_cents=800,
        effective_month=datetime.date(2027, 1, 1),
        source=RateSource.RULE,
        created_by=w["board"],
    )
    resolved = AssessmentRate.objects.create(
        amount_cents=900,
        effective_month=datetime.date(2027, 2, 1),
        source=RateSource.RULE,
        resolution=_resolution(w),
        created_by=w["board"],
    )
    budget_row = AssessmentRate.objects.create(
        amount_cents=950, effective_month=datetime.date(2027, 3, 1), source=RateSource.BUDGET
    )
    module = importlib.import_module("ledger.migrations.0077_budget_proposed_amount")
    module.hold_unresolved_changes(django_apps, None)
    held = set(AssessmentRateHold.objects.values_list("rate_id", flat=True))
    assert typed.pk in held and resolved.pk not in held and budget_row.pk not in held


# --- Release 0.115 security review fixes --------------------------------------------------


def test_adopting_a_kept_amount_off_the_rounding_step_keeps_it(w):
    # Review BUG-002: today's $45.50 kept is what adoption charges, not $46.00.
    community.set_rule(key="dues.monthly_cents", value="4550", citation=CITE, actor=SYSTEM)
    cat = ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Grounds"})[0]
    budget = ledger.create_budget(fiscal_year=2027, actor=w["manager"])
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=4550 * 36,
        income_source="assessments",
        actor=w["manager"],
    )
    ledger.add_line(
        budget, kind="expense", name="Grounds", annual_cents=30000, category=cat, actor=w["manager"]
    )
    bv.ensure_balanced(budget, actor=w["manager"])
    assert budget_prep.per_home(budget)["monthly_cents"] == 4550
    ledger.adopt_budget(budget, actor=w["board"], resolution=_resolution(w))
    budget.refresh_from_db()
    assert budget.proposed_monthly_cents == 4550
    assert budget_prep.per_home(budget)["monthly_cents"] == 4550
    assert AssessmentRate.objects.get(budget=budget).amount_cents == 4550
    assert dues.next_change() is None and dues.amount_for(2027, 1) == 4550


def test_the_migration_keeps_each_drafts_drafted_amount(w):
    # Review BUG-001: the draft keeps the amount its assessment income collects.
    module = importlib.import_module("ledger.migrations.0077_budget_proposed_amount")
    budget = ledger.create_budget(fiscal_year=2027, actor=w["manager"])
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=6000 * 36 + 5,
        income_source="assessments",
        actor=w["manager"],
    )
    empty = ledger.create_budget(fiscal_year=2028, actor=w["manager"])
    with system_access("t"):
        module.propose_drafted_amounts(apps, None)
    budget.refresh_from_db()
    empty.refresh_from_db()
    assert budget.proposed_monthly_cents == 6001
    assert empty.proposed_monthly_cents is None


def test_a_blank_proposal_means_todays_amount_again(w):
    # Review BUG-007: drafts that had the old keep box unticked.
    budget, _income, _line = _budget(w)
    from ledger.models import Budget

    Budget.objects.filter(pk=budget.pk).update(keep_current_assessment=False)
    budget.refresh_from_db()
    bv.set_proposed_amount(budget, None, actor=w["manager"])
    budget.refresh_from_db()
    assert budget.keep_current_assessment and budget.proposed_monthly_cents is None


def test_a_held_change_lapses_once_its_month_begins(w, clock):
    # Review BUG-004: no forms that can no longer work.
    _held_rate(w)
    assert len(dues.held()) == 1
    clock.move_to(datetime.datetime(2027, 1, 2, 15, tzinfo=datetime.UTC))
    assert dues.held() == []
    assert dues.amount_for(2027, 1) == 4500


def test_a_first_amount_is_not_held_and_a_held_one_still_counts(clock):
    # Review BUG-003: a first amount typed for a month to come is setup, not
    # a change; and while only held amounts exist, a new one is a change.
    from ledger.models import AssessmentRateHold

    board = make_member(board=True)
    first = AssessmentRate.objects.create(
        amount_cents=800,
        effective_month=datetime.date(2027, 1, 1),
        source=RateSource.RULE,
        created_by=board,
    )
    module = importlib.import_module("ledger.migrations.0077_budget_proposed_amount")
    module.hold_unresolved_changes(apps, None)
    assert not AssessmentRateHold.objects.filter(rate=first).exists()
    AssessmentRateHold.objects.create(rate=first)
    with pytest.raises(dues.DuesError, match="Restate budget"):
        dues.schedule_from_rule(
            amount_cents=900,
            citation=CITE,
            effective_month=datetime.date(2027, 2, 1),
            actor=board,
        )


def test_a_typed_reference_is_kept_beside_a_similar_one():
    # Review BUG-005: "2026-1" is not named by "Board resolution 2026-14".
    assert dues._resolution_citation("Board resolution 2026-14", None, "2026-1") == (
        "2026-1; Board resolution 2026-14"
    )
    assert dues._resolution_citation("2026-1; Declaration § 8.1", None, "2026-1") == (
        "2026-1; Declaration § 8.1"
    )


def test_the_audit_log_names_the_resolution(june, w):
    # Review EXP-002.
    budget, _income, _line = _budget(w, year=2026)
    resolution = _resolution(w, "2026-24")
    ledger.adopt_budget(budget, actor=w["board"], resolution=resolution)
    event = AuditEvent.objects.filter(action="ledger.assessment_scheduled").latest("id")
    assert event.metadata["resolution_id"] == resolution.pk
    bv.restate(
        budget,
        annual={},
        monthly_cents=dues.amount_for(2026, 7) + 700,
        resolution_ref="2026-25",
        effective_on=datetime.date(2026, 7, 1),
        reason="Restated",
        actor=w["board"],
    )
    event = AuditEvent.objects.filter(action="ledger.assessment_scheduled").latest("id")
    assert event.metadata["resolution_ref"] == "2026-25"
    rate = _held_rate(w)
    dues.cancel(rate, reason="Not adopted", actor=w["board"])
    cancelled = AuditEvent.objects.get(action="ledger.assessment_schedule_cancelled")
    assert cancelled.metadata["rate_id"] == rate.pk


def test_a_restated_amount_replaces_a_later_one_in_the_year(june, w):
    # Review BUG-101: an earlier restatement's later month must not override.
    budget, _income, _line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    base = dues.amount_for(2026, 7)
    common = {"annual": {}, "resolution_ref": "R", "reason": "x", "actor": w["board"]}
    bv.restate(budget, monthly_cents=base + 500, effective_on=datetime.date(2026, 9, 1), **common)
    bv.restate(budget, monthly_cents=base + 300, effective_on=datetime.date(2026, 8, 1), **common)
    assert [dues.amount_for(2026, m) for m in (7, 8, 9, 12)] == [base] + [base + 300] * 3
    assert bv.summary(budget)["balanced"]


def test_giving_the_amount_and_an_assessment_income_is_refused(june, w):
    # Review BUG-106.
    budget, income, _line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    with pytest.raises(bv.BudgetError, match="not both"):
        bv.restate(
            budget,
            annual={income.pk: income.annual_cents + 3600},
            monthly_cents=dues.amount_for(2026, 7) + 100,
            resolution_ref="R",
            effective_on=datetime.date(2026, 7, 1),
            reason="x",
            actor=w["board"],
        )


def test_a_first_amount_can_be_corrected_before_it_starts(clock):
    # Review BUG-104: setup, nothing in effect and nothing from a budget.
    board = make_member(board=True)
    dues.schedule_from_rule(
        amount_cents=4500,
        citation=CITE,
        effective_month=datetime.date(2026, 12, 1),
        actor=board,
    )
    assert dues.in_setup()
    dues.schedule_from_rule(
        amount_cents=5400,
        citation=CITE,
        effective_month=datetime.date(2026, 12, 1),
        actor=board,
    )
    assert dues.amount_for(2026, 12) == 5400


def test_the_restate_link_finds_a_fiscal_year_named_for_last_year(client, w):
    # Review BUG-103: a July fiscal year adopted as FY2026 covers March 2027.
    from ledger.models import Budget

    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 7
    profile.save()
    budget = ledger.create_budget(fiscal_year=2026, actor=w["manager"])
    Budget.objects.filter(pk=budget.pk).update(status="adopted")
    with time_machine.travel(datetime.datetime(2027, 3, 10, 15, tzinfo=datetime.UTC)):
        client.force_login(w["board"])
        page = client.get(reverse("community_settings")).content.decode()
    assert reverse("budget_detail", args=[budget.pk]) + "#restate" in page


# --- The restatement editor (owner 2026-12-15) ---------------------------------------------


def test_restate_opens_the_lines_with_begun_months_locked(client, june, w):
    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    client.force_login(w["board"])
    html = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    panel = html[html.index('data-testid="restate-lines"') :]
    assert f'name="ry_{line.pk}"' in panel
    # January-June have begun (June 10): locked, no field name; July on open.
    assert f'name="rm_{line.pk}_6"' not in panel and f'name="rm_{line.pk}_7"' in panel
    assert "(locked)" in panel and 'data-testid="restate-actual"' in panel
    assert 'name="homes"' in html and 'value="2026-07-01"' in html
    assert 'value="2026-06-01"' not in html  # June has begun: not offered


def test_restating_a_year_spreads_it_from_the_effective_month(client, june, w):
    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    old = line.monthly_cents()
    client.force_login(w["board"])
    client.post(
        reverse("budget_action", args=[budget.pk]),
        {
            "action": "restate",
            f"ry_{line.pk}": f"{(line.annual_cents + 60000) / 100:.2f}",
            **{f"rm_{line.pk}_{n}": f"{old[n - 1] / 100:.2f}" for n in range(7, 13)},
            "monthly_amount": f"{dues.amount_for(2026, 7) / 100:.2f}",
            "homes": "3",
            "resolution_ref": "R-1",
            "effective_on": "2026-07-01",
            "reason": "Mowing",
        },
    )
    line.refresh_from_db()
    assert line.monthly_cents()[:6] == old[:6]
    assert line.annual_cents == sum(old) + 60000
    assert bv.summary(budget)["balanced"]


def _restate_post(line, old, year_cents, months, effective="2026-07-01"):
    return {
        "action": "restate",
        f"ry_{line.pk}": f"{year_cents / 100:.2f}",
        **{f"rm_{line.pk}_{n}": f"{months[n - 1] / 100:.2f}" for n in range(7, 13)},
        "monthly_amount": f"{dues.amount_for(2026, 7) / 100:.2f}",
        "homes": "3",
        "resolution_ref": "R-1",
        "effective_on": effective,
        "reason": "Mowing",
    }


def test_a_year_and_months_that_agree_are_taken(client, june, w):
    """The page's script spreads a changed year over the open months, so
    both arrive changed and adding up (owner, 2026-12-15)."""
    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    old = line.monthly_cents()
    months = [*old[:6], *(m + 10000 for m in old[6:11]), old[11] + 5000]
    client.force_login(w["board"])
    client.post(
        reverse("budget_action", args=[budget.pk]),
        _restate_post(line, old, sum(months), months),
    )
    line.refresh_from_db()
    assert line.monthly_cents() == months


def test_a_year_and_months_that_disagree_are_refused(client, june, w):
    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    old = line.monthly_cents()
    months = [*old[:11], old[11] + 5000]
    client.force_login(w["board"])
    response = client.post(
        reverse("budget_action", args=[budget.pk]),
        _restate_post(line, old, sum(old) + 99900, months),
    )
    assert "the months add up to" in response.content.decode()
    line.refresh_from_db()
    assert line.monthly_cents() == old


def test_the_restate_editor_offers_spread_over_open_months(client, june, w):
    budget, _income, _line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    client.force_login(w["board"])
    html = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'data-testid="restate-spread"' in html
    assert "data-restate-locked" in html


def test_restating_months_and_homes_sets_the_assessment_income(client, june, w):
    budget, income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    old = line.monthly_cents()
    amount = dues.amount_for(2026, 7)
    client.force_login(w["board"])
    client.post(
        reverse("budget_action", args=[budget.pk]),
        {
            "action": "restate",
            f"ry_{line.pk}": f"{line.annual_cents / 100:.2f}",
            f"rm_{line.pk}_6": "999.00",  # locked: no such field is offered; ignored
            **{f"rm_{line.pk}_{n}": f"{old[n - 1] / 100:.2f}" for n in range(7, 12)},
            f"rm_{line.pk}_12": f"{(old[11] + 10000) / 100:.2f}",
            "monthly_amount": f"{amount / 100:.2f}",
            "homes": "2",
            "resolution_ref": "R-2",
            "effective_on": "2026-08-01",
            "reason": "One home is not expected to pay",
        },
    )
    line.refresh_from_db()
    income.refresh_from_db()
    budget.refresh_from_db()
    assert line.monthly_cents()[5] == old[5] and line.monthly_cents()[11] == old[11] + 10000
    assert budget.paying_homes == 2
    assert income.monthly_cents()[7:] == [amount * 2] * 5
    assert bv.summary(budget)["balanced"]
    assert dues.amount_for(2026, 8) == amount  # the amount itself did not change


def test_a_restatement_in_a_month_that_has_begun_is_refused(june, w):
    budget, _income, line = _budget(w, year=2026)
    ledger.adopt_budget(budget, actor=w["board"])
    with pytest.raises(bv.BudgetError, match="locked as budgeted"):
        bv.restate(
            budget,
            annual={line.pk: line.annual_cents + 100},
            resolution_ref="R",
            effective_on=datetime.date(2026, 6, 20),
            reason="x",
            actor=w["board"],
        )


def test_the_draft_proposes_the_homes_expected_to_pay(client, w):
    budget, income, _line = _budget(w)
    client.force_login(w["manager"])
    html = client.get(reverse("budget_detail", args=[budget.pk])).content.decode()
    assert 'id="paying-homes"' in html
    amount = budget_prep.per_home(budget)["monthly_cents"]
    client.post(
        reverse("budget_action", args=[budget.pk]),
        {"action": "propose_amount", "amount": f"{amount / 100:.2f}", "homes": "2"},
    )
    budget.refresh_from_db()
    income.refresh_from_db()
    assert budget.paying_homes == 2
    assert income.annual_cents == amount * 2 * 12
    with pytest.raises(bv.BudgetError, match="1 to 3"):
        bv.set_proposed_amount(budget, amount, homes=9, actor=w["manager"])
