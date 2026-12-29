"""Small points left on invitations, letters and sign-in (issues 822, 760, 766, 753, 756, 780;
D-SWEEP-MESSAGES-1228). Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import invite_last_days, phone_signin, rollout, services
from accounts.models import PhoneSignIn, User
from accounts.tests.test_first_day_signup import _invs
from accounts.tests.test_golive_rehearsal_1227 import (  # noqa: F401
    _someone_else_signs_in_with,
    board,
    paper_on,
)
from accounts.tests.test_invite_last_days import _later, pat  # noqa: F401
from accounts.tests.test_rollout import _inv, _owner, _set_rule
from audit.models import AuditEvent, Channel
from comms import sms
from community import services as community
from community.models import Ownership
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def jobs():
    with (
        mock.patch("accounts.tasks.send_invitation.defer") as defer,
        mock.patch("django.db.transaction.on_commit", side_effect=lambda fn, **kw: fn()),
    ):
        yield defer


# --- Invitation emails -------------------------------------------------------------------------


def test_a_reminder_is_not_sent_to_an_email_another_account_took_since(pat, jobs):  # noqa: F811
    with _later(days=5, hours=1):
        assert invite_last_days.send() == 1
        _someone_else_signs_in_with("pat@example.test")
        assert services.send_invitation_email(_inv(pat).pk, reminder=True) is False
    with _later(days=6, hours=1):
        invite_last_days.send()
    assert jobs.call_count == 1 and mail.outbox == []  # not queued again either


def test_reminders_sent_again_count_toward_the_days_cap(pat, jobs):  # noqa: F811
    more = _owner("Casey Example", "casey@example.test")
    services.create_invitation(person=more, actor=SYSTEM)
    services.send_invitation_email(_inv(more).pk)
    with _later(days=5, hours=1):
        assert invite_last_days.send() == 2  # neither email goes
    jobs.reset_mock()
    _set_rule("invitations.daily_cap", 1)
    with _later(days=6, hours=1):
        invite_last_days.send()
        assert jobs.call_count == 1 and rollout.remaining_today() == 0


def test_a_failed_invitation_is_not_emailed_again_after_the_board_sent_it(jobs):
    person = _owner("Pat Example", "pat@example.test")
    services.create_invitation(person=person, actor=SYSTEM)  # its first try fails
    inv = _inv(person)
    services.resend_invitation(inv, actor=SYSTEM)
    assert services.send_invitation_email(inv.pk) is True
    link = _inv(person).token_hash
    assert services.send_invitation_email(inv.pk) is False  # the first job, tried again
    assert _inv(person).token_hash == link and len(mail.outbox) == 1


def test_a_setup_link_the_owner_sent_is_recorded_as_the_workers():
    person = _owner("Pat Example", "pat@example.test")
    services.create_invitation(person=person, actor=SYSTEM, by_worker=True)
    assert AuditEvent.objects.get(action="invite.created").channel == Channel.WORKER


# --- Letters -----------------------------------------------------------------------------------


@pytest.mark.parametrize("second_owner", [True, False])
def test_no_letter_is_offered_whose_code_would_be_refused(
    client,
    board,  # noqa: F811
    paper_on,  # noqa: F811
    second_owner,
):
    lot = LotFactory()
    two_homes = _owner("Avery Lee (demo)", "", lot)
    community.record_ownership(
        person=two_homes, lot=LotFactory(), start_date=days_ago(30), actor=SYSTEM
    )
    if second_owner:
        other = _owner("Morgan Lee (demo)", "", lot)
    rows = {e["person"].pk: e for e in rollout.overview().owners}
    client.force_login(board)
    page = client.get(reverse("rollout")).content.decode()
    assert rows[two_homes.pk]["can_letter"] is not second_owner
    assert ("rollout-own-email" in page) is second_owner
    if second_owner:
        assert rows[other.pk]["can_letter"]
        with pytest.raises(rollout.RolloutError):
            rollout.print_letters([two_homes.pk], actor=board)


def test_a_letter_never_printed_marks_no_other_owner_as_mailed(board, paper_on):  # noqa: F811
    lot = LotFactory()
    leaves, stays = _owner("Avery Lee (demo)", "", lot), _owner("Morgan Lee (demo)", "", lot)
    rollout.mail_letters([leaves.pk, stays.pk], actor=board)
    letter = _invs(leaves)[0]
    with system_access("test"):
        row = Ownership.objects.get(person=leaves)
    community.end_ownership(ownership=row, end_date=days_ago(0), actor=SYSTEM)
    rollout.letter_went_out(letter, timezone.now(), by=board)
    assert _invs(stays)[0].mailed_at is None


@pytest.mark.parametrize(
    ("home", "address", "same"),
    [
        ("7 Example Lane Hillcrest PA 17000", "7 Example Ln Unit 2\nHillcrest, PA 17000", True),
        ("7 Example Lane Hillcrest PA 17000", "7 Example Ln Apt B", True),
        ("7 Example Lane Hillcrest PA 17000", "17 Example Ln Unit 2", False),
        ("7 Example Lane Hillcrest PA 17000", "7 Other Ln Unit 2", False),
    ],
    ids=["unit_and_town", "unit", "other_number", "other_street"],
)
def test_a_unit_on_the_mailing_address_still_names_the_home(home, address, same):
    assert rollout._names_street(address, LotFactory(street_address=home)) is same


# --- Sign-in phones and texts ------------------------------------------------------------------

NUMBER = "+12155550123"


def _confirmed(user, *codes):
    """A sign-in phone confirmed now; ``codes``: (channel, minutes before) of each code sent."""
    now = timezone.now()
    with system_access("t"):
        row = PhoneSignIn.objects.create(
            user=user, number=NUMBER, usable_from=now, last_verified_at=now
        )
        for channel, minutes in codes:
            AuditEvent.objects.create(
                action="phone_signin.code_sent",
                actor=user,
                target_type="accounts.user",
                target_id=str(user.pk),
                occurred_at=now - datetime.timedelta(minutes=minutes),
                metadata={"channel": channel, "purpose": "signin"},
            )
    return row


@pytest.mark.parametrize(
    ("codes", "by_text"),
    [
        ([("sms", 1)], True),
        ([("call", 2), ("sms", 1)], False),  # the call's code may be the one typed
        ([("call", 30), ("sms", 1)], True),  # that one had run out
        ([("sms", 2), ("call", 1)], False),
        ([], False),
    ],
)
def test_a_call_a_moment_before_a_text_counts_as_a_call(codes, by_text):
    row = _confirmed(make_member(lots=[LotFactory()]), *codes)
    assert phone_signin.last_code_was_a_text(row) is by_text


def test_texts_stopped_in_another_tab_need_a_new_code(monkeypatch):
    owner = make_member(lots=[LotFactory()])
    monkeypatch.setattr(sms, "available", lambda request=None: True)
    _confirmed(owner, ("sms", 1))
    assert sms.turn_on_with_signin_number(user=owner, number=NUMBER) == NUMBER
    sms.stop(user=owner)
    assert sms.turn_on_with_signin_number(user=owner, number=NUMBER) == ""


def test_a_phone_saved_while_this_wasnt_me_is_used_is_not_kept(rf, monkeypatch):
    owner = make_member(lots=[LotFactory()], mfa=False)
    request = rf.post("/")
    request.user, request.session = owner, {}
    for name, value in (
        ("enrol_refusal", lambda user: ""),
        ("_first_number_or_fresh", lambda user, request: True),
        ("pending_number", lambda request: NUMBER),
    ):
        monkeypatch.setattr(phone_signin, name, value)

    def signed_out_meanwhile(*args, **kwargs):
        User.objects.filter(pk=owner.pk).update(session_generation=owner.session_generation + 1)
        return True

    monkeypatch.setattr(phone_signin, "_check", signed_out_meanwhile)
    with pytest.raises(phone_signin.PhoneSignInError):
        phone_signin.confirm_enrolment(owner, "123456", request=request)
    assert not PhoneSignIn.objects.unscoped("t").filter(user=owner).exists()
    assert AuditEvent.objects.filter(action="phone_signin.refused").exists()  # not undone with it
