"""Easier sign-in (D-SIGNIN-EASY, owner 2026-12-21: "as frictionless as
possible, balanced with security ... it's a HOA portal, not a nuclear
facility"): no password at any sign-up (the first sysadmin too) and a
server-console link when every method is lost; owners stay signed in 90 days
and may have a device remembered for 90 days (board-tunable), board and staff
unchanged; the emailed code lasts 15 minutes and 5 tries; "Add a passkey on
this device?" asked once; a backup prompt for board and staff only."""

from __future__ import annotations

import datetime
import io
import time

import pytest
from allauth.mfa.models import Authenticator
from django.conf import settings
from django.core import mail, signing
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, RequestFactory
from django.urls import reverse

from accounts import console_link, owner_session, passkey_nudge
from accounts.models import User
from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


# --- Settings --------------------------------------------------------------------------------


def test_the_loosened_limits_owner_approved():
    assert settings.ACCOUNT_LOGIN_BY_CODE_TIMEOUT == 15 * 60
    assert settings.ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS == 5
    assert settings.AXES_FAILURE_LIMIT == 10
    assert settings.AXES_COOLOFF_TIME == 0.25
    assert settings.MFA_TRUST_ENABLED is False  # our own owners-only remembered device


def test_owner_days_are_governing_rules_with_their_defaults():
    from community.rules import rule

    assert int(rule("security.owner_session_days")) == 90
    assert int(rule("security.owner_device_days")) == 365  # D-SIMPLER
    assert owner_session.session_days() == 90 and owner_session.device_days() == 365


def test_longer_owner_days_count_as_loosening():
    from core import rule_guard

    assert "security.owner_session_days" in rule_guard.GUARDED
    assert "security.owner_device_days" in rule_guard.GUARDED


# --- Staying signed in -----------------------------------------------------------------------


def _req(user, session=None):
    from django.contrib.sessions.backends.db import SessionStore

    r = RequestFactory().get("/")
    r.user = user
    r.session = session or SessionStore()
    r.COOKIES = {}
    return r


def test_an_owner_stays_signed_in_90_days():
    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    owner_session.apply_on_login(r, owner)
    assert r.session.get_expiry_age() == 90 * owner_session.DAY
    assert r.session[owner_session.OWNER_KEY]


def test_board_and_staff_keep_the_short_session():
    board = make_member(board=True, lots=[LotFactory()])
    admin = make_member(roles=[Role.SYSADMIN])
    for user in (board, admin):
        r = _req(user)
        owner_session.apply_on_login(r, user)
        assert r.session.get_expiry_age() == settings.SESSION_COOKIE_AGE
        assert owner_session.OWNER_KEY not in r.session


def test_the_session_rolls_and_ends_soon_after_they_join_the_board():
    from community import services
    from community.models import Person, SeatType
    from community.tests.factories import days_ago
    from core.policy import SYSTEM
    from core.scoping import system_access

    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    owner_session.apply_on_login(r, owner)
    r.session[owner_session.TOUCH_KEY] = 0
    owner_session.touch(r)
    assert r.session.get_expiry_age() == 90 * owner_session.DAY
    with system_access("t"):
        person = Person.objects.get(user=owner)
    services.record_board_seat(
        person=person, seat_type=SeatType.OWNER_ELECTED, term_start=days_ago(1), actor=SYSTEM
    )
    r.session[owner_session.TOUCH_KEY] = 0
    owner_session.touch(r)
    assert r.session.get_expiry_age() == settings.SESSION_COOKIE_AGE
    assert owner_session.OWNER_KEY not in r.session
    # Signed in on a remembered device, without a second step: they sign in again as a
    # board member (catch-up #431 BUG-001).
    # On the very next page, not at the next check (release 0.166 review SEC-002).
    r.session[owner_session.OWNER_KEY] = True
    r.session[owner_session.TOUCH_KEY] = int(time.time())
    r.session[owner_session.TRUSTED_KEY] = "strong"
    owner_session.touch(r)
    assert not r.user.is_authenticated


# --- Remembering a device --------------------------------------------------------------------


def _with_code_record(r, user, method="code"):
    from allauth.account.internal.flows.login import record_authentication

    record_authentication(r, user, method=method, email=user.email)


def _cookie_for(user, at=None):
    return signing.Signer(salt=owner_session.SALT).sign_object(
        [[owner_session._fingerprint(user), int(at or time.time())]]
    )


def test_a_remembered_device_skips_the_second_step_after_an_emailed_code():
    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    _with_code_record(r, owner)
    r.COOKIES[owner_session.COOKIE] = _cookie_for(owner)
    assert owner_session.trusted(r, owner)


def test_never_after_a_password():
    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    _with_code_record(r, owner, method="password")
    r.COOKIES[owner_session.COOKIE] = _cookie_for(owner)
    assert not owner_session.trusted(r, owner)


def test_never_for_board_or_staff():
    board = make_member(board=True, lots=[LotFactory()])
    r = _req(board)
    _with_code_record(r, board)
    r.COOKIES[owner_session.COOKIE] = _cookie_for(board)
    assert not owner_session.trusted(r, board)


def test_a_changed_sign_in_setup_forgets_the_device():
    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    _with_code_record(r, owner)
    r.COOKIES[owner_session.COOKIE] = _cookie_for(owner)
    Authenticator.objects.create(user=owner, type=Authenticator.Type.WEBAUTHN, data={})
    assert not owner_session.trusted(r, owner)


def test_an_old_or_forged_cookie_is_ignored():
    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    _with_code_record(r, owner)
    r.COOKIES[owner_session.COOKIE] = _cookie_for(owner, at=time.time() - 366 * 86400)
    assert not owner_session.trusted(r, owner)
    r.COOKIES[owner_session.COOKIE] = signing.Signer(salt="other").sign_object(
        [[owner_session._fingerprint(owner), int(time.time())]]
    )
    assert not owner_session.trusted(r, owner)


def test_zero_days_switches_remembering_off(monkeypatch):
    owner = make_member(lots=[LotFactory()])
    monkeypatch.setattr(owner_session, "device_days", lambda: 0)
    r = _req(owner)
    _with_code_record(r, owner)
    r.COOKIES[owner_session.COOKIE] = _cookie_for(owner)
    assert not owner_session.trusted(r, owner)


def test_the_cookie_is_set_only_when_ticked():
    from django.http import HttpResponse

    owner = make_member(lots=[LotFactory()])
    r = RequestFactory().post("/", {"remember_device": "on"})
    r.COOKIES = {}
    owner_session.mark_remember(r, owner)
    response = HttpResponse()
    owner_session.remember(r, response)
    cookie = response.cookies[owner_session.COOKIE]
    assert cookie["httponly"] and cookie["max-age"] == 365 * owner_session.DAY
    r2 = RequestFactory().post("/", {})
    owner_session.mark_remember(r2, owner)
    assert not hasattr(r2, "_remember_device_for")


# --- Asking once for a passkey ----------------------------------------------------------------


def _signed_in(user, offer=True):
    c = Client()
    c.force_login(user)
    if offer:
        s = c.session
        s[passkey_nudge.OFFER_KEY] = True
        s.save()
    return c


def test_the_passkey_question_shows_once_and_not_now_is_remembered():
    owner = make_member(lots=[LotFactory()])
    c = _signed_in(owner)
    page = c.get(reverse("my_profile")).content.decode()
    assert 'data-testid="passkey-ask"' in page
    r = c.post(reverse("passkey_later"), {"next": reverse("my_profile")})
    assert r.status_code == 302 and r["Location"] == reverse("my_profile")
    assert c.cookies[passkey_nudge.COOKIE].value == "1"
    assert 'data-testid="passkey-ask"' not in c.get(reverse("my_profile")).content.decode()


def test_the_passkey_question_waits_for_a_device_that_can_make_a_passkey():
    """Owner 2026-12-21: hidden until static/js/passkey-ask.js finds a fingerprint, face or
    screen lock; Not now sits before Add a passkey; the icon has its own column."""
    owner = make_member(lots=[LotFactory()])
    page = _signed_in(owner).get(reverse("my_profile")).content.decode()
    start = page.index('data-testid="passkey-ask"')
    box = page[page.rindex("<div", 0, start) : page.index("</div>", start)]
    assert " hidden" in box and "data-passkey-ask" in box
    assert box.index('data-testid="passkey-ask-later"') < box.index('data-testid="passkey-ask-add"')
    assert "js/passkey-ask.js" in page
    script = (settings.BASE_DIR / "static/js/passkey-ask.js").read_text()
    assert "isUserVerifyingPlatformAuthenticatorAvailable" in script
    assert "fetch(" not in script and "cookie" not in script.lower()


def test_not_now_never_sends_you_off_site():
    owner = make_member(lots=[LotFactory()])
    r = _signed_in(owner).post(reverse("passkey_later"), {"next": "https://evil.example/"})
    assert r["Location"] == "/"


def test_a_passkey_sign_in_is_never_asked():
    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    from allauth.account.internal.flows.login import record_authentication

    record_authentication(r, owner, method="mfa", type="webauthn")
    passkey_nudge.on_login(r, owner)
    assert not r.session.get(passkey_nudge.OFFER_KEY)


def test_board_and_staff_with_one_method_are_asked_for_a_backup():
    board = make_member(board=True, lots=[LotFactory()])
    owner = make_member(lots=[LotFactory()])
    assert passkey_nudge.needs_backup(board)
    assert not passkey_nudge.needs_backup(owner)  # owners are never nagged
    page = _signed_in(board, offer=False).get(reverse("my_profile")).content.decode()
    assert 'data-testid="backup-ask"' in page
    Authenticator.objects.create(user=board, type=Authenticator.Type.WEBAUTHN, data={})
    assert not passkey_nudge.needs_backup(board)


def test_a_device_without_passkeys_still_gets_the_backup_question():
    """Stand-in review: a board login offered the passkey question also gets the backup
    question, hidden, which static/js/passkey-ask.js shows where no passkey can be made."""
    board = make_member(board=True, lots=[LotFactory()])
    page = _signed_in(board).get(reverse("my_profile")).content.decode()
    assert 'data-testid="passkey-ask"' in page
    start = page.index('data-testid="backup-ask"')
    assert "data-backup-fallback hidden" in page[start : page.index(">", start)]
    assert page.index("js/passkey-ask.js") > start  # the script runs after both boxes exist
    owner_page = _signed_in(make_member(lots=[LotFactory()])).get(reverse("my_profile"))
    assert 'data-testid="backup-ask"' not in owner_page.content.decode()
    script = (settings.BASE_DIR / "static/js/passkey-ask.js").read_text()
    assert "data-backup-fallback" in script


def test_my_profile_has_add_a_passkey():
    owner = make_member(lots=[LotFactory()])
    page = _signed_in(owner, offer=False).get(reverse("my_profile")).content.decode()
    assert f'href="{reverse("mfa_add_webauthn")}" data-testid="add-passkey"' in page


# --- The server-console link -----------------------------------------------------------------


def test_the_console_link_signs_in_once_and_wipes_old_methods(django_capture_on_commit_callbacks):
    admin = make_member(roles=[Role.SYSADMIN])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        path = console_link.issue(admin.email)
    assert not Authenticator.objects.filter(user=admin).exists()
    assert any("reset from the server" in m.subject for m in mail.outbox)
    c = Client()
    page = c.get(path)
    assert page.status_code == 200 and b"console-signin" in page.content
    r = c.post(path)
    assert r.status_code == 302 and r["Location"] == reverse("mfa_index")
    assert AuditEvent.objects.filter(action="signin.console_link_used").count() == 1
    assert Client().post(path).status_code == 404  # used


def test_a_bad_or_expired_console_link_is_refused(monkeypatch):
    admin = make_member(roles=[Role.SYSADMIN])
    path = console_link.issue(admin.email)
    token = path.rstrip("/").rsplit("/", 1)[-1]
    assert Client().get(path[:-3] + "xx/").status_code == 404
    monkeypatch.setattr(console_link, "MAX_AGE", -1)
    with pytest.raises(console_link.ConsoleLinkError, match="expired"):
        console_link.check(token)


def test_a_later_sign_in_change_kills_the_link():
    admin = make_member(roles=[Role.SYSADMIN])
    path = console_link.issue(admin.email)
    User.objects.filter(pk=admin.pk).update(session_generation=admin.session_generation + 5)
    assert Client().get(path).status_code == 404


def test_the_command_only_while_the_board_cannot_reset():
    admin = make_member(board=True, roles=[Role.SYSADMIN], mfa=False)
    out = io.StringIO()
    call_command(
        "breakglass_signin_link",
        email=admin.email,
        actor=admin.email,
        reason="lost my only passkey after install",
        stdout=out,
    )
    assert "/signin/console/" in out.getvalue()
    make_member(board=True)
    make_member(board=True)
    with pytest.raises(CommandError, match="assisted reset"):
        call_command(
            "breakglass_signin_link",
            email=admin.email,
            actor=admin.email,
            reason="should use the assisted reset now",
        )


def test_the_locked_out_board_option_is_logged_and_the_board_told(
    django_capture_on_commit_callbacks,
):
    """Owner 2026-12-22 (D-EMERGENCY-SHEET): passkeys on file may be lost ones."""
    admin = make_member(board=True, roles=[Role.SYSADMIN])
    others = [make_member(board=True), make_member(board=True)]
    how = {"email": admin.email, "actor": admin.email, "reason": "nobody on the board can sign in"}

    def run(**extra):
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            call_command("breakglass_signin_link", **how, **extra, stdout=io.StringIO())
        event = AuditEvent.objects.filter(action="signin.console_link_issued").latest("pk")
        told = {m.to[0]: m.body for m in mail.outbox if "Whoever ran it said" in m.body}
        name = admin.person.display_name
        assert any(f"in the name of {name}." in m.body for m in mail.outbox)
        return event.metadata["board_skipped"], told

    with pytest.raises(CommandError, match="--board-locked-out"):
        run()
    assert not AuditEvent.objects.filter(action="signin.console_link_issued").exists()
    assert Authenticator.objects.filter(user=admin).exists()  # a refusal changes nothing
    skipped, told = run(board_locked_out=True)
    ran = AuditEvent.objects.filter(action="sysadmin.breakglass").latest("pk")
    assert ran.actor_id == admin.pk and ran.metadata["target_id"] == str(admin.pk)
    assert skipped is True
    assert {u.email for u in others} <= set(told)
    # Typed when the gate would not have stopped it: nothing was skipped, nothing is claimed.
    Authenticator.objects.filter(user=others[0]).delete()
    assert run(board_locked_out=True) == (False, {})


def test_a_signed_in_browser_cannot_use_a_console_link():
    admin = make_member(roles=[Role.SYSADMIN])
    path = console_link.issue(admin.email)
    c = Client()
    c.force_login(make_member(lots=[LotFactory()]))
    assert c.post(path).status_code == 400


# --- Stand-in round 1 (D-SIGNIN-EASY) ---------------------------------------------------------


def test_a_remembered_sign_in_is_audited_without_error():
    """SIR-801 (logic): the auth.login record takes remembered_device."""
    from audit.services import _validate_metadata

    meta = {"method": "code", "factor": "", "remembered_device": True}
    assert _validate_metadata("auth.login", meta) == meta


def test_a_reset_or_phone_change_forgets_the_device():
    """SIR-801 (design) / SIR-808: phone codes and session_generation are in the print."""
    owner = make_member(lots=[LotFactory()])
    before = owner_session._fingerprint(owner)
    User.objects.filter(pk=owner.pk).update(session_generation=owner.session_generation + 1)
    owner.refresh_from_db()
    assert owner_session._fingerprint(owner) != before


def test_a_method_added_on_a_remembered_device_waits_like_a_phone_one():
    """SIR-802: the emailed code alone never vouches for a new passkey at once."""
    from accounts import new_methods

    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    assert not new_methods.needs_hold(r, owner)
    r.session[owner_session.TRUSTED_KEY] = "strong"
    assert new_methods.needs_hold(r, owner)
    # E-signing reads phone_session only, so a remembered owner can still sign (SIR-832).
    assert not new_methods.phone_session(r, owner)


def test_no_second_factor_left_means_no_skip(monkeypatch):
    """SIR-807 (logic): the phone step's own refusal applies."""
    from accounts import phone_stage

    owner = make_member(lots=[LotFactory()], mfa=False)
    r = _req(owner)
    monkeypatch.setattr(owner_session, "trusted", lambda request, user: True)
    assert not phone_stage._remembered(r, owner)
    other = make_member(lots=[LotFactory()])
    assert phone_stage._remembered(_req(other), other)


def test_the_console_link_cancels_an_open_assisted_reset(monkeypatch):
    """SIR-803 (logic): an approved, unused reset would trap the link's sign-in."""
    from django.utils import timezone

    from accounts.mfa_reset import open_reset_for
    from accounts.models import MfaReset

    admin = make_member(roles=[Role.SYSADMIN])
    starter, approver = make_member(board=True), make_member(board=True)
    MfaReset.objects.unscoped("t").create(
        subject=admin,
        started_by=starter,
        approved_by=approver,
        approved_at=timezone.now(),
        request_expires_at=timezone.now() + datetime.timedelta(days=1),
        verification_method="in_person",
    )
    assert open_reset_for(admin) is not None
    console_link.issue(admin.email)
    assert open_reset_for(admin) is None
    assert AuditEvent.objects.filter(action="mfa_reset.cancelled", target_id=str(admin.pk)).exists()


def test_the_code_email_says_15_minutes():
    from django.template.loader import render_to_string

    text = render_to_string("account/email/login_code_message.txt", {"code": "ABCD-EFGH"})
    assert "for 15 minutes" in text and "10 minutes" not in text


def test_a_text_code_on_one_browser_keeps_the_others_remembered(monkeypatch):
    """SIR-821/831: the last code's time is not part of the print."""
    import types

    from accounts import phone_signin

    owner = make_member(lots=[LotFactory()])
    row = types.SimpleNamespace(
        number="+15555550100", previous_number="", usable_from="t0", last_verified_at="a"
    )
    monkeypatch.setattr(phone_signin, "method_of", lambda user: row)
    before = owner_session._fingerprint(owner)
    row.last_verified_at = "b"
    assert owner_session._fingerprint(owner) == before
    row.number = "+15555550101"
    assert owner_session._fingerprint(owner) != before


def test_a_phone_code_owner_on_a_remembered_device_counts_as_a_phone_session():
    """SIR-841/852: never stronger than a real text code (e-signing refused too)."""
    from django.utils import timezone

    from accounts import new_methods
    from accounts.models import PhoneSignIn

    owner = make_member(lots=[LotFactory()], mfa=False)
    PhoneSignIn.objects.unscoped("t").create(
        user=owner, number="+15555550123", usable_from=timezone.now()
    )
    r = _req(owner)
    r.session[owner_session.TRUSTED_KEY] = "phone"
    assert new_methods.phone_session(r, owner)


def test_a_held_method_on_a_remembered_device_is_still_emailed(django_capture_on_commit_callbacks):
    """SIR-851: an app-only owner has no phone notice, so the email goes."""
    from accounts import new_methods

    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    r.session[owner_session.TRUSTED_KEY] = "strong"
    auth = Authenticator.objects.create(user=owner, type=Authenticator.Type.WEBAUTHN, data={})
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        new_methods.tell_added(None, r, owner, auth)
    assert any("sign-in method changed" in m.subject for m in mail.outbox)


@pytest.mark.parametrize("board", [False, True])
def test_the_passkey_question_after_a_remembered_sign_in(board):  # UNIT-54405
    """SIR-853: not where a passkey added then would wait (a board login); an
    owner's works at once (D-SIMPLER), so it is offered."""
    from allauth.account.internal.flows.login import record_authentication

    owner = make_member(lots=[LotFactory()], board=board)
    r = _req(owner)
    record_authentication(r, owner, method="code", email=owner.email)
    r.session[owner_session.TRUSTED_KEY] = "strong"
    passkey_nudge.on_login(r, owner)
    assert bool(r.session.get(passkey_nudge.OFFER_KEY)) is not board


def test_an_owner_with_an_app_and_phone_codes_can_still_e_sign_when_remembered():
    """SIR-861/871: their second step is the app, never a text code."""
    from django.utils import timezone

    from accounts import new_methods
    from accounts.models import PhoneSignIn

    owner = make_member(lots=[LotFactory()])  # has an authenticator app
    PhoneSignIn.objects.unscoped("t").create(
        user=owner, number="+15555550124", usable_from=timezone.now()
    )
    r = _req(owner)
    r.session[owner_session.TRUSTED_KEY] = "strong"
    assert not new_methods.phone_session(r, owner)
    assert new_methods.needs_hold(r, owner)


def test_the_held_email_says_it_waits_24_hours(django_capture_on_commit_callbacks):
    """SIR-872: a held method's email names the wait (a board login, D-SIMPLER)."""
    from accounts import new_methods

    owner = make_member(lots=[LotFactory()], board=True)
    r = _req(owner)
    r.session[owner_session.TRUSTED_KEY] = "strong"
    auth = Authenticator.objects.create(user=owner, type=Authenticator.Type.WEBAUTHN, data={})
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        new_methods.tell_added(None, r, owner, auth)
    body = next(m.body for m in mail.outbox if "sign-in method changed" in m.subject)
    assert "starts working in 24 hours" in body and "/account/new-sign-in-method/" in body


def test_with_no_wait_set_the_held_email_says_nothing_about_waiting(
    monkeypatch, django_capture_on_commit_callbacks
):
    """Catch-up #416 SIR-901: not "starts working in 0 hours"."""
    from accounts import new_methods

    monkeypatch.setattr(new_methods, "wait", lambda: datetime.timedelta(0))
    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    r.session[owner_session.TRUSTED_KEY] = "strong"
    auth = Authenticator.objects.create(user=owner, type=Authenticator.Type.WEBAUTHN, data={})
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        new_methods.tell_added(None, r, owner, auth)
    body = next(m.body for m in mail.outbox if "sign-in method changed" in m.subject)
    assert "starts working" not in body and "/account/new-sign-in-method/" not in body


def test_an_owner_with_an_app_and_phone_codes_gets_one_notice_for_a_new_method(
    django_capture_on_commit_callbacks,
):
    """Catch-up #416 SIR-913: the hold's phone notice, never the email of ``tell_added`` too."""
    from django.utils import timezone

    from accounts import new_methods
    from accounts.models import PhoneSignIn

    owner = make_member(lots=[LotFactory()])  # an app
    PhoneSignIn.objects.unscoped("t").create(
        user=owner, number="+15555550126", usable_from=timezone.now()
    )
    r = _req(owner)
    r.session[owner_session.TRUSTED_KEY] = "strong"
    auth = Authenticator.objects.create(user=owner, type=Authenticator.Type.WEBAUTHN, data={})
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        new_methods.on_authenticator_added(None, r, owner, auth)
        new_methods.tell_added(None, r, owner, auth)
    assert len([m for m in mail.outbox if owner.email in m.to]) == 1


def test_a_remembered_phone_session_stays_one_after_a_passkey_starts_working():
    """SIR-881/891: decided at sign-in, not re-read from today's methods."""
    from accounts import new_methods

    owner = make_member(lots=[LotFactory()])  # an app now works
    r = _req(owner)
    r.session[owner_session.TRUSTED_KEY] = "phone"
    from django.utils import timezone

    from accounts.models import PhoneSignIn

    PhoneSignIn.objects.unscoped("t").create(
        user=owner, number="+15555550125", usable_from=timezone.now()
    )
    assert new_methods.phone_session(r, owner)


def test_the_remembered_step_is_recorded_at_sign_in():
    from accounts import phone_stage

    owner = make_member(lots=[LotFactory()])
    r = _req(owner)
    import unittest.mock as m

    with m.patch.object(owner_session, "trusted", lambda request, user: True):
        assert phone_stage._remembered(r, owner)
    assert r.session[owner_session.TRUSTED_KEY] == "strong"


def test_the_remembered_step_of_a_phone_code_owner_is_recorded_as_phone():
    """Catch-up #416 SIR-913."""
    import unittest.mock as m

    from django.utils import timezone

    from accounts import phone_stage
    from accounts.models import PhoneSignIn

    owner = make_member(lots=[LotFactory()], mfa=False)
    PhoneSignIn.objects.unscoped("t").create(
        user=owner, number="+15555550127", usable_from=timezone.now()
    )
    r = _req(owner)
    with (
        m.patch.object(owner_session, "trusted", lambda request, user: True),
        m.patch("accounts.phone_signin.feature_on", lambda *args: True),
        m.patch("accounts.phone_signin.provider", lambda: m.Mock(available=True)),
    ):
        assert phone_stage._remembered(r, owner)
    assert r.session[owner_session.TRUSTED_KEY] == "phone"


def test_a_blank_start_seats_the_kept_sysadmin_as_a_real_first_board_member(settings):
    """Owner 2026-12-21 (opening the live portal to the board from a Blank reset): the
    kept sysadmin's seat is owner-elected and its citation says nothing about demo data;
    the other datasets keep the demo seat."""
    from community.demo.attach import attach_requester
    from community.models import BoardSeat, SeatType
    from core.models import HostTask
    from core.scoping import system_access

    settings.SEED_DEMO_ALLOWED, settings.DEPLOYMENT_STAGE = True, "poc"
    admin = make_member(roles=[Role.SYSADMIN], email="first.officer@portal-test.invalid")
    call_command("seed_demo", dataset="blank", stdout=io.StringIO())
    task = HostTask.objects.create(
        kind="reseed_demo", dataset="blank", attach_requester=True, requested_by=admin
    )
    seat = attach_requester(task.pk)["seat"]
    assert seat.seat_type == SeatType.OWNER_ELECTED and "Demo" not in seat.citation
    with system_access("t"):
        assert BoardSeat.objects.active().filter(person__user=admin).count() == 1


def test_the_passkey_question_never_shows_on_sign_in_and_security():
    # Owner 2026-12-22: the page has its own Add a passkey and lists the passkeys.
    board = make_member(board=True, lots=[LotFactory()])
    page = _signed_in(board).get(reverse("mfa_index")).content.decode()
    assert 'data-testid="passkey-ask"' not in page
    assert 'data-testid="backup-ask"' not in page


def test_a_login_with_a_passkey_is_told_it_may_be_on_another_device():
    # Owner 2026-12-22: "it's prompting me for a passkey, but I have a passkey set".
    owner = make_member(lots=[LotFactory()])
    Authenticator.objects.create(user=owner, type=Authenticator.Type.WEBAUTHN, data={})
    page = _signed_in(owner).get(reverse("my_profile")).content.decode()
    assert 'data-testid="passkey-ask-other-device"' in page
    assert "You have a passkey, but didn't use it this time." in page
    assert "Sign in faster on this device next time?" not in page


def test_the_passkey_question_goes_by_its_own_width():
    """Catch-up #416 (SIR-1001..1003): the short words beside an open menu too."""
    css = (settings.BASE_DIR / "static/css/site.css").read_text()
    assert ".passkey-ask-box { container: passkey-ask / inline-size; }" in css
    rule = next(x for x in css.splitlines() if x.startswith("@container passkey-ask"))
    assert ".wide-only { display: none; }" in rule and ".narrow-only { display: inline; }" in rule
    page = (settings.BASE_DIR / "templates/base.html").read_text()
    assert page.count('<div class="passkey-ask-box">') == page.count(
        'class="alert info passkey-ask"'
    )
    for words in (
        '<span class="wide-only">Sign in faster on this device next time?</span>',
        '<span class="narrow-only">Sign in faster next time?</span>',
        '<span class="narrow-only">Add a passkey on this device.</span>',
    ):
        assert words in page
