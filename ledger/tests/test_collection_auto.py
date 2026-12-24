"""The reminder and first two collection notices go out by themselves
(D-COLLECT-AUTO), and holds on a home. A fake PostGrid; fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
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
    assert any(collection_auto.ON_ITS_WAY in t for t in titles(due["board"]))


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


def test_more_notices_than_the_board_allows_stop_the_day(due):
    owe(due["lot_b"])
    CourtesyReminder.objects.create(
        lot=due["lot_b"],
        period=ago(10).strftime("%Y-%m"),
        amount_cents=150_00,
        sent_at=timezone.now() - datetime.timedelta(days=10),
    )
    on(due, day_notices=1)
    assert collection_auto.run() == "stopped"
    assert "over the limit of 1" in steps(outcome="stopped").get().reason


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
    on(due, day_notices=0)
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
    assert collection_auto._early([t], TODAY() + datetime.timedelta(days=9)) == {t.lot.pk}
    assert collection_auto._early([t], TODAY() + datetime.timedelta(days=10)) == set()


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
