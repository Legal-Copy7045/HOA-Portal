"""The year-end reserve process as three board resolutions (0.48.0; D115,
D124): the coming year's minimum, the sweep from operating to reserve with
its working (operating cash floor, never more than the operating account
holds), expected transfer lines matched when the bank lines arrive, and the
owner credit proposed only when it qualifies, then through the disbursement
approvals. Also BUG-006: the minimum in force at the year end, recorded only
once the year is closed."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import services as community
from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core import features
from core.models import FeatureSetting
from core.policy import SYSTEM
from governance import agenda
from governance.models import AgendaItem
from ledger import budget_versions, reserve_minimum, reserve_plan, year_end
from ledger import services as ledger
from ledger.bankfeeds import services as bank
from ledger.bankfeeds.base import BalanceInfo, TransactionInfo
from ledger.books import funds
from ledger.books.models import Fund, GLEntry
from ledger.models import (
    AccountingSetup,
    ExpectedTransferMatch,
    ReserveExcess,
    ReserveExcessProposal,
    ReserveMinimum,
    ReserveSweep,
    YearEndOutcome,
    YearEndProposal,
)
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db
JAN = datetime.datetime(2027, 1, 10, 15, tzinfo=datetime.UTC)


@pytest.fixture
def w():
    profile = CommunityProfile.get()
    profile.fiscal_year_start_month = 1
    profile.save()
    features.set_feature("reserves", True, actor=SYSTEM)
    community.set_rule(
        key="disbursement.surplus_by_share_paid", value="false", citation="t", actor=SYSTEM
    )
    board = [make_member(board=True) for _ in range(3)]
    owners = [make_member(lots=[LotFactory(street_address=f"{n} Alpha Way")]) for n in (1, 2)]
    return {"board": board, "owners": owners}


def _adopt_through_the_agenda(w, prop):
    item = AgendaItem.objects.unscoped("t").get(
        source_key=year_end.SOURCE[prop.step], source_id=prop.pk
    )
    decision = agenda.send(item, path="consent", actor=w["board"][0])
    for member in w["board"]:
        agenda.sign(decision, approve=True, fresh=True, actor=member)
    item.refresh_from_db()
    return item


def _typed_reserve(w, cents, minimum=100000):
    reserve_plan.save_settings(
        starting_balance_cents=cents,
        balance_as_of=datetime.date(2026, 12, 31),
        annual_contribution_cents=0,
        inflation_bp=0,
        interest_bp=0,
        horizon_years=5,
        actor=w["board"][0],
    )
    reserve_minimum.adopt(
        amount_cents=minimum,
        resolution_ref="Resolution 2026-04",
        effective_on=datetime.date(2026, 1, 1),
        actor=w["board"][0],
    )


# --- 1. The new minimum ------------------------------------------------------------------------


def test_the_board_sets_the_coming_years_minimum_by_resolution(w):
    with time_machine.travel(JAN, tick=False):
        with pytest.raises(PermissionDenied):
            year_end.propose_minimum(fiscal_year=2026, amount_cents=1, actor=w["owners"][0])
        prop = year_end.propose_minimum(fiscal_year=2026, amount_cents=150000, actor=w["board"][0])
        item = _adopt_through_the_agenda(w, prop)
    assert item.state == "recorded" and item.resolution is not None
    m = ReserveMinimum.objects.get(amount_cents=150000)
    assert m.resolution == item.resolution and m.effective_on == datetime.date(2027, 1, 1)
    assert YearEndOutcome.objects.get(proposal=prop).minimum == m
    assert AuditEvent.objects.filter(action="year_end.applied").exists()
    assert "Set the reserve minimum for FY2027 at $1,500.00" in item.title


# --- 2. The sweep ---------------------------------------------------------------------------


@pytest.fixture
def books(w):
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2025, 12, 31)
    setup.save()
    op = bank.add_file_account(display_name="Operating", actor=w["board"][0])
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=1_000_000, actor=SYSTEM
    )
    rs = bank.add_file_account(display_name="Reserve", actor=w["board"][0])
    funds.save_account(
        rs, fund=Fund.RESERVE, is_primary=False, opening_balance_cents=0, actor=SYSTEM
    )
    cat = ExpenseCategory.objects.create(code="5100", name="Grounds")
    budget = ledger.create_budget(fiscal_year=2027, actor=w["board"][0])
    ledger.add_line(
        budget, kind="expense", name="Grounds", annual_cents=1_200_000, category=cat,
        actor=w["board"][0],
    )  # fmt: skip
    ledger.add_line(
        budget, kind="income", name="Assessments", annual_cents=1_200_000,
        income_source="assessments", actor=w["board"][0],
    )  # fmt: skip
    ledger.adopt_budget(budget, actor=w["board"][0])
    return {"op": op, "rs": rs}


def test_the_floor_defaults_to_next_months_budgeted_operating_expenses(w, books):
    assert year_end.operating_floor(2026) == (100000, "January 2027's budgeted operating expenses")
    community.set_rule(
        key="finance.operating_cash_floor_cents", value="250000", citation="t", actor=SYSTEM
    )
    assert year_end.operating_floor(2026)[0] == 250000


def test_the_sweep_is_worked_out_and_never_empties_the_operating_account(w, books):
    with time_machine.travel(JAN, tick=False):
        bank.store_balance(
            books["op"], BalanceInfo(datetime.date(2027, 1, 9), 1_000_000), "entered"
        )
        work = year_end.sweep_working(2026)
        assert work["amount"] == 900000 and not work["problem"]
        labels = [row[0] for row in work["working"]]
        assert "Operating cash at the end of FY2026" in labels
        assert any("operating cash floor" in label for label in labels)
        # The bank holds less now (counting uncleared items): limited to it.
        bank.store_balance(books["op"], BalanceInfo(datetime.date(2027, 1, 10), 400_000), "entered")
        work = year_end.sweep_working(2026)
        assert work["amount"] == 400000
        assert "Limited to what the operating account holds now" in [r[0] for r in work["working"]]


def test_an_adopted_sweep_is_in_transit_until_the_bank_lines_arrive(w, books):
    with time_machine.travel(JAN, tick=False):
        bank.store_balance(
            books["op"], BalanceInfo(datetime.date(2027, 1, 9), 1_000_000), "entered"
        )
        prop = year_end.propose_sweep(2026)
        assert prop.amount_cents == 900000 and prop.proposed_by is None
        item = AgendaItem.objects.unscoped("t").get(source_key="year_end_sweep")
        assert "Operating cash at the end of FY2026: $10,000.00" in item.description
        assert item.kind == "reserve_plan" and agenda.consent_offered(item)  # asynchronous
        item = _adopt_through_the_agenda(w, prop)
        sweep = ReserveSweep.objects.get()
        assert sweep.resolution == item.resolution and sweep.amount_cents == 900000
        lines = {x.connection_id: x.amount_cents for x in sweep.lines.all()}
        assert lines == {books["op"].pk: -900000, books["rs"].pk: 900000}
        assert len(year_end.open_expected()) == 2
        # Nothing else matches; the real lines do, as a transfer.
        bank.store_lines(
            books["op"],
            [TransactionInfo("csv:o", datetime.date(2027, 1, 11), -900000, "TRANSFER TO RESERVE")],
            source="csv",
            actor=w["board"][0],
        )
        bank.store_lines(
            books["rs"],
            [
                TransactionInfo("csv:x", datetime.date(2027, 1, 11), 1000, "INTEREST"),
                TransactionInfo("csv:r", datetime.date(2027, 1, 12), 900000, "TRANSFER IN"),
            ],
            source="csv",
            actor=w["board"][0],
        )
    with time_machine.travel(JAN + datetime.timedelta(days=3), tick=False):
        assert year_end.match_expected_transfers() == 2
        assert year_end.match_expected_transfers() == 0
    assert ExpectedTransferMatch.objects.count() == 2 and not year_end.open_expected()
    coded = GLEntry.objects.filter(category__key="transfer")
    assert sorted(g.amount_cents for g in coded) == [-900000, 900000]
    assert not GLEntry.objects.filter(transaction__description="INTEREST").exists()
    assert AuditEvent.objects.filter(action="year_end.transfer_matched").count() == 2


def test_a_sweep_the_account_no_longer_covers_is_refused_at_adoption(w, books):
    with time_machine.travel(JAN, tick=False):
        bank.store_balance(
            books["op"], BalanceInfo(datetime.date(2027, 1, 9), 1_000_000), "entered"
        )
        prop = year_end.propose_sweep(2026)
        item = AgendaItem.objects.unscoped("t").get(source_key="year_end_sweep")
        decision = agenda.send(item, path="consent", actor=w["board"][0])
        bank.store_balance(books["op"], BalanceInfo(datetime.date(2027, 1, 10), 100_000), "entered")
        for member in w["board"]:
            agenda.sign(decision, approve=True, fresh=True, actor=member)
    item.refresh_from_db()
    assert item.state == "adopted" and "Not yet applied" in item.outcome_note
    assert not ReserveSweep.objects.exists() and not hasattr(prop, "outcome")


# --- 3. The owner credit --------------------------------------------------------------------


def test_the_credit_is_proposed_when_it_qualifies_and_goes_through_the_approvals(w):
    from ledger import disbursements

    _typed_reserve(w, 200000)
    with time_machine.travel(JAN, tick=False):
        out = year_end.run()
        assert out["excess"] == 1 and out["credit"] == 1
        assert year_end.run()["credit"] == 0  # once a year
        prop = YearEndProposal.objects.get(step="credit")
        assert prop.amount_cents == 100000
        assert reserve_minimum.waiting() == []  # the agenda handles it, not My items
        item = _adopt_through_the_agenda(w, prop)
    row = ReserveExcessProposal.objects.get()
    assert row.batch.resolution == item.resolution and row.batch.total_cents == 100000
    # The resolution credits nothing: the disbursement still needs its approvals.
    assert disbursements.batch_state(row.batch).status == "awaiting"
    assert "approvals" in item.outcome_note


def test_no_credit_within_the_margin(w):
    _typed_reserve(w, 105000)
    with time_machine.travel(JAN, tick=False):
        year_end.run()
        prop = YearEndProposal.objects.get(step="credit")
        item = AgendaItem.objects.unscoped("t").get(source_key="year_end_credit")
        reason = agenda.agenda_sources.blocked_reason(item)
        assert "10% margin" in reason and prop.amount_cents == 0
        assert "not proposed" in item.title
        with pytest.raises(agenda.AgendaError, match="margin"):
            agenda.send(item, path="consent", actor=w["board"][0])


def test_a_planned_project_that_would_take_the_reserve_below_the_minimum_stops_it(client, w):
    from operations.models_options import CapitalProject

    _typed_reserve(w, 200000)
    CapitalProject.objects.create(
        title="Pond dredging (demo)",
        budget_cents=150000,
        funding="reserve",
        state="planned",
        created_by=w["board"][0],
    )
    with time_machine.travel(JAN, tick=False):
        year_end.run()
        item = AgendaItem.objects.unscoped("t").get(source_key="year_end_credit")
        reason = agenda.agenda_sources.blocked_reason(item)
        assert "below the minimum" in reason and "Pond dredging (demo)" in reason
        client.force_login(w["board"][0])
        page = client.get(reverse("agenda_item", args=[item.pk])).content.decode()
        assert (
            'data-testid="item-blocked"' in page and 'data-testid="send-for-approval"' not in page
        )
        page = client.get(reverse("reserve_plan")).content.decode()
        assert 'data-testid="year-end"' in page and "Pond dredging (demo)" in page


def test_owners_and_the_manager_cannot_propose(client, w):
    from community.models import Role

    manager = make_member(roles=[Role.MANAGER])
    for who in (w["owners"][0], manager):
        client.force_login(who)
        r = client.post(
            reverse("reserve_minimum_action"), {"action": "year_end_minimum", "amount": "100"}
        )
        assert r.status_code in (302, 403, 404)
    assert not YearEndProposal.objects.exists()


# --- BUG-006 --------------------------------------------------------------------------------


def test_the_minimum_in_force_at_the_year_end_is_used(w):
    _typed_reserve(w, 200000)
    with time_machine.travel(JAN, tick=False):
        reserve_minimum.adopt(
            amount_cents=180000,
            resolution_ref="Resolution 2027-01",
            effective_on=datetime.date(2027, 1, 10),
            actor=w["board"][0],
        )
        row = reserve_minimum.find_year_end()
    assert row.fiscal_year == 2026 and row.minimum_cents == 100000 and row.excess_cents == 100000


def test_nothing_is_recorded_before_the_year_is_closed(w, books):
    reserve_minimum.adopt(
        amount_cents=100,
        resolution_ref="Resolution 2026-04",
        effective_on=datetime.date(2026, 1, 1),
        actor=w["board"][0],
    )
    with time_machine.travel(JAN, tick=False):
        assert not year_end.year_closed(2026)
        assert reserve_minimum.find_year_end() is None
        assert year_end.run()["sweep"] == 0  # the sweep waits for the close too
    assert not ReserveExcess.objects.exists() and not YearEndProposal.objects.exists()


def test_the_governance_calendar_topic(w):
    from governance import govcal

    with time_machine.travel(JAN, tick=False):
        (due,) = govcal.TOPICS["year_end_reserve"].due(datetime.date(2027, 1, 10))
    assert due.cycle == 2026 and due.due_on == datetime.date(2027, 1, 30)
    assert "three resolutions" in due.title and due.url.endswith("#year-end")


def test_budget_versions_helper_used_by_the_demo(w):
    cat = ExpenseCategory.objects.create(code="5200", name="Snow")
    b = ledger.create_budget(fiscal_year=2028, actor=w["board"][0])
    ledger.add_line(
        b, kind="expense", name="Snow", annual_cents=1000, category=cat, actor=w["board"][0]
    )
    budget_versions.ensure_balanced(b, actor=w["board"][0])
    assert budget_versions.summary(b)["balanced"]
    assert budget_versions.ensure_balanced(b, actor=w["board"][0]) is None


def test_unproposed_steps_say_when_they_will_be_proposed(client):
    # Owner, 0.52.0: "not proposed yet" read as "you can do it now".
    from ledger.models import YearEndStep

    board = make_member(board=True)
    features.set_feature("reserves", True, actor=board)
    fy = year_end.ended_year()
    _start, end = year_end._bounds(fy)
    if not year_end.year_closed(fy):
        expected = f"proposed automatically once {end:%B %Y} is closed in the books"
        assert year_end.not_yet_words(YearEndStep.SWEEP, fy) == expected
    assert "enters the minimum" in year_end.not_yet_words(YearEndStep.MINIMUM, fy)
    client.force_login(board)
    page = client.get(reverse("reserve_plan")).content.decode()
    assert "not proposed yet" not in page and 'data-testid="year-end-when"' in page
