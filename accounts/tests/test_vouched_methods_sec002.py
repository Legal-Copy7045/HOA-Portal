"""0.132.0 review SEC-002 (option A, coordinator 2026-12-18, D-SEC002): a
passkey or app added while signed in only with a method that no second board
member has confirmed inherits its "not confirmed" mark, with no wait."""

from __future__ import annotations

import datetime

import pytest
from allauth.mfa import signals
from allauth.mfa.models import Authenticator
from django.core import mail
from django.test import RequestFactory
from django.utils import timezone

from accounts import new_methods
from accounts.models import AuthenticatorHold
from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core import elevation, request_cache

pytestmark = pytest.mark.django_db


def _held_past_wait(user, authenticator, *, confirmed_by=None):
    now = timezone.now()
    AuthenticatorHold.objects.unscoped("test").create(
        authenticator=authenticator,
        user=user,
        kind=str(authenticator.type),
        created_at=now - datetime.timedelta(days=2),
        active_from=now - datetime.timedelta(days=1),
        confirmed_by=confirmed_by,
        confirmed_at=now if confirmed_by else None,
    )
    request_cache.forget_all()


def _request(user, *used):
    request = RequestFactory().post("/accounts/2fa/webauthn/add/")
    request.user = user
    request.session = {
        new_methods.SESSION_KEY: [
            {"method": "mfa", "type": str(a.type), "id": a.pk, "at": 0} for a in used
        ]
    }
    return request


def _add(user, request, kind=Authenticator.Type.WEBAUTHN):
    key = Authenticator.objects.create(user=user, type=kind, data={"name": "New"})
    signals.authenticator_added.send(
        sender=Authenticator, request=request, user=user, authenticator=key
    )
    request_cache.forget_all()
    return key


def _hold(key):
    return AuthenticatorHold.objects.unscoped("test").filter(authenticator=key).first()


def _homeowner_with_planted_passkey():
    owner = make_member(lots=[LotFactory()], mfa=False)
    planted = Authenticator.objects.create(
        user=owner, type=Authenticator.Type.WEBAUTHN, data={"name": "Planted"}
    )
    _held_past_wait(owner, planted)
    return owner, planted


def test_a_method_vouched_for_by_an_unconfirmed_one_inherits_the_mark_without_a_wait():
    owner, planted = _homeowner_with_planted_passkey()
    key = _add(owner, _request(owner, planted))
    hold = _hold(key)
    assert hold is not None and hold.confirmed_at is None
    assert hold.active_from <= timezone.now()  # no wait: it works at once
    assert key.pk in new_methods.unconfirmed_ids(owner)
    assert key.pk not in new_methods.waiting_ids(owner)
    assert AuditEvent.objects.filter(action="mfa.new_method_inherited").exists()


def test_a_homeowner_sees_no_change_only_the_usual_email(django_capture_on_commit_callbacks):
    owner, planted = _homeowner_with_planted_passkey()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _add(owner, _request(owner, planted))
    assert new_methods.has_active(owner)
    assert new_methods.pending_for(owner) == []  # nothing to cancel, nothing waiting
    assert mail.outbox and all("was added to your sign-in" in m.body for m in mail.outbox)
    assert not any("works after 24 hours" in m.body for m in mail.outbox)


def test_given_a_role_later_the_inherited_method_does_not_lift_the_guard():
    owner, planted = _homeowner_with_planted_passkey()
    key = _add(owner, _request(owner, planted))
    assert key.pk in elevation._excluded(owner)
    assert not elevation.lifting_authenticator(owner)
    board = make_member(board=True, lots=[LotFactory()])
    rows = new_methods.to_confirm(board)
    assert rows == []  # a homeowner: the board has nothing to confirm yet
    from community import services
    from community.models import AppointedBy, Role
    from community.tests.factories import days_ago
    from core import policy

    services.grant_role(
        person=owner.person,
        role=Role.ARC_REVIEWER,
        start_date=days_ago(1),
        appointed_by=AppointedBy.BOARD,
        actor=policy.SYSTEM,
    )
    policy.invalidate_roles()
    request_cache.forget_all()
    assert {r.authenticator_id for r in new_methods.to_confirm(board)} >= {key.pk, planted.pk}


def test_a_confirmed_method_in_the_session_vouches_as_before():
    owner = make_member(lots=[LotFactory()])  # a never-held app
    app = Authenticator.objects.get(user=owner, type=Authenticator.Type.TOTP)
    planted = Authenticator.objects.create(
        user=owner, type=Authenticator.Type.WEBAUTHN, data={"name": "Planted"}
    )
    _held_past_wait(owner, planted)
    key = _add(owner, _request(owner, planted, app))
    assert _hold(key) is None


def test_a_board_confirmed_method_vouches_as_before():
    board = make_member(board=True, lots=[LotFactory()])
    owner = make_member(lots=[LotFactory()], mfa=False)
    planted = Authenticator.objects.create(
        user=owner, type=Authenticator.Type.WEBAUTHN, data={"name": "Planted"}
    )
    _held_past_wait(owner, planted, confirmed_by=board)
    key = _add(owner, _request(owner, planted))
    assert _hold(key) is None


def test_a_recovery_code_session_is_not_trusted():
    """Builder review: a recovery code (or no passkey or app use at all) never
    vouches while the login has an unconfirmed method."""
    owner, _planted = _homeowner_with_planted_passkey()
    request = _request(owner)
    request.session[new_methods.SESSION_KEY] = [{"method": "mfa", "type": "recovery_codes"}]
    key = _add(owner, request)
    assert key.pk in new_methods.unconfirmed_ids(owner)


def test_a_removed_voucher_does_not_vouch():
    """Builder review: add P2 with unconfirmed P1, remove P1, then add P3 in a
    session that used P1: P3 still inherits the mark."""
    owner, planted = _homeowner_with_planted_passkey()
    second = _add(owner, _request(owner, planted))
    request = _request(owner, planted)
    planted.delete()
    request_cache.forget_all()
    third = _add(owner, request)
    assert {second.pk, third.pk} <= new_methods.unconfirmed_ids(owner)


def test_a_login_without_unconfirmed_methods_is_never_marked():
    owner = make_member(lots=[LotFactory()])
    key = _add(owner, _request(owner))
    assert _hold(key) is None
