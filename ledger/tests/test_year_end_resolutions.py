"""The reserve target and the November sweep as board resolutions (0.48.0;
D115, D124; reworked in 0.109.0, D-NOVEMBER, owner 2026-12-14): the coming
year's reserve target and operating minimum; in November the operating money
above the operating minimum moves to the reserve up to the target and the
rest is credited to the owners (Declaration § 8.10), never anything out of
the reserve; the transfer waits for the bank (expected lines matched when
the real ones arrive) and the credit for its disbursement approvals."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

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
        prop = year_end.propose_minimum(
            fiscal_year=2026,
            amount_cents=150000,
            operating_minimum_cents=40000,
            actor=w["board"][0],
        )
        item = _adopt_through_the_agenda(w, prop)
    assert item.state == "recorded" and item.resolution is not None
    m = ReserveMinimum.objects.get(amount_cents=150000)
    assert m.resolution == item.resolution and m.effective_on == datetime.date(2027, 1, 1)
    assert m.operating_minimum_cents == 40000
    assert YearEndOutcome.objects.get(proposal=prop).minimum == m
    assert AuditEvent.objects.filter(action="year_end.applied").exists()
    assert (
        "Set the reserve target for FY2027 at $1,500.00 and the operating minimum at $400.00"
        in item.title
    )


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


NOV = datetime.datetime(2027, 11, 5, 15, tzinfo=datetime.UTC)


def _target(w, target, operating_min, on=datetime.date(2027, 1, 1)):
    reserve_minimum.adopt(
        amount_cents=target,
        operating_minimum_cents=operating_min,
        resolution_ref="Resolution 2027-01",
        effective_on=on,
        actor=w["board"][0],
    )


def _balances(books, operating, reserve):
    from ledger.books.models import BankAccountSetup

    BankAccountSetup.objects.filter(connection=books["op"]).update(opening_balance_cents=operating)
    BankAccountSetup.objects.filter(connection=books["rs"]).update(opening_balance_cents=reserve)
    bank.store_balance(books["op"], BalanceInfo(datetime.date(2027, 11, 4), operating), "entered")
    bank.store_balance(books["rs"], BalanceInfo(datetime.date(2027, 11, 4), reserve), "entered")


def test_the_owners_first_year_moves_15000_and_credits_2000(w, books):
    # The owner's example (2026-12-14): $21,000 in operating in November, $5,000 in
    # reserve, target $20,000, operating minimum $4,000.
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        work = year_end.sweep_working(2027)
    assert work["amount"] == 1_500_000 and work["credit"] == 200_000 and not work["problem"]
    labels = [r[0] for r in work["working"]]
    assert "Reserve target: the reserve is filled up to it" in labels
    assert "Room under the reserve target" in labels
    # Owner 2026-12-15: the working reads in sections, accounts before and after.
    assert [x for x in labels if x.startswith(year_end.SECTION)] == [
        "## 1. The operating fund",
        "## 2. The reserve account",
        "## 3. The board's decisions",
        "## 4. What moves where",
        "## 5. After the sweep",
    ]
    after = dict(work["working"])
    assert after["Reserve, after the transfer"] == 2_000_000
    assert any("§ 8.10" in label for label in labels)


def test_the_owners_second_year_moves_nothing_and_credits_18000(w, books):
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_200_000, 2_000_000)
        work = year_end.sweep_working(2027)
    assert work["amount"] == 0 and work["credit"] == 1_800_000


def test_the_sweep_never_takes_operating_below_its_minimum(w, books):
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 1_000_000, 500_000)
        work = year_end.sweep_working(2027)
    # $6,000 above the minimum, $15,000 of room: all of it moves, no credit.
    assert work["amount"] == 600_000 and work["credit"] == 0
    with time_machine.travel(NOV, tick=False):
        _balances(books, 300_000, 500_000)
        work = year_end.sweep_working(2027)
    assert work["amount"] == 0 and work["credit"] == 0 and "Nothing is above" in work["problem"]


def test_prepayments_owed_to_owners_are_not_surplus(w, books):
    _target(w, 500_000, 400_000)
    from community.models import Lot

    lot = Lot.objects.unscoped("t").get(street_address="1 Alpha Way")
    with time_machine.travel(NOV, tick=False):
        _balances(books, 1_000_000, 500_000)
        ledger.record_payment(
            lot=lot, amount_cents=30_000, received_on=datetime.date(2027, 11, 1),
            actor=w["board"][0],
        )  # fmt: skip
        work = year_end.sweep_working(2027)
    assert ["Less prepayments and credits already owed to owners", -30_000] in work["working"]
    assert work["amount"] == 0 and work["credit"] == 1_000_000 - 30_000 - 400_000


def test_with_owner_credits_off_the_rest_stays_in_operating(w, books):
    community.set_rule(key="reserves.year_end_credit", value="false", citation="t", actor=SYSTEM)
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        work = year_end.sweep_working(2027)
    assert work["amount"] == 1_500_000 and work["credit"] == 0


def test_the_daily_run_proposes_in_november_once_october_is_closed(w, books, monkeypatch):
    from ledger.books import periods

    _target(w, 2_000_000, 400_000)
    closed = {"yes": False}
    monkeypatch.setattr(periods, "is_closed", lambda day: closed["yes"])
    with time_machine.travel(datetime.datetime(2027, 10, 20, 15, tzinfo=datetime.UTC)):
        assert year_end.run()["sweep"] == 0  # not November yet
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        assert year_end.run()["sweep"] == 0  # October not closed
        assert "October 2027 is closed" in year_end.not_yet_words("sweep", 2027)
        closed["yes"] = True
        out = year_end.run()
        assert out["sweep"] == 1 and out["credit"] == 1
        assert year_end.run()["sweep"] == 0  # once in the sweep month
    prop = YearEndProposal.objects.get(step="sweep")
    assert (prop.fiscal_year, prop.amount_cents, prop.credit_cents) == (2027, 1_500_000, 200_000)
    item = AgendaItem.objects.unscoped("t").get(source_key="year_end_sweep")
    assert "move $15,000.00 to reserve and credit owners $2,000.00" in item.title
    assert "Nothing is paid out of the reserve" in year_end.motion(prop)


def test_adopting_the_sweep_waits_for_the_bank_and_proposes_the_credit(w, books):
    from ledger import disbursements

    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        item = _adopt_through_the_agenda(w, prop)
    assert item.state == "recorded", item.outcome_note
    sweep = ReserveSweep.objects.get()
    assert sweep.resolution == item.resolution and sweep.amount_cents == 1_500_000
    lines = {x.connection_id: x.amount_cents for x in sweep.lines.all()}
    assert lines == {books["op"].pk: -1_500_000, books["rs"].pk: 1_500_000}
    outcome = YearEndOutcome.objects.get(proposal=prop)
    batch = outcome.credit_batch
    assert batch.total_cents == 200_000 and batch.resolution == item.resolution
    assert "§ 8.10" in batch.note
    # The resolution credits nothing by itself: the disbursement needs its approvals.
    assert disbursements.batch_state(batch).status == "awaiting"
    assert "waiting" in year_end.title(prop) or "bank" in item.outcome_note
    # While the transfer is on its way, the next working counts it in the reserve.
    with time_machine.travel(NOV, tick=False):
        reserve, _rows = year_end.reserve_now()
    assert reserve == 2_000_000


def test_an_adopted_sweep_is_matched_when_the_bank_lines_arrive(w, books):
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        _adopt_through_the_agenda(w, prop)
        bank.store_lines(
            books["op"],
            [TransactionInfo("csv:o", datetime.date(2027, 11, 6), -1_500_000, "TO RESERVE")],
            source="csv",
            actor=w["board"][0],
        )
        bank.store_lines(
            books["rs"],
            [
                TransactionInfo("csv:x", datetime.date(2027, 11, 6), 1000, "INTEREST"),
                TransactionInfo("csv:r", datetime.date(2027, 11, 7), 1_500_000, "TRANSFER IN"),
            ],
            source="csv",
            actor=w["board"][0],
        )
    with time_machine.travel(NOV + datetime.timedelta(days=3), tick=False):
        assert year_end.match_expected_transfers() == 2
        assert year_end.match_expected_transfers() == 0
    assert ExpectedTransferMatch.objects.count() == 2 and not year_end.open_expected()
    coded = GLEntry.objects.filter(category__key="transfer")
    assert sorted(g.amount_cents for g in coded) == [-1_500_000, 1_500_000]
    assert not GLEntry.objects.filter(transaction__description="INTEREST").exists()


def test_a_sweep_the_account_no_longer_covers_is_refused_at_adoption(w, books):
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        item = AgendaItem.objects.unscoped("t").get(source_key="year_end_sweep")
        decision = agenda.send(item, path="consent", actor=w["board"][0])
        bank.store_balance(books["op"], BalanceInfo(datetime.date(2027, 11, 5), 100_000), "entered")
        for member in w["board"]:
            agenda.sign(decision, approve=True, fresh=True, actor=member)
    item.refresh_from_db()
    assert item.state == "adopted" and "Not yet applied" in item.outcome_note
    assert not ReserveSweep.objects.exists() and not hasattr(prop, "outcome")


def test_a_credit_only_sweep_is_checked_again_at_adoption(w, books):
    """Review BUG-002: bills cleared while the board decided, so the credit
    would take operating below its minimum: not applied."""
    _target(w, 500_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 1_000_000, 600_000)  # target met: the whole 600,000 is a credit
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        assert prop.amount_cents == 0 and prop.credit_cents == 600_000
        item = AgendaItem.objects.unscoped("t").get(source_key="year_end_sweep")
        decision = agenda.send(item, path="consent", actor=w["board"][0])
        bank.store_balance(books["op"], BalanceInfo(datetime.date(2027, 11, 5), 700_000), "entered")
        for member in w["board"]:
            agenda.sign(decision, approve=True, fresh=True, actor=member)
    item.refresh_from_db()
    assert item.state == "adopted" and "Not yet applied" in item.outcome_note
    assert not hasattr(prop, "outcome")


def test_a_restated_sweep_never_moves_or_credits_the_same_money_twice(w, books):
    """0.111.0 (owner 2026-12-15: the board restates the sweep at any time;
    replaces the 0.109.0 once-a-year rule, review BUG-001): the earlier
    sweep's transfer in transit and its credit awaiting approval are counted
    first, so a restatement works only on new money."""
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        first = year_end.propose_sweep(2027, actor=w["board"][0])
        _adopt_through_the_agenda(w, first)
        assert year_end.credits_awaiting() == 200_000
        with pytest.raises(year_end.YearEndError, match="Nothing is above"):
            year_end.propose_sweep(2027, actor=w["board"][0])
        assert year_end.propose_sweep(2027) is None
        assert year_end.run(datetime.date(2027, 11, 6))["sweep"] == 0
        # $3,000 more came in: the restatement credits only that.
        bank.store_balance(
            books["op"], BalanceInfo(datetime.date(2027, 11, 5), 2_400_000), "entered"
        )
        again = year_end.propose_sweep(2027, actor=w["board"][0])
    assert again.restates == first
    assert (again.amount_cents, again.credit_cents) == (0, 300_000)
    assert year_end.title(again) == "Restated sweep FY2027: credit owners $3,000.00"
    assert "restates the sweep adopted on" in year_end.motion(again)


def test_an_unadopted_sweep_is_superseded_by_a_later_restatement(w, books):
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        old = year_end.propose_sweep(2027, actor=w["board"][0])
        year_end.propose_sweep(2027, actor=w["board"][0])
        assert year_end.sweep_blocked(old) == year_end.SUPERSEDED


def test_the_board_may_restate_the_sweep_before_november(w, books):
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(datetime.datetime(2027, 6, 10, 15, tzinfo=datetime.UTC), tick=False):
        _balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        assert prop.amount_cents == 1_500_000
        _adopt_through_the_agenda(w, prop)
    assert ReserveSweep.objects.filter(proposal=prop).exists()


def test_the_board_may_revise_the_target_at_once(w):
    with time_machine.travel(datetime.datetime(2027, 11, 20, 15, tzinfo=datetime.UTC), tick=False):
        prop = year_end.propose_minimum(
            fiscal_year=2027,
            amount_cents=300_000,
            operating_minimum_cents=50_000,
            from_today=True,
            actor=w["board"][0],
        )
        assert "in force at once" in year_end.title(prop)
        assert "Set the reserve target for FY2027" in year_end.title(prop)
        _adopt_through_the_agenda(w, prop)
        row = reserve_minimum.in_force_row(timezone.localdate())
    assert row.amount_cents == 300_000 and row.effective_on == datetime.date(2027, 11, 20)


def test_a_zero_target_says_the_sweep_is_off(w, books):
    """Review BUG-006: a target set to 0 ends the sweep and the credit, and says so."""
    _target(w, 0, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        working = year_end.sweep_working(2027)
    assert "set to 0" in working["problem"] and working["credit"] == 0


# --- Nothing out of the reserve (0.109.0) ------------------------------------------------------


def test_the_reserve_is_never_credited_to_owners(client, w):
    _typed_reserve(w, 200000)
    with time_machine.travel(JAN, tick=False):
        out = year_end.run()
        assert out["credit"] == 0 and out["excess"] == 0
        assert reserve_minimum.find_year_end() is None
    assert not ReserveExcess.objects.exists() and not YearEndProposal.objects.exists()
    assert reserve_minimum.board_items(w["board"][0]) == []
    # An earlier year's figure cannot be proposed any more either.
    excess = ReserveExcess.objects.create(
        fiscal_year=2025,
        year_end=datetime.date(2025, 12, 31),
        balance_cents=200000,
        minimum_cents=100000,
        excess_cents=100000,
        minimum=ReserveMinimum.objects.first(),
        source="typed",
    )
    with pytest.raises(reserve_minimum.ReserveMinimumError, match="no longer credited"):
        reserve_minimum.propose(excess, actor=w["board"][0])
    assert not ReserveExcessProposal.objects.exists()
    assert "Retired" in year_end.credit_blocked(None)
    # Surplus distributions are the operating fund's on the statements.
    from community.rules import RETIRED

    assert "books.surplus_from_reserve" in RETIRED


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


def test_the_governance_calendar_topic(w):
    from governance import govcal

    with time_machine.travel(JAN, tick=False):
        (due,) = govcal.TOPICS["year_end_reserve"].due(datetime.date(2027, 1, 10))
    assert due.cycle == 2027 and due.due_on == datetime.date(2027, 11, 30)
    assert "November sweep" in due.title and due.url.endswith("#year-end")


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
    fy = year_end.current_year()
    when = year_end.sweep_date(fy)
    if timezone.localdate() < when:
        expected = f"proposed automatically in {when:%B %Y}"
        assert year_end.not_yet_words(YearEndStep.SWEEP, fy) == expected
    assert "enters the reserve target" in year_end.not_yet_words(YearEndStep.MINIMUM, fy)
    client.force_login(board)
    page = client.get(reverse("reserve_plan")).content.decode()
    assert "not proposed yet" not in page and 'data-testid="year-end-when"' in page
