"""A canceled meeting's notice stops: no emails, no reminders to mail its letters, and the
board is asked to stop the letters still waiting (D-NOTICE-OVER). Fictional data only."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from comms import owner_comms
from comms import services as comms
from comms.mailhold_release import _source_changed
from comms.models import Announcement
from community.models import ContactProfile
from community.tests.factories import owned_lot
from core import my_items
from core.scoping import system_access
from governance import services as gov
from governance.models import MeetingStatus
from governance.tests.test_live_meeting_090 import w  # noqa: F401

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)


def _noticed(w):  # noqa: F811
    owned_lot()  # no email: a paper letter
    meeting = gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Township hall",
        starts_at=timezone.now() + 30 * DAY,
        agenda="1. Budget",
        actor=w["board"][0],
    )
    comm = gov.draft_notice(meeting, actor=w["board"][0])
    owner_comms.approve(comm, actor=w["board"][1])
    meeting.refresh_from_db()
    assert owner_comms.status(comm).paper_waiting
    return meeting, comm


def _cancel(w, meeting):  # noqa: F811
    gov.set_meeting_status(meeting, MeetingStatus.CANCELLED, actor=w["board"][0])
    mail.outbox.clear()


def _letters(user):
    return [i.title for i in my_items.items_for(user) if "paper letters for" in i.title]


def test_nobody_is_reminded_to_mail_a_canceled_meetings_letters(w):  # noqa: F811
    meeting, _comm = _noticed(w)
    assert _letters(w["board"][0]) == ["Mail the paper letters for the notice of Annual meeting"]
    _cancel(w, meeting)
    assert _letters(w["board"][0]) == ["Stop the paper letters for the notice of Annual meeting"]
    assert owner_comms.send_reminders(timezone.now() + 4 * DAY) == 0
    assert not mail.outbox


def test_the_pages_say_why_the_letters_should_stop(w, client):  # noqa: F811
    meeting, comm = _noticed(w)
    release = owner_comms.status(comm).release
    pages = [
        (reverse("owner_communication", args=[comm.pk]), "notice-over"),
        (reverse("paper_mail_detail", args=[release.mailing_id]), "paper-over"),
    ]
    client.force_login(w["board"][0])
    for url, mark in pages:
        assert mark not in client.get(url).content.decode()
    _cancel(w, meeting)
    for url, mark in pages:
        page = client.get(url).content.decode()
        assert mark in page and "The meeting was canceled" in page


def test_a_held_message_about_a_canceled_meeting_says_so(w):  # noqa: F811
    meeting, comm = _noticed(w)
    mailing = owner_comms.status(comm).release.mailing_id
    abouts = [f"owner_comm:{comm.pk}", f"mailing:{mailing}"]
    assert [_source_changed(a, timezone.now()) for a in abouts] == ["", ""]
    _cancel(w, meeting)
    for about in abouts:
        assert _source_changed(about, timezone.now()) == "The meeting was canceled since."


def _emailed(w):  # noqa: F811
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=w["owner"].person,
            defaults={"electronic_notice_consent": True, "consent_changed_at": timezone.now()},
        )
    meeting, comm = _noticed(w)
    return meeting, comm, owner_comms.email_people(comm)


def test_a_late_bounce_makes_no_letter_once_the_meeting_is_canceled(w):  # noqa: F811
    meeting, comm, people = _emailed(w)
    _cancel(w, meeting)
    assert owner_comms.on_bounce(people[0], f"owner_comm:{comm.pk}") == []


def test_emails_still_waiting_are_stopped(w):  # noqa: F811
    meeting, comm, people = _emailed(w)
    assert people
    _cancel(w, meeting)
    stopped = []
    assert owner_comms.deliver_emails(comm, stopped=stopped.extend) == 0
    assert stopped == people and not mail.outbox


def test_a_taken_down_announcements_letters_are_not_asked_for_again(w):  # noqa: F811
    owned_lot()
    board = w["board"][0]
    comm = owner_comms.draft(kind="announcement", subject="Water off", body="Tuesday", actor=board)
    owner_comms.approve(comm, actor=w["board"][1])
    posted = Announcement.objects.get(communication=comm)
    comms.set_taken_down(posted, down=True, actor=board)
    assert owner_comms.send_reminders(timezone.now() + 4 * DAY) == 0
    assert _letters(board)[0].startswith("Stop ")
    comms.set_taken_down(posted, down=False, actor=board)
    assert _letters(board)[0].startswith("Mail ")
    assert owner_comms.send_reminders(timezone.now() + 4 * DAY) == 1
