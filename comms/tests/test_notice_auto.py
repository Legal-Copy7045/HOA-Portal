"""The standard budget and board meeting notices go out by themselves
(D-NOTICE-AUTO). A fake PostGrid; fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import notice_auto, owner_comms
from comms.models import CommunicationRelease, NoticeAutoRun, OwnerCommunication, ServiceSend
from comms.tests.test_print_mail import w  # noqa: F401  (fixture)
from comms.tests.worker import run_sends
from community import services as community
from community.models import ContactProfile, Person
from core import background
from core.append_only import AppendOnlyError
from core.models import BackgroundRun
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from governance import services as gov
from ledger import services as ledger
from ledger.models import Budget, BudgetStatus
from operations import standing
from operations.standing_specs import NOTICES
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate
CITE = "Bylaws, article 4 (test)"
LIMITS = {"batch_cents": 50_00, "days_ahead": 14}


@pytest.fixture
def n(w, monkeypatch):  # noqa: F811
    """Home A takes email, home B paper; ten days' notice of a meeting."""
    from core import environment

    monkeypatch.setattr(environment, "is_production", lambda: False)
    community.set_rule(key="meeting.owner_notice_days", value="10", citation=CITE, actor=SYSTEM)
    community.set_rule(key="dues.monthly_cents", value="4500", citation=CITE, actor=SYSTEM)
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=Person.objects.get(user=w["owner_a"]),
            defaults={"electronic_notice_consent": True},
        )
    with mock.patch("core.background._defer"):
        yield w


def on(n, days=40, **limits):
    return turn_on(
        NOTICES,
        by=n["board"],
        second=n["board2"],
        limits=LIMITS | limits,
        category=n["postage"],
        days=days,
    )


def meeting(n, days=12, **fields):
    data = {
        "title": "March board meeting",
        "kind": "board",
        "starts_at": timezone.now() + datetime.timedelta(days=days, minutes=5),
        "location": "Library, room 2",
        "actor": n["board"],
    }
    return gov.create_meeting(**(data | fields))


def adopted(days=1) -> Budget:
    return Budget.objects.create(
        fiscal_year=TODAY().year + 1,
        status=BudgetStatus.ADOPTED,
        adopted_on=TODAY() - datetime.timedelta(days=days),
    )


def comms():
    return OwnerCommunication.objects.unscoped("t")


def runs(**which):
    return NoticeAutoRun.objects.unscoped("t").filter(**which)


def titles(user):
    return [f"{i.title}: {i.detail}" for i in items_for(user)]


# --- Off, and its limits ------------------------------------------------------------------


def test_off_until_the_board_turns_it_on(n):
    meeting(n)
    adopted()
    assert notice_auto.run() == 0 and not comms().exists()


def test_never_less_notice_than_the_documents_ask(n):
    with pytest.raises(standing.StandingError, match="at least 10 days"):
        standing.propose(
            NOTICES,
            limits=LIMITS | {"days_ahead": 9},
            category_id=n["postage"].pk,
            actor=n["board"],
        )
    assert standing.propose(NOTICES, limits=LIMITS, category_id=n["postage"].pk, actor=n["board"])


# --- They go --------------------------------------------------------------------------------


def test_a_board_meetings_notice_goes_by_email_and_paper_together(n):
    row = on(n)
    m = meeting(n)
    assert notice_auto.run() == 1
    comm = comms().get()
    release = CommunicationRelease.objects.unscoped("t").get()
    assert comm.drafted_by is None and release.released_by is None and release.standing == row
    send = ServiceSend.objects.unscoped("t").get()
    assert send.requested_by is None and send.standing == row
    m.refresh_from_db()
    assert m.notice_sent_at is not None
    mail.outbox.clear()
    background.execute(BackgroundRun.objects.get(kind=owner_comms.RUN).pk)
    to = [a for x in mail.outbox if x.subject.endswith(comm.subject) for a in x.to]
    assert to == ["owner-a@example.test"]
    run_sends(send.mailing)
    assert len(n["fake"].letters()) == release.paper_letters > 0
    event = AuditEvent.objects.get(action="owner_comm.auto")
    assert event.metadata["standing_id"] == row.pk and event.metadata["outcome"] == "sent"
    assert notice_auto.run() == 0 and comms().count() == 1  # once


def test_not_before_its_day(n):
    on(n)
    meeting(n, days=20)
    assert notice_auto.run() == 0 and not comms().exists()


def test_the_adopted_budgets_notice_goes_the_next_day(n):
    on(n)
    budget = adopted(days=0)
    assert notice_auto.run() == 0
    Budget.objects.filter(pk=budget.pk).update(adopted_on=TODAY() - datetime.timedelta(days=1))
    assert notice_auto.run() == 1
    budget.refresh_from_db()
    assert budget.adopted_notice_sent_at is not None and "45.00" in comms().get().body


def test_a_budget_adopted_before_it_was_turned_on_stays_with_people(n):
    on(n, days=2)
    adopted(days=5)
    assert notice_auto.run() == 0 and not comms().exists()


# --- What stays with people -----------------------------------------------------------------


@pytest.mark.parametrize("kind", ["annual", "special", "executive"])
def test_owners_meetings_and_executive_sessions_stay_with_people(n, kind):
    on(n)
    meeting(n, kind=kind)
    assert notice_auto.run() == 0 and not comms().exists()


def test_a_meeting_the_manager_called_stays_with_people(n):
    on(n)
    meeting(n, actor=n["manager"])
    assert notice_auto.run() == 0 and not comms().exists()


def test_a_notice_somebody_drafted_is_never_touched(n):
    on(n)
    m = meeting(n)
    comm = gov.draft_notice(m, actor=n["manager"])
    assert notice_auto.run() == 0
    with pytest.raises(owner_comms.CommunicationError):
        owner_comms.release_standing(comm, standing=standing.in_force(NOTICES).approval)
    owner_comms.cancel(comm, actor=n["board"], note="Not yet")  # also once it was canceled
    assert notice_auto.run() == 0 and comms().count() == 1


def test_too_late_for_the_notice_rule_a_person_decides(n):
    on(n)
    meeting(n, days=6)
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        assert notice_auto.run() == 0 == notice_auto.run()
    assert not comms().exists() and "fewer days" in runs().get().reason
    told = [x for x in mail.outbox if "was not sent" in x.subject]
    assert told and len(told) == len({tuple(x.to) for x in told})
    assert any("The portal left it to you" in t for t in titles(n["board"]))


def test_over_the_cost_limit_nothing_goes_email_included(n):
    on(n, batch_cents=1)
    m = meeting(n)
    assert notice_auto.run() == 0
    m.refresh_from_db()
    assert m.notice_sent_at is None and not comms().exists()
    assert not ServiceSend.objects.unscoped("t").exists() and not BackgroundRun.objects.exists()
    assert "over the" in runs(outcome="held").get().reason


def test_a_budget_without_its_monthly_amount_waits(n):
    on(n)
    adopted()
    with mock.patch(
        "ledger.services.budget_notice_wording", return_value=("s", "b", {"monthly amount": ""})
    ):
        assert notice_auto.run() == 0
    assert "monthly amount" in runs().get().reason


def test_one_board_member_turns_it_off(n):
    row = on(n)
    standing.stop(row.pk, actor=n["board2"])
    meeting(n)
    assert notice_auto.run() == 0 and not comms().exists()


# --- What people see ------------------------------------------------------------------------


def test_the_estimated_cost_shows_at_the_decision(n, client):
    client.force_login(n["board"])
    budget = Budget.objects.create(fiscal_year=TODAY().year + 1)
    url = reverse("budget_detail", args=[budget.pk])
    assert 'data-testid="auto-notice"' not in client.get(url).content.decode()
    on(n)
    page = client.get(url).content.decode()
    assert "Adopting it also approves its standard notice" in page
    assert "about 1 email and 1 letter, about $" in page
    m = meeting(n, days=20)
    page = client.get(reverse("meeting_detail", args=[m.pk]) + "?step=notice").content.decode()
    assert "The portal sends the standard notice on" in page


def test_owners_see_none_of_it(n, client):
    on(n)
    m = meeting(n)
    notice_auto.run()
    client.force_login(n["owner_a"])
    page = client.get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert "to mail" not in page
    assert not NoticeAutoRun.objects.for_user(n["owner_a"]).exists()


def test_the_automations_page_lists_it(n, client):
    on(n)
    meeting(n)
    notice_auto.run()
    client.force_login(n["board"])
    assert "Meeting notice sent" in client.get(reverse("automations")).content.decode()


def test_letters_postgrid_did_not_take_reach_the_board(n):
    on(n)
    meeting(n)
    notice_auto.run()
    mail.outbox.clear()
    with TestCase.captureOnCommitCallbacks(execute=True):
        notice_auto.failed(ServiceSend.objects.unscoped("t").get())
    assert "paper letters of a notice were not mailed" in mail.outbox[0].subject


def test_the_record_is_append_only(n):
    on(n)
    meeting(n)
    notice_auto.run()
    with pytest.raises(AppendOnlyError):
        runs().get().delete()


# --- Weekends, and a budget nobody would tell about (stand-in review) --------------------------


@pytest.mark.parametrize("extra", range(7))
def test_a_notice_due_on_a_weekend_goes_the_friday_before(n, extra):
    m = meeting(n, days=20 + extra)
    day = notice_auto._send_day(m, 10)
    ahead = (timezone.localdate(m.starts_at) - day).days
    assert day.weekday() < 5 and 10 <= ahead <= 12


def test_the_notice_rule_raised_later_still_holds(n):
    community.set_rule(key="meeting.owner_notice_days", value="21", citation=CITE, actor=SYSTEM)
    m = meeting(n, days=40)
    assert (timezone.localdate(m.starts_at) - notice_auto._send_day(m, 14)).days >= 21


def test_a_budget_adopted_just_before_it_was_turned_off_is_not_forgotten(n):
    row = on(n)
    budget = adopted(days=0)
    assert not [t for t in titles(n["board"]) if "Send the notice of the FY" in t]
    standing.stop(row.pk, actor=n["board2"])
    assert [t for t in titles(n["board"]) if "Send the notice of the FY" in t]
    ledger.draft_budget_notice(budget, stage="adopted", actor=n["board"])
    assert not [t for t in titles(n["board"]) if "Send the notice of the FY" in t]


def test_the_meetings_page_says_when_the_portal_will_not_send(n):
    on(n)
    nowhere = meeting(n)
    nowhere.location = ""
    assert "will leave the notice to you" in notice_auto.meeting_words(nowhere)
    late = meeting(n, days=3)
    assert "fewer days are left" in notice_auto.meeting_words(late)


def test_an_interest_in_postgrid_recorded_later_stops_a_notice(n, monkeypatch):
    """The approval of somebody PostGrid's disclosure names since: no email goes
    without its letter either."""
    monkeypatch.setattr("comms.auto_mail.interested", lambda state: True)
    on(n)
    meeting(n)
    notice_auto.run()
    assert not comms()
    assert "conflict of interest" in runs()[0].reason


def test_a_meeting_called_by_somebody_who_left_the_board_since_still_goes(n):
    from community.models import BoardSeat

    on(n)
    m = meeting(n)
    Meeting = type(m)
    Meeting.objects.filter(pk=m.pk).update(created_at=timezone.now() - datetime.timedelta(days=30))
    seats = BoardSeat.objects.unscoped("t").filter(person__user=n["board"])
    seats.update(ended_on=TODAY() - datetime.timedelta(days=1), end_reason="resigned")
    assert notice_auto.called_by_board(Meeting.objects.get(pk=m.pk))
    assert notice_auto.run() == 1


def test_a_meeting_canceled_after_the_list_was_made_is_not_announced(n):
    from governance.models import Meeting, MeetingStatus

    on(n)
    m = meeting(n)
    state = standing.in_force(NOTICES)
    Meeting.objects.filter(pk=m.pk).update(status=MeetingStatus.CANCELLED)
    assert notice_auto._send(notice_auto.MEETING, m, state) is False
    assert not comms().exists() and not runs().exists()  # nothing left to do, so no email


def test_the_failure_email_says_what_to_look_for_first(n):
    send = mock.Mock(mailing_id=1)
    with (
        mock.patch("comms.service_send.to_check_words", return_value="Look on PostGrid."),
        mock.patch.object(notice_auto, "_tell_board") as told,
    ):
        notice_auto.failed(send)
    assert "First: Look on PostGrid." in told.call_args.args[1]
