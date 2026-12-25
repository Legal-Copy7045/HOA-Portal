"""Passwordless sign-up and sign-in (D-OWNER-SETUP, owner 2026-12-19: "let's go
passwordless if we can").

An invitation is accepted without a password; the login then signs in with a
passkey alone, or an emailed sign-in code followed by an authenticator app or
(homeowners, D164) a text code. The emailed code is never enough by itself.
A phone-only login with no password is re-checked with a fresh text code."""

from __future__ import annotations

import re
import time
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse

from accounts import enrollment, phone_signin, services
from accounts.models import PhoneSignIn, User
from accounts.tests.test_phone_signin import (  # noqa: F401
    CODE,
    NUMBER,
    NUMBER_TYPED,
    fake,
    feature_on,
)
from audit.models import AuditEvent
from community.services import record_ownership
from community.tests.factories import (
    LotFactory,
    PersonFactory,
    days_ago,
    enroll_totp,
    make_member,
)
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _invited_owner():
    lot = LotFactory()
    person = PersonFactory(email="morgan.lee@example.com")
    record_ownership(lot=lot, person=person, start_date=days_ago(1), actor=SYSTEM)
    with mock.patch("accounts.tasks.send_invitation.defer"):
        invitation = services.create_invitation(person=person, actor=SYSTEM)
    mail.outbox = []
    services.send_invitation_email(invitation.pk)
    token = re.search(r"/invite/([^/\s]+)/", mail.outbox[-1].body).group(1)
    return person, token


def _accept_passwordless(client, token):
    client.get(reverse("invite_landing", args=[token]))
    return client.post(reverse("invite_accept"), {"step": "passwordless"})


def _sign_in_by_code(client, email):
    mail.outbox = []
    client.post(reverse("account_request_login_code"), {"email": email})
    assert mail.outbox, "a sign-in code is emailed"
    code = re.search(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b", mail.outbox[-1].body).group(1)
    return client.post(reverse("account_confirm_login_code"), {"code": code})


def test_the_accept_page_asks_for_no_password(client):
    _person, token = _invited_owner()
    client.get(reverse("invite_landing", args=[token]))
    page = client.get(reverse("invite_accept")).content.decode()
    assert "No password to remember" in page
    assert 'name="step" value="passwordless"' in page
    # No password at sign-up at all (owner 2026-12-20): it is set on My profile.
    assert "Rather use a password?" not in page and 'name="password1"' not in page


@pytest.mark.parametrize("step", ["password", ""], ids=["password-step", "no-step"])
def test_an_owner_cannot_post_a_password_or_sign_up_by_accident(client, step):
    """An owner is never offered a password (owner 2026-12-20), and only Continue
    creates the login: a hand-made password POST, an older tab or a double tap
    without the step shows the page again (stand-in SIR-508)."""
    _person, token = _invited_owner()
    client.get(reverse("invite_landing", args=[token]))
    page = client.get(reverse("invite_accept")).content.decode()
    assert 'data-testid="board-password"' not in page
    secret = "Some Password 41!"  # nosec B105 - test-only
    response = client.post(
        reverse("invite_accept"), {"step": step, "password1": secret, "password2": secret}
    )
    assert response.status_code == 200
    assert not User.objects.filter(email="morgan.lee@example.com").exists()


def test_continue_makes_a_login_with_no_password_and_opens_setup(client):
    person, token = _invited_owner()
    response = _accept_passwordless(client, token)
    assert response["Location"] == reverse("mfa_index")
    user = User.objects.get(email="morgan.lee@example.com")
    assert not user.has_usable_password()
    assert client.session.get(enrollment.SESSION_KEY)
    page = client.get(reverse("mfa_index")).content.decode()
    assert "How would you like to sign in?" in page
    assert "Your password alone" not in page
    # The first method is added without a re-check (there is nothing to check with).
    assert client.get(reverse("mfa_activate_totp")).status_code == 200
    event = AuditEvent.objects.filter(action="invite.accepted").latest("id")
    assert event.metadata["password"] is False
    person.refresh_from_db()
    assert person.user_id == user.pk


def test_the_window_ends_with_setup_and_the_re_check_returns(client):
    _person, token = _invited_owner()
    _accept_passwordless(client, token)
    user = User.objects.get(email="morgan.lee@example.com")
    enroll_totp(user)
    session = client.session  # setup done: the window and the passwordless mark go
    session.pop(enrollment.SESSION_KEY, None)
    session.pop(enrollment.PASSWORDLESS_KEY, None)
    session.save()
    response = client.get(reverse("mfa_generate_recovery_codes"))
    assert response.status_code == 302
    assert reverse("mfa_reauthenticate") in response["Location"]


def test_an_emailed_code_alone_never_signs_in(client):
    user = make_member(lots=[LotFactory()])  # has an authenticator app
    user.set_unusable_password()
    user.save()
    response = _sign_in_by_code(client, user.email)
    assert client.session.get("_auth_user_id") is None
    assert reverse("mfa_authenticate") in response["Location"]


def test_a_text_code_follows_the_emailed_code(client, fake, feature_on):  # noqa: F811
    user = make_member(lots=[LotFactory()], mfa=False)
    user.set_unusable_password()
    user.save()
    with system_access("test"):
        PhoneSignIn.objects.create(user=user, number=NUMBER, usable_from=user.date_joined)
    response = _sign_in_by_code(client, user.email)
    assert response["Location"] == reverse("mfa_phone_authenticate")
    assert client.session.get("_auth_user_id") is None
    client.post(reverse("mfa_phone_authenticate"), {"action": "send", "channel": "sms"})
    client.post(reverse("mfa_phone_authenticate"), {"action": "verify", "code": CODE})
    assert client.session.get("_auth_user_id") == str(user.pk)


def test_a_phone_only_login_is_re_checked_with_a_fresh_text_code(client, fake, feature_on):  # noqa: F811
    user = make_member(lots=[LotFactory()], mfa=False)
    user.set_unusable_password()
    user.save()
    with system_access("test"):
        PhoneSignIn.objects.create(user=user, number=NUMBER, usable_from=user.date_joined)
    client.force_login(user)
    # allauth's re-check (here before adding a passkey) is the text code.
    response = client.get(reverse("mfa_add_webauthn"))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("mfa_phone_reconfirm"))
    session = client.session
    session[phone_signin.RECONFIRM_KEY] = time.time()
    session.save()
    assert client.get(reverse("mfa_add_webauthn")).status_code == 200


def test_a_login_with_a_password_keeps_allauths_re_check(client, fake, feature_on):  # noqa: F811
    user = make_member(lots=[LotFactory()], mfa=False)
    with system_access("test"):
        PhoneSignIn.objects.create(user=user, number=NUMBER, usable_from=user.date_joined)
    client.force_login(user)
    response = client.get(reverse("mfa_add_webauthn"))
    assert response.status_code == 302
    assert reverse("account_reauthenticate") in response["Location"]


def test_the_setup_page_offers_text_codes_last_and_equally(client, fake, feature_on):  # noqa: F811
    _person, token = _invited_owner()
    _accept_passwordless(client, token)
    page = client.get(reverse("mfa_index")).content.decode()
    assert (
        page.index(reverse("mfa_add_webauthn"))
        < page.index(reverse("mfa_activate_totp"))
        < page.index("phone-signin-option")
    )
    assert "less safe" not in page and "Simplest" not in page  # no nudge toward texts
    assert NUMBER_TYPED not in page


# --- The sign-in page ---------------------------------------------------------------


def test_sign_in_page_puts_the_emailed_code_before_the_folded_password(client):
    page = client.get(reverse("account_login")).content.decode()
    assert page.index('id="passkey_login"') < page.index('data-testid="email-code"')
    assert page.index('data-testid="email-code"') < page.index('data-testid="signin-password"')
    assert "Email me a sign-in code" in page
    assert "We'll email you a sign-in link and code." in page
    assert "No password to remember" not in page  # the shorter line (owner 2026-12-20)
    # Password and recovery are folded under "Other sign-in options".
    fold = page[page.index('data-testid="signin-password"') :]
    assert "Other sign-in options" in fold and "Password sign-in and account recovery" in fold
    assert fold.index('id="password_sign_in"') < fold.index('data-testid="forgot-password"')
    assert reverse("signin_help") in fold
    # Letters off: no invite-code way in.
    assert 'data-testid="have-invite-code"' not in page


def test_sign_in_page_offers_the_invite_code_while_letters_are_on(client):
    from core.models import FeatureSetting

    FeatureSetting.objects.create(key="paper_invitations", enabled=True)
    page = client.get(reverse("account_login")).content.decode()
    assert 'data-testid="have-invite-code"' in page
    assert "Have an activation code?" in page and reverse("invite_code") in page


def test_a_wrong_password_opens_the_folded_password(client):
    user = make_member(lots=[LotFactory()])
    page = client.post(
        reverse("account_login"),
        {"login": user.email, "password": "not the password"},  # nosec B105 - test-only
    ).content.decode()
    assert '<details class="signin-password" open' in page


def test_the_sign_in_email_has_a_link_that_keeps_the_code_off_the_server(client):
    user = make_member(lots=[LotFactory()])
    mail.outbox = []
    client.post(reverse("account_request_login_code"), {"email": user.email})
    body = mail.outbox[-1].body
    code = re.search(r"\b([A-Z0-9]{4}-[A-Z0-9]{4})\b", body).group(1)
    # The code rides in the fragment (#code=), which browsers never send.
    assert f"{reverse('account_confirm_login_code')}#code={code}" in body
    assert "?code=" not in body


# --- Sign-in page tidy (owner 2026-12-20) ----------------------------------------------


def test_the_sign_in_page_asks_for_the_email_once(client):
    """ "If you want to use a password, don't ask for the mail address again": one
    Email field for the emailed code and the folded password."""
    page = client.get(reverse("account_login")).content.decode()
    assert page.count('type="email"') == 1
    assert 'name="login"' in page and 'name="email"' not in page
    # The code button sends the one form to the code request; the password's own
    # Sign in button and the Enter key in the password box sign in.
    assert f'formaction="{reverse("account_request_login_code")}"' in page
    assert 'id="password_sign_in"' in page and 'data-enter-presses="password_sign_in"' in page
    assert page.index('data-testid="email-code"') < page.index('data-testid="signin-password"')


def test_no_explanation_under_the_passkey_button(client):
    page = client.get(reverse("account_login")).content.decode()
    assert "Sign in with a passkey" in page
    assert "fingerprint" not in page and "screen lock" not in page


def test_show_password_is_an_eye_at_the_end_of_the_box(client):
    page = client.get(reverse("account_login")).content.decode()
    assert "Show password</label>" not in page and "data-show-password" not in page
    box = re.search(r'<div class="password-box">(.*?)</div>', page, re.S).group(1)
    assert box.index('id="id_password"') < box.index('data-reveal-password="id_password"')
    assert 'aria-label="Show password"' in box and 'aria-pressed="false"' in box
    assert "icons.svg#eye" in box and "icons.svg#eye-off" in box


def test_the_shared_field_requests_a_sign_in_code(client):
    """SigninCodeForm reads the email from ``login`` when no ``email`` is sent."""
    user = make_member(lots=[LotFactory()])
    mail.outbox = []
    response = client.post(
        reverse("account_request_login_code"),
        {"login": user.email, "password": ""},  # nosec B105 - test-only
    )
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_confirm_login_code"))
    assert mail.outbox and mail.outbox[-1].to == [user.email]


def test_the_shared_field_still_signs_in_with_a_password(client):
    user = make_member(lots=[LotFactory()])
    secret = "a long test password 41"  # nosec B105 - test-only
    user.set_password(secret)
    user.save()
    response = client.post(reverse("account_login"), {"login": user.email, "password": secret})
    # Password accepted: the second step (MFA or setup) follows, never this page again.
    assert response.status_code == 302


def test_an_unknown_email_gets_the_same_answer_as_a_known_one(client):
    """No account enumeration through the shared field."""
    mail.outbox = []
    response = client.post(reverse("account_request_login_code"), {"login": "nobody@example.com"})
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_confirm_login_code"))
    # ... and no email goes to an address with no account: it could do nothing with it
    # (owner 2026-12-20).
    assert mail.outbox == []


def test_a_password_reset_for_an_unknown_email_sends_nothing(client):
    mail.outbox = []
    response = client.post(reverse("account_reset_password"), {"email": "nobody@example.com"})
    assert response.status_code == 302
    assert mail.outbox == []


def test_the_code_page_is_neutral_and_ready_for_the_code(client):
    """ "If you have an account ...": the page never confirms an account, says it once
    (no message box repeating it), and the code box is focused and autofillable."""
    response = client.post(reverse("account_request_login_code"), {"login": "nobody@example.com"})
    page = client.get(response["Location"]).content.decode()
    note = re.search(r'data-testid="code-sent-note">(.*?)</p>', page, re.S).group(1)
    assert re.search(r"If <strong[^>]*>nobody@example.com</strong> has an account", note)
    assert "sent to" not in page.lower() and 'class="alert' not in page
    field = re.search(r'<input[^>]*name="code"[^>]*>', page).group(0)
    assert 'autocomplete="one-time-code"' in field and "autofocus" in field
    assert 'form="logout-from-stage"' in page  # Cancel


def test_the_code_sent_message_is_empty():
    from django.template.loader import render_to_string

    assert render_to_string("account/messages/login_code_sent.txt", {}).strip() == ""


def test_the_setup_window_skips_the_re_check_only_on_sign_in_method_pages(client):
    """Inside a passwordless sign-up's window the first sign-in method needs no
    re-check, but changing the email address still does."""
    _person, token = _invited_owner()
    _accept_passwordless(client, token)
    assert client.session.get(enrollment.PASSWORDLESS_KEY)
    user = User.objects.get(email="morgan.lee@example.com")
    # The first method: no re-check (nothing to re-check with yet).
    assert client.get(reverse("mfa_activate_totp")).status_code == 200
    enroll_totp(user)
    from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes

    RecoveryCodes.activate(user)
    # The recovery codes made with it may be shown once in the window ...
    assert client.get(reverse("mfa_view_recovery_codes")).status_code == 200
    # ... but making new ones, or a second method, needs the usual re-check.
    for name in ("mfa_generate_recovery_codes", "mfa_add_webauthn"):
        response = client.get(reverse(name))
        assert response.status_code == 302, name
        assert "reauthenticate" in response["Location"], name
    response = client.get(reverse("account_set_password"))
    assert response.status_code == 302
    assert "reauthenticate" in response["Location"]


def test_a_refused_passwordless_acceptance_shows_why(client):
    """The passwordless form is unbound: a refusal is shown, never a crash."""
    _person, token = _invited_owner()
    client.get(reverse("invite_landing", args=[token]))
    with mock.patch(
        "accounts.services.accept_invitation",
        side_effect=services.InvitationError("This invitation is no longer valid."),
    ):
        page = client.post(reverse("invite_accept"), {"step": "passwordless"})
    assert page.status_code == 200
    assert "This invitation is no longer valid." in page.content.decode()


def test_the_text_code_re_check_carries_out_the_form_that_asked(client, fake, feature_on):  # noqa: F811
    """allauth kept the POST that needed the re-check; the right code replays it."""
    from allauth.account.internal.flows import reauthentication

    user = make_member(lots=[LotFactory()], mfa=False)
    user.set_unusable_password()
    user.save()
    with system_access("test"):
        PhoneSignIn.objects.create(user=user, number=NUMBER, usable_from=user.date_joined)
    client.force_login(user)
    target = reverse("mfa_add_webauthn")
    response = client.post(target, {"name": "Laptop"})
    assert response.status_code == 302
    assert client.session.get(reauthentication.STATE_SESSION_KEY)
    client.post(
        reverse("mfa_phone_reconfirm"), {"action": "send", "channel": "sms", "next": target}
    )
    with mock.patch(
        "allauth.account.internal.flows.reauthentication.resume_request",
        wraps=reauthentication.resume_request,
    ) as resume:
        client.post(
            reverse("mfa_phone_reconfirm"), {"action": "verify", "code": CODE, "next": target}
        )
    resume.assert_called_once()


def test_a_passwordless_login_back_from_recovery_adds_its_first_method(client):
    """After a reset or recovery removed every method, the window is the proof."""
    user = make_member(lots=[LotFactory()], mfa=False)
    user.set_unusable_password()
    user.save()
    client.force_login(user)
    session = client.session
    session[enrollment.SESSION_KEY] = int(time.time()) + 600
    session[enrollment.VIA_KEY] = "recovery"
    session.save()
    assert client.get(reverse("mfa_activate_totp")).status_code == 200
    enroll_totp(user)
    response = client.get(reverse("mfa_generate_recovery_codes"))
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
