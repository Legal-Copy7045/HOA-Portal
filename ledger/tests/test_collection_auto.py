"""The reminder and first two collection notices go out by themselves
(D-COLLECT-AUTO), and holds on a home. A fake PostGrid; fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms.models import ServiceSend
from comms.tests.test_print_mail import w  # noqa: F401  (fixture)
from comms.tests.worker import run_sends
from community import services as community
from community.models import Role
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import accounting, bank_news, collection_auto, collection_holds, services
from ledger import collection_policy as cp
from ledger.models import (
    BankConnection,
    CollectionAutoStep,
    CollectionHold,
    CollectionLetter,
    CourtesyReminder,
    EntryKind,
    LedgerEntry,
)
from ledger.tests.test_former_owners import _consent
from ledger.tests.test_former_owners import w as sold  # noqa: F401  (fixture)
from operations import standing
from operations.standing_specs import COLLECTION
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate
CITE = "Board resolution 2027-02 (test)"
LIMITS = {"day_notices": 5, "owed_cents": 1_000_00, "batch_cents": 40_00, "bank_days": 3}


def ago(days):
    return TODAY() - datetime.timedelta(days=days)


def rule(key, value):
    community.set_rule(key=key, value=str(value), citation=CITE, actor=SYSTEM)


def owe(lot, days=40, cents=150_00):
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=cents,
        description="Assessment share (test)",
        posted_on=ago(days),
        actor=SYSTEM,
    )


@pytest.fixture
def c(w, monkeypatch):  # noqa: F811
    """A cited policy, assessments under way, the bank seen today, one home 40 days late."""
    from core import environment

    monkeypatch.setattr(environment, "is_production", lambda: False)
    for step, days in (("reminder", 15), ("first_notice", 30), ("second_notice", 60)):
        rule(f"collections.{step}_days", days)
    rule("collections.final_notice_days", 90)
    rule("golive.first_charge_on", ago(200))
    BankConnection.objects.create(
        provider="file",
        display_name="Operating",
        created_by=w["board"],
        last_synced_at=timezone.now(),
    )
    owe(w["lot_a"])
    return w


@pytest.fixture
def due(c):
    """The first notice is due: the reminder went ten days ago."""
    CourtesyReminder.objects.create(
        lot=c["lot_a"],
        period=ago(10).strftime("%Y-%m"),
        amount_cents=150_00,
        sent_at=timezone.now() - datetime.timedelta(days=10),
    )
    return c


def on(c, days=70, **limits):
    return turn_on(
        COLLECTION,
        by=c["board"],
        second=c["board2"],
        limits=LIMITS | limits,
        category=c["postage"],
        days=days,
    )


def steps(**which):
    return CollectionAutoStep.objects.unscoped("test").filter(**which)


def letters():
    return CollectionLetter.objects.unscoped("test")


def held_reason(c, lot="lot_a"):
    return steps(lot=c[lot], outcome="held").first().reason


def titles(user):
    return [f"{i.title}: {i.detail}" for i in items_for(user)]


# --- Off, and when it may be turned on ----------------------------------------------------


def test_off_until_the_board_turns_it_on(due):
    assert collection_auto.run() == "off"
    assert not letters().exists() and not steps().exists()


def test_one_notice_by_hand_comes_first(due):
    assert "Send one collection notice" in collection_auto.not_ready()
    with pytest.raises(standing.StandingError, match="Send one collection notice"):
        standing.propose(
            COLLECTION, limits=LIMITS, category_id=due["postage"].pk, actor=due["board"]
        )
    from comms import print_mail

    result = cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])
    print_mail.send(result.mailing, actor=due["board"], category=due["postage"])
    run_sends(result.mailing)
    assert collection_auto.not_ready() == ""


def test_an_uncited_policy_or_no_bank_information_is_not_ready(due):
    community.set_rule(key="collections.reminder_days", value="15", citation="x", actor=SYSTEM)
    with mock.patch.object(
        cp, "steps", return_value=[{"key": cp.FIRST, "days": 3, "citation": ""}]
    ):
        assert "citation" in collection_auto.not_ready()
    with mock.patch.object(bank_news, "seen_until", return_value=None):
        assert "bank account" in collection_auto.not_ready()


# --- The steps go -------------------------------------------------------------------------


def test_the_reminder_then_the_first_notice_a_week_later(c):
    on(c)
    assert collection_auto.run() == "1 sent"
    assert CourtesyReminder.objects.unscoped("t").filter(lot=c["lot_a"]).count() == 1
    assert steps(outcome="sent").get().step == cp.REMINDER
    assert collection_auto.run() == "0 sent" and not letters().exists()
    day = TODAY() + datetime.timedelta(days=collection_auto.AFTER_REMINDER)
    assert [t.lot for t in collection_auto._due(day)] == [c["lot_a"]]


def test_the_first_notice_goes_by_paper_and_email_under_the_boards_approval(due):
    row = on(due)
    mail.outbox.clear()
    assert collection_auto.run() == "1 sent"
    letter = letters().get()
    assert letter.generated_by is None and letter.case.opened_by is None
    send = ServiceSend.objects.unscoped("t").get()
    assert send.requested_by is None and send.standing == row
    step = steps(outcome="sent").get()
    assert step.letter == letter and step.estimated_cents > 0
    run_sends(send.mailing)
    assert len(due["fake"].letters()) == 1
    event = AuditEvent.objects.get(action="collections.auto_step")
    assert event.metadata["standing_id"] == row.pk and event.actor is None
    assert collection_auto.run() == "0 sent" and letters().count() == 1  # once


def test_it_never_goes_past_the_second_notice(due):
    from core import policy

    row = cp.timeline(due["lot_a"], today=TODAY())
    row.next_key, row.due_on = cp.FINAL, ago(1)
    with mock.patch.object(cp, "timelines", return_value={due["lot_a"].pk: row}):
        on(due)
        assert collection_auto.run() == "0 sent"
    assert not letters().exists() and policy.can(due["board"], "collections.refer")


# --- What waits for a person -----------------------------------------------------------


@pytest.mark.parametrize("reason", ["hardship", "dispute", "bankruptcy", "payment"])
def test_a_home_on_hold_gets_nothing_from_anyone(due, reason):
    collection_holds.place(due["lot_a"], reason=reason, actor=due["manager"])
    on(due)
    assert collection_auto.run() == "0 sent"
    with pytest.raises(ValueError):
        cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])
    case = services.open_case(lot=due["lot_a"], actor=due["board"])
    with pytest.raises(ValueError, match="on hold"):
        accounting.generate_case_letter(case, actor=due["board"])
    assert not letters().exists()


def test_a_payment_on_its_way_waits_and_shows(due):
    with mock.patch("payments.bank_status.all_processing_cents", return_value=150_00):
        on(due)
        assert collection_auto.run() == "0 sent"
        assert held_reason(due) == collection_auto.ON_ITS_WAY
        assert collection_auto.run() == "0 sent" and steps().count() == 1  # said once
    assert not [t for t in titles(due["board"]) if "First notice" in t]  # nothing to do


@pytest.mark.parametrize(
    ("name", "value", "why"),
    [("retry_cents", 150_00, "RETRY"), ("posted_late_cents", {"2026-05": 150_00}, "POSTED_LATE")],
)
def test_an_automatic_payment_about_to_be_made_waits(due, name, value, why):
    with mock.patch(f"payments.autopay.{name}", return_value=value):
        on(due)
        assert collection_auto.run() == "0 sent"
        assert held_reason(due) == getattr(collection_auto, why)
    assert not letters().exists()


def test_the_page_says_why_the_portal_waits(due, client):
    deposit(150_00, "ZELLE FROM SPOUSE LLC")
    on(due)
    collection_auto.run()
    assert not [t for t in titles(due["board"]) if "First notice" in t]
    client.force_login(due["board"])
    page = client.get(reverse("collections")).content.decode()
    assert "The portal sends it later: a bank deposit that names nobody" in page


def test_a_deposit_that_may_be_theirs_waits(due):
    from ledger.accounts import current_account_id

    account = current_account_id(due["lot_a"].pk)
    with mock.patch("ledger.statement_checks._deposits", return_value={account}):
        on(due)
        collection_auto.run()
    assert held_reason(due) == collection_auto.DEPOSIT


def test_a_billing_question_waits(due):
    from operations.models import OwnerRequest, RequestType

    with system_access("test"):
        OwnerRequest.objects.create(
            lot=due["lot_a"],
            request_type=RequestType.BILLING,
            subject="Why this charge?",
            description="It looks wrong.",
            requested_by=due["owner_a"],
        )
    on(due)
    collection_auto.run()
    assert held_reason(due) == collection_auto.QUESTION


def test_a_home_over_the_limit_waits(due):
    on(due, owed_cents=100_00)
    collection_auto.run()
    assert "owes more than" in held_reason(due) and not letters().exists()


def test_a_board_members_home_waits(due):
    community.record_ownership(
        person=due["board"].person, lot=due["lot_a"], start_date=ago(300), actor=SYSTEM
    )
    on(due)
    collection_auto.run()
    assert held_reason(due) == collection_auto.BOARD_HOME


def test_a_letter_over_the_cost_limit_leaves_nothing_behind(due):
    on(due, batch_cents=10)
    mail.outbox.clear()
    assert collection_auto.run() == "0 sent"
    assert "over the" in held_reason(due)
    assert not letters().exists() and not ServiceSend.objects.unscoped("t").exists()
    assert cp.timeline(due["lot_a"], today=TODAY()).next_key == cp.FIRST


def test_a_home_without_a_usable_address_waits(due):
    from community.models import ContactProfile

    with system_access("test"):
        due["lot_a"].street_address = "1 Alpha Way"
        due["lot_a"].save()
        ContactProfile.objects.filter(person=due["owner_a"].person).update(mailing_address="")
    on(due)
    assert collection_auto.run() == "0 sent"
    assert not letters().exists() and steps(outcome="held").count() == 1


# --- The whole day stops --------------------------------------------------------------


def test_old_bank_information_stops_the_day_and_tells_the_board_once(due):
    BankConnection.objects.update(last_synced_at=timezone.now() - datetime.timedelta(days=9))
    on(due)
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        assert collection_auto.run() == "stopped" == collection_auto.run()
    assert not letters().exists()
    told = [m for m in mail.outbox if "Collection notices were not sent" in m.subject]
    assert told and len(told) == len({tuple(m.to) for m in told})  # once each
    assert any("newest bank information" in t for t in titles(due["board"]))


def test_more_notices_than_the_board_allows_go_out_over_several_days(due):
    owe(due["lot_b"], days=35)
    CourtesyReminder.objects.create(
        lot=due["lot_b"],
        period=ago(10).strftime("%Y-%m"),
        amount_cents=150_00,
        sent_at=timezone.now() - datetime.timedelta(days=10),
    )
    on(due, day_notices=1)
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        assert collection_auto.run() == "1 sent"
    assert steps(outcome="sent").get().lot == due["lot_a"]  # the longest due
    assert held_reason(due, "lot_b") == collection_auto.TURN
    told = [m for m in mail.outbox if "over several days" in m.subject]
    assert told and "1 follow on the next working days" in " ".join(told[0].body.split())
    assert not [t for t in titles(due["board"]) if "First notice" in t]
    mail.outbox.clear()
    assert collection_auto.run() == "0 sent"  # once more the same day: the day is full
    with time_machine.travel(timezone.now() + datetime.timedelta(days=1), tick=True):
        BankConnection.objects.update(last_synced_at=timezone.now())
        with TestCase.captureOnCommitCallbacks(execute=True):
            assert collection_auto.run() == "1 sent"
    assert {s.lot for s in steps(outcome="sent")} == {due["lot_a"], due["lot_b"]}
    assert not [m for m in mail.outbox if "over several days" in m.subject]  # said once


def test_nothing_before_the_first_charge(due):
    rule("golive.first_charge_on", TODAY() + datetime.timedelta(days=30))
    on(due)
    assert collection_auto.run() == "nothing" and not letters().exists()


def test_turned_off_by_one_board_member(due):
    row = on(due)
    standing.stop(row.pk, actor=due["board2"])
    assert collection_auto.run() == "off"


# --- What people see --------------------------------------------------------------------


def test_people_are_not_asked_while_the_portal_looks_after_it(due, client):
    on(due, days=1)
    assert not [t for t in titles(due["board"]) if "First notice" in t]
    client.force_login(due["board"])
    page = client.get(reverse("collections")).content.decode()
    assert 'data-testid="auto-taking"' in page


def test_the_automations_page_names_no_home(due, client):
    on(due)
    collection_auto.run()
    client.force_login(due["board"])
    page = client.get(reverse("automations")).content.decode()
    assert "First notice sent" in page and due["lot_a"].label not in page


def test_an_undelivered_send_reaches_the_board(due):
    on(due)
    collection_auto.run()
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        collection_auto.failed(ServiceSend.objects.unscoped("t").get())
    assert "A collection notice was not mailed" in mail.outbox[0].subject
    assert due["lot_a"].label not in mail.outbox[0].body


# --- Holds --------------------------------------------------------------------------------


def test_the_board_lifts_a_hold_and_the_manager_does_not(c):
    lot = c["lot_a"]
    with pytest.raises(ValueError, match="Choose the reason"):
        collection_holds.place(lot, reason="", actor=c["manager"])
    with pytest.raises(ValueError, match="Say why"):
        collection_holds.place(lot, reason="other", actor=c["manager"])
    collection_holds.place(lot, reason="dispute", note="Reads the bill", actor=c["manager"])
    assert collection_holds.in_force(lot.pk).reason == "dispute"
    with pytest.raises(PermissionDenied):
        collection_holds.lift(lot, actor=c["manager"])
    collection_holds.lift(lot, actor=c["board"])
    assert collection_holds.in_force(lot.pk) is None and not collection_holds.in_force_map()
    with pytest.raises(ValueError, match="not on hold"):
        collection_holds.lift(lot, actor=c["board"])
    events = AuditEvent.objects.filter(action="collections.hold")
    assert [e.metadata["step"] for e in events.order_by("id")] == ["placed", "lifted"]
    assert "Reads the bill" not in str([e.metadata for e in events])


def test_nobody_holds_or_lifts_their_own_home(c):
    community.record_ownership(
        person=c["board"].person, lot=c["lot_a"], start_date=ago(300), actor=SYSTEM
    )
    with pytest.raises(ValueError):
        collection_holds.place(c["lot_a"], reason="hardship", actor=c["board"])
    collection_holds.place(c["lot_a"], reason="hardship", actor=c["board2"])
    with pytest.raises(ValueError):
        collection_holds.lift(c["lot_a"], actor=c["board"])


def test_a_hold_ends_with_the_sale(c):
    from ledger.accounts import current_account_id

    collection_holds.place(c["lot_a"], reason="bankruptcy", actor=c["board"])
    other = (current_account_id(c["lot_a"].pk) or 0) + 999
    with mock.patch.object(collection_holds, "current_account_id", return_value=other):
        assert collection_holds.in_force(c["lot_a"].pk) is None


def test_owners_and_other_roles_reach_no_hold(c, client):
    lot = c["lot_a"]
    url = reverse("lot_ledger_action", args=[lot.pk, "hold"])
    for user in (c["owner_a"], c["owner_b"], make_member(roles=[Role.AUDITOR])):
        client.force_login(user)
        assert client.post(url, {"reason": "dispute"}).status_code in (403, 404)
        assert not CollectionHold.objects.for_user(user).exists()
    assert not CollectionHold.objects.unscoped("t").exists()
    collection_holds.place(lot, reason="hardship", note="Private words", actor=c["board"])
    client.force_login(c["owner_a"])
    page = client.get(reverse("my_account")).content.decode()
    assert "Private words" not in page and "on hold" not in page.lower()


def test_the_hold_on_the_homes_page(c, client):
    lot = c["lot_a"]
    client.force_login(c["board"])
    client.post(reverse("lot_ledger_action", args=[lot.pk, "hold"]), {"reason": "hardship"})
    page = client.get(reverse("lot_ledger", args=[lot.pk])).content.decode()
    assert 'data-testid="collection-hold"' in page and "Lift the hold" in page
    client.post(reverse("lot_ledger_action", args=[lot.pk, "lifthold"]), {"note": "Agreed"})
    assert collection_holds.in_force(lot.pk) is None


def test_a_hold_stops_the_courtesy_email_and_not_the_interest(c):
    collection_holds.place(c["lot_a"], reason="hardship", actor=c["board"])
    before = LedgerEntry.objects.unscoped("t").count()
    with pytest.raises(ValueError):
        cp.send_reminder(c["lot_a"], actor=c["board"])
    assert LedgerEntry.objects.unscoped("t").count() == before


def test_the_records_are_append_only(due):
    on(due)
    collection_auto.run()
    collection_holds.place(due["lot_a"], reason="hardship", actor=due["board"])
    for row in (steps().first(), CollectionHold.objects.unscoped("t").first()):
        with pytest.raises(AppendOnlyError):
            row.delete()


# --- The paper really went, and a hold reaches every way out (stand-in review) -----------------


def _second_due(c):
    """The first notice is on the case; its second is due today."""
    t = cp.timeline(c["lot_a"], today=TODAY())
    t.next_key, t.due_on, t.case = cp.SECOND, TODAY(), letters().get().case
    return t


def test_the_second_notice_waits_while_the_first_was_never_mailed(due):
    on(due)
    collection_auto.run()  # with PostGrid, not taken yet
    t = _second_due(due)
    assert collection_auto.concerns([t], 1_000_00) == {t.lot.pk: collection_auto.NOT_MAILED}
    run_sends(ServiceSend.objects.unscoped("t").get().mailing)
    assert collection_auto.concerns([t], 1_000_00) == {}


def test_a_hold_stops_a_notice_already_with_the_worker(due):
    on(due)
    collection_auto.run()
    send = ServiceSend.objects.unscoped("t").get()
    collection_holds.place(due["lot_a"], reason="bankruptcy", actor=due["board"])
    run_sends(send.mailing)
    assert not due["fake"].letters()


def test_a_hold_stops_a_prepared_notice_and_the_send_button(due):
    from comms import print_mail, sendable

    result = cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])
    key = f"{result.case.pk}-first"
    assert sendable.collection_notice(key, due["board"]) is not None
    collection_holds.place(due["lot_a"], reason="bankruptcy", actor=due["board"])
    assert sendable.collection_notice(key, due["board"]) is None
    with pytest.raises(print_mail.PrintMailError, match="on hold"):
        print_mail.check_send(result.mailing, actor=due["board"], category=due["postage"])


def test_a_hold_stops_the_dues_reminder_text(c):
    from comms import texts

    with mock.patch("ledger.collection_holds.in_force", return_value=object()):
        assert texts._will_owe(c["lot_a"].pk, TODAY(), TODAY()) is False


def test_a_stop_ends_once_people_sent_the_notices(due):
    on(due)
    with mock.patch("comms.auto_mail.service_problem", return_value="PostGrid is off"):
        assert collection_auto.run() == "stopped" and collection_auto.stopped()
    cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])
    collection_auto.run()
    assert collection_auto.stopped() is None


def test_the_second_notice_counts_from_the_day_the_first_was_mailed(due):
    from comms import papermail

    result = cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])
    papermail.record_mailed(result.mailing, mailed_on=TODAY(), actor=due["board"])
    t = _second_due(due)
    assert collection_auto._first_days([t]) == {t.lot.pk: TODAY()}
    assert collection_auto._from([t]) == {t.lot.pk: TODAY() + datetime.timedelta(days=10)}


def test_a_first_notice_sent_from_the_case_page_counts_as_mailed(due):
    from comms import document_send, papermail, sendable

    result = cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"], paper=False)
    assert collection_auto._first_mailed_on(result.case.pk) is None
    doc = sendable.collection_notice(f"{result.case.pk}-first", due["board"])
    with mock.patch("comms.services.send_if_service_ready", return_value=("manual", {})):
        mailing, _outcome, _service = document_send._mail(
            doc, "first_class", actor=due["board"], request=None
        )
    papermail.record_mailed(mailing, mailed_on=TODAY(), actor=due["board"])
    assert collection_auto._first_mailed_on(result.case.pk) == TODAY()
    from comms import print_mail

    collection_holds.place(due["lot_a"], reason="dispute", actor=due["board"])
    assert print_mail.on_hold(mailing)


def test_the_board_is_not_told_to_mail_what_a_hold_stopped(due):
    on(due)
    collection_auto.run()
    collection_holds.place(due["lot_a"], reason="bankruptcy", actor=due["board"])
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        run_sends(ServiceSend.objects.unscoped("t").get().mailing)
    told = [m for m in mail.outbox if "stopped by the hold" in m.subject]
    assert told and "print and mail it" not in told[0].body


# --- News of the bank's own, and what people read meanwhile (release review) ------------------


def _fed(c, *, errors=0, balance_on=None):
    """The bank's feed answered today."""
    from ledger.bankfeeds.models import BankFeedFetch, FeedConnection
    from ledger.models import BankBalance

    conn = BankConnection.objects.get()
    conn.feed = FeedConnection.objects.create(name="Bank", provider="simplefin", credential="x")
    conn.provider, conn.external_account_id = "simplefin", "acc-1"
    conn.save(update_fields=["feed", "provider", "external_account_id"])
    BankFeedFetch.objects.create(kind="sync", ok=True, feed=conn.feed, bridge_errors=errors)
    if balance_on is not None:
        BankBalance.objects.create(
            connection=conn, as_of=balance_on, balance_cents=1, source="simplefin"
        )


def test_a_feed_that_only_repeats_old_news_is_old_news(c):
    _fed(c, errors=1, balance_on=ago(10))
    assert bank_news.seen_until() == ago(10)
    assert "newest bank information" in bank_news.problem(3)


def test_a_feed_in_trouble_without_a_balance_date_says_nothing(c):
    _fed(c, errors=1)
    assert bank_news.seen_until() is None and bank_news.problem(3)


def test_a_feed_with_todays_balance_is_current(c):
    _fed(c, balance_on=TODAY())
    assert bank_news.seen_until() == TODAY() and bank_news.problem(0) == ""


def test_a_stop_ends_on_a_day_that_leaves_every_home_to_a_person(due):
    on(due)
    with mock.patch("comms.auto_mail.service_problem", return_value="PostGrid is off"):
        assert collection_auto.run() == "stopped" and collection_auto.stopped()
    with (
        mock.patch.object(collection_auto, "_day_problem", return_value=""),
        mock.patch.object(collection_auto, "_mail", side_effect=collection_auto._Waits("no")),
    ):
        assert collection_auto.run() == "0 sent"
    assert steps(outcome="held").exists() and collection_auto.stopped() is None


def test_a_step_the_portal_is_only_waiting_to_take_is_not_a_persons(due):
    row = on(due)
    t = _due_line(due)
    CollectionAutoStep.objects.create(
        standing=row, lot=t.lot, step=cp.FIRST, outcome="held", reason="old"
    )
    assert collection_auto.notes([t]) == {t.lot.pk: (False, "old")}
    later = {t.lot.pk: TODAY() + datetime.timedelta(days=2)}
    with mock.patch.object(collection_auto, "_from", return_value=later):
        assert collection_auto.notes([t]) == {t.lot.pk: (True, "")}


def test_patience_counts_from_the_day_the_portal_may_take_the_step(due):
    on(due)
    t = _due_line(due)
    t.due_on = ago(8)
    with mock.patch.object(collection_auto, "_from", return_value={t.lot.pk: ago(1)}):
        assert collection_auto.notes([t]) == {t.lot.pk: (True, "")}
    with mock.patch.object(collection_auto, "_from", return_value={}):
        assert collection_auto.notes([t]) == {}


def _due_line(c):
    t = cp.timeline(c["lot_a"], today=TODAY())
    assert t.next_key == cp.FIRST and t.due
    return t


def test_a_notice_already_made_still_prints_from_its_mailing_on_hold(due):
    from comms import sendable

    result = cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])
    collection_holds.place(due["lot_a"], reason="dispute", actor=due["board"])
    key = f"{result.case.pk}-first"
    assert sendable.collection_notice(key, due["board"]) is None
    assert sendable.collection_notice(key, None) is not None


def test_a_hold_after_postgrid_took_the_letter_says_to_cancel_it(due):
    from comms.models import ServiceSendStep

    on(due)
    collection_auto.run()
    send = ServiceSend.objects.unscoped("t").get()
    collection_holds.place(due["lot_a"], reason="bankruptcy", actor=due["board"])
    ServiceSendStep.objects.create(
        send=send, kind=ServiceSendStep.FAILED, result={"left": ["letter_test"], "lost": []}
    )
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        collection_auto.failed(send)
    told = [m for m in mail.outbox if "stopped by the hold" in m.subject]
    assert "may still have the letter" in told[0].body and "was not mailed" not in told[0].body


# --- Money that may be theirs, found by the check of all automations together --------------------


def deposit(cents, words, bank_id="t1", on=None):
    from ledger.models import BankTransaction

    return BankTransaction.objects.create(
        connection=BankConnection.objects.first(),
        bank_id=bank_id,
        posted_on=on or ago(2),
        amount_cents=cents,
        description=words,
        source="csv",
    )


def test_a_deposit_that_names_nobody_and_is_what_they_owe_waits(due):
    deposit(150_00, "ZELLE FROM SPOUSE LLC")
    on(due)
    collection_auto.run()
    assert held_reason(due) == collection_auto.SAME_AMOUNT and not letters().exists()


def test_a_deposit_of_what_the_notice_asked_for_counts_after_a_new_charge(due):
    owe(due["lot_a"], days=35, cents=20_00)
    owe(due["lot_a"], days=1, cents=45_00)
    deposit(170_00, "ZELLE FROM SPOUSE LLC")
    assert collection_auto.payment_concerns([due["lot_a"].pk])


@pytest.mark.parametrize("cents", [149_99, -150_00])
def test_another_amount_or_money_out_stops_nothing(due, cents):
    deposit(cents, "ZELLE FROM SPOUSE LLC")
    assert collection_auto.payment_concerns([due["lot_a"].pk]) == {}


def test_a_deposit_the_books_have_already_stops_nothing(due):
    deposit(150_00, "MOBILE DEPOSIT")
    assert collection_auto.payment_concerns([due["lot_a"].pk])
    other = services.record_payment(
        lot=due["lot_b"], amount_cents=150_00, received_on=ago(3), actor=due["board"]
    )
    accounting.create_deposit(entry_ids=[other.pk], deposited_on=ago(2), actor=due["board"])
    assert collection_auto.payment_concerns([due["lot_a"].pk]) == {}
    deposit(150_00, "ZELLE FROM SPOUSE LLC", bank_id="t2")  # one deposit explains one line
    assert collection_auto.payment_concerns([due["lot_a"].pk])


def test_a_claim_they_asked_to_have_credited_waits(due):
    """An approved expense claim whose credit the board still has to make."""
    from community.models import Person
    from documents.tests.helpers import pdf
    from governance import services as governance
    from operations import claim_credit, reimbursements
    from operations.models import ExpenseCategory

    owner = make_member(lots=[due["lot_a"]])
    grounds = governance.create_committee(name="Grounds", actor=due["board"])
    with system_access("t"):
        person = Person.objects.get(user=owner)
    governance.appoint_committee_member(grounds, person=person, actor=due["board"])
    claim = reimbursements.submit(
        amount_cents=200_00,
        spent_on=ago(3),
        payee="Garden center",
        category=ExpenseCategory.objects.create(code="5599", name="Grounds (test)"),
        description="Plants for the entrance",
        files=[pdf("receipt.pdf")],
        actor=owner,
    )
    reimbursements.approve(claim, actor=due["board"])
    assert claim_credit.waiting_accounts() == set()
    (home,) = claim_credit.homes(claim)
    claim_credit.ask(
        claim,
        account_id=home.account_id,
        agreed=claim_credit.agreement(home, 200_00),
        actor=owner,
    )
    on(due)
    collection_auto.run()
    assert held_reason(due) == collection_auto.CREDIT and not letters().exists()


@pytest.mark.parametrize(("reason", "sent"), [("bankruptcy", False), ("dispute", True)])
def test_no_statement_is_emailed_by_itself_in_a_bankruptcy(c, reason, sent):
    from ledger import statement_email

    collection_holds.place(c["lot_a"], reason=reason, actor=c["board"])
    with mock.patch.object(statement_email, "send_for_account", return_value=0) as send:
        statement_email.send_monthly_statements(year=TODAY().year, month=TODAY().month)
    lots = {call.args[0].lot_id for call in send.call_args_list}
    assert (c["lot_a"].pk in lots) is sent and c["lot_b"].pk in lots


def test_a_bankruptcy_hold_placed_while_the_statement_is_made_stops_its_email(due):
    from community.models import Account
    from core.scoping import system_access
    from ledger import statement_email
    from ledger.accounts import current_account_id

    _consent(due["owner_a"].person)
    with system_access("t"):
        account = Account.objects.get(pk=current_account_id(due["lot_a"].pk))
    before = len(mail.outbox)
    real = statement_email._body

    def placed_meanwhile(*args, **kwargs):
        collection_holds.place(due["lot_a"], reason="bankruptcy", actor=due["board"])
        return real(*args, **kwargs)

    with (
        mock.patch.object(statement_email, "_body", side_effect=placed_meanwhile) as made,
        mock.patch.object(statement_email, "mail_instead") as by_mail,
    ):
        sent = statement_email.send_for_account(account, year=TODAY().year, month=TODAY().month)
    assert made.called and sent == 0 and not by_mail.called
    assert not [m for m in mail.outbox[before:] if due["owner_a"].email in m.to]


def test_an_interest_in_postgrid_recorded_later_stops_the_notices(due, monkeypatch):
    """The approval of somebody PostGrid's disclosure names since: no email goes
    without its letter either."""
    monkeypatch.setattr("comms.auto_mail.interested", lambda state: True)
    on(due)
    before = len(mail.outbox)
    assert collection_auto.run() == "stopped"
    assert "conflict of interest" in collection_auto.stopped().reason
    assert not ServiceSend.objects.unscoped("t").exists()
    assert not [m for m in mail.outbox[before:] if due["owner_a"].email in m.to]


def test_a_notice_that_cannot_go_takes_nobodys_place(due):
    from comms import auto_mail

    owe(due["lot_b"], days=35)
    CourtesyReminder.objects.create(
        lot=due["lot_b"],
        period=ago(10).strftime("%Y-%m"),
        amount_cents=150_00,
        sent_at=timezone.now() - datetime.timedelta(days=10),
    )
    on(due, day_notices=1)
    with mock.patch("comms.auto_mail.cost", side_effect=[auto_mail.Refused("too dear"), 1_50]):
        assert collection_auto.run() == "1 sent"
    assert held_reason(due) == "too dear"
    assert steps(outcome="sent").get().lot == due["lot_b"]


def test_only_the_board_changes_a_hold_and_nobody_sees_their_own(c, client):
    lot = c["lot_a"]
    collection_holds.place(lot, reason="bankruptcy", note="Private words", actor=c["board2"])
    with pytest.raises(ValueError, match="lifts that hold first"):
        collection_holds.place(lot, reason="payment", actor=c["manager"])
    assert collection_holds.in_force(lot.pk).reason == "bankruptcy"
    with mock.patch("ledger.views.conflicts.is_own", return_value=True):
        client.force_login(c["board2"])
        page = client.get(reverse("lot_ledger", args=[lot.pk])).content.decode()
    assert "Private words" not in page and "collection-hold" not in page
    with mock.patch("ledger.views.conflicts.is_own", return_value=True):
        page = client.get(reverse("collections")).content.decode()
    assert "Bankruptcy" not in page and "Paused" in page


def test_a_reminder_the_mail_service_refused_is_tried_again(c):
    on(c)
    with mock.patch("ledger.collection_policy.send_courtesy_email", return_value=0):
        assert collection_auto.run() == "0 sent"
    assert held_reason(c) == collection_auto.MAIL_DOWN
    assert not [t for t in titles(c["board"]) if "eminder" in t]
    t = cp.timelines()[c["lot_a"].pk]
    assert collection_auto.notes([t])[t.lot.pk] == (True, collection_auto.MAIL_DOWN)
    with mock.patch.object(collection_auto, "PATIENCE", 0):  # days later it is a person's
        assert collection_auto.notes([t])[t.lot.pk][0] is False
    assert collection_auto.run() == "1 sent"


def test_no_second_reminder_in_the_same_month(due):
    assert collection_auto._next_reminder([due["lot_b"].pk]) == {}
    CourtesyReminder.objects.create(
        lot=due["lot_b"], period=TODAY().strftime("%Y-%m"), amount_cents=1_00
    )
    (day,) = collection_auto._next_reminder([due["lot_b"].pk]).values()
    assert day > TODAY() and day.day == 1


def test_a_coded_line_explains_itself_and_a_reference_comes_first(due, monkeypatch):
    from ledger.bankfeeds import matching
    from ledger.books import coding

    line = deposit(150_00, "ZELLE FROM SPOUSE LLC")
    assert collection_auto._unnamed_deposits(TODAY()) == {150_00}
    monkeypatch.setattr(coding, "handled_line_ids", lambda: {line.pk})
    assert collection_auto._unnamed_deposits(TODAY()) == set()
    named = deposit(150_00, "DEPOSIT D0007", bank_id="named")
    item = matching.Candidate("deposit", 1, ago(2), 150_00, "D0007", 0, ("D0007",))
    monkeypatch.setattr(matching, "_open_items", lambda today: [item])
    assert matching.unrecorded([line, named]) == [line]


def test_no_new_paper_copy_while_on_hold(due):
    from comms import papermail

    result = cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])
    letter = letters().get(case=result.case)
    collection_holds.place(due["lot_a"], reason="dispute", actor=due["board"])
    with pytest.raises(papermail.PaperMailError, match="on hold"):
        papermail.prepare_case_copy(letter, actor=due["board"])


def test_after_a_sale_in_bankruptcy_a_person_decides_whether_to_write(sold, client):  # noqa: F811
    """0.189.0 review EXP-001: the hold ended with the sale, the bankruptcy didn't."""
    from ledger import former_owners
    from ledger.models_auto import CollectionHold

    CollectionHold.objects.create(
        lot=sold["lot"],
        account_id=sold["closed"].pk,
        recorded_by=sold["board"],
        reason="bankruptcy",
    )
    _consent(sold["seller_person"])
    now = {"year": TODAY().year, "month": TODAY().month}
    assert former_owners.email_statements(**now) == 0
    _consent(sold["seller_person"], False)
    assert former_owners.mail_statements(**now) == 0
    assert not [t for t in titles(sold["board"]) if "former owner" in t]
    with pytest.raises(former_owners.FormerOwnerError, match="bankruptcy"):
        former_owners.take_step(sold["closed"], former_owners.STATEMENT, actor=sold["board"])
    client.force_login(sold["board"])
    page = client.get(reverse("collections")).content.decode()
    assert "on hold since the sale" in page and 'data-testid="former-lift"' in page
    client.post(
        reverse("lot_ledger_action", args=[sold["lot"].pk, "lifthold"]),
        {"former": sold["closed"].pk},
    )
    assert not collection_holds.bankrupt(sold["closed"].pk)
    _consent(sold["seller_person"])
    assert former_owners.email_statements(**now) == 1


def test_lifting_the_sellers_hold_leaves_the_buyers(sold):  # noqa: F811
    lot, board = sold["lot"], sold["board"]
    CollectionHold.objects.create(
        lot=lot, account_id=sold["closed"].pk, recorded_by=board, reason="bankruptcy"
    )
    assert collection_holds.in_force(lot.pk) is None and not collection_holds.in_force_map()
    placed = collection_holds.place(lot, reason="dispute", actor=board)
    collection_holds.lift(lot, actor=board, former=sold["closed"].pk)
    assert not collection_holds.bankrupt(sold["closed"].pk)
    assert collection_holds.in_force(lot.pk) == placed
    assert collection_holds.in_force_map() == {lot.pk: placed}
    collection_holds.lift(lot, actor=board)
    assert collection_holds.in_force(lot.pk) is None and not collection_holds.in_force_map()


def test_nobody_reads_the_bankruptcy_hold_on_their_own_former_account(sold, client):  # noqa: F811
    from community.models import SeatType

    community.record_board_seat(
        person=sold["seller_person"],
        seat_type=SeatType.OWNER_ELECTED,
        term_start=ago(30),
        actor=SYSTEM,
    )
    CollectionHold.objects.create(
        lot=sold["lot"],
        account_id=sold["closed"].pk,
        recorded_by=sold["board"],
        reason="bankruptcy",
    )
    for user, shown in ((sold["seller"], False), (sold["board"], True)):
        client.force_login(user)
        page = client.get(reverse("collections")).content.decode()
        assert ("bankruptcy" in page) is shown and ("Former owner: paused" in page) is not shown
        assert ("former-lift" in page) is shown


def test_a_prepared_notice_stays_stopped_after_a_sale_in_bankruptcy(due):
    from comms import print_mail

    result = cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])
    collection_holds.place(due["lot_a"], reason="bankruptcy", actor=due["board"])
    buyer = make_member()
    community.transfer_lot(
        due["lot_a"], new_owners=[buyer.person], transfer_date=TODAY(), actor=SYSTEM
    )
    assert collection_holds.in_force(due["lot_a"].pk) is None
    said = print_mail.on_hold(result.mailing)  # kept with the send: never the reason
    assert said == collection_holds.HELD_WORDS  # as for every hold (#759)
    with pytest.raises(print_mail.PrintMailError, match="on hold"):
        print_mail.check_send(result.mailing, actor=due["board"], category=due["postage"])


def test_a_lifted_hold_stays_lifted_after_the_next_sale(c):
    lot = c["lot_a"]
    CollectionHold.objects.create(lot=lot, recorded_by=c["board"], reason="dispute")  # no account
    collection_holds.lift(lot, actor=c["board"])
    with mock.patch.object(collection_holds, "current_account_id", return_value=999_999):
        assert collection_holds.in_force(lot.pk) is None and not collection_holds.in_force_map()


# --- After the outside review of 0.189.0 (#749) ------------------------------------------------


def test_a_period_still_running_and_a_reversed_import_are_no_news(c):
    from ledger.bankfeeds.models import ImportBatch, ImportReversal, StatementImport

    conn = BankConnection.objects.get()
    conn.last_synced_at = None
    conn.save(update_fields=["last_synced_at"])

    def imported(end, on=0):
        row = StatementImport.objects.create(
            connection=conn,
            status="committed",
            chosen_end=end,
            uploaded_by=c["board"],
            uploaded_at=timezone.now() - datetime.timedelta(days=on),
        )
        return ImportBatch.objects.create(
            statement=row,
            connection=conn,
            sha256=f"{row.pk:064d}",
            line_count=0,
            money_in_cents=0,
            money_out_cents=0,
        )

    imported(ago(9))
    imported(ago(2), on=20)  # its period is over, but the import came long before its end
    assert bank_news.seen_until() == ago(9)
    newest = imported(ago(1))
    assert bank_news.seen_until() == ago(1)
    today = imported(TODAY() + datetime.timedelta(days=20))  # still running: up to today
    assert bank_news.seen_until() == TODAY()
    ImportReversal.objects.create(batch=today, reversed_by=c["board"], reason="Wrong file")
    ImportReversal.objects.create(batch=newest, reversed_by=c["board"], reason="Wrong file")
    assert bank_news.seen_until() == ago(9)


def test_a_hold_placed_during_the_run_stops_the_later_emails(c):
    from community.models import Account
    from ledger import statement_email
    from ledger.accounts import current_account_id
    from ledger.models import CourtesyReminder

    lot = c["lot_a"]
    collection_holds.place(lot, reason="bankruptcy", actor=c["board"])
    mail.outbox.clear()
    with pytest.raises(cp.CollectionPolicyError, match="on hold"):
        cp.send_courtesy_email(lot, ["owner@example.com"], 45_00, TODAY())
    account = Account.objects.unscoped("t").get(pk=current_account_id(lot.pk))
    assert statement_email.send_for_account(account, year=TODAY().year, month=1) == 0
    assert not mail.outbox and not CourtesyReminder.objects.unscoped("t").exists()


def test_a_question_asked_during_the_run_leaves_the_home_to_a_person(due):
    seen = []

    def asked(ids):
        seen.append(ids)
        return ids if len(seen) > 1 else []

    on(due)
    with mock.patch.object(collection_auto, "_asked", side_effect=asked):
        assert collection_auto.run() == "0 sent"
    assert held_reason(due) == collection_auto.QUESTION


def test_a_lowered_limit_during_the_run_stops_the_later_steps(due):
    row = on(due)
    real = collection_auto.concerns

    def lowered(lines, most):
        out = real(lines, most)
        standing.set_tolerances(row.pk, {"owed_cents": 1_00}, actor=due["board"])
        return out

    with mock.patch.object(collection_auto, "concerns", side_effect=lowered):
        assert collection_auto.run() == "0 sent"


def test_lifting_ends_only_the_hold_the_page_showed(c):
    lot = c["lot_a"]
    first = collection_holds.place(lot, reason="dispute", actor=c["board"])
    collection_holds.lift(lot, actor=c["board"], seen=first.pk)
    second = collection_holds.place(lot, reason="bankruptcy", actor=c["board"])
    with pytest.raises(ValueError, match="changed since"):
        collection_holds.lift(lot, actor=c["board"], seen=first.pk)
    assert collection_holds.in_force(lot.pk) == second


def test_a_sole_board_member_does_not_read_the_hold_on_their_own_home(c, client):
    community.record_ownership(
        person=c["board"].person, lot=c["lot_a"], start_date=ago(300), actor=SYSTEM
    )
    collection_holds.place(c["lot_a"], reason="dispute", note="Private", actor=c["board2"])
    client.force_login(c["board"])
    with mock.patch("core.sole_board.own_matter_override", return_value=True):
        page = client.get(reverse("lot_ledger", args=[c["lot_a"].pk])).content.decode()
        assert "Private" not in page and "on hold:" not in page
        # The only one who can lift it (D177), so the page still offers that.
        assert "/lifthold" in page
        collection_holds.lift(c["lot_a"], actor=c["board"])
    with mock.patch("core.sole_board.own_matter_override", return_value=False):
        collection_holds.place(c["lot_a"], reason="dispute", note="Private", actor=c["board2"])
        page = client.get(reverse("lot_ledger", args=[c["lot_a"].pk])).content.decode()
        assert "Private" not in page and 'data-testid="collection-hold"' not in page


def test_equal_deposits_are_paired_in_the_order_they_came(due, monkeypatch):
    from ledger.bankfeeds import matching

    lines = [deposit(150_00, "A", bank_id="a", on=ago(6)), deposit(150_00, "B", bank_id="b")]
    days = [ago(5), ago(6)]  # newest first, as the books list them
    items = [matching.Candidate("deposit", i, d, 150_00, "", 0) for i, d in enumerate(days)]
    monkeypatch.setattr(matching, "_open_items", lambda today: items)
    assert matching.unrecorded(lines) == []


def test_a_hold_placed_while_the_letter_is_made_still_stops_it(due):
    """#749 point 14: after the worker's checks, before PostGrid gets the letter."""
    from comms import print_mail

    result = cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])
    real = print_mail.service_letter

    def held_meanwhile(*args, **kwargs):
        made = real(*args, **kwargs)
        if collection_holds.in_force(due["lot_a"].pk) is None:
            collection_holds.place(due["lot_a"], reason="dispute", actor=due["board"])
        return made

    with (
        mock.patch.object(print_mail, "service_letter", held_meanwhile),
        pytest.raises(print_mail.PrintMailError, match="on hold"),
    ):
        print_mail.send(result.mailing, actor=due["board"], category=due["postage"])
    assert not due["fake"].letters()


def test_nobody_is_asked_to_mail_a_notice_its_hold_stopped(due):
    """#743 point 6."""
    cp.take_step(due["lot_a"], cp.FIRST, actor=due["board"])

    def asked():
        return [i for i in items_for(due["board"]) if "not marked as mailed" in i.title]

    assert asked()
    collection_holds.place(due["lot_a"], reason="dispute", actor=due["board"])
    assert not asked()
    with mock.patch("comms.service_send.to_check", return_value={"left": ["letter_1"]}):
        assert [i for i in items_for(due["board"]) if "cancel" in i.title]
        with mock.patch("core.conflicts.is_own", return_value=True):  # their own home's
            assert not [i for i in items_for(due["board"]) if "cancel" in i.title]
    collection_holds.lift(due["lot_a"], actor=due["board"])
    assert asked()


def test_a_hold_without_owners_ends_also_when_the_sale_is_recorded_late(c):
    """#749 point 22: the deed's date is before the hold, the recording after it."""
    from community.models import Account
    from ledger.accounts import current_account_id

    lot = c["lot_a"]
    CollectionHold.objects.create(lot=lot, recorded_by=c["board"], reason="dispute")  # no account
    account = Account.objects.unscoped("t").filter(pk=current_account_id(lot.pk))
    assert collection_holds.in_force(lot.pk) is not None
    account.update(created_at=timezone.now() + datetime.timedelta(minutes=1))
    assert collection_holds.in_force(lot.pk) is None and not collection_holds.in_force_map()
    assert not collection_holds.PastHolds().cover(lot.pk, account.get().pk, TODAY())
