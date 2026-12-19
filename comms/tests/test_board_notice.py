"""Board notices kept until they have gone (catch-up #290, CodeRabbit on PR 286):
``core.delayed.tell_board`` used to send at commit and only log a failure. All data is
fictional; no mail leaves the test."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.db import transaction
from django.utils import timezone

from audit.models import AuditEvent
from comms import board_notice
from comms.models import BoardDigestItem, BoardNotice
from community.models import ContactProfile, Person
from community.tests.factories import LotFactory, make_member
from core import delayed
from core.scoping import system_access

pytestmark = pytest.mark.django_db

LATER = board_notice.RETRY_AFTER + datetime.timedelta(minutes=1)


@pytest.fixture
def members():
    return [
        make_member(board=True, lots=[LotFactory()], email="morgan@example.test"),
        make_member(board=True, lots=[LotFactory()], email="casey@example.test"),
    ]


def _tell(django_capture_on_commit_callbacks, subject="Approval waiting"):
    with django_capture_on_commit_callbacks(execute=True):
        delayed.tell_board(subject, "Something needs a second board member.", "/approvals/")


def test_it_goes_after_the_commit_and_its_words_are_cleared(
    members, django_capture_on_commit_callbacks
):
    _tell(django_capture_on_commit_callbacks)
    assert sorted(m.to[0] for m in mail.outbox) == ["casey@example.test", "morgan@example.test"]
    assert "/approvals/" in mail.outbox[0].body
    notice = BoardNotice.objects.get()
    assert notice.sent_at is not None and notice.tries == 1
    assert notice.body == "" and notice.link == ""  # an outbox, not a record


def test_a_rolled_back_action_tells_nobody(members, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                delayed.tell_board("Approval waiting", "x")
                raise RuntimeError("the action failed")
    assert not mail.outbox and not BoardNotice.objects.exists()


def test_a_failed_send_is_kept_and_tried_again(members, django_capture_on_commit_callbacks):
    with mock.patch("comms.notify.send_mail", side_effect=OSError("mail service down")):
        _tell(django_capture_on_commit_callbacks)
    notice = BoardNotice.objects.get()
    assert not mail.outbox and notice.sent_at is None and notice.tries == 1
    assert "second board member" in notice.body
    # Too soon for the sweep: a fresh notice is left to its own first try.
    assert board_notice.sweep() == 0
    assert board_notice.sweep(now=timezone.now() + LATER) == 1
    assert len(mail.outbox) == 2
    notice.refresh_from_db()
    assert notice.sent_at is not None and notice.body == ""
    assert board_notice.sweep(now=timezone.now() + LATER) == 0  # never twice


def test_a_retry_never_holds_the_digest_twice(members, django_capture_on_commit_callbacks):
    with system_access("t"):
        person = Person.objects.get(user=members[0])
        ContactProfile.objects.update_or_create(
            person=person, defaults={"board_email_mode": "daily"}
        )
    with mock.patch("comms.notify.send_mail", side_effect=OSError("mail service down")):
        _tell(django_capture_on_commit_callbacks)
    with system_access("t"):
        assert not BoardDigestItem.objects.exists()  # rolled back with the failed try
    assert board_notice.sweep(now=timezone.now() + LATER) == 1
    with system_access("t"):
        assert BoardDigestItem.objects.filter(user=members[0]).count() == 1
    assert [m.to[0] for m in mail.outbox] == ["casey@example.test"]


def test_given_up_after_the_last_try_audited_with_ids_only(
    members, django_capture_on_commit_callbacks
):
    with mock.patch("comms.notify.send_mail", side_effect=OSError("mail service down")):
        _tell(django_capture_on_commit_callbacks)
        for i in range(board_notice.MAX_TRIES):
            board_notice.sweep(now=timezone.now() + LATER * (i + 1))
    notice = BoardNotice.objects.get()
    assert notice.given_up_at is not None and notice.tries == board_notice.MAX_TRIES
    assert notice.body == ""
    event = AuditEvent.objects.get(action="comms.board_notice_failed")
    assert event.outcome == "failure"
    assert set(event.metadata) == {"notice_id", "tries"}


def test_a_notice_older_than_two_days_is_given_up(members, django_capture_on_commit_callbacks):
    with mock.patch("comms.notify.send_mail", side_effect=OSError("mail service down")):
        _tell(django_capture_on_commit_callbacks)
    later = timezone.now() + board_notice.KEEP_TRYING + datetime.timedelta(hours=1)
    assert board_notice.sweep(now=later) == 0
    notice = BoardNotice.objects.get()
    assert notice.given_up_at is not None and notice.body == ""
    assert not mail.outbox
