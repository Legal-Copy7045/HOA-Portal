"""A volunteer who sells their home no longer holds their coming turns
(#706): the turn opens again at the sale (or on the day a later-dated sale
takes effect), the backup list and the committee are told, the seller gets no
"Your turn" email, and committee mail leaves out a member who has sold.
Fictional data."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail

from audit.models import AuditEvent
from community import services as community
from community.models import Lot, Person
from community.tests.factories import LotFactory, days_ago, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from governance import services as gov
from governance import surveys
from operations import volunteering as vol
from operations.volunteering_models import TurnAction, VolunteerTurnChange

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2026, 6, 15)  # a Monday
START = datetime.date(2026, 6, 22)


@pytest.fixture(autouse=True)
def _feature_on(db):
    FeatureSetting.objects.update_or_create(key="volunteering", defaults={"enabled": True})


def _person(user):
    with system_access("test"):
        return Person.objects.get(user=user)


def _lot_of(user):
    with system_access("test"):
        return Lot.objects.get(ownerships__person__user=user)


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def chair(board):
    grounds = gov.create_committee(name="Grounds committee", actor=board)
    user = make_member(lots=[LotFactory()])
    gov.appoint_committee_member(grounds, person=_person(user), actor=board)
    user.grounds = grounds
    return user


@pytest.fixture
def activity(chair):
    a = vol.create_activity(
        values={
            "title": "Lawn care 2026",
            "subtitle": "One week each",
            "job_text": "Mow the common lawn",
            "places": "Common lawn",
            "committee": chair.grounds,
            "season_start": START,
            "season_end": START + datetime.timedelta(days=69),
            "turn_days": 7,
            "back_out_hours": 48,
            "swap_hours": 24,
            "open_alert_days": 4,
            "late_days": 2,
            "photo_required": False,
        },
        actor=chair,
    )
    return vol.set_state(a, state="open", actor=chair)


def _volunteer(lots=None):
    user = make_member(lots=lots if lots is not None else [LotFactory()])
    vol.accept_terms(typed_name="Pat Example", adult=True, agree=True, actor=user)
    return user


def _sent_to(user):
    return [m for m in mail.outbox if user.email in m.to + m.bcc]


@pytest.mark.parametrize("when", ["today", "backdated"])
def test_a_sellers_turn_opens_again_and_the_committee_and_backups_hear(
    activity, chair, django_capture_on_commit_callbacks, when
):
    seller = _volunteer()
    backup = _volunteer()
    vol.join_backup(activity, actor=backup)
    turn = vol.turns(activity)[2]  # starts July 6
    vol.take(turn, actor=seller)
    mail.outbox.clear()
    on = None if when == "today" else days_ago(5)
    with django_capture_on_commit_callbacks(execute=True):
        community.transfer_lot(
            _lot_of(seller), new_owners=[_person(make_member())], transfer_date=on, actor=SYSTEM
        )
    turn.refresh_from_db()
    assert turn.holder_id is None
    with system_access("test"):
        change = VolunteerTurnChange.objects.filter(turn=turn).latest("at")
    assert change.action == TurnAction.CLEARED and change.note == vol.LEFT_NOTE
    assert change.previous_id == _person(seller).pk
    assert [m.subject for m in _sent_to(chair) if "open again" in m.subject]
    assert [m.subject for m in _sent_to(backup) if "A turn opened up" in m.subject]
    assert not _sent_to(seller)
    event = AuditEvent.objects.get(action="volunteer.turn_opened_holder_left")
    assert event.metadata == {"activity_id": activity.pk, "turn_id": turn.pk}
    # Anyone may take it now.
    vol.take(turn, actor=backup)


def test_an_owner_who_stays_on_the_deed_keeps_their_turn(
    activity, django_capture_on_commit_callbacks
):
    owner = _volunteer()
    turn = vol.turns(activity)[2]
    vol.take(turn, actor=owner)
    with django_capture_on_commit_callbacks(execute=True):
        community.transfer_lot(
            _lot_of(owner),
            new_owners=[_person(owner), _person(make_member())],
            actor=SYSTEM,
        )
    turn.refresh_from_db()
    assert turn.holder_id == _person(owner).pk


def test_a_co_owner_who_leaves_the_deed_loses_the_turn_and_the_one_who_stays_keeps_theirs(
    activity, django_capture_on_commit_callbacks
):
    lot = LotFactory()
    stays, leaves = _volunteer(lots=[lot]), _volunteer(lots=[lot])
    mine, theirs = vol.turns(activity)[2], vol.turns(activity)[3]
    vol.take(mine, actor=stays)
    vol.take(theirs, actor=leaves)
    with django_capture_on_commit_callbacks(execute=True):
        community.transfer_lot(lot, new_owners=[_person(stays)], actor=SYSTEM)
    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert mine.holder_id == _person(stays).pk
    assert theirs.holder_id is None


def test_the_daily_run_opens_the_turn_of_someone_whose_login_was_switched_off(
    activity, chair, django_capture_on_commit_callbacks
):
    holder = _volunteer()
    turn = vol.turns(activity)[2]
    vol.take(turn, actor=holder)
    holder.is_active = False
    holder.save(update_fields=["is_active"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        vol.send_reminders(FIXED_DAY)
    turn.refresh_from_db()
    assert turn.holder_id is None
    assert [m for m in _sent_to(chair) if "open again" in m.subject]
    # Once: the next morning says nothing more about it.
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        vol.send_reminders(FIXED_DAY + datetime.timedelta(days=1))
    assert not [m for m in mail.outbox if "open again" in m.subject]


def test_a_finished_turn_stays_with_the_person_who_did_it(activity, time_machine):
    seller = _volunteer()
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=seller)
    time_machine.move_to(
        datetime.datetime.combine(turn.ends_on, datetime.time(12)).astimezone(), tick=True
    )
    vol.mark_done(turn, done_on=turn.ends_on, covered=["Common lawn"], actor=seller)
    community.transfer_lot(_lot_of(seller), new_owners=[_person(make_member())], actor=SYSTEM)
    assert vol.release_departed() == 0
    turn.refresh_from_db()
    assert turn.holder_id == _person(seller).pk


def test_committee_mail_leaves_out_a_member_who_sold(activity, chair, board):
    member = make_member(lots=[LotFactory()])
    gov.appoint_committee_member(chair.grounds, person=_person(member), actor=board)
    assert set(vol.runner_emails(activity)) == {chair.email, member.email}
    survey = surveys.create_committee_survey(
        chair.grounds,
        title="Mower",
        opens_on=FIXED_DAY,
        closes_on=FIXED_DAY + datetime.timedelta(days=7),
        actor=chair,
    )
    assert surveys.audience_people(survey) == {_person(chair).pk, _person(member).pk}
    community.transfer_lot(_lot_of(member), new_owners=[_person(make_member())], actor=SYSTEM)
    assert vol.runner_emails(activity) == [chair.email]
    assert surveys.audience_people(survey) == {_person(chair).pk}
