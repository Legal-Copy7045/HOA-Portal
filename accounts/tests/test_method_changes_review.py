"""Whole-codebase security review 2026-12-18, M-1: adding or removing a
passkey or authenticator app.

An elevated login (board, staff, sysadmin) that already has a working passkey
or app confirms it again before adding or removing one, never only with the
password; and every passkey or app added beside an existing one, or removed,
is told to every email on file, whatever the session's second factor."""

from __future__ import annotations

import datetime

import pytest
from allauth.mfa.models import Authenticator
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


def _signed_in(client, user, method="password", **extra):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods_user"] = str(user.pk)
    entry = {"method": method, "at": timezone.now().timestamp(), "reauthenticated": True}
    entry.update(extra)
    session["account_authentication_methods"] = [entry]
    session.save()


def _app(user):
    return Authenticator.objects.get(user=user, type=Authenticator.Type.TOTP)


@pytest.mark.parametrize("name", ["mfa_add_webauthn", "mfa_activate_totp"])
def test_a_board_member_with_a_password_reauth_only_is_sent_to_confirm_their_app(client, name):
    board = make_member(board=True, lots=[LotFactory()])  # has an authenticator app
    _signed_in(client, board)  # password re-auth: allauth alone would let it through
    response = client.get(reverse(name))
    assert response.status_code == 302
    assert reverse("mfa_reauthenticate") in response["Location"]


def test_a_board_member_who_just_confirmed_the_app_may_add_a_passkey(client):
    board = make_member(board=True, lots=[LotFactory()])
    _signed_in(client, board, method="mfa", type="totp", id=_app(board).pk)
    response = client.get(reverse("mfa_add_webauthn"))
    assert response.status_code == 200


def test_removing_a_passkey_as_a_sysadmin_needs_a_fresh_check(client):
    admin = make_member(roles=[Role.SYSADMIN], lots=[LotFactory()])
    key = Authenticator.objects.create(
        user=admin, type=Authenticator.Type.WEBAUTHN, data={"name": "Laptop"}
    )
    _signed_in(client, admin)
    response = client.post(reverse("mfa_remove_webauthn", args=[key.pk]))
    assert response.status_code == 302
    assert Authenticator.objects.filter(pk=key.pk).exists()


def test_a_homeowner_is_not_asked_again(client):
    owner = make_member(lots=[LotFactory()])
    _signed_in(client, owner)
    assert client.get(reverse("mfa_add_webauthn")).status_code == 200


def test_a_board_member_setting_up_their_first_method_is_not_asked(rf):
    from accounts.mfa_views import _fresh_for_elevated

    board = make_member(board=True, lots=[LotFactory()], mfa=False)
    request = rf.get(reverse("mfa_activate_totp"))
    request.user = board
    request.session = {}
    assert _fresh_for_elevated(request, adding=True) is None


def test_a_second_method_added_or_one_removed_is_told_by_email(django_capture_on_commit_callbacks):
    from allauth.mfa import signals

    owner = make_member(lots=[LotFactory()], email="casey.test@example.com")
    key = Authenticator.objects.create(
        user=owner, type=Authenticator.Type.WEBAUTHN, data={"name": "Phone"}
    )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        signals.authenticator_added.send(
            sender=Authenticator, request=None, user=owner, authenticator=key
        )
    # One message per address on file, the sign-in address among them.
    assert mail.outbox and all("passkey was added to your sign-in" in m.body for m in mail.outbox)
    assert any("casey.test@example.com" in m.to for m in mail.outbox)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        signals.authenticator_removed.send(
            sender=Authenticator, request=None, user=owner, authenticator=key
        )
    assert mail.outbox and all("passkey was removed from" in m.body for m in mail.outbox)


def _hold_notice(user, row):
    from comms.notify import send_now

    send_now([user.email], subject="Changed", body="A passkey was added")


@pytest.mark.parametrize("by_phone_code", [False, True])
def test_a_notice_the_mail_service_did_not_take_is_sent_later(monkeypatch, by_phone_code):
    """#780: without the email nobody has the "This wasn't me" link."""
    from unittest import mock

    from allauth.mfa import signals

    from accounts import tasks
    from core.email import EmailUnavailable

    owner = make_member(lots=[LotFactory()], email="casey.test@example.com")
    key = Authenticator.objects.create(
        user=owner, type=Authenticator.Type.WEBAUTHN, data={"name": "Phone"}
    )
    monkeypatch.setattr("django.db.transaction.on_commit", lambda fn, *a, **k: fn())
    jobs, down = [], [True]
    job = mock.Mock(defer=lambda **kw: jobs.append(kw))
    monkeypatch.setattr(tasks.send_method_notice, "configure", lambda **kw: job)
    real = mail.backends.locmem.EmailBackend.send_messages

    def send(self, messages):
        if down[0]:
            raise OSError("down")
        return real(self, messages)

    monkeypatch.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", send)
    monkeypatch.setattr("django.conf.settings.EMAIL_BACKEND", "core.email.RedirectingBackend")
    mail.outbox.clear()
    if by_phone_code:  # its own notice, of the hold
        from accounts import new_methods

        monkeypatch.setattr(new_methods, "notify", _hold_notice)
        monkeypatch.setattr(new_methods, "wait_for", lambda user: datetime.timedelta(hours=24))
        new_methods.hold(owner, key)
    else:
        signals.authenticator_added.send(
            sender=Authenticator, request=None, user=owner, authenticator=key
        )
    (args,) = jobs
    assert mail.outbox == []
    with pytest.raises(EmailUnavailable):
        tasks.send_method_notice(**args)
    down[0] = False
    tasks.send_method_notice(**args)
    if by_phone_code:  # the wait left, whatever kind of code
        assert "an emailed or texted code" in mail.outbox[0].body
        assert "starts working in" in mail.outbox[0].body
    assert mail.outbox and all("passkey was added to your sign-in" in m.body for m in mail.outbox)
    mail.outbox.clear()
    key.delete()  # removed meanwhile: its removal has its own email
    tasks.send_method_notice(**args)
    assert mail.outbox == []


def test_the_first_method_set_up_sends_no_notice(django_capture_on_commit_callbacks):
    from allauth.mfa import signals

    owner = make_member(lots=[LotFactory()], mfa=False)
    key = Authenticator.objects.create(
        user=owner, type=Authenticator.Type.WEBAUTHN, data={"name": "Phone"}
    )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        signals.authenticator_added.send(
            sender=Authenticator, request=None, user=owner, authenticator=key
        )
    assert mail.outbox == []


def _held_past_wait(user, authenticator):
    """A method added from a phone-code session: past its wait, never
    confirmed by a second board member."""
    import datetime

    from accounts.models import AuthenticatorHold
    from core import request_cache

    now = timezone.now()
    AuthenticatorHold.objects.unscoped("test").create(
        authenticator=authenticator,
        user=user,
        kind=str(authenticator.type),
        created_at=now - datetime.timedelta(days=2),
        active_from=now - datetime.timedelta(days=1),
    )
    request_cache.forget_all()


def test_an_unconfirmed_method_cannot_vouch_for_a_new_one(client):
    """Aikido PR 222: a method planted from a phone-code session, past its
    wait but never confirmed, does not count as the fresh check for adding
    another, which would then skip the board's confirmation."""
    board = make_member(board=True, lots=[LotFactory()])  # a confirmed app
    planted = Authenticator.objects.create(
        user=board, type=Authenticator.Type.WEBAUTHN, data={"name": "Other"}
    )
    _held_past_wait(board, planted)
    _signed_in(client, board, method="mfa", type="webauthn", id=planted.pk)
    response = client.get(reverse("mfa_activate_totp"))
    assert response.status_code == 302
    assert "reauthenticate" in response["Location"]


def test_with_only_an_unconfirmed_method_adding_is_refused_and_removing_is_not(client):
    board = make_member(board=True, lots=[LotFactory()], mfa=False)
    planted = Authenticator.objects.create(
        user=board, type=Authenticator.Type.WEBAUTHN, data={"name": "Other"}
    )
    _held_past_wait(board, planted)
    _signed_in(client, board, method="mfa", type="webauthn", id=planted.pk)
    assert client.get(reverse("mfa_activate_totp")).status_code == 403
    assert client.get(reverse("mfa_remove_webauthn", args=[planted.pk])).status_code != 403


def test_an_app_counts_when_the_only_passkey_is_unconfirmed(client):
    """Release 0.132.0 review SEC-003: a trusted app beside an unconfirmed
    passkey still passes the check (no endless passkey prompt)."""
    board = make_member(board=True, lots=[LotFactory()])  # a confirmed app
    planted = Authenticator.objects.create(
        user=board, type=Authenticator.Type.WEBAUTHN, data={"name": "Other"}
    )
    _held_past_wait(board, planted)
    _signed_in(client, board, method="mfa", type="totp", id=_app(board).pk)
    from accounts.mfa_views import _fresh_for_elevated

    request = client.get(reverse("mfa_index")).wsgi_request
    assert _fresh_for_elevated(request, adding=True) is None


def test_new_recovery_codes_need_a_fresh_check_for_a_board_member(client):
    """Release 0.132.0 review SEC-001: recovery codes are a way to sign in."""
    board = make_member(board=True, lots=[LotFactory()])
    _signed_in(client, board)  # password re-auth only
    response = client.get(reverse("mfa_generate_recovery_codes"))
    assert response.status_code == 302
    assert reverse("mfa_reauthenticate") in response["Location"]
    _signed_in(client, board, method="mfa", type="totp", id=_app(board).pk)
    assert client.get(reverse("mfa_generate_recovery_codes")).status_code == 200


def test_new_recovery_codes_are_told_by_email(django_capture_on_commit_callbacks):
    from allauth.mfa import signals

    owner = make_member(lots=[LotFactory()], email="morgan.test@example.com")
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        signals.authenticator_reset.send(
            sender=Authenticator, request=None, user=owner, authenticator=_app(owner)
        )
    assert mail.outbox and all("recovery codes was made for" in m.body for m in mail.outbox)
