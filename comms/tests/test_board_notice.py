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

LATER = board_notice.FIRST_WAIT + datetime.timedelta(minutes=1)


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
    assert notice.body == "" and notice.subject == "" and notice.pending_to is None


def test_a_rolled_back_action_tells_nobody(members, django_capture_on_commit_callbacks):
    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(RuntimeError),
        transaction.atomic(),
    ):
        delayed.tell_board("Approval waiting", "x")
        raise RuntimeError("the action failed")
    assert not mail.outbox and not BoardNotice.objects.exists()


def test_a_failed_send_is_kept_and_tried_again(members, django_capture_on_commit_callbacks):
    with mock.patch("django.core.mail.send_mail", side_effect=OSError("mail service down")):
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
    with mock.patch("django.core.mail.send_mail", side_effect=OSError("mail service down")):
        _tell(django_capture_on_commit_callbacks)
    with system_access("t"):  # held once, on the first try
        assert BoardDigestItem.objects.filter(user=members[0]).count() == 1
    assert board_notice.sweep(now=timezone.now() + LATER) == 1
    with system_access("t"):
        assert BoardDigestItem.objects.filter(user=members[0]).count() == 1
    assert [m.to[0] for m in mail.outbox] == ["casey@example.test"]


def test_given_up_after_the_last_try_audited_with_ids_only(
    members, django_capture_on_commit_callbacks
):
    """The waits double between tries (review SIR-004): 8 tries take about a day."""
    with mock.patch("django.core.mail.send_mail", side_effect=OSError("mail service down")):
        _tell(django_capture_on_commit_callbacks)
        for _ in range(board_notice.MAX_TRIES * 2):
            notice = BoardNotice.objects.get()
            if notice.given_up_at:
                break
            board_notice.sweep(now=notice.next_try_at + datetime.timedelta(seconds=1))
    assert notice.given_up_at - notice.created_at < board_notice.KEEP_TRYING
    notice = BoardNotice.objects.get()
    assert notice.given_up_at is not None and notice.tries == board_notice.MAX_TRIES
    assert notice.body == "" and notice.pending_to is None
    event = AuditEvent.objects.get(action="comms.board_notice_failed")
    assert event.outcome == "failure"
    assert set(event.metadata) == {"notice_id", "tries"}


def test_the_waits_grow_between_tries(members, django_capture_on_commit_callbacks):
    with mock.patch("django.core.mail.send_mail", side_effect=OSError("down")):
        _tell(django_capture_on_commit_callbacks)
        notice = BoardNotice.objects.get()
        first = notice.next_try_at
        board_notice.sweep(now=first + datetime.timedelta(seconds=1))
    notice.refresh_from_db()
    assert notice.tries == 2
    assert notice.next_try_at - first >= 2 * board_notice.FIRST_WAIT - datetime.timedelta(seconds=5)


def test_one_refused_address_never_stops_the_others_or_repeats_them(
    members, django_capture_on_commit_callbacks
):
    """Review SIR-001: each address on its own; a retry goes only to the one that failed."""
    from django.core.mail import send_mail as real

    def refuse_morgan(subject, body, sender, to, **kw):
        if to == ["morgan@example.test"]:
            raise OSError("refused")
        return real(subject, body, sender, to, **kw)

    with mock.patch("django.core.mail.send_mail", side_effect=refuse_morgan):
        _tell(django_capture_on_commit_callbacks)
    assert [m.to[0] for m in mail.outbox] == ["casey@example.test"]
    notice = BoardNotice.objects.get()
    assert notice.pending_to == ["morgan@example.test"] and notice.sent_at is None
    assert board_notice.sweep(now=timezone.now() + LATER) == 1
    assert sorted(m.to[0] for m in mail.outbox) == ["casey@example.test", "morgan@example.test"]


def test_finished_rows_are_deleted_after_thirty_days(members, django_capture_on_commit_callbacks):
    _tell(django_capture_on_commit_callbacks)
    board_notice.sweep(now=timezone.now() + datetime.timedelta(days=31))
    assert not BoardNotice.objects.exists()


def test_a_notice_older_than_two_days_is_given_up(members, django_capture_on_commit_callbacks):
    with mock.patch("django.core.mail.send_mail", side_effect=OSError("mail service down")):
        _tell(django_capture_on_commit_callbacks)
    later = timezone.now() + board_notice.KEEP_TRYING + datetime.timedelta(hours=1)
    assert board_notice.sweep(now=later) == 0
    notice = BoardNotice.objects.get()
    assert notice.given_up_at is not None and notice.body == ""
    assert not mail.outbox


def _refusing(addresses, *, result=None):
    """send_mail that raises for ``addresses`` (or returns ``result`` for them)."""
    from django.core.mail import send_mail as real

    def send(subject, body, sender, to, **kw):
        if to[0] in addresses:
            if result is None:
                raise OSError("refused")
            return result
        return real(subject, body, sender, to, **kw)

    return send


def test_a_retry_never_goes_to_someone_no_longer_on_the_board(
    members, django_capture_on_commit_callbacks
):
    """Catch-up #325 (CodeRabbit on 0.145): a seat that ends inside the retry window
    gets nothing more."""
    from community.models import BoardSeat, SeatEndReason, today

    with mock.patch("django.core.mail.send_mail", side_effect=_refusing({"morgan@example.test"})):
        _tell(django_capture_on_commit_callbacks)
    with system_access("t"):
        BoardSeat.objects.filter(person__user=members[0]).update(
            ended_on=today(), end_reason=SeatEndReason.values[0]
        )
    mail.outbox = []
    assert board_notice.sweep(now=timezone.now() + LATER) == 1
    assert mail.outbox == []
    assert BoardNotice.objects.get().sent_at is not None


def test_a_retry_is_not_marked_for_someone_who_joined_since(
    members, django_capture_on_commit_callbacks
):
    """#523: they saw the subject of a notice that was never sent to them."""
    from core import email as core_email

    marked = []

    def send(*args, **kwargs):
        marked.append(core_email._audience.get())
        return 1

    with mock.patch("django.core.mail.send_mail", side_effect=_refusing({"morgan@example.test"})):
        _tell(django_capture_on_commit_callbacks)
    make_member(board=True, lots=[LotFactory()], email="riley@example.test")
    with mock.patch("django.core.mail.send_mail", side_effect=send):
        assert board_notice.sweep(now=timezone.now() + LATER) == 1
    assert marked == [("casey@example.test", "morgan@example.test")]


def test_a_late_first_try_is_marked_for_everyone_it_goes_to(
    members, django_capture_on_commit_callbacks
):
    """0.171.5 review: the server stopped before the first try, so it also goes to a member
    who joined meanwhile, and they may see its subject."""
    from core import email as core_email

    marked = []

    def send(*args, **kwargs):
        marked.append((args[3][0], core_email._audience.get()))
        return 1

    with mock.patch("comms.board_notice.run"):
        _tell(django_capture_on_commit_callbacks)
    make_member(board=True, lots=[LotFactory()], email="riley@example.test")
    with mock.patch("django.core.mail.send_mail", side_effect=send):
        assert board_notice.sweep(now=timezone.now() + LATER) == 1
    assert {to for to, _audience in marked} >= {"riley@example.test", "morgan@example.test"}
    assert all(to in audience for to, audience in marked)


def test_a_retry_after_a_late_first_try_keeps_who_it_was_for(
    members, django_capture_on_commit_callbacks
):
    """#543, #547: Riley joined before the late first try, which reached them; the retry
    for Morgan is still marked for Riley, and never for Casey's successor, who came after."""
    from core import email as core_email

    marked = []

    def send(*args, **kwargs):
        marked.append(core_email._audience.get())
        return 1

    with mock.patch("comms.board_notice.run"):
        _tell(django_capture_on_commit_callbacks)
    make_member(board=True, lots=[LotFactory()], email="riley@example.test")
    with mock.patch("django.core.mail.send_mail", side_effect=_refusing({"morgan@example.test"})):
        assert board_notice.sweep(now=timezone.now() + LATER) == 0
    make_member(board=True, lots=[LotFactory()], email="jordan@example.test")
    with mock.patch("django.core.mail.send_mail", side_effect=send):
        assert board_notice.sweep(now=timezone.now() + 5 * LATER) == 1
    [audience] = marked
    assert "riley@example.test" in audience and "jordan@example.test" not in audience


def test_a_send_accepted_for_no_one_is_tried_again(members, django_capture_on_commit_callbacks):
    """Catch-up #325: the backend can return 0 without raising (the elevation guard
    failing closed); that address is still to do."""
    with mock.patch(
        "django.core.mail.send_mail", side_effect=_refusing({"morgan@example.test"}, result=0)
    ):
        _tell(django_capture_on_commit_callbacks)
    notice = BoardNotice.objects.get()
    assert notice.sent_at is None and notice.pending_to == ["morgan@example.test"]


def test_a_copy_held_on_purpose_counts_as_done(members, django_capture_on_commit_callbacks):
    """Catch-up #325: a copy the pre-launch hold or the elevation guard keeps back is
    done, as for every other send, never retried a day long."""
    with (
        mock.patch(
            "django.core.mail.send_mail", side_effect=_refusing({"morgan@example.test"}, result=0)
        ),
        mock.patch("comms.mailhold.held_on_purpose", return_value=True),
    ):
        _tell(django_capture_on_commit_callbacks)
    assert BoardNotice.objects.get().sent_at is not None


def test_a_try_that_lost_its_claim_stops_and_writes_nothing(
    members, django_capture_on_commit_callbacks
):
    """Catch-up #325: a send that stalls past the claim lets another try take the
    notice; the stalled try sends no more and leaves the other try's result alone."""
    taken = []

    def stall(subject, body, sender, to, **kw):
        taken.append(to[0])
        if len(taken) == 1:  # another worker takes the notice while this send stalls
            BoardNotice.objects.update(claimed_until=timezone.now() + datetime.timedelta(hours=1))
        return 1

    with mock.patch("django.core.mail.send_mail", side_effect=stall):
        _tell(django_capture_on_commit_callbacks)
    assert len(taken) == 1  # the second address was left to the try that holds the claim
    notice = BoardNotice.objects.get()
    assert notice.sent_at is None and notice.tries == 1


def test_a_try_that_stops_part_way_never_emails_the_ones_already_sent(
    members, django_capture_on_commit_callbacks
):
    """Stand-in SIR-504: who is still to be sent to is kept as the try goes,
    so a worker stopped in the middle leaves only the rest for the next one."""

    def stop_at_the_second(subject, body, sender, to, **kw):
        if to == ["morgan@example.test"]:
            raise SystemExit
        return 1

    with (
        mock.patch("django.core.mail.send_mail", side_effect=stop_at_the_second),
        pytest.raises(SystemExit),
    ):
        _tell(django_capture_on_commit_callbacks)
    assert BoardNotice.objects.get().pending_to == ["morgan@example.test"]
