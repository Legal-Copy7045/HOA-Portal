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
    with on_day(2027, 7, 1):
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
    assert not [i for i in items_for(f["board"]) if "Decide the late fee" in i.title]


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
    with on_day(2027, 8, 1):
        services.post_monthly_assessments(year=2027, month=8, actor=SYSTEM)
    with on_day(2027, 8, 20):
        BankConnection.objects.update(last_synced_at=timezone.now())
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


# --- Special assessment installments beside the monthly fee (release review) ------------------


def levied(f, *due):
    """A special assessment on both homes with an installment on each day; late fees apply."""
    from ledger import special_assessments as sa

    rule("special_assessment.late_fees", "true")
    with on_day(2027, 7, 1):  # posted on its due day, not later
        return sa.levy(
            title="Pond dredging",
            purpose="Dredge the pond",
            total_cents=200_00,
            due_dates=list(due),
            resolution_ref="Resolution 2026-20 (test)",
            actor=SYSTEM,
        )


def test_a_boards_special_assessment_fee_never_stands_in_for_the_monthly_one(f):
    from ledger import special_assessments as sa

    levied(f, datetime.date(2027, 7, 1))
    assert sa.post_late_fees(actor=f["board"], on=DAY) == 2
    on(f)
    assert [r["lot"] for r in late_fee_auto.rows(DAY)] == [f["late"]]
    assert late_fee_auto.run() == 1
    assert fees(f["late"]).filter(period="2027-07").count() == 1


def test_an_installment_late_before_it_was_turned_on_stays_with_people(f):
    levied(f, datetime.date(2027, 7, 1))
    turn_on(LATE_FEES, by=f["board"], second=f["board2"], limits=LIMITS, days=0)
    assert late_fee_auto._special(DAY, late_fee_auto._since()) == []
    assert late_fee_auto.run() == 0 or not fees(f["paid"]).exists()
    assert not fees(f["paid"]).exists()


def test_an_installments_fee_posts_once_and_never_after_a_typed_one(f):
    levied(f, datetime.date(2027, 7, 1))
    services.post_charge(
        lot=f["late"],
        kind=EntryKind.LATE_FEE,
        amount_cents=25_00,
        description="Late fee, pond",
        actor=f["board"],
    )
    on(f)
    assert late_fee_auto.run() == 1 and late_fee_auto.run() == 0
    assert fees(f["paid"]).count() == 1 and fees(f["late"]).count() == 1


def test_a_stop_over_installments_only_names_the_assessments_page(f):
    made = levied(f, datetime.date(2027, 7, 1))
    services.record_payment(lot=f["late"], amount_cents=45_00, received_on=DAY, actor=f["board"])
    on(f, homes=0)
    with mock.patch.object(
        late_fee_auto, "_months", return_value={}
    ):  # nobody is late on the monthly charge
        mail.outbox.clear()
        with TestCase.captureOnCommitCallbacks(execute=True):
            assert late_fee_auto.run() == 0
        page = reverse("special_assessment_detail", args=[made.pk])
        told = [m for m in mail.outbox if "Late fees were not posted" in m.subject]
        assert page in told[0].body and "late-this-month" not in told[0].body
        assert [i.url for i in items_for(f["board"]) if "did not post" in i.title] == [page]


# --- An owner pays on the day they send it (owner's rule, 2026-12-25) --------------------------


def bank_payment(lot, cents, sent, charges=()):
    """A bank payment started on ``sent`` that has not cleared."""
    from core.policy import roles_for
    from ledger.accounts import current_account_id
    from payments.models import CheckoutState, Method, PendingCheckout

    payer = make_member(lots=[lot])
    at = datetime.datetime.combine(sent, datetime.time(22), tzinfo=timezone.get_default_timezone())
    return PendingCheckout.objects.create(
        nonce=f"n-{lot.pk}-{sent}-{cents}",
        lot=lot,
        account_id=current_account_id(lot.pk),
        user=payer,
        person_id=roles_for(payer).person_id,
        method=Method.BANK,
        charge_ids=[c.pk for c in charges],
        base_cents=cents,
        total_cents=cents,
        state=CheckoutState.PROCESSING,
        created_at=at,
        state_changed_at=at,
        expires_at=at + datetime.timedelta(days=1),
    )


@pytest.mark.parametrize(
    ("day", "cents", "late"),
    [(16, 45_00, False), (17, 45_00, True), (16, 44_99, True)],
    ids=["last day in time", "a day late", "not all of it"],
)
def test_a_bank_payment_counts_on_the_day_it_was_sent(f, day, cents, late):
    bank_payment(f["late"], cents, datetime.date(2027, 7, day))
    lots = [r["lot"] for r in services.late_fee_candidates(year=2027, month=7, on=DAY)]
    assert lots == ([f["late"]] if late else [])
    assert services.post_late_fees(year=2027, month=7, actor=f["board"], on=DAY) == int(late)


def test_money_sent_for_another_charge_does_not_pay_the_month(f):
    other = services.post_charge(
        lot=f["late"],
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=45_00,
        description="Gate key",
        actor=SYSTEM,
    )
    bank_payment(f["late"], 45_00, datetime.date(2027, 7, 10), charges=[other])
    # The law puts July, past due by now, before the charge they chose (D-LAW-ORDER).
    assert not services.late_fee_candidates(year=2027, month=7, on=DAY)
    rule("ledger.assessments_before_fees", "true")  # a Declaration with its own order
    assert services.late_fee_candidates(year=2027, month=7, on=DAY)


def test_the_fee_follows_once_the_payment_failed(f):
    from payments.models import CheckoutState

    on(f)
    paying = bank_payment(f["late"], 45_00, datetime.date(2027, 7, 14))
    assert late_fee_auto.run() == 0 and not steps(outcome="held").exists()
    paying.state = CheckoutState.FAILED
    paying.save()
    assert late_fee_auto.run() == 1 and fees().get().lot == f["late"]


def test_an_installment_paid_in_time_gets_no_fee(f):
    from ledger import special_assessments as sa

    levied(f, datetime.date(2027, 7, 1))
    assert {r["lot"] for r in sa.late_fee_candidates(DAY)} == {f["late"], f["paid"]}
    bank_payment(f["late"], 145_00, datetime.date(2027, 7, 10))
    assert {r["lot"] for r in sa.late_fee_candidates(DAY)} == {f["paid"]}


def test_a_month_looked_at_after_its_end_counts_what_cleared_since():
    """Month close asks about the end of the month; the payment cleared after it."""
    from payments.models import CheckoutState, PendingCheckout, StripePayment

    lot, board = owned_lot(), make_member(board=True)
    for key, value in (("dues.monthly_cents", 45_00), ("late_fee.cents", 25_00)):
        rule(key, value)
    rule("late_fee.grace_days", 20)
    services.post_monthly_assessments(year=2027, month=6, actor=SYSTEM)
    end = datetime.date(2027, 6, 30)
    paying = bank_payment(lot, 45_00, datetime.date(2027, 6, 20))
    entry = services.record_payment(
        lot=lot, amount_cents=45_00, received_on=datetime.date(2027, 7, 2), actor=board
    )
    assert not services.late_fee_candidates(year=2027, month=6, on=end)  # sent in time
    PendingCheckout.objects.unscoped("t").filter(pk=paying.pk).update(state=CheckoutState.PAID)
    assert services.late_fee_candidates(year=2027, month=6, on=end)  # nothing says whose it is
    StripePayment.objects.create(
        checkout=paying,
        lot=lot,
        entry=entry,
        payment_intent_id="pi_t",
        charge_id="ch_t",
        method="bank",
        base_cents=45_00,
    )
    assert not services.late_fee_candidates(year=2027, month=6, on=end)
    services.reverse_entry(entry, reason="Came back", actor=board)
    assert services.late_fee_candidates(year=2027, month=6, on=end)


# --- Grace days that end in the next month -----------------------------------------------------


@pytest.mark.parametrize("automatic", [True, False], ids=["by itself", "by hand"])
def test_a_month_whose_grace_ends_in_the_next_one_gets_its_fee_once(f, automatic):
    """Due on the 1st with 30 days of grace: July falls late on August 1."""
    rule("late_fee.grace_days", 30)
    if automatic:
        on(f)
    assert late_fee_auto.rows(DAY) == []
    for day in (1, 2, 9):
        at = datetime.datetime(2027, 8, day, 16, tzinfo=datetime.UTC)
        with time_machine.travel(at, tick=True):
            BankConnection.objects.update(last_synced_at=timezone.now())
            today = timezone.localdate()
            if automatic:
                late_fee_auto.run()
            else:
                assert len(late_fee_auto.rows(today)) == (day == 1)
                late_fee_auto.post_by_hand(today, actor=f["board"])
    assert [(e.lot, e.period) for e in fees()] == [(f["late"], "2027-07")]


def on_day(year, month, day):
    at = datetime.datetime(year, month, day, 16, tzinfo=datetime.UTC)
    return time_machine.travel(at, tick=True)


def test_turning_it_on_keeps_last_months_fees_nobody_posted_yet(f):
    """July falls late on August 1; the board turns the automation on on August 9."""
    rule("late_fee.grace_days", 30)
    with on_day(2027, 8, 9):
        BankConnection.objects.update(last_synced_at=timezone.now())
        assert [r["lot"] for r in late_fee_auto.rows(timezone.localdate())] == [f["late"]]
        turn_on(LATE_FEES, by=f["board"], second=f["board2"], limits=LIMITS, days=0)
        assert late_fee_auto.run() == 1
    assert fees().get().period == "2027-07"


@pytest.mark.parametrize("ending", ["failed", "returned", "neither"])
def test_a_payment_that_fell_through_next_month_still_gets_the_fee(f, ending):
    """Late from July 17, held by a payment sent on the 14th until the bank refused it."""
    from payments.models import CheckoutState, EventKind, StripeEvent, StripePayment

    paying = bank_payment(f["late"], 45_00, datetime.date(2027, 7, 14))
    with on_day(2027, 8, 3):
        if ending == "neither":
            assert late_fee_auto.rows(timezone.localdate()) == []
            return
        paying.state = CheckoutState.FAILED if ending == "failed" else CheckoutState.PAID
        paying.state_changed_at = timezone.now()
        paying.save()
        if ending == "returned":
            entry = services.record_payment(
                lot=f["late"],
                amount_cents=45_00,
                received_on=datetime.date(2027, 7, 21),
                actor=f["board"],
            )
            payment = StripePayment.objects.create(
                checkout=paying,
                lot=f["late"],
                entry=entry,
                payment_intent_id="pi_t",
                charge_id="ch_t",
                method="bank",
                base_cents=45_00,
            )
            assert late_fee_auto.rows(timezone.localdate()) == []
            services.reverse_entry(entry, reason="Came back", actor=f["board"])
            StripeEvent.objects.create(
                kind=EventKind.RETURNED, payment=payment, stripe_id="ch_t", amount_cents=45_00
            )
        assert [r["lot"] for r in late_fee_auto.rows(timezone.localdate())] == [f["late"]]
        assert late_fee_auto.post_by_hand(timezone.localdate(), actor=f["board"]) == 1
    assert fees().get().period == "2027-07"


# --- After the outside review of 0.189.0 (#749) ------------------------------------------------


def test_sixty_grace_days_still_reach_the_month(f):
    """June's dues fall late on August 1, July's on August 31. The home that paid a month
    in full before August 1 gets no fee for June (D-LAW-ORDER)."""
    rule("late_fee.grace_days", 60)
    services.post_monthly_assessments(year=2027, month=6, actor=SYSTEM)
    with on_day(2027, 8, 20):
        rows = late_fee_auto.rows(timezone.localdate())
        assert [(r["lot"], r["entry"].period) for r in rows] == [(f["late"], "2027-06")]
    with on_day(2027, 9, 1):
        months = late_fee_auto._months(timezone.localdate(), datetime.date(2027, 8, 1))
        assert [r["lot"] for r in months[(2027, 7)]] == [f["late"]]


def test_the_limit_holds_when_the_amount_goes_up_meanwhile(f):
    on(f)
    with mock.patch.object(late_fee_auto, "_problem", return_value=""):  # checked before
        rule("late_fee.cents", LIMITS["fee_cents"] + 1)
        assert late_fee_auto.run() == 0
    assert not fees().exists()


def test_only_the_homes_that_were_checked_are_charged(f):
    n = services.post_late_fees(
        year=2027, month=7, actor=f["board"], on=DAY, only_lots=frozenset({f["paid"].pk})
    )
    assert n == 0 and not fees().exists()


def test_a_fee_typed_on_the_sellers_account_is_not_the_buyers(f):
    row = late_fee_auto.rows(DAY)
    with mock.patch.object(late_fee_auto, "_typed", return_value={(f["late"].pk, -1, DAY)}):
        on(f)
        assert late_fee_auto.rows(DAY) == row
    typed = {(f["late"].pk, row[0]["account_id"], DAY)}
    with mock.patch.object(late_fee_auto, "_typed", return_value=typed):
        assert late_fee_auto.rows(DAY) == []


def test_a_fee_typed_the_day_after_the_next_month_fell_late_is_that_months(f):
    """July is late from July 17 and August from August 17: August 18 is August's."""
    on(f)
    account = late_fee_auto.rows(DAY)[0]["account_id"]
    typed = {(f["late"].pk, account, datetime.date(2027, 8, 18))}
    with on_day(2027, 8, 1):
        services.post_monthly_assessments(year=2027, month=8, actor=SYSTEM)
    with on_day(2027, 8, 20), mock.patch.object(late_fee_auto, "_typed", return_value=typed):
        months = late_fee_auto._months(timezone.localdate(), datetime.date(2027, 7, 1))
    assert [r["lot"] for r in months[(2027, 7)]] == [f["late"]]
    assert [r["lot"] for r in months[(2027, 8)]] == [f["paid"]]


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize(
    ("placed", "lifted", "charged"),
    [((7, 10), (7, 19), False), ((7, 25), (8, 2), False), ((7, 1), (7, 9), True)],
    ids=["fell due during it", "began later that month", "over before it fell due"],
)
def test_no_fee_for_the_time_on_hold_after_it_is_lifted(f, automatic, placed, lifted, charged):
    """#743 point 1: neither by the portal nor on the board's list and button."""
    if automatic:
        on(f)
    with on_day(2027, *placed):
        collection_holds.place(f["late"], reason="hardship", actor=f["board"])
    with on_day(2027, *lifted):
        collection_holds.lift(f["late"], actor=f["board"])
    with on_day(2027, 8, 3):
        late = services.late_fee_candidates(year=2027, month=7)
        assert [r["lot"] for r in late] == ([f["late"]] if charged else [])
        if automatic:
            services.post_late_fees(year=2027, month=7, actor=f["board"])
            assert fees().exists() == charged


def test_a_sellers_hold_spares_no_buyer_and_one_without_owners_ends_at_the_sale(f):
    from core.scoping import system_access
    from ledger.accounts import current_account_id
    from ledger.models_auto import CollectionHold

    account = current_account_id(f["late"].pk)
    with system_access("t"):
        CollectionHold.objects.create(
            lot=f["late"],
            reason="hardship",
            recorded_by=f["board"],
            recorded_at=timezone.now() - datetime.timedelta(days=9000),
        )
    assert collection_holds.in_force(f["late"].pk) is None  # nobody's then, bought since
    assert not collection_holds.PastHolds().cover(f["late"].pk, account, DAY)
    with system_access("t"):
        row = CollectionHold.objects.create(
            lot=f["late"], reason="hardship", account_id=account, recorded_by=f["board"]
        )
    assert collection_holds.in_force(f["late"].pk) == row
    assert not collection_holds.PastHolds().cover(f["paid"].pk, account, DAY)


@pytest.mark.parametrize(("sold", "spared"), [(0, False), (1, True)])
def test_a_hold_ends_the_day_before_the_sale(f, sold, spared):
    from community.models import Account
    from core.scoping import system_access
    from ledger.accounts import current_account_id
    from ledger.models_auto import CollectionHold

    account = current_account_id(f["late"].pk)
    with system_access("t"):
        CollectionHold.objects.create(
            lot=f["late"],
            reason="hardship",
            account_id=account,
            recorded_by=f["board"],
            recorded_at=timezone.make_aware(datetime.datetime(2027, 7, 5, 12)),
        )
        closed = DAY + datetime.timedelta(days=sold)
        Account.objects.filter(pk=account).update(closed_on=closed)
    assert collection_holds.PastHolds().cover(f["late"].pk, account, DAY) is spared


def test_a_failed_payment_brings_back_only_a_fee_it_would_have_paid(f):
    """#743 point 2, #749 point 25."""
    from payments.models import CheckoutState

    small = bank_payment(f["late"], 10_00, datetime.date(2027, 7, 14))
    with on_day(2027, 8, 3):
        small.state, small.state_changed_at = CheckoutState.FAILED, timezone.now()
        small.save()
        assert late_fee_auto.rows(timezone.localdate()) == []
        rest = bank_payment(f["late"], 35_00, datetime.date(2027, 7, 14))
        assert rest.state == CheckoutState.PROCESSING
        # Together they paid all of it, so the fee follows the one that failed.
        assert [r["lot"] for r in late_fee_auto.rows(timezone.localdate())] == [f["late"]]


@pytest.mark.parametrize(("heard", "late"), [((0, 20), False), ((9, 0), True)])
def test_a_payment_counts_from_when_it_was_sent_not_when_its_page_was_opened(f, heard, late):
    """#749 point 24: the page opened on the last day in time stays open for a day."""
    paying = bank_payment(f["late"], 45_00, datetime.date(2027, 7, 16))
    day = datetime.datetime(2027, 7, 17, *heard, tzinfo=timezone.get_default_timezone())
    paying.session_id, paying.state_changed_at = "cs_test_page", day
    paying.save()
    assert bool(services.late_fee_candidates(year=2027, month=7, on=DAY)) == late
    paying.session_id = None  # an automatic payment has no page: sent when it was made
    paying.save()
    assert not services.late_fee_candidates(year=2027, month=7, on=DAY)


def test_a_month_posted_late_gives_every_owner_the_grace_days(f):
    """The week's review, point 1: the grace days count from the day it was posted."""
    on(f)
    with on_day(2027, 8, 20):
        services.post_monthly_assessments(year=2027, month=8, actor=SYSTEM)
        assert [r["lot"] for r in _of(8)] == []
        late_fee_auto.run()
        assert not fees().filter(period="2027-08").exists()
        # The board's own list still shows them: a person can decide otherwise.
        assert len(services.late_fee_candidates(year=2027, month=8)) == 2
    with on_day(2027, 9, 4):
        assert _of(8) == []
    with on_day(2027, 9, 5):
        assert {r["lot"] for r in _of(8)} == {f["late"], f["paid"]}


@pytest.mark.parametrize(("cents", "late"), [(45_00, False), (44_00, True)], ids=["full", "short"])
def test_a_month_posted_late_and_paid_in_full_by_then_brings_no_fee(f, cents, late):
    """An older fee took part of the money (D-LAW-ORDER): the days that count are those the
    owners really had, from the day the month was posted."""
    on(f)
    with on_day(2027, 7, 20):
        assert late_fee_auto.run() == 1  # July's fee, still owed with July
    with on_day(2027, 8, 20):
        services.post_monthly_assessments(year=2027, month=8, actor=SYSTEM)
    services.record_payment(
        lot=f["late"],
        amount_cents=cents,
        received_on=datetime.date(2027, 8, 25),
        actor=f["board"],
    )
    with on_day(2027, 9, 5):
        assert (f["late"] in [r["lot"] for r in _of(8)]) == late


def test_a_month_posted_six_weeks_late_still_falls_late(f):
    on(f)
    with on_day(2027, 9, 20):
        services.post_monthly_assessments(year=2027, month=8, actor=SYSTEM)
    with on_day(2027, 10, 5):
        assert _of(8) == []
    with on_day(2027, 10, 6):
        assert len(_of(8)) == 2


def _of(month: int) -> list[dict]:
    today = timezone.localdate()
    return late_fee_auto._months(today, late_fee_auto._since()).get((2027, month), [])


@pytest.mark.parametrize(
    ("posted", "typed", "looked"),
    [((8, 20), (8, 25), (9, 6)), ((8, 20), (9, 20), (9, 24)), ((9, 20), (10, 7), (10, 9))],
    ids=["before the portals day", "weeks after it", "posted six weeks late"],
)
def test_a_fee_typed_for_a_month_posted_late_is_not_charged_again(f, posted, typed, looked):
    """The board's list shows a month posted late from its due day, so people may type it then."""
    on(f)
    with on_day(2027, *posted):
        services.post_monthly_assessments(year=2027, month=8, actor=SYSTEM)
    with on_day(2027, *typed):
        services.post_charge(
            lot=f["late"],
            kind=EntryKind.LATE_FEE,
            amount_cents=25_00,
            description="Late fee August",
            actor=f["board"],
        )
    with on_day(2027, *looked):
        assert {r["lot"] for r in _of(8)} == {f["paid"]}


def test_one_typed_fee_spares_one_of_two_late_months(f):
    """September 20 can be August's, posted late, or September's: only August is spared."""
    on(f)
    with on_day(2027, 8, 20):
        services.post_monthly_assessments(year=2027, month=8, actor=SYSTEM)
    with on_day(2027, 9, 1):
        services.post_monthly_assessments(year=2027, month=9, actor=SYSTEM)
    account = late_fee_auto.rows(DAY)[0]["account_id"]
    typed = [(f["late"].pk, account, datetime.date(2027, 9, 20))]
    with on_day(2027, 9, 24), mock.patch.object(late_fee_auto, "_typed", return_value=typed):
        assert {r["lot"] for r in _of(8)} == {f["paid"]}
        assert f["late"] in {r["lot"] for r in _of(9)}


def test_an_installments_fee_typed_before_it_was_turned_on_counts(f):
    levied(f, datetime.date(2027, 7, 1))
    on(f)
    typed = {
        (lot.pk, r["account_id"], datetime.date(2027, 7, 18))
        for lot in (f["late"], f["paid"])
        for r in late_fee_auto._special(DAY, datetime.date(2027, 7, 1))
        if r["lot"] == lot
    }
    assert len(typed) == 2
    # Posted late: its own day is July 25, the board's list had it from July 17.
    with (
        mock.patch.object(late_fee_auto, "_counted", side_effect=_later),
        mock.patch.object(late_fee_auto, "_typed", return_value=typed) as asked,
    ):
        assert late_fee_auto._special(DAY, datetime.date(2027, 7, 20)) == []
    asked.assert_called_once_with(datetime.date(2027, 7, 17))


def _later(late, today):
    week = datetime.timedelta(days=8)
    return [r | {"late_from": r["late_from"] + week, "by_due_day": r["late_from"]} for r in late]


def test_a_hold_on_the_portals_later_day_spares_the_fee(f):
    on(f)
    with on_day(2027, 8, 20):
        services.post_monthly_assessments(year=2027, month=8, actor=SYSTEM)
    with on_day(2027, 9, 2):
        collection_holds.place(f["late"], reason="hardship", actor=f["board"])
    with on_day(2027, 9, 8):
        collection_holds.lift(f["late"], actor=f["board"])
    with on_day(2027, 9, 9):
        assert {r["lot"] for r in _of(8)} == {f["paid"]}


@pytest.mark.parametrize("reason", ["bankruptcy", "hardship"])
def test_only_a_bankruptcy_hold_goes_on_after_the_sale(f, reason):
    from community.models import Account
    from ledger.accounts import current_account_id

    account = current_account_id(f["late"].pk)
    with on_day(2027, 7, 5):
        collection_holds.place(f["late"], reason=reason, actor=f["board"])
    Account.objects.unscoped("t").filter(pk=account).update(closed_on=datetime.date(2027, 7, 10))
    covered = collection_holds.PastHolds().cover(f["late"].pk, account, datetime.date(2027, 7, 17))
    assert covered is (reason == "bankruptcy")
    # Also when it was placed after the month the fee fell due.
    june = datetime.date(2027, 6, 17)
    covered = collection_holds.PastHolds().cover(f["late"].pk, account, june)
    assert covered is (reason == "bankruptcy")


@pytest.mark.parametrize("change", ["turned off", "limit", "hold"])
def test_a_change_during_the_run_stops_the_fees_not_saved_yet(f, change):
    row = on(f)
    wanted = services.late_fee_candidates

    def meanwhile(**which):
        late = wanted(**which)
        if late and change == "turned off":
            standing.stop(row.pk, actor=f["board"])
        elif late and change == "limit":
            standing.propose(LATE_FEES, limits=LIMITS | {"homes": 1}, actor=f["board"])
        elif late:
            collection_holds.place(f["late"], reason="hardship", actor=f["board"])
        return late

    state = late_fee_auto.approved()
    with mock.patch.object(services, "late_fee_candidates", side_effect=meanwhile):
        n = services.post_late_fees(year=2027, month=7, actor=SYSTEM, on=DAY, approval=state)
    assert n == 0 and not fees().exists()
