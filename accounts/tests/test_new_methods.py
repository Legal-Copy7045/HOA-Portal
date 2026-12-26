"""0.57.0 security review: a passkey or app added from a phone-code session
(BUG-001, BUG-002; owner decision 2026-12-01, the D164 addendum) and the
fresh check before the sign-in phone or emails change (EXP-003).

No test touches the network: Twilio is the fake of test_phone_signin."""

from __future__ import annotations

import datetime
import re
import time
from unittest import mock

import pytest
from allauth.mfa.models import Authenticator
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import new_methods, phone_signin
from accounts.models import AuthenticatorHold, PhoneSignIn
from accounts.tests.helpers import PASSWORD, totp_code
from accounts.tests.test_phone_signin import (
    CODE,
    NUMBER,
    FakeVerify,
    _appoint_board,
    _cool_down,
    _owner,
    _plant,
    _sign_in,
    _signed_in,
)
from audit.models import AuditEvent
from community.tests.factories import LotFactory, enroll_totp, make_member
from core import elevation, fresh_mfa, policy

pytestmark = pytest.mark.django_db


@pytest.fixture
def fake(monkeypatch):
    double = FakeVerify()
    monkeypatch.setattr(phone_signin, "provider", lambda: double)
    return double


@pytest.fixture
def feature_on():
    from core.models import FeatureSetting

    return FeatureSetting.objects.create(key="phone_signin", enabled=True)


@pytest.fixture
def waits(monkeypatch):
    """The wait of a board or staff login, for the tests of what waiting means
    (an owner's own new method works at once, D-SIMPLER)."""
    monkeypatch.setattr(new_methods, "wait_for", lambda user: new_methods.wait())


def _activate_totp(client):
    page = client.get(reverse("mfa_activate_totp"))
    if page.status_code == 302 and "reauthenticate" in page["Location"]:
        # allauth asks for the password again: whoever has the session and
        # the password (the BUG-001 attacker) can give it.
        client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
        page = client.get(reverse("mfa_activate_totp"))
    secret = page.context["form"].secret
    with pytest.MonkeyPatch.context() as mp:
        # allauth sends the added signal after the commit.
        mp.setattr("django.db.transaction.on_commit", lambda fn, *a, **k: fn())
        response = client.post(reverse("mfa_activate_totp"), {"code": totp_code(secret)})
    return response, secret


def _phone_owner_signed_in(client):
    owner = _owner()
    _plant(owner)
    _sign_in(client, owner)
    assert _signed_in(client) == str(owner.pk)
    return owner


def _held(owner):
    return AuthenticatorHold.objects.unscoped("t").filter(user=owner)


def _end_wait(owner):
    _held(owner).update(active_from=timezone.now() - datetime.timedelta(minutes=1))


# --- BUG-001/002: the 24-hour wait and the notices ------------------------------------------


def test_an_app_added_from_a_phone_code_session_waits_24_hours(client, fake, feature_on, waits):
    owner = _phone_owner_signed_in(client)
    mail.outbox.clear()
    response, _secret = _activate_totp(client)
    assert response.status_code == 302
    totp = Authenticator.objects.get(user=owner, type="totp")
    hold = _held(owner).get()
    assert hold.authenticator_id == totp.pk
    assert hold.active_from > timezone.now() + datetime.timedelta(hours=23)
    # It does nothing yet: no second factor of its own, no fresh check, and
    # the phone keeps working (the owner is not locked out).
    from accounts.auth import has_second_factor, has_strong_authenticator

    assert has_strong_authenticator(owner) is False
    assert has_second_factor(owner) is True  # through the phone codes
    assert phone_signin.signin_refusal(owner) == ""
    assert fresh_mfa.has_passkey(owner) is False
    # BUG-002: the owner is told at once, by every email on file, with how to cancel.
    told = [m for m in mail.outbox if owner.email in m.to]
    assert told and "authenticator app was added" in told[-1].body
    assert reverse("mfa_new_method") in told[-1].body
    assert NUMBER[-4:] not in told[-1].body
    held = AuditEvent.objects.get(action="mfa.new_method_held")
    assert held.metadata == {"type": "totp", "hold_id": hold.pk, "wait_hours": 24}


def test_the_sign_in_phone_is_texted_when_texts_are_set_up(client, fake, feature_on, monkeypatch):
    from comms import sms

    sent = []

    class Texts:
        def send(self, number, body):
            sent.append((number, body))

    monkeypatch.setattr(sms, "available", lambda: True)
    monkeypatch.setattr(sms, "can_send", lambda: True)
    monkeypatch.setattr(sms, "provider", lambda: Texts())
    _phone_owner_signed_in(client)
    _activate_totp(client)
    assert sent and sent[0][0] == NUMBER and "was added to your sign-in" in sent[0][1]


@pytest.mark.parametrize("hours,words", [(48, "48 hours"), (0, "")])
def test_the_email_and_page_say_the_wait_the_board_set(
    client, fake, feature_on, waits, monkeypatch, hours, words
):
    """Catch-up #416 SIR-901, SIR-911, SIR-912: never a fixed 24 hours, and with no wait
    nothing about waiting or canceling."""
    monkeypatch.setattr(new_methods, "wait", lambda: datetime.timedelta(hours=hours))
    texts = []
    real = phone_signin.notify_change
    monkeypatch.setattr(
        phone_signin,
        "notify_change",
        lambda *a, **k: (texts.append(k["what_words"]), real(*a, **k)),
    )
    owner = _phone_owner_signed_in(client)
    mail.outbox.clear()
    _activate_totp(client)
    body = [m for m in mail.outbox if owner.email in m.to][-1].body
    page = client.get(reverse("mfa_new_method")).content.decode()
    assert "24 hours" not in body + page + texts[0]
    if words:
        assert "It can be used from" in body and reverse("mfa_new_method") in body
        assert f"it works after {words}" in texts[0] and f"works only after {words}" in page
    else:
        assert "It works from now on" in body and f"{reverse('mfa_new_method')}\n" not in body
        assert "works after" not in texts[0] and "0 hours" not in body + page


def test_a_waiting_app_cannot_be_used_to_sign_in(client, fake, feature_on, waits):
    owner = _phone_owner_signed_in(client)
    _response, secret = _activate_totp(client)
    client.logout()
    _cool_down()
    # The password leads to the phone step, never the app's.
    response = client.post(reverse("account_login"), {"login": owner.email, "password": PASSWORD})
    assert response["Location"] == reverse("mfa_phone_authenticate")
    # After the wait, the app is asked for, as for anyone with one.
    client.get(reverse("account_logout"))
    client.logout()
    _end_wait(owner)
    response = client.post(reverse("account_login"), {"login": owner.email, "password": PASSWORD})
    assert response["Location"] == reverse("mfa_authenticate")
    assert totp_code(secret)


def test_a_waiting_method_used_in_a_session_is_refused_at_the_phone_step(
    fake, feature_on, rf, waits
):
    """A passwordless passkey or any record of a waiting method never
    completes a sign-in."""
    from accounts.phone_stage import _used_a_waiting_method

    owner = _owner()
    _plant(owner)
    passkey = Authenticator.objects.create(user=owner, type="webauthn", data={})
    new_methods.hold(owner, passkey)
    request = rf.get("/")
    request.session = {
        "account_authentication_methods": [
            {"method": "mfa", "type": "webauthn", "id": passkey.pk, "at": time.time()}
        ]
    }
    assert _used_a_waiting_method(request, owner) is True
    _end_wait(owner)
    from core import request_cache

    request_cache.forget_all()
    assert _used_a_waiting_method(request, owner) is False


def test_a_waiting_app_never_makes_a_check_fresh(client, fake, feature_on, waits):
    owner = _phone_owner_signed_in(client)
    _activate_totp(client)
    totp = Authenticator.objects.get(user=owner, type="totp")
    session = client.session
    session["account_authentication_methods"] = [
        *session.get("account_authentication_methods", []),
        {"method": "mfa", "type": "totp", "id": totp.pk, "at": time.time()},
    ]
    session.save()
    response = client.get(reverse("home"))
    assert fresh_mfa.is_fresh(response.wsgi_request) is False


def test_my_items_gives_the_first_start_of_several_waiting_methods(client, fake, feature_on, waits):
    """Stand-in SIR-6054: it gave the newest one's start, after the other already works."""
    from core import my_items

    owner = _phone_owner_signed_in(client)
    _activate_totp(client)
    hold = _held(owner).get()
    later = mock.Mock(active_from=hold.active_from + datetime.timedelta(hours=11))
    with mock.patch.object(new_methods, "pending_for", return_value=[later, hold]):
        item = next(i for i in my_items._signin_items(owner) if "waiting" in str(i))
    assert "2 new sign-in methods are waiting" in str(item)
    assert new_methods.when_words(hold.active_from) in str(item)
    assert new_methods.when_words(later.active_from) not in str(item)


def test_the_owner_cancels_a_waiting_app_from_a_phone_code_session(client, fake, feature_on, waits):
    owner = _phone_owner_signed_in(client)
    _activate_totp(client)
    hold = _held(owner).get()
    page = client.get(reverse("mfa_new_method"))
    assert page.status_code == 200 and b"Cancel it" in page.content
    # My items says so too.
    assert "A new sign-in method is waiting" in client.get(reverse("home")).content.decode()
    client.post(reverse("mfa_new_method"), {"hold": hold.pk})
    assert not Authenticator.objects.filter(user=owner).exists()  # recovery codes too
    assert not _held(owner).exists()
    assert AuditEvent.objects.filter(
        action="mfa.new_method_cancelled", metadata__hold_id=hold.pk
    ).exists()


def test_one_owner_cannot_cancel_anothers_waiting_method(client, fake, feature_on, waits):
    other = _owner()
    _plant(other, "+12155550143")
    passkey = Authenticator.objects.create(user=other, type="webauthn", data={})
    hold = new_methods.hold(other, passkey)
    _phone_owner_signed_in(client)
    client.post(reverse("mfa_new_method"), {"hold": hold.pk})
    assert Authenticator.objects.filter(pk=passkey.pk).exists()
    assert b"Passkey" not in client.get(reverse("mfa_new_method")).content


def test_an_app_added_with_a_passkey_or_in_the_setup_window_is_not_held(client, fake, feature_on):
    owner = make_member(lots=[LotFactory()])  # has an app already
    client.force_login(owner)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "password", "at": time.time()},
        {"method": "mfa", "type": "totp", "at": time.time()},
    ]
    session.save()
    passkey = Authenticator.objects.create(user=owner, type="webauthn", data={})
    from django.test import RequestFactory

    request = RequestFactory().get("/")
    request.session = client.session
    new_methods.on_authenticator_added(None, request=request, user=owner, authenticator=passkey)
    assert not _held(owner).exists()


def test_new_recovery_codes_are_not_a_new_method(client, fake, feature_on):
    owner = _phone_owner_signed_in(client)
    codes = Authenticator.objects.create(user=owner, type="recovery_codes", data={})
    request = client.get(reverse("home")).wsgi_request
    new_methods.on_authenticator_added(None, request=request, user=owner, authenticator=codes)
    assert not _held(owner).exists()


def test_after_the_wait_the_app_replaces_the_phone_for_a_homeowner(client, fake, feature_on):
    owner = _phone_owner_signed_in(client)
    _activate_totp(client)
    _end_wait(owner)
    from accounts.auth import has_strong_authenticator
    from core import request_cache

    request_cache.forget_all()
    assert has_strong_authenticator(owner) is True
    assert phone_signin.signin_refusal(owner) == "has_strong"


# --- D-SIMPLER (owner 2026-12-25): an owner's new method works at once ----------------------


def _not_me_link(message):
    return re.search(r"https?://[^/\s]+(/account/new-sign-in-method/not-me/\S+)", message.body)[1]


def test_an_owners_new_app_works_at_once_and_the_email_can_undo_it(
    client, fake, feature_on
):  # UNIT-54401
    from django.test import Client

    from accounts.auth import has_strong_authenticator

    board = make_member(board=True)
    owner = _phone_owner_signed_in(client)
    mail.outbox.clear()
    _activate_totp(client)
    assert has_strong_authenticator(owner) is True
    assert new_methods.pending_for(owner) == []
    told = [m for m in mail.outbox if owner.email in m.to][-1]
    assert "It works from now on" in told.body
    link = _not_me_link(told)
    # Opening it (a mail scanner does too) changes nothing; the button does.
    stranger = Client()
    page = stranger.get(link)
    assert page.status_code == 200 and b"authenticator app" in page.content
    assert owner.email.encode() not in page.content
    assert Authenticator.objects.filter(user=owner, type="totp").exists()
    # A second way in added after it goes too, one from before it stays.
    passkey = Authenticator.objects.create(user=owner, type="webauthn", data={})
    new_methods.hold(owner, passkey)
    generation = owner.session_generation
    mail.outbox.clear()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("django.db.transaction.on_commit", lambda fn, *a, **k: fn())
        assert b"removed" in stranger.post(link).content
    assert not Authenticator.objects.filter(user=owner).exists()
    owner.refresh_from_db()
    assert owner.session_generation == generation + 1
    assert client.get(reverse("mfa_new_method")).status_code == 302  # signed out everywhere
    assert any(board.email in m.to and "wasn't theirs" in m.subject for m in mail.outbox)
    event = AuditEvent.objects.get(action="mfa.new_method_not_me")
    assert event.metadata["type"] == "totp" and event.metadata["removed"] >= 2
    # Spent: a second click removes nothing more.
    assert stranger.post(link).status_code == 404
    assert AuditEvent.objects.filter(action="mfa.new_method_not_me").count() == 1


def test_the_not_me_link_is_refused_when_changed_or_old(client, fake, feature_on):  # UNIT-54402
    import time_machine

    owner = _phone_owner_signed_in(client)
    _activate_totp(client)
    link = _not_me_link([m for m in mail.outbox if owner.email in m.to][-1])
    assert client.get(link[:-3] + "zz/").status_code == 404
    assert client.post(link[:-3] + "zz/").status_code == 404
    with time_machine.travel(timezone.now() + datetime.timedelta(days=8)):
        assert client.post(link).status_code == 404
    # One the board confirmed for its holder is not removed by an email.
    _held(owner).update(confirmed_at=timezone.now())
    assert client.post(link).status_code == 404
    assert Authenticator.objects.filter(user=owner, type="totp").exists()


def test_a_board_login_or_one_without_email_still_waits(client, fake, feature_on):  # UNIT-54403
    owner = _phone_owner_signed_in(client)
    _appoint_board(owner)
    mail.outbox.clear()
    _activate_totp(client)
    hold = _held(owner).get()
    assert hold.active_from > timezone.now() + datetime.timedelta(hours=23)
    assert "not-me" not in "".join(m.body for m in mail.outbox)
    assert new_methods.privileged(owner) and new_methods.unconfirmed_ids(owner)
    quiet = make_member(lots=[LotFactory()], mfa=False)
    with mock.patch("community.services.recovery_contacts", return_value=([], "")):
        assert new_methods.wait_for(quiet) == datetime.timedelta(hours=24)
    assert new_methods.wait_for(quiet) == datetime.timedelta(0)


def test_the_not_me_link_works_after_its_own_method_is_removed(client, fake, feature_on):
    """Whoever added a passkey can add another and take the first away again: the
    first email's link still undoes it all."""
    owner = _phone_owner_signed_in(client)
    _activate_totp(client)
    link = _not_me_link([m for m in mail.outbox if owner.email in m.to][-1])
    second = Authenticator.objects.create(user=owner, type="webauthn", data={})
    new_methods.hold(owner, second)
    Authenticator.objects.filter(user=owner).exclude(pk=second.pk).delete()
    assert client.get(link).status_code == 200
    assert client.post(link).status_code == 200
    assert not Authenticator.objects.filter(user=owner).exists()
    # Nothing left: spent. One removed on its own still signs everyone out, once.
    assert client.post(link).status_code == 404
    # Also when the owner adds one of their own afterwards: it stays.
    third = Authenticator.objects.create(user=owner, type="webauthn", data={})
    owner.refresh_from_db()
    new_methods.hold(owner, third)
    assert client.post(link).status_code == 404


def test_the_not_me_link_of_a_removed_method_signs_everyone_out(client, fake, feature_on):
    owner = _phone_owner_signed_in(client)
    third = Authenticator.objects.create(user=owner, type="webauthn", data={})
    new_methods.hold(owner, third)
    alone = new_methods.not_me_url(_held(owner).get()).split("://", 1)[1]
    alone = alone[alone.index("/") :]
    third.delete()
    before = owner.session_generation
    assert client.post(alone).status_code == 200
    owner.refresh_from_db()
    assert owner.session_generation == before + 1
    assert client.post(alone).status_code == 404


def test_the_earlier_not_me_link_works_after_the_later_one(client, fake, feature_on):
    """Two new methods, the newer email answered first: the older one's link still removes it."""
    owner = _phone_owner_signed_in(client)
    links = []
    for kind in ("totp", "webauthn"):
        new_methods.hold(owner, Authenticator.objects.create(user=owner, type=kind, data={}))
        row = _held(owner).order_by("-pk").first()
        if kind == "totp":  # five minutes before the passkey
            earlier = timezone.now() - datetime.timedelta(minutes=5)
            _held(owner).filter(pk=row.pk).update(created_at=earlier)
            Authenticator.objects.filter(pk=row.authenticator_id).update(created_at=earlier)
            row.refresh_from_db()
        link = new_methods.not_me_url(row).split("://", 1)[1]
        links.append(link[link.index("/") :])
    assert client.post(links[1]).status_code == 200
    assert [a.type for a in Authenticator.objects.filter(user=owner)] == ["totp"]
    assert client.post(links[0]).status_code == 200
    assert not Authenticator.objects.filter(user=owner).exists()
    assert client.post(links[0]).status_code == 404


def test_an_add_that_waited_while_everyone_was_signed_out_adds_nothing(rf):
    """A request already past its sign-in check when "This wasn't me" was used."""
    from accounts import mfa_views

    owner = make_member(lots=[LotFactory()], mfa=False)
    calls = []
    guarded = mfa_views._guarded(lambda request: calls.append(1), adding=False)
    request = rf.post("/")
    request.user = owner
    guarded(request)
    assert calls == [1]
    type(owner).objects.filter(pk=owner.pk).update(session_generation=owner.session_generation + 1)
    assert guarded(request)["Location"] == reverse("mfa_index")
    assert calls == [1]


def test_a_removed_method_vouches_for_nothing(client, fake, feature_on, rf):
    """SIR-101: use a new passkey, remove it, add another: that one is held (and
    told) too, and the first link takes one without a hold as well."""
    from core import request_cache

    owner = _phone_owner_signed_in(client)
    _activate_totp(client)
    link = _not_me_link([m for m in mail.outbox if owner.email in m.to][-1])
    first = Authenticator.objects.get(user=owner, type="totp")
    _strong_with(client, first)
    request = rf.get("/")
    request.session, request.user = client.session, owner
    assert not new_methods.needs_hold(request, owner)
    first.delete()
    request_cache.forget_all()
    assert new_methods.needs_hold(request, owner)
    Authenticator.objects.create(user=owner, type="webauthn", data={})  # no hold
    assert client.post(link).status_code == 200
    assert not Authenticator.objects.filter(user=owner).exists()


@pytest.mark.parametrize("changes", [0, 1, 2])
def test_the_not_me_link_undoes_a_changed_sign_in_phone(client, fake, feature_on, changes):
    from audit.services import record_event

    owner = _phone_owner_signed_in(client)
    row = PhoneSignIn.objects.unscoped("t").get(user=owner)
    old = row.number
    long_ago = timezone.now() - datetime.timedelta(days=30)
    PhoneSignIn.objects.unscoped("t").filter(pk=row.pk).update(
        created_at=long_ago, updated_at=long_ago, usable_from=long_ago
    )
    _activate_totp(client)
    link = _not_me_link([m for m in mail.outbox if owner.email in m.to][-1])
    for n in range(changes):
        row.refresh_from_db()
        row.previous_number, row.number = row.number, f"+1484555019{n}"
        row.updated_at = timezone.now() + datetime.timedelta(seconds=1)
        row.usable_from = timezone.now() + datetime.timedelta(hours=24)
        row.save()
        record_event("phone_signin.number_set", actor=owner, target=owner, metadata={})
    assert client.post(link).status_code == 200
    left = PhoneSignIn.objects.unscoped("t").filter(user=owner).first()
    if changes == 2:  # which number is theirs can't be told: codes by phone are off
        assert left is None
    else:
        assert left.number == old and left.previous_number == ""
        assert left.usable_number() == old
    event = AuditEvent.objects.get(action="mfa.new_method_not_me")
    assert event.metadata["phone_undone"] is bool(changes)


# --- BUG-001: the elevation guard needs the wait and a second board member ---------------


def _strong_with(client, authenticator):
    session = client.session
    session["account_authentication_methods"] = [
        *session.get("account_authentication_methods", []),
        {"method": "mfa", "type": authenticator.type, "id": authenticator.pk, "at": time.time()},
    ]
    session.save()


def test_the_attack_in_bug_001_no_longer_lifts_the_guard(client, fake, feature_on):
    """Password plus a phone code (a SIM swap), then an app of the
    attacker's: the board powers stay off, during the wait and after it,
    until another board member confirms."""
    owner = _phone_owner_signed_in(client)
    _appoint_board(owner)
    _activate_totp(client)
    totp = Authenticator.objects.get(user=owner, type="totp")
    totp.record_usage()
    _strong_with(client, totp)
    assert client.get(reverse("rollout")).status_code == 403
    _end_wait(owner)
    policy.invalidate_roles()
    assert client.get(reverse("rollout")).status_code == 403
    assert policy.can(owner, "seat.manage") is False  # outside a request too
    assert "needs a second board member" in client.get(reverse("home")).content.decode()
    # Removing the phone codes never lifts it either.
    PhoneSignIn.objects.unscoped("t").filter(user=owner).delete()
    policy.invalidate_roles()
    assert client.get(reverse("rollout")).status_code == 403


def _fresh_board(client, board):
    client.force_login(board)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def test_a_second_board_member_confirms_then_the_guard_lifts(client, fake, feature_on):
    from django.test import Client

    owner = _phone_owner_signed_in(client)
    _appoint_board(owner)
    _activate_totp(client)
    totp = Authenticator.objects.get(user=owner, type="totp")
    _end_wait(owner)
    other = make_member(board=True)
    board = Client()
    _fresh_board(board, other)
    assert "1 new sign-in method to confirm" in board.get(reverse("my_items")).content.decode()
    page = board.get(reverse("new_method_confirmations")).content.decode()
    assert "Confirm it was them" in page
    hold = _held(owner).get()
    board.post(reverse("new_method_confirmations"), {"hold": hold.pk})
    hold.refresh_from_db()
    assert hold.confirmed_by_id == other.pk and hold.confirmed_at
    event = AuditEvent.objects.get(action="mfa.new_method_confirmed")
    assert event.metadata == {"type": "totp", "hold_id": hold.pk}
    policy.invalidate_roles()
    _strong_with(client, totp)
    assert client.get(reverse("rollout")).status_code == 200


def test_a_confirmation_ends_the_wait(client, fake, feature_on):  # UNIT-54404
    """Steve, 2026-12-25: once another board member has confirmed it, the
    24-hour wait adds nothing; without the confirmation it still runs."""
    from django.test import Client

    from accounts.auth import has_strong_authenticator
    from core import request_cache

    owner = _phone_owner_signed_in(client)
    _appoint_board(owner)
    mail.outbox.clear()
    _activate_totp(client)
    hold = _held(owner).get()
    told = [m for m in mail.outbox if owner.email in m.to][-1]
    assert "or as soon as another board member confirms it" in told.body
    assert has_strong_authenticator(owner) is False
    board = Client()
    _fresh_board(board, make_member(board=True))
    board.post(reverse("new_method_confirmations"), {"hold": hold.pk})
    hold.refresh_from_db()
    assert hold.active_from <= timezone.now() and new_methods.pending_for(owner) == []
    request_cache.forget_all()
    policy.invalidate_roles()
    assert has_strong_authenticator(owner) is True
    _strong_with(client, Authenticator.objects.get(user=owner, type="totp"))
    assert client.get(reverse("rollout")).status_code == 200


def test_confirming_needs_a_fresh_second_factor(client, fake, feature_on):
    owner = _owner()
    _plant(owner)
    _appoint_board(owner)
    passkey = Authenticator.objects.create(user=owner, type="webauthn", data={})
    hold = new_methods.hold(owner, passkey)
    other = make_member(board=True)
    client.force_login(other)
    response = client.post(reverse("new_method_confirmations"), {"hold": hold.pk})
    assert "reauthenticate" in response["Location"]
    hold.refresh_from_db()
    assert hold.confirmed_at is None


def test_nobody_confirms_their_own_or_without_the_board_permission(client, fake, feature_on, rf):
    owner = _owner()
    _plant(owner)
    _appoint_board(owner)
    passkey = Authenticator.objects.create(user=owner, type="webauthn", data={})
    hold = new_methods.hold(owner, passkey)
    request = rf.post("/")
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    request.user = owner
    # The person: the guard holds their board powers, and it is their own.
    from django.core.exceptions import PermissionDenied

    with pytest.raises((PermissionDenied, new_methods.NewMethodError)):
        new_methods.confirm(owner, hold.pk, request=request)
    # An owner without a seat, and the page for them.
    neighbour = make_member(lots=[LotFactory()])
    with pytest.raises(PermissionDenied):
        new_methods.confirm(neighbour, hold.pk, request=request)
    client.force_login(neighbour)
    assert client.get(reverse("new_method_confirmations")).status_code == 403
    hold.refresh_from_db()
    assert hold.confirmed_at is None


def test_a_board_member_on_the_same_deed_is_recused(fake, feature_on, rf):
    """Own matters (D65): a co-owner of the person's home never confirms."""
    lot = LotFactory()
    owner = make_member(lots=[lot], mfa=False)
    _plant(owner)
    _appoint_board(owner)
    co_owner = make_member(board=True, lots=[lot])
    passkey = Authenticator.objects.create(user=owner, type="webauthn", data={})
    hold = new_methods.hold(owner, passkey)
    from core import conflicts

    assert conflicts.own_matter(co_owner, hold) is True
    assert hold not in new_methods.to_confirm(co_owner)
    request = rf.post("/")
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    request.user = co_owner
    with pytest.raises(new_methods.NewMethodError):
        new_methods.confirm(co_owner, hold.pk, request=request)
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def test_homeowners_need_no_board_confirmation(client, fake, feature_on):
    owner = _phone_owner_signed_in(client)
    _activate_totp(client)
    other = make_member(board=True)
    assert new_methods.to_confirm(other) == []
    assert elevation.waiting(owner) == ""  # nothing to lift: no role


def test_a_hand_posted_hold_of_a_homeowner_is_not_confirmed(fake, feature_on, rf):
    """Aikido #4: confirm() checks the person holds a privileged role, as
    the list does, so a hold id posted by hand is refused."""
    owner = _owner()
    _plant(owner)
    passkey = Authenticator.objects.create(user=owner, type="webauthn", data={})
    hold = new_methods.hold(owner, passkey)
    other = make_member(board=True)
    request = rf.post("/")
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    request.user = other
    with pytest.raises(new_methods.NewMethodError, match="does not need"):
        new_methods.confirm(other, hold.pk, request=request)
    hold.refresh_from_db()
    assert hold.confirmed_at is None


# --- EXP-003: a fresh check before the sign-in phone or emails change ---------------------


def test_changing_the_sign_in_phone_needs_a_new_code_to_the_current_number(
    client, fake, feature_on
):
    _phone_owner_signed_in(client)
    _cool_down()
    fake.sent.clear()
    response = client.post(reverse("mfa_phone_setup"), {"number": "215-555-0143", "channel": "sms"})
    assert reverse("mfa_phone_reconfirm") in response["Location"]
    # The check: a code to the CURRENT number, sent at once (owner 2026-12-22);
    # nothing to the new number.
    assert fake.sent == [(NUMBER, "sms")]
    response = client.post(
        reverse("mfa_phone_reconfirm"),
        {"action": "verify", "code": CODE, "next": reverse("mfa_phone_setup")},
    )
    # Confirmed: the second code goes to the new number at once (owner 2026-12-22).
    assert response["Location"] == reverse("mfa_phone_confirm")
    assert AuditEvent.objects.filter(action="phone_signin.reconfirmed").exists()
    assert fake.sent[-1][0] == "+12155550143"


def test_a_stale_reconfirmation_is_asked_again(client, fake, feature_on):
    _phone_owner_signed_in(client)
    session = client.session
    session[phone_signin.RECONFIRM_KEY] = time.time() - 3600
    session.save()
    response = client.post(reverse("mfa_phone_remove"))
    assert reverse("mfa_phone_reconfirm") in response["Location"]


def test_the_service_refuses_without_a_fresh_check(client, fake, feature_on):
    owner = _phone_owner_signed_in(client)
    request = client.get(reverse("home")).wsgi_request
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.start_enrolment(owner, "215-555-0143", "sms", request=request)
    assert exc.value.code == "not_fresh"
    with pytest.raises(phone_signin.PhoneSignInError):
        phone_signin.remove(owner, request=request)


def test_a_login_with_an_app_confirms_with_the_app(client, fake, feature_on):
    owner = _owner()
    enroll_totp(owner)
    client.force_login(owner)
    response = client.post(reverse("mfa_phone_setup"), {"number": "215-555-0143", "channel": "sms"})
    # Owner 2026-12-02: a FIRST sign-in phone asks for no fresh check.
    assert response["Location"] == reverse("mfa_phone_confirm")
    assert client.get(reverse("mfa_phone_reconfirm"))["Location"].startswith(
        reverse("mfa_reauthenticate")
    )


def test_a_phone_code_users_email_change_needs_a_fresh_check_and_tells_every_email(
    client, fake, feature_on, django_capture_on_commit_callbacks
):
    from community import services
    from community.models import ContactMethod, ContactMethodKind
    from core.scoping import system_access

    owner = _phone_owner_signed_in(client)
    with system_access("t"):
        old = ContactMethod.objects.create(
            person=owner.person, kind=ContactMethodKind.EMAIL, value="old.extra@example.com"
        )
    response = client.post(reverse("contact_method_remove", args=[old.pk]))
    assert reverse("mfa_phone_reconfirm") in response["Location"]
    with system_access("t"):
        assert ContactMethod.objects.filter(pk=old.pk).exists()
    response = client.post(
        reverse("contact_method_add"), {"kind": "email", "value": "new.extra@example.com"}
    )
    assert reverse("mfa_phone_reconfirm") in response["Location"]
    with system_access("t"):
        assert not ContactMethod.objects.filter(value="new.extra@example.com").exists()
    # After a new code to the current number, it goes, and the removed
    # address hears of it too.
    session = client.session
    session[phone_signin.RECONFIRM_KEY] = time.time()
    session.save()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("contact_method_remove", args=[old.pk]))
    told = {a for m in mail.outbox if "account details changed" in m.subject for a in m.to}
    assert {"old.extra@example.com", owner.email} <= told
    assert services  # the service itself refuses too (above, through the view)


def test_a_stale_phone_code_session_cannot_switch_notices_on_an_email(client, fake, feature_on):
    """Aikido #58: as adding or removing an email."""
    from community import services
    from community.models import ContactMethod, ContactMethodKind
    from core.scoping import system_access

    owner = _phone_owner_signed_in(client)
    with system_access("t"):
        extra = ContactMethod.objects.create(
            person=owner.person, kind=ContactMethodKind.EMAIL, value="extra@example.com"
        )
    request = client.get(reverse("home")).wsgi_request
    with pytest.raises((services.CommunityError, phone_signin.PhoneSignInError)):
        services.set_method_notices(extra, notices=False, actor=owner, request=request)


def test_people_without_phone_codes_change_emails_as_before(client):
    from community.models import ContactMethod

    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    client.post(reverse("contact_method_add"), {"kind": "email", "value": "x.extra@example.com"})
    from core.scoping import system_access

    with system_access("t"):
        assert ContactMethod.objects.filter(value="x.extra@example.com").exists()


@pytest.mark.parametrize("adding", [True, False])
def test_adding_and_removing_a_method_take_turns_on_the_login(rf, monkeypatch, adding):
    """CodeRabbit sweep (signin-security F011): the hold of a new method is read under
    the same lock the removal of another one takes."""
    from django.db import connection
    from django.http import HttpResponse
    from django.test.utils import CaptureQueriesContext

    from accounts import mfa_views

    monkeypatch.setattr(mfa_views, "_fresh_for_elevated", lambda *a, **kw: None)
    wrapped = mfa_views._guarded(lambda request: HttpResponse("ok"), adding=adding)
    request = rf.post("/")
    request.user = make_member()
    with CaptureQueriesContext(connection) as queries:
        assert wrapped(request).status_code == 200
    assert any("FOR UPDATE" in q["sql"] for q in queries)
    request = rf.get("/")
    request.user = make_member()
    with CaptureQueriesContext(connection) as queries:
        wrapped(request)
    assert not any("FOR UPDATE" in q["sql"] for q in queries)


@pytest.mark.parametrize("hours, said", [(1, "after 1 hour)"), (0, "with now, so it")])
def test_the_last_method_stays_in_the_words_of_the_boards_wait(monkeypatch, hours, said):
    """#503 SIR-502: the refusal always said 24 hours."""
    from accounts import mfa_views

    monkeypatch.setattr(new_methods, "wait", lambda: datetime.timedelta(hours=hours))
    monkeypatch.setattr(new_methods, "needs_hold", lambda _request, _user: True)
    words = mfa_views.last_one(mock.Mock())
    assert said in words and "24" not in words


def test_signing_out_the_other_devices_leaves_a_removed_methods_not_me_link(
    client, fake, feature_on
):
    """0.204.0 review: one press ended the link once the added method was gone."""
    owner = _phone_owner_signed_in(client)
    added = Authenticator.objects.create(user=owner, type="webauthn", data={})
    new_methods.hold(owner, added)
    link = new_methods.not_me_url(_held(owner).get()).split("://", 1)[1]
    link = link[link.index("/") :]
    added.delete()
    client.post(reverse("sign_out_others"))
    assert client.get(link).status_code == 200
    assert client.post(link).status_code == 200
    assert client.post(link).status_code == 404
