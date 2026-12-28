"""D-SIGNIN-EMAIL: the board changes the sign-in email of an owner who lost
their mailbox, and no single board member both redirects a sign-in and opens
it. Fictional data only."""

from __future__ import annotations

import time

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from accounts import mfa_reset, recovery
from accounts.models import User, VerificationMethod
from audit.models import AuditEvent
from community import services
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db

OLD, NEW = "casey.old@example.org", "casey.new@example.org"


def _sign_in(client, user, *, fresh=True):
    client.force_login(user)
    session = client.session
    at = time.time() if fresh else time.time() - 7200
    session["account_authentication_methods"] = [{"method": "mfa", "type": "totp", "at": at}]
    session.save()


def _request(rf, user):
    request = rf.post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


@pytest.fixture
def w():
    owner = make_member(lots=[LotFactory()], email=OLD)
    with system_access("t"):
        Person.objects.filter(user=owner).update(email=OLD)
        person = Person.objects.get(user=owner)
    return {
        "owner": owner,
        "person": person,
        "board": make_member(board=True),
        "second": make_member(board=True),
    }


def _email(user):
    return User.objects.get(pk=user.pk).email


def _change(rf, w, actor=None, email=NEW):
    actor = actor or w["board"]
    return services.set_signin_email_by_board(
        w["person"], email, actor=actor, request=_request(rf, actor)
    )


def test_the_board_changes_it_from_the_persons_page(client, w, django_capture_on_commit_callbacks):
    _sign_in(client, w["board"])
    page = client.get(reverse("person_detail", args=[w["person"].pk])).content.decode()
    assert "They lost this mailbox" in page
    with django_capture_on_commit_callbacks(execute=True):
        done = client.post(
            reverse("person_email", args=[w["person"].pk]), {"email": NEW}, follow=True
        )
    assert "Sign-in email changed" in done.content.decode()
    assert _email(w["owner"]) == NEW
    told = {address for m in mail.outbox for address in m.to}
    assert {OLD, NEW, w["board"].email, w["second"].email} <= told
    event = AuditEvent.objects.get(action="signin_email.changed_by_board")
    assert event.actor_id == w["board"].pk
    assert event.metadata == {"person_id": w["person"].pk, "user_id": w["owner"].pk}


def test_it_needs_a_fresh_check(client, w):
    _sign_in(client, w["board"], fresh=False)
    client.post(reverse("person_email", args=[w["person"].pk]), {"email": NEW})
    assert _email(w["owner"]) == OLD


@pytest.mark.parametrize("role", ["owner", "arc_reviewer", "manager", "sysadmin"])
def test_only_the_board_may(client, rf, w, role):
    roles = [] if role == "owner" else [role]
    other = make_member(lots=[LotFactory()], roles=roles)
    with pytest.raises(PermissionDenied):
        _change(rf, w, actor=other)
    _sign_in(client, other)
    response = client.post(reverse("person_email", args=[w["person"].pk]), {"email": NEW})
    assert response.status_code in (403, 404)
    assert _email(w["owner"]) == OLD


def test_board_and_staff_logins_are_refused(rf, w):
    with system_access("t"):
        second = Person.objects.get(user=w["second"])
    with pytest.raises(services.CommunityError, match="change their own"):
        services.set_signin_email_by_board(
            second, NEW, actor=w["board"], request=_request(rf, w["board"])
        )
    assert _email(w["second"]) != NEW


def test_never_ones_own_or_a_household_members(rf, w):
    lot = LotFactory()
    board = make_member(board=True, lots=[lot])
    partner = make_member(lots=[lot])
    with system_access("t"):
        people = [Person.objects.get(user=u) for u in (board, partner)]
    for person in people:
        with pytest.raises(services.CommunityError):
            services.set_signin_email_by_board(
                person, NEW, actor=board, request=_request(rf, board)
            )
    assert not User.objects.filter(email=NEW).exists()


def test_someone_elses_address_is_refused(rf, w):
    make_member(lots=[LotFactory()], email=NEW)
    with pytest.raises(services.CommunityError, match="belongs to someone else"):
        _change(rf, w)
    assert _email(w["owner"]) == OLD


def _reset(rf, w, starter, approver):
    reset = mfa_reset.start_reset(
        subject=w["owner"],
        verification_method=VerificationMethod.values[0],
        actor=starter,
        request=_request(rf, starter),
    )
    return mfa_reset.approve_reset(reset, actor=approver, request=_request(rf, approver))


def test_the_same_board_member_cannot_then_reset_the_sign_in(rf, w):
    _change(rf, w)
    with pytest.raises(mfa_reset.MfaResetError, match="different board member"):
        _reset(rf, w, w["second"], w["board"])


def test_a_different_board_member_resets_it(rf, w):
    _change(rf, w)
    assert _reset(rf, w, w["board"], w["second"])


def test_recovery_by_email_is_off_for_a_week(rf, w, monkeypatch):
    monkeypatch.setattr("accounts.auth.has_strong_authenticator", lambda user: True)
    user = User.objects.get(pk=w["owner"].pk)
    assert recovery.eligible(user)
    _change(rf, w)
    user = User.objects.get(pk=w["owner"].pk)
    assert not recovery.eligible(user)
    later = timezone.now() + timezone.timedelta(days=8)
    monkeypatch.setattr("accounts.signin_email.timezone.now", lambda: later)
    assert recovery.eligible(user)


def test_a_login_that_never_set_up_a_way_in_gets_no_setup_link_for_a_week(rf, w):
    from accounts import setup_requests
    from accounts.services import setup_again_refusal

    never = make_member(lots=[LotFactory()], email="robin@example.org", mfa=False)
    with system_access("t"):
        Person.objects.filter(user=never).update(email="robin@example.org")
        person = Person.objects.get(user=never)
    assert setup_again_refusal(person) is None
    services.set_signin_email_by_board(
        person, NEW, actor=w["board"], request=_request(rf, w["board"])
    )
    person.refresh_from_db()
    assert "sign-in reset" in setup_again_refusal(person)
    assert setup_requests.record_request(never.pk) == "not_eligible"
