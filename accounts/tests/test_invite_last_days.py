"""The one reminder with a fresh link before an emailed invitation runs out (#655)."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.utils import timezone

from accounts import invite_last_days, rollout, services
from accounts.models import Invitation, InvitationChannel
from accounts.tasks import invitation_last_days
from accounts.tests.test_rollout import _bounce, _inv, _owner, _set_rule
from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core import environment
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def pat():
    person = _owner("Pat Example", "pat@example.test")
    services.create_invitation(person=person, actor=SYSTEM)
    services.send_invitation_email(_inv(person).pk)
    mail.outbox.clear()
    return person


def _later(**delta):
    return time_machine.travel(timezone.now() + datetime.timedelta(**delta), tick=False)


def _set(person, **fields):
    with system_access("test"):
        Invitation.objects.filter(person=person).update(**fields)


def test_it_goes_once_with_a_fresh_link_before_the_old_one_ends(pat):
    before = _inv(pat)
    with _later(days=4):
        assert invite_last_days.send() == 0  # not in its last days yet
    with _later(days=5, hours=1), mock.patch("accounts.tasks.send_invitation.defer") as defer:
        with mock.patch("django.db.transaction.on_commit", side_effect=lambda fn, **kw: fn()):
            assert invite_last_days.send() == 1
        assert defer.call_args.kwargs == {"invitation_id": before.pk, "reminder": True}
        assert services.send_invitation_email(before.pk, reminder=True)
        after = _inv(pat)
        assert after.pk == before.pk and after.token_hash not in ("", before.token_hash)
        assert (after.expires_at - timezone.now()).days == 7
        (message,) = mail.outbox
        assert message.to == ["pat@example.test"] and message.subject.startswith("A reminder:")
        event = AuditEvent.objects.get(action="invite.resent")
        assert event.actor_id is None and event.metadata["reminder"] is True
    with _later(days=11):  # the fresh link's last days: never a second one
        assert invite_last_days.send() == 0


@pytest.mark.parametrize(
    "why", ["signed_up", "bouncing", "canceled", "run_out", "letter", "co_owner", "unsent"]
)
def test_nobody_else_is_reminded(pat, why):
    if why == "signed_up":
        with system_access("test"):
            pat.user = make_member().person.user
            type(pat).objects.filter(user=pat.user).update(user=None)
            pat.save(update_fields=["user"])
    elif why == "bouncing":
        _bounce(pat, "pat@example.test")
    elif why == "canceled":
        _set(pat, revoked_at=timezone.now())
    elif why == "run_out":
        _set(pat, expires_at=timezone.now())
    elif why == "letter":
        _set(pat, channel=InvitationChannel.PAPER)
    elif why == "co_owner":
        _set(pat, channel=InvitationChannel.COOWNER)
    elif why == "unsent":
        _set(pat, sent_at=None)
    with _later(days=6):
        assert invite_last_days.due() == [] and invite_last_days.send() == 0


def test_a_link_opened_today_is_left_alone_until_the_next_run(pat):
    with _later(days=5, hours=1):
        _set(pat, opened_at=timezone.now() - datetime.timedelta(hours=1))
        assert invite_last_days.due() == []
    with _later(days=6, hours=1):
        assert [i.person_id for i in invite_last_days.due()] == [pat.pk]


def test_an_address_changed_since_gets_nothing(pat):
    with system_access("test"):
        pat.email = "new@example.test"
        pat.save(update_fields=["email"])
    with _later(days=6):
        assert invite_last_days.send() == 0
    assert _inv(pat).reminded_at is None


def test_the_daily_cap_counts_them(pat):
    _set_rule("invitations.daily_cap", 1)
    other = _owner("Casey Example", "casey@example.test")
    services.create_invitation(person=other, actor=SYSTEM)
    services.send_invitation_email(_inv(other).pk)
    with _later(days=5, hours=1):
        assert invite_last_days.send() == 1
        assert rollout.remaining_today() == 0
        assert _inv(other).reminded_at is None
        # It went: one that did not is sent again first and takes the next day's room (#760).
        assert services.send_invitation_email(_inv(pat).pk, reminder=True)
    with _later(days=6, hours=1):
        assert invite_last_days.send() == 1  # the next day's run
        assert _inv(other).reminded_at is not None


def test_the_board_is_not_offered_the_same_reminder_right_after(pat):
    with _later(days=6):
        assert invite_last_days.send() == 1
    with _later(days=8):
        assert rollout.reminders_due(rollout.overview()) == []


def test_the_job_is_paused_on_the_test_box(pat, settings):
    settings.ENVIRONMENT = "test"
    with _later(days=6):
        assert invitation_last_days(timestamp=0) == 0
        with environment.by_hand("invitation_last_days"):
            assert invitation_last_days(timestamp=0) == 1


def test_somebody_who_sold_gets_none_and_a_board_member_without_a_home_does(pat):
    from community import services as community

    with system_access("test"):
        lot = pat.ownerships.get().lot
    community.transfer_lot(
        lot, new_owners=[make_member().person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    other = community.record_person(
        display_name="Morgan Example", email="morgan@example.test", actor=SYSTEM
    )
    services.create_invitation(person=other, actor=SYSTEM)
    services.send_invitation_email(_inv(other).pk)
    with _later(days=6):
        assert [i.person_id for i in invite_last_days.due()] == [other.pk]


def test_the_prelaunch_hold_never_costs_anybody_a_working_link(pat, monkeypatch):
    from comms import mailhold

    monkeypatch.setattr(mailhold, "active", lambda: True)
    monkeypatch.setattr(mailhold, "signups_open", lambda: False)
    before = _inv(pat).token_hash
    with _later(days=6):
        assert invite_last_days.send() == 0
        assert _inv(pat).token_hash == before and _inv(pat).reminded_at is None
        monkeypatch.setattr(mailhold, "signups_open", lambda: True)
        assert invite_last_days.send() == 1


def test_a_reminder_whose_email_failed_goes_again_the_next_day(pat):
    with (
        mock.patch("accounts.tasks.send_invitation.defer") as defer,
        mock.patch("django.db.transaction.on_commit", side_effect=lambda fn, **kw: fn()),
    ):
        with _later(days=5, hours=1):
            assert invite_last_days.send() == 1
            assert not _inv(pat).token_hash
        with _later(days=6, hours=1):
            assert invite_last_days.send() == 0
        assert [c.kwargs["reminder"] for c in defer.call_args_list] == [True, True]
        services.send_invitation_email(_inv(pat).pk, reminder=True)
        with _later(days=6, hours=3):
            invite_last_days.send()
        assert defer.call_count == 2  # it went: not again


@pytest.mark.parametrize("why", ["sold", "bouncing"])
def test_a_failed_reminder_is_not_tried_again_for_somebody_it_no_longer_fits(pat, why):
    from community import services as community

    with (
        mock.patch("accounts.tasks.send_invitation.defer") as defer,
        mock.patch("django.db.transaction.on_commit", side_effect=lambda fn, **kw: fn()),
    ):
        with _later(days=5, hours=1):
            assert invite_last_days.send() == 1
        if why == "bouncing":
            _bounce(pat, "pat@example.test")
        else:
            with system_access("test"):
                lot = pat.ownerships.get().lot
            community.transfer_lot(
                lot,
                new_owners=[make_member().person],
                transfer_date=timezone.localdate(),
                actor=SYSTEM,
            )
        with _later(days=6, hours=1):
            invite_last_days.send()
        assert defer.call_count == 1


def test_a_buyer_before_closing_still_gets_the_reminder(pat):
    """Once an owner, and of another home from a day still to come."""
    from community.models import Ownership

    today = timezone.localdate()
    with system_access("test"):
        row = pat.ownerships.get()
        Ownership.objects.filter(pk=row.pk).update(end_date=today)
        Ownership.objects.create(
            lot=LotFactory(), person=pat, start_date=today + datetime.timedelta(days=30)
        )
    with _later(days=6):
        assert [i.person_id for i in invite_last_days.due()] == [pat.pk]


def test_a_new_board_member_is_reminded_while_sign_ups_are_closed(pat, monkeypatch):
    """Their invitation goes out then, so the reminder does too (D-GOLIVE-FIXES)."""
    from comms import mailhold

    monkeypatch.setattr(mailhold, "active", lambda: True)
    monkeypatch.setattr(mailhold, "signups_open", lambda: False)
    monkeypatch.setattr(mailhold, "waiting_addresses", lambda: {"pat@example.test"})
    with _later(days=6):
        assert [i.person_id for i in invite_last_days.due()] == [pat.pk]


def test_a_reminder_queued_twice_goes_once_and_its_link_stays_good(pat):
    with _later(days=5, hours=1), mock.patch("accounts.tasks.send_invitation.defer"):
        assert invite_last_days.send() == 1
        pk = _inv(pat).pk
    with _later(days=5, hours=2):
        assert services.send_invitation_email(pk, reminder=True)
        link = _inv(pat).token_hash
        assert not services.send_invitation_email(pk, reminder=True)
        assert _inv(pat).token_hash == link and len(mail.outbox) == 1


def test_another_address_that_bounces_does_not_stop_the_reminder(pat):
    from comms import bounces

    other = [{"address": "old@example.test"}]
    with _later(days=6), mock.patch.object(bounces, "bouncing", return_value=other):
        assert [i.person_id for i in invite_last_days.due()] == [pat.pk]
