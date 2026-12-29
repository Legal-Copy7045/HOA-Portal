"""D-SIGNIN-EMAIL: the person changes the address they sign in with, after a
fresh check and a code emailed to the new address. Fictional data only."""

from __future__ import annotations

import re
import time

import pytest
from allauth.account.models import EmailAddress
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import signin_email
from accounts.models import RecoveryLink, User
from audit.models import AuditEvent
from community import services
from community.models import ContactMethod, Person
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


@pytest.fixture
def owner():
    user = make_member(lots=[LotFactory()], email=OLD)
    with system_access("t"):
        Person.objects.filter(user=user).update(email=OLD)
        EmailAddress.objects.filter(user=user).delete()
        EmailAddress.objects.create(user=user, email=OLD, verified=True, primary=True)
    return user


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _ask(client, email=NEW):
    return client.post(reverse("signin_email"), {"step": "email", "email": email}, follow=True)


def _code(to=NEW):
    text = next(m.body for m in reversed(mail.outbox) if m.to == [to])
    return re.search(r"\b(\d{6})\b", text).group(1)


def _type(client, code):
    return client.post(reverse("signin_email"), {"step": "code", "code": code}, follow=True)


def _email(user):
    return User.objects.get(pk=user.pk).email


def test_the_owner_changes_it_and_everything_follows(
    client, owner, django_capture_on_commit_callbacks
):
    with system_access("t"):
        RecoveryLink.objects.create(
            subject=owner,
            purpose="start",
            token_hash="a" * 64,
            expires_at=timezone.now() + timezone.timedelta(hours=1),
        )
    _sign_in(client, owner)
    assert reverse("signin_email") in client.get(reverse("my_profile")).content.decode()
    page = _ask(client, " Casey.New@Example.org ")
    assert NEW in page.content.decode()
    assert _email(owner) == OLD  # nothing until the code is typed
    code = _code()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        page = _type(client, code)
    assert page.redirect_chain[-1][0].startswith(reverse("my_profile"))
    assert _email(owner) == NEW
    assert _person(owner).email == NEW
    rows = EmailAddress.objects.filter(user=owner)
    assert [(r.email, r.primary, r.verified) for r in rows] == [(NEW, True, True)]
    assert services.email_on_file(_person(owner)) == NEW
    told = {address for m in mail.outbox for address in m.to}
    assert told == {OLD, NEW}
    assert all(OLD not in m.body and NEW not in m.body for m in mail.outbox)
    with system_access("t"):
        assert not RecoveryLink.objects.filter(subject=owner, used_at=None).exists()
    assert client.get(reverse("my_profile")).status_code == 200  # still signed in
    events = AuditEvent.objects.filter(action__startswith="signin_email.")
    assert {e.action for e in events} == {"signin_email.code_sent", "signin_email.changed"}
    assert not any("example.org" in str(e.metadata) for e in events)
    # The code works once.
    assert "Send a code to your new address first" in _type(client, code).content.decode()


def test_the_next_sign_in_code_goes_to_the_new_address_only(client, owner):
    _sign_in(client, owner)
    _ask(client)
    _type(client, _code())
    client.logout()
    mail.outbox.clear()
    client.post(reverse("account_request_login_code"), {"email": NEW})
    assert [m.to for m in mail.outbox] == [[NEW]]
    assert re.search(r"code", mail.outbox[0].body, re.I)


def test_without_a_fresh_check_nothing_happens(client, owner):
    _sign_in(client, owner, fresh=False)
    for data in ({}, {"step": "email", "email": NEW}, {"step": "code", "code": "123456"}):
        response = client.post(reverse("signin_email"), data)
        assert response.status_code == 302
        assert reverse("signin_email") in response["Location"].replace("%2F", "/")
    assert mail.outbox == []
    assert _email(owner) == OLD


def test_the_check_must_still_be_fresh_when_the_code_is_typed(client, owner):
    _sign_in(client, owner)
    _ask(client)
    code = _code()
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time() - 7200}
    ]
    session.save()
    _type(client, code)
    assert _email(owner) == OLD


def test_wrong_codes_run_out(client, owner):
    _sign_in(client, owner)
    _ask(client)
    code = _code()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(signin_email.TRIES):
        _type(client, wrong)
    _type(client, code)
    assert _email(owner) == OLD


def test_an_old_code_is_refused(client, owner):
    _sign_in(client, owner)
    _ask(client)
    code = _code()
    session = client.session
    state = session[signin_email.SESSION_KEY]
    state["expires"] = time.time() - 1
    session[signin_email.SESSION_KEY] = state
    session.save()
    assert "expired" in _type(client, code).content.decode()
    assert _email(owner) == OLD


def test_someone_elses_address_looks_the_same_and_gets_a_notice(client, owner):
    other = make_member(lots=[LotFactory()], email="morgan@example.org")
    _sign_in(client, owner)
    page = _ask(client, "morgan@example.org").content.decode()
    assert "We emailed a 6-digit code" in page
    assert len(mail.outbox) == 1
    assert not re.search(r"\b\d{6}\b", mail.outbox[0].body)
    assert _email(owner) == OLD and _email(other) == "morgan@example.org"


def test_an_address_taken_meanwhile_is_refused(client, owner):
    _sign_in(client, owner)
    _ask(client)
    code = _code()
    make_member(lots=[LotFactory()], email=NEW)
    assert services.EMAIL_TAKEN in _type(client, code).content.decode()
    assert _email(owner) == OLD
    assert _person(owner).email == OLD


def test_ones_own_other_email_becomes_the_sign_in_email(client, owner):
    with system_access("t"):
        ContactMethod.objects.create(person=_person(owner), kind="email", value=NEW)
    _sign_in(client, owner)
    _ask(client)
    _type(client, _code())
    assert _email(owner) == NEW
    with system_access("t"):
        assert not ContactMethod.objects.filter(person=_person(owner), kind="email").exists()


def test_only_a_few_codes_an_hour(client, owner):
    _sign_in(client, owner)
    for n in range(signin_email.SENDS):
        _ask(client, f"casey.{n}@example.org")
    assert "Too many codes" in _ask(client).content.decode()
    assert len(mail.outbox) == signin_email.SENDS


def test_a_board_member_changes_their_own(client):
    board = make_member(board=True, email=OLD)
    _sign_in(client, board)
    _ask(client)
    _type(client, _code())
    assert _email(board) == NEW


def test_a_new_session_does_not_inherit_the_code(client, owner):
    _sign_in(client, owner)
    _ask(client)
    code = _code()
    other = make_member(lots=[LotFactory()], email="morgan@example.org")
    state = client.session[signin_email.SESSION_KEY]
    client.logout()
    _sign_in(client, other)
    session = client.session
    session[signin_email.SESSION_KEY] = state
    session.save()
    _type(client, code)
    assert _email(other) == "morgan@example.org"


def test_a_just_recovered_login_is_refused(client, owner, monkeypatch):
    from accounts import recovery

    _sign_in(client, owner)
    until = timezone.now() + timezone.timedelta(hours=5)
    monkeypatch.setattr(recovery, "locked_until", lambda user: until)
    page = _ask(client)
    assert page.status_code == 200
    assert mail.outbox == []
    assert _email(owner) == OLD


def test_a_former_owner_changes_nothing(client, owner):
    from community.models import Ownership, today

    with system_access("t"):
        Ownership.objects.filter(person=_person(owner)).update(
            start_date=today() - timezone.timedelta(days=90),
            end_date=today() - timezone.timedelta(days=10),
        )
    _sign_in(client, owner)
    assert client.post(reverse("signin_email"), {"step": "email", "email": NEW}).status_code in (
        302,
        403,
    )
    assert mail.outbox == []
    assert _email(owner) == OLD


def test_failing_mail_changes_nothing(client, owner, monkeypatch):
    def down(*args, **kwargs):
        raise OSError("relay down")

    monkeypatch.setattr("django.core.mail.send_mail", down)
    _sign_in(client, owner)
    assert "could not be sent" in _ask(client).content.decode()
    assert signin_email.SESSION_KEY not in client.session


def test_the_two_pages_agree(client, owner):
    _sign_in(client, owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert "ask the board to change your sign-in email" not in page
    assert "Change my sign-in email" in page
