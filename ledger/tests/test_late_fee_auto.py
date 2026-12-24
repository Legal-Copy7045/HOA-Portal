"""Late fees: never without a cited board resolution, and by themselves only while the
board's standing approval is in force (D-LATE-FEE-AUTO). Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.tests.factories import make_member, owned_lot
from core.my_items import items_for
from core.policy import SYSTEM
from ledger import collection_auto, collection_holds, late_fee_auto, services
from ledger.models import BankConnection, CollectionAutoStep, EntryKind, LedgerEntry
from operations import standing
from operations.standing_specs import LATE_FEES
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db
CITE = "Board resolution 2027-05 (test)"
LIMITS = {"fee_cents": 25_00, "homes": 5, "bank_days": 3}
# Assessments start April 1; 60 days without late fees; so July is the first full month.
DAY = datetime.date(2027, 7, 20)


def rule(key, value, citation=CITE):
    community.set_rule(key=key, value=str(value), citation=citation, actor=SYSTEM)


@pytest.fixture(autouse=True)
def _july():
    noon = datetime.datetime(2027, 7, 20, 12, tzinfo=timezone.get_default_timezone())
    with time_machine.travel(noon, tick=True):
        yield


@pytest.fixture
def f():
    """Two homes; one paid July, one didn't; the bank seen today."""
    board, board2 = make_member(board=True), make_member(board=True)
    late, paid = owned_lot(), owned_lot()
    rule("golive.first_charge_on", "2027-04-01")
    rule("golive.grace_start", "2027-04-01")
    rule("golive.grace_end", "2027-05-31")
    rule("golive.grace_all_charges", "true")
    rule("dues.monthly_cents", 45_00)
    rule("late_fee.cents", 25_00)
    rule("late_fee.grace_days", 15)
    services.post_monthly_assessments(year=2027, month=7, actor=SYSTEM)
    services.record_payment(
        lot=paid, amount_cents=45_00, received_on=datetime.date(2027, 7, 2), actor=board
    )
    BankConnection.objects.create(
        provider="file", display_name="Operating", created_by=board, last_synced_at=timezone.now()
    )
    return {"board": board, "board2": board2, "late": late, "paid": paid}


def on(f, **limits):
    return turn_on(LATE_FEES, by=f["board"], second=f["board2"], limits=LIMITS | limits)


def fees(lot=None):
    rows = LedgerEntry.objects.unscoped("t").filter(kind=EntryKind.LATE_FEE)
    return rows if lot is None else rows.filter(lot=lot)


def steps(**which):
    return CollectionAutoStep.objects.unscoped("t").filter(**which)


# --- No fee without a resolution ------------------------------------------------------------


def uncited():
    """The amount is recorded, no resolution named (a value from before citations)."""
    from community.rules import rule_with_citation

    def without(key, *a, **k):
        value, cite = rule_with_citation(key, *a, **k)
        return (value, "") if key == "late_fee.cents" else (value, cite)

    return mock.patch("ledger.services.rule_with_citation", side_effect=without)


def test_nobody_charges_a_late_fee_without_a_cited_resolution(f):
    with uncited():
        with pytest.raises(services.LedgerError, match="the board sets one by resolution"):
            services.post_late_fees(year=2027, month=7, actor=f["board"], on=DAY)
        assert "Declaration provides for interest" in late_fee_auto.not_ready()
        on(f)
        assert late_fee_auto.run() == 0
        with pytest.raises(services.LedgerError):
            services.post_charge(
                lot=f["late"],
                kind=EntryKind.LATE_FEE,
                amount_cents=25_00,
                description="Late fee",
                actor=f["board"],
            )
    assert not fees().exists()


@pytest.mark.parametrize("cents", [25_01, 100_00])
def test_a_typed_fee_is_never_above_the_resolution(f, cents):
    with pytest.raises(services.LedgerError):
        services.post_charge(
            lot=f["late"],
            kind=EntryKind.LATE_FEE,
            amount_cents=cents,
            description="Late fee",
            actor=f["board"],
        )
    assert not fees().exists()


# --- On and off -------------------------------------------------------------------------------


def test_off_until_the_board_turns_it_on(f):
    assert late_fee_auto.not_ready() == ""
    assert late_fee_auto.run() == 0 and not fees().exists()
    row = standing.propose(LATE_FEES, limits=LIMITS, actor=f["board"])
    assert late_fee_auto.run() == 0 and not fees().exists()  # one board member isn't enough
    standing.approve(row.pk, actor=f["board2"])
    assert late_fee_auto.run() == 1


def test_the_fee_posts_once_a_month_with_its_citation(f):
    on(f)
    assert late_fee_auto.run() == 1 and late_fee_auto.run() == 0
    fee = fees().get()
    assert fee.lot == f["late"] and fee.amount_cents == 25_00 and fee.posted_by is None
    assert CITE in fee.description
    event = AuditEvent.objects.get(action="ledger.late_fees_posted", metadata__lots=1)
    assert event.metadata["automatic"] is True


def test_one_board_member_turns_it_off(f):
    row = on(f)
    standing.stop(row.pk, actor=f["board2"])
    assert late_fee_auto.run() == 0 and not fees().exists()


def test_the_retired_setting_turns_nothing_on(f):
    from community.rules import RETIRED

    assert "late_fee.auto_apply" in RETIRED
    assert services.post_late_fees(year=2027, month=7, actor=SYSTEM, on=DAY) == 0


# --- Never in the period without late fees --------------------------------------------------


@pytest.mark.parametrize("month", [4, 5])
def test_no_fee_ever_for_the_months_without_late_fees(f, month):
    services.post_monthly_assessments(year=2027, month=month, actor=SYSTEM)
    on(f)
    late_fee_auto.run()
    assert services.post_late_fees(year=2027, month=month, actor=f["board"], on=DAY) == 0
    assert not fees().filter(period=f"2027-{month:02d}").exists()


@pytest.mark.parametrize("missing", ["window", "covers_all", "first_charge_on"])
def test_not_ready_without_the_period_on_record(f, missing):
    with mock.patch(f"ledger.go_live.{missing}", return_value=None):
        assert late_fee_auto.not_ready()
        on(f)
        assert late_fee_auto.run() == 0
    assert not fees().exists()


# --- What waits -------------------------------------------------------------------------------


def test_a_payment_on_its_way_waits_for_a_board_member(f):
    on(f)
    with mock.patch("payments.bank_status.all_processing_cents", return_value=45_00):
        assert late_fee_auto.run() == 0
    assert not fees().exists()
    assert steps(outcome="held").get().reason == collection_auto.ON_ITS_WAY
    assert [i for i in items_for(f["board"]) if "Decide the late fee" in i.title]


def test_a_hold_stops_the_fee_by_hand_and_by_itself(f):
    collection_holds.place(f["late"], reason="hardship", actor=f["board"])
    on(f)
    assert late_fee_auto.run() == 0
    assert services.post_late_fees(year=2027, month=7, actor=f["board"], on=DAY) == 0
    assert not fees().exists()


@pytest.mark.parametrize(
    ("limits", "words"), [({"fee_cents": 10_00}, "over the"), ({"homes": 0}, "over the limit")]
)
def test_over_a_limit_nothing_posts_and_the_board_hears_once(f, limits, words):
    on(f, **limits)
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        assert late_fee_auto.run() == 0 == late_fee_auto.run()
    assert words in steps(outcome="stopped").get().reason and not fees().exists()
    told = [m for m in mail.outbox if "Late fees were not posted" in m.subject]
    assert told and len(told) == len({tuple(m.to) for m in told})


def test_old_bank_information_stops_it(f):
    BankConnection.objects.update(last_synced_at=timezone.now() - datetime.timedelta(days=9))
    on(f)
    assert late_fee_auto.run() == 0
    assert "newest bank information" in late_fee_auto.panel()["stopped"]
    assert [i for i in items_for(f["board"]) if "did not post" in i.title]


def test_the_owner_accounts_page_says_so(f, client):
    client.force_login(f["board"])
    assert "The board reviews this list" in client.get(reverse("ledger_home")).content.decode()
    on(f)
    assert "The portal posts it by itself" in client.get(reverse("ledger_home")).content.decode()
    late_fee_auto.run()
    page = client.get(reverse("automations")).content.decode()
    assert "1 late fee posted" in page


# --- What a person decided already, and what month end must not lose (stand-in review) ---------


def test_a_fee_waived_on_month_close_is_never_charged(f):
    on(f)
    with mock.patch(
        "ledger.books.close.waived_late_fee_lots",
        side_effect=lambda period: {f["late"].pk} if period == "2027-07" else set(),
    ):
        assert late_fee_auto.run() == 0
    assert not fees().exists()


def test_a_fee_typed_by_the_board_is_not_charged_again(f):
    services.post_charge(
        lot=f["late"],
        kind=EntryKind.LATE_FEE,
        amount_cents=25_00,
        description="Late fee July",
        actor=f["board"],
    )
    on(f)
    assert late_fee_auto.run() == 0 and fees().count() == 1


def test_a_stopped_months_fee_still_posts_after_month_end(f):
    BankConnection.objects.update(last_synced_at=timezone.now() - datetime.timedelta(days=9))
    on(f)
    assert late_fee_auto.run() == 0
    with time_machine.travel(datetime.datetime(2027, 8, 3, 16, tzinfo=datetime.UTC), tick=True):
        assert late_fee_auto.panel()["stopped"]  # still said in the new month
        BankConnection.objects.update(last_synced_at=timezone.now())
        assert late_fee_auto.run() == 1 and fees().get().period == "2027-07"
        assert not late_fee_auto.panel()["stopped"]


def test_a_month_late_before_it_was_turned_on_is_not_reached_back_for(f):
    turn_on(LATE_FEES, by=f["board"], second=f["board2"], limits=LIMITS, days=0)
    with time_machine.travel(datetime.datetime(2027, 8, 3, 16, tzinfo=datetime.UTC), tick=True):
        BankConnection.objects.update(last_synced_at=timezone.now())
        assert late_fee_auto.run() == 0 and not fees().exists()


def test_a_stop_ends_once_people_posted_the_fees(f):
    row = on(f, homes=0)
    late_fee_auto.run()
    assert late_fee_auto.panel()["stopped"]
    services.post_late_fees(year=2027, month=7, actor=f["board"], on=DAY)
    assert late_fee_auto.run() == 0 and not late_fee_auto.panel()["stopped"]
    assert steps(outcome="cleared").get().standing == row


def test_a_former_owners_charge_is_a_persons(f):
    on(f)
    with mock.patch("ledger.accounts.current_account_id", return_value=999_999):
        assert late_fee_auto.run() == 0
    assert steps(outcome="held").get().reason == late_fee_auto.SOLD and not fees().exists()


def test_month_close_and_the_fee_schedule_know_an_uncited_fee_is_not_charged(f):
    from ledger import fee_schedule
    from ledger.books import close

    assert not close._late_fee_check("2027-07").skipped
    with uncited(), mock.patch.object(fee_schedule, "_cited", return_value=(25_00, "")):
        assert "no board resolution" in close._late_fee_check("2027-07").skipped
        assert fee_schedule._late_fee({}, False).status == fee_schedule.NOT_CHARGED


def test_a_typed_fee_counts_for_one_month_only(f):
    on(f)
    with time_machine.travel(datetime.datetime(2027, 8, 20, 16, tzinfo=datetime.UTC), tick=True):
        BankConnection.objects.update(last_synced_at=timezone.now())
        services.post_monthly_assessments(year=2027, month=8, actor=SYSTEM)
        services.post_charge(
            lot=f["late"],
            kind=EntryKind.LATE_FEE,
            amount_cents=25_00,
            description="Late fee July",
            posted_on=datetime.date(2027, 8, 2),
            actor=f["board"],
        )
        late_fee_auto.run()
        assert set(fees(f["late"]).values_list("period", flat=True)) == {"", "2027-08"}


def test_the_board_sees_and_posts_last_months_fee_the_portal_left(f, client):
    on(f)
    with mock.patch("payments.bank_status.all_processing_cents", return_value=45_00):
        late_fee_auto.run()
    with time_machine.travel(datetime.datetime(2027, 8, 3, 16, tzinfo=datetime.UTC), tick=True):
        assert [r["lot"] for r in late_fee_auto.rows(timezone.localdate())] == [f["late"]]
        n = late_fee_auto.post_by_hand(timezone.localdate(), actor=f["board"])
        assert n == 1 and fees().get().period == "2027-07"
        assert late_fee_auto.rows(timezone.localdate()) == []
