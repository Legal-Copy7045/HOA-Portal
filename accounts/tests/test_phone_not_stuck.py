"""Codes by phone count as a homeowner's way in for the board's warnings
(owner report 2026-12-17, D164).

Homeowners who sign in with a password and a code by text or call were
listed on the board's My items as "can't sign in yet: no passkey or app
after 7 days", showed "MFA not enrolled" on their page, "Signed in, no
passkey or app yet" on Invitations and the onboarding list, and counted in
the weekly "haven't signed up" nudge. Working phone codes now count for a
homeowner-side login; a board or staff login still needs a passkey or app,
and so does a login whose codes could not be used now (the feature off,
Twilio not connected, a first number still waiting, the pre-launch hold).
No test touches the network: Twilio is a fake."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts import phone_signin, rollout, services
from accounts.models import Invitation, PhoneCodeEvent, PhoneCodeEventKind, PhoneSignIn, User
from accounts.tests.test_phone_signin import FakeVerify
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.my_items import items_for
from core.scoping import system_access

pytestmark = pytest.mark.django_db

NUMBER = "+12155550142"  # fictional (555 exchange)


@pytest.fixture
def fake(monkeypatch):
    double = FakeVerify()
    monkeypatch.setattr(phone_signin, "provider", lambda: double)
    return double


@pytest.fixture
def feature_on():
    return FeatureSetting.objects.create(key="phone_signin", enabled=True)


@pytest.fixture
def board():
    return make_member(board=True)


def _week_old(user):
    User.objects.filter(pk=user.pk).update(
        date_joined=timezone.now() - datetime.timedelta(days=8),
        last_login=timezone.now() - datetime.timedelta(days=6),
    )


def _phone(user, *, usable=True):
    with system_access("test"):
        return PhoneSignIn.objects.create(
            user=user,
            number=NUMBER,
            usable_from=timezone.now() + datetime.timedelta(hours=0 if usable else 24),
            last_verified_at=timezone.now() - datetime.timedelta(minutes=5),
        )


def _owner_by_phone(**kwargs):
    user = make_member(lots=[LotFactory()], mfa=False, **kwargs)
    _week_old(user)
    _phone(user)
    return user


def _person(user):
    with system_access("test"):
        return Person.objects.get(user=user)


def _stuck_titles(board):
    return [i.title for i in items_for(board) if "can't sign in yet" in i.title]


def _stuck_ids():
    return {p.user_id for p in services.stuck_logins()}


def test_a_homeowner_signing_in_with_phone_codes_is_not_stuck(board, fake, feature_on):
    user = _owner_by_phone()
    assert user.pk not in _stuck_ids()
    assert _stuck_titles(board) == []
    assert phone_signin.works_for(user)


def test_a_homeowner_with_no_way_in_is_still_listed(board, fake, feature_on):
    user = make_member(lots=[LotFactory()], mfa=False)
    _week_old(user)
    assert user.pk in _stuck_ids()
    assert _stuck_titles(board) == [f"{_person(user).display_name} can't sign in yet"]


def test_phone_codes_count_only_while_the_board_has_them_on(board, fake):
    user = _owner_by_phone()
    assert user.pk in _stuck_ids()  # feature off: the codes can't be used
    FeatureSetting.objects.create(key="phone_signin", enabled=True)
    assert user.pk not in _stuck_ids()


def test_phone_codes_count_only_while_twilio_is_connected(board, fake, feature_on):
    user = _owner_by_phone()
    fake.available = False
    assert user.pk in _stuck_ids()


def test_a_first_number_still_waiting_does_not_count(board, fake, feature_on):
    user = make_member(lots=[LotFactory()], mfa=False)
    _week_old(user)
    _phone(user, usable=False)
    assert user.pk in _stuck_ids()


def test_codes_held_until_go_live_do_not_count(board, fake, feature_on):
    from comms import mailhold

    user = _owner_by_phone()
    with (
        mock.patch.object(mailhold, "active", return_value=True),
        mock.patch.object(mailhold, "allowed_user_ids", return_value=set()),
    ):
        assert user.pk in _stuck_ids()
    with (
        mock.patch.object(mailhold, "active", return_value=True),
        mock.patch.object(mailhold, "allowed_user_ids", return_value={user.pk}),
    ):
        assert user.pk not in _stuck_ids()


def test_a_board_member_with_phone_codes_still_needs_a_passkey_or_app(fake, feature_on):
    """D164 elevation guard: board and staff never count phone codes."""
    viewer = make_member(board=True)
    member = make_member(board=True, lots=[LotFactory()], mfa=False)
    _week_old(member)
    _phone(member)
    assert member.pk in _stuck_ids()
    assert not phone_signin.works_for(member)
    assert f"{_person(member).display_name} can't sign in yet" in _stuck_titles(viewer)


def test_a_staff_login_with_phone_codes_still_needs_a_passkey_or_app(fake, feature_on):
    user = _owner_by_phone()
    User.objects.filter(pk=user.pk).update(is_staff=True)
    assert user.pk in _stuck_ids()


def test_phone_codes_never_count_as_a_passkey_or_app_for_fresh_checks(fake, feature_on):
    """The fix is for the board's warnings only: fresh checks, signatures and
    keys keep asking for a passkey or app."""
    from accounts.auth import has_strong_authenticator

    user = _owner_by_phone()
    assert phone_signin.works_for(user)
    assert not has_strong_authenticator(user)


def test_person_page_shows_phone_codes_as_mfa(client, board, fake, feature_on):
    user = _owner_by_phone()
    client.force_login(board)
    page = client.get(reverse("person_detail", args=[_person(user).pk])).content.decode()
    assert "MFA: codes by phone" in page
    assert "MFA not enrolled" not in page
    assert "never added a passkey or app" not in page


def test_person_page_still_warns_for_a_board_member_with_phone_codes(
    client, board, fake, feature_on
):
    member = make_member(board=True, lots=[LotFactory()], mfa=False)
    _phone(member)
    client.force_login(board)
    page = client.get(reverse("person_detail", args=[_person(member).pk])).content.decode()
    assert "MFA not enrolled" in page
    assert "MFA: codes by phone" not in page


def test_invitations_page_shows_phone_users_as_signed_up(board, fake, feature_on):
    user = _owner_by_phone()
    entry = next(e for e in rollout.overview().owners if e["person"].user_id == user.pk)
    assert entry["status"] == "signed_up"
    assert rollout.owner_status(has_login=True, by_phone=True, has_email=True, bouncing=False) == (
        "signed_up"
    )
    assert (
        rollout.owner_status(has_login=True, has_email=True, bouncing=False) == "no_authenticator"
    )


def test_onboarding_list_shows_phone_users_as_signed_up(board, fake, feature_on):
    user = _owner_by_phone()
    row = next(r for r in services.onboarding_rows() if r["person"].user_id == user.pk)
    assert row["status"] == "signed_up"


def test_weekly_nudge_does_not_count_phone_users(board, fake, feature_on):
    user = make_member(lots=[LotFactory()], mfa=False)
    _week_old(user)
    person = _person(user)
    _phone(user)
    month_ago = timezone.now() - datetime.timedelta(days=30)
    with system_access("test"):
        # The first invitation, accepted a month ago (the login it made).
        Invitation.objects.create(
            person=person,
            email=user.email,
            created_at=month_ago,
            expires_at=month_ago + datetime.timedelta(days=14),
            accepted_at=month_ago,
            accepted_user=user,
        )
    assert person.pk not in rollout.stale_person_ids(days=14)
    FeatureSetting.objects.filter(key="phone_signin").update(enabled=False)
    assert person.pk in rollout.stale_person_ids(days=14)


def test_a_number_never_verified_does_not_count(board, fake, feature_on):
    """0.128.0 review low: a number nobody ever approved a code to (set up some
    other way) leaves the board's warning in place."""
    user = make_member(lots=[LotFactory()], mfa=False)
    _week_old(user)
    with system_access("test"):
        PhoneSignIn.objects.create(user=user, number=NUMBER, usable_from=timezone.now())
    assert user.pk in _stuck_ids()
    assert not phone_signin.works_for(user)


def test_a_number_refused_since_its_last_code_does_not_count(board, fake, feature_on):
    """A line check that refused this person after their last approved code
    puts the warning back; an older refusal does not."""
    user = _owner_by_phone()
    with system_access("test"):
        PhoneCodeEvent.objects.create(
            user=user,
            kind=PhoneCodeEventKind.REFUSED,
            at=timezone.now() - datetime.timedelta(days=1),
        )
    assert user.pk not in _stuck_ids()
    with system_access("test"):
        PhoneCodeEvent.objects.create(user=user, kind=PhoneCodeEventKind.REFUSED)
    assert user.pk in _stuck_ids()
    assert not phone_signin.works_for(user)


def test_the_latest_refusal_outlives_the_two_day_clean_up(board, fake, feature_on):
    """Aikido (catch-up): the clean-up of old phone code events keeps each person's latest
    refusal (address hash blanked), so a refused number does not look working again."""
    user = _owner_by_phone()
    other = make_member(lots=[LotFactory()], mfa=False)
    old = timezone.now() - datetime.timedelta(days=3)
    with system_access("test"):
        PhoneCodeEvent.objects.create(
            user=user, kind=PhoneCodeEventKind.REFUSED, ip_hash="h1", at=old
        )
        PhoneCodeEvent.objects.create(user=user, kind=PhoneCodeEventKind.SENT, at=old)
        # make the number's verification older than the refusal
        PhoneSignIn.objects.filter(user=user).update(
            last_verified_at=old - datetime.timedelta(hours=1)
        )
    phone_signin._note(PhoneCodeEventKind.SENT, other, "h2")
    with system_access("test"):
        kept = list(PhoneCodeEvent.objects.filter(user=user))
    assert [(e.kind, e.ip_hash) for e in kept] == [(PhoneCodeEventKind.REFUSED, "")]
    assert user.pk in _stuck_ids()


def test_a_sign_in_reset_that_ran_out_hides_nobody(board):
    """#401: only a reset that still works counts as help on its way."""
    from accounts.models import MfaReset

    owner = make_member(lots=[LotFactory()], mfa=False)
    _week_old(owner)
    now = timezone.now()
    with system_access("test"):
        reset = MfaReset.objects.create(
            subject=owner,
            started_by=board,
            request_expires_at=now + datetime.timedelta(hours=1),
        )
        assert owner.person not in services.stuck_logins()
        MfaReset.objects.filter(pk=reset.pk).update(
            request_expires_at=now - datetime.timedelta(hours=1)
        )
        assert owner.person in services.stuck_logins()


def test_signing_out_the_other_devices_keeps_this_one(client):
    """#676: a lost phone stayed signed in until the password changed."""
    from django.test import Client
    from django.urls import reverse

    from audit.models import AuditEvent

    owner = make_member(lots=[LotFactory()])
    phone = Client()
    phone.force_login(owner)
    client.force_login(owner)
    home = reverse("my_profile")
    assert phone.get(home).status_code == client.get(home).status_code == 200
    assert client.get(reverse("sign_out_others")).status_code == 405
    page = client.post(reverse("sign_out_others"), follow=True)
    assert page.status_code == 200 and "other devices are signed out" in page.content.decode()
    assert client.get(home).status_code == 200
    assert phone.get(home).status_code == 302
    assert AuditEvent.objects.filter(action="auth.other_devices_signed_out").count() == 1


def test_signing_out_the_other_devices_leaves_the_this_was_not_me_link(client):
    """Whoever set up a login with somebody else's letter could end the owner's link."""
    from django.urls import reverse

    from accounts import home_signup

    owner = make_member(lots=[LotFactory()])
    token = home_signup.not_me_token(owner)
    client.force_login(owner)
    client.post(reverse("sign_out_others"))
    assert home_signup.user_for_not_me(token) == owner
    owner.refresh_from_db()
    owner.session_generation += 1  # a reset by the board
    owner.save(update_fields=["session_generation"])
    assert home_signup.user_for_not_me(token) is None
