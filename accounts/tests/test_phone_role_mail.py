"""Role mail and the elevation guard (D164, coordinator 2026-12-01).

While the guard holds a phone-code user's privileged role off, every email
sent to them because of that role (the board digest, a decision waiting, an
ARC review update...) is swapped in the email backend for one content-free
notice, at most once a day. Homeowner-side mail is unchanged, and once they
have used a passkey or app the role mail is normal again."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.utils import timezone

from accounts.models import PhoneCodeEvent, PhoneSignIn
from community.models import SeatType
from community.tests.factories import LotFactory, days_ago, enroll_totp, make_member
from core import elevation, policy
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _real_backend(settings):
    """The portal's own backend (pytest-django swaps in locmem), with locmem
    as its relay: the guard sits in the backend, where every email passes."""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"


BOARD_ONLY_TEXT = "Pond contractor dispute 4471"


def _guarded_board_member():
    from community import services

    user = make_member(lots=[LotFactory()], mfa=False)
    with system_access("t"):
        PhoneSignIn.objects.create(user=user, number="+12155550142", usable_from=timezone.now())
    services.record_board_seat(
        person=user.person, seat_type=SeatType.OWNER_ELECTED, term_start=days_ago(1), actor=SYSTEM
    )
    policy.invalidate_roles()
    return user


def _to(user):
    return [m for m in mail.outbox if user.email in m.to]


def _only_the_notice(user):
    got = _to(user)
    assert len(got) == 1, [m.subject for m in got]
    message = got[0]
    assert elevation.ROLE_NOTICE_TEXT in message.body
    text = message.subject + message.body
    assert BOARD_ONLY_TEXT not in text and "[Board]" not in text
    return message


@pytest.fixture
def other_board():
    return make_member(board=True, lots=[LotFactory()])


def test_a_board_digest_becomes_the_notice(other_board):
    from comms import board_digest
    from comms.models import BoardDigestItem
    from community.models import ContactProfile

    user = _guarded_board_member()
    with system_access("t"):
        ContactProfile.objects.create(person=user.person, board_email_mode="daily")
        BoardDigestItem.objects.create(
            user=user, area="Finance", subject=BOARD_ONLY_TEXT, link="http://testserver/finance/"
        )
    mail.outbox.clear()
    board_digest.send_digests("daily")
    _only_the_notice(user)


def test_a_decision_waiting_email_becomes_the_notice(
    other_board, django_capture_on_commit_callbacks
):
    from core import delayed

    user = _guarded_board_member()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        delayed.tell_board(f"Approve or refuse: {BOARD_ONLY_TEXT}", "A change waits for you.")
    _only_the_notice(user)
    # The other board member gets the real mail.
    assert any(BOARD_ONLY_TEXT in m.subject for m in _to(other_board))


def test_an_arc_review_email_becomes_the_notice(django_capture_on_commit_callbacks):
    from arc.models import ArcRequest
    from comms import threads
    from community import services
    from community.models import AppointedBy, Role

    reviewer = make_member(lots=[LotFactory()], mfa=False)
    with system_access("t"):
        PhoneSignIn.objects.create(user=reviewer, number="+12155550142", usable_from=timezone.now())
    services.grant_role(
        person=reviewer.person,
        role=Role.ARC_REVIEWER,
        start_date=days_ago(1),
        appointed_by=AppointedBy.BOARD,
        actor=SYSTEM,
    )
    policy.invalidate_roles()
    lot = LotFactory()
    applicant = make_member(lots=[lot])
    with system_access("t"):
        req = ArcRequest.objects.create(
            lot=lot,
            applicant=applicant.person,
            title=BOARD_ONLY_TEXT,
            description="Fence",
        )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.notify_staff("arc", req)
    _only_the_notice(reviewer)


def test_at_most_one_notice_a_day(other_board, django_capture_on_commit_callbacks):
    from comms.notify import mail_board
    from community.services import board_emails

    user = _guarded_board_member()
    mail.outbox.clear()
    for n in range(3):
        mail_board(board_emails(), subject=f"{BOARD_ONLY_TEXT} {n}", body="x")
    _only_the_notice(user)
    PhoneCodeEvent.objects.unscoped("t").update(at=timezone.now() - datetime.timedelta(hours=25))
    mail_board(board_emails(), subject=BOARD_ONLY_TEXT, body="x")
    assert len(_to(user)) == 2


def test_homeowner_mail_is_unchanged(django_capture_on_commit_callbacks):
    from comms.notify import send_update

    user = _guarded_board_member()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        send_update(
            {user.email},
            subject=f"[Oak] {BOARD_ONLY_TEXT}",
            body="Your own request has an update.",
            link="http://testserver/",
        )
    got = _to(user)
    assert len(got) == 1 and BOARD_ONLY_TEXT in got[0].subject


def test_after_using_a_passkey_or_app_role_mail_is_normal(other_board):
    from allauth.mfa.models import Authenticator

    from comms.notify import mail_board
    from community.services import board_emails

    user = _guarded_board_member()
    enroll_totp(user)
    mail.outbox.clear()
    mail_board(board_emails(), subject=BOARD_ONLY_TEXT, body="x")
    _only_the_notice(user)  # set up, but never used yet
    Authenticator.objects.get(user=user, type=Authenticator.Type.TOTP).record_usage()
    policy.invalidate_roles()
    mail.outbox.clear()
    mail_board(board_emails(), subject=BOARD_ONLY_TEXT, body="x")
    got = _to(user)
    assert len(got) == 1 and BOARD_ONLY_TEXT in got[0].subject


def test_people_without_phone_codes_are_untouched(other_board):
    from comms.notify import mail_board
    from community.services import board_emails

    mail.outbox.clear()
    mail_board(board_emails(), subject=BOARD_ONLY_TEXT, body="x")
    assert [m.subject for m in _to(other_board)] == [f"[Board] {BOARD_ONLY_TEXT}"]
    assert not PhoneCodeEvent.objects.unscoped("t").exists()
