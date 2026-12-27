"""D133: the board digest, per board member."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from comms import board_digest
from comms.models import BoardDigestItem
from comms.notify import mail_board, send_now, send_update
from community.models import ContactProfile
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _mode(user, mode):
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=user.person, defaults={"board_email_mode": mode}
        )


def _link(tag):
    from django.conf import settings

    return settings.PORTAL_BASE_URL + reverse("my_items") + "?t=" + tag


@pytest.fixture
def board():
    return make_member(board=True)


def test_immediately_is_the_default_and_sends_at_once(board):
    mail_board([board.email], subject="Renewals coming up", body="See https://x.test/a")
    assert [m.to for m in mail.outbox] == [[board.email]]
    assert not BoardDigestItem.objects.exists()


@pytest.mark.parametrize("mode", ["daily", "weekly"])
def test_a_digest_member_has_board_mail_collected(board, mode, django_capture_on_commit_callbacks):
    _mode(board, mode)
    mail_board([board.email], subject="Renewals coming up", body="See https://x.test/a.")
    with django_capture_on_commit_callbacks(execute=True):
        send_now([board.email], subject="Vendor onboarding", body="x", board=True, area="Vendors")
        send_update(
            [board.email],
            subject="Update on request #1",
            body="x",
            link="https://x.test/r",
            board=True,
        )
    assert mail.outbox == []
    rows = list(BoardDigestItem.objects.order_by("id").values_list("area", "subject", "link"))
    assert rows[0] == ("Other", "Renewals coming up", "https://x.test/a")
    assert rows[1][:2] == ("Vendors", "Vendor onboarding")
    assert rows[2][2] == "https://x.test/r"


def test_only_the_member_who_chose_it_is_held(board):
    other = make_member(board=True)
    _mode(board, "daily")
    mail_board([board.email, other.email], subject="Renewals coming up", body="b")
    assert [m.to for m in mail.outbox] == [[other.email]]
    assert BoardDigestItem.objects.get().user == board


def test_urgent_always_goes_at_once(board, django_capture_on_commit_callbacks):
    _mode(board, "weekly")
    today = timezone.localdate()
    with django_capture_on_commit_callbacks(execute=True):
        mail_board([board.email], subject="Something", body="b", urgent=True)
        mail_board(
            [board.email], subject="Due soon", body="b", due=today + datetime.timedelta(days=2)
        )
        mail_board(
            [board.email], subject="Overdue", body="b", due=today - datetime.timedelta(days=3)
        )
        mail_board([board.email], subject="Incident #4 opened", body="b")
        mail_board([board.email], subject="Backup failed", body="b")
        send_now([board.email], subject="Key changed", body="b", board=True, urgent=True)
    assert len(mail.outbox) == 6
    assert not BoardDigestItem.objects.exists()
    mail_board([board.email], subject="Later", body="b", due=today + datetime.timedelta(days=3))
    assert BoardDigestItem.objects.count() == 1


def test_services_mark_security_mail_urgent(board):
    from community.tasks import URGENT_KINDS, notify_board

    _mode(board, "daily")
    assert "role_granted" in URGENT_KINDS
    notify_board.func("role_granted")
    assert len(mail.outbox) == 1
    notify_board.func("board_seat_recorded")  # not security: held
    assert len(mail.outbox) == 1 and BoardDigestItem.objects.count() == 1


def test_owner_facing_personal_mail_is_never_digested(django_capture_on_commit_callbacks):
    owner = make_member(lots=[LotFactory()])
    _mode(owner, "daily")  # even a stray preference
    with django_capture_on_commit_callbacks(execute=True):
        send_now([owner.email], subject="Your statement", body="x")  # not board=True
    assert len(mail.outbox) == 1 and not BoardDigestItem.objects.exists()


def test_digest_content_is_grouped_with_counts_and_links(board):
    _mode(board, "daily")
    for subject, area in (("A", "Vendors"), ("B", "Vendors"), ("C", "Finance")):
        mail_board([board.email], subject=subject, body="Open " + _link(subject), area=area)
    assert board_digest.send_digests("daily") == 1
    (msg,) = mail.outbox
    assert msg.to == [board.email] and "daily board digest" in msg.subject
    assert "3 board updates in 2 areas" in msg.body
    assert "Vendors (2)" in msg.body and "Finance (1)" in msg.body
    assert _link("A") in msg.body
    assert "unsubscribe" not in msg.body.lower()
    from core.email_html import render_html

    html = render_html(msg.subject, msg.body, "board")
    assert "Vendors (2)" in html and _link("C") in html
    assert "unsubscribe" not in html.lower()
    assert not BoardDigestItem.objects.exists()


def test_daily_job_skips_weekly_people_and_empty_digests(board):
    other = make_member(board=True)
    _mode(board, "daily")
    _mode(other, "weekly")
    assert board_digest.send_digests("daily") == 0  # nothing held: no empty email
    mail_board([board.email, other.email], subject="Renewals coming up", body="b")
    assert board_digest.send_digests("daily") == 1
    assert [m.to for m in mail.outbox] == [[board.email]]
    assert BoardDigestItem.objects.get().user == other  # the weekly one waits
    assert board_digest.send_digests("weekly") == 1


def test_nothing_is_lost_when_the_job_fails_and_the_retry_sends(board, monkeypatch):
    _mode(board, "daily")
    mail_board([board.email], subject="Renewals coming up", body="b")

    def boom(*a, **k):
        raise OSError("relay down")

    monkeypatch.setattr(board_digest, "send_mail", boom)
    with pytest.raises(RuntimeError):
        board_digest.send_digests("daily")
    assert BoardDigestItem.objects.count() == 1
    monkeypatch.undo()
    assert board_digest.send_digests("daily") == 1
    assert not BoardDigestItem.objects.exists()


def test_one_failure_does_not_block_the_others(monkeypatch):
    a, b = make_member(board=True), make_member(board=True)
    for u in (a, b):
        _mode(u, "daily")
    mail_board([a.email, b.email], subject="Renewals coming up", body="b")
    real = board_digest.send_mail

    def flaky(subject, body, frm, to, **k):
        if to == [a.email]:
            raise OSError("down")
        return real(subject, body, frm, to, **k)

    monkeypatch.setattr(board_digest, "send_mail", flaky)
    with pytest.raises(RuntimeError):
        board_digest.send_digests("daily")
    assert [m.to for m in mail.outbox] == [[b.email]]
    assert list(BoardDigestItem.objects.values_list("user", flat=True)) == [a.pk]


def test_items_the_member_can_no_longer_open_are_dropped(board):
    _mode(board, "daily")
    mail_board([board.email], subject="Renewals coming up", body="b")
    from accounts.models import User

    User.objects.filter(pk=board.pk).update(is_active=False)
    assert board_digest.send_digests("daily") == 0
    assert not BoardDigestItem.objects.exists()


def test_schedule_is_morning_community_time_daily_and_monday_weekly():
    from comms import tasks
    from core import schedule

    schedule.apply_zone("America/New_York")
    rows = {r["task"]: r for r in schedule.schedule()}
    daily = rows["comms.tasks.board_digest_daily"]
    weekly = rows["comms.tasks.board_digest_weekly"]
    assert daily["zone"] == "America/New_York" and weekly["zone"] == "America/New_York"
    assert str(daily["cron"]).startswith("5 7 * * *") and str(weekly["cron"]).startswith(
        "10 7 * * 1"
    )
    assert tasks.board_digest_daily and tasks.board_digest_weekly


def test_my_profile_choice_is_for_board_members_only_and_saved(client, board):
    client.force_login(board)
    page = client.get(reverse("my_profile")).content.decode()
    assert "Daily digest" in page and "Weekly digest" in page and "Immediately (as today)" in page
    client.post(
        reverse("my_profile"),
        {"section": "prefs", "weekly_digest": "now", "board_email_mode": "weekly"},
    )
    with system_access("test"):
        assert ContactProfile.objects.get(person=board.person).board_email_mode == "weekly"

    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert "Board emails" not in client.get(reverse("my_profile")).content.decode()
    client.post(
        reverse("my_profile"),
        {"section": "prefs", "weekly_digest": "now", "board_email_mode": "daily"},
    )
    with system_access("test"):
        profile = ContactProfile.objects.filter(person=owner.person).first()
    assert profile is None or profile.board_email_mode == "now"


def test_what_waits_still_goes_after_going_back_to_immediately(board):
    """#395: the updates held for the digest were never sent."""
    _mode(board, "weekly")
    mail_board([board.email], subject="Renewals coming up", body="See " + _link("a"))
    assert board_digest.send_digests("daily") == 0  # still theirs, on their own day
    _mode(board, "now")
    assert board_digest.send_digests("daily") == 1
    assert "Renewals coming up" in mail.outbox[-1].body
    assert not BoardDigestItem.objects.exists()
    # In words of its own: they no longer have a digest to switch back from.
    assert mail.outbox[-1].subject == "[Board] Updates that were waiting"
    assert "You chose this digest" not in mail.outbox[-1].body
    assert "This is the last digest." in mail.outbox[-1].body


def test_somebody_who_left_the_board_gets_nothing_that_still_waited(board):
    """They may still own a home here: the updates were for board work."""
    from community.models import BoardSeat

    _mode(board, "daily")
    mail_board([board.email], subject="Renewals coming up", body="See " + _link("a"))
    with system_access("test"):
        BoardSeat.objects.filter(person=board.person).update(
            ended_on=timezone.localdate(), end_reason="resigned"
        )
    from community import services
    from core.policy import SYSTEM

    services.record_ownership(
        person=board.person, lot=LotFactory(), start_date=timezone.localdate(), actor=SYSTEM
    )
    assert board_digest.send_digests("daily") == 0
    assert mail.outbox == [] and not BoardDigestItem.objects.exists()
