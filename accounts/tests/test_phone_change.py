"""Changing the number for sign-in codes (owner 2026-12-22: "it says it's sent
a code but then doesn't and doesn't have a box to type it in"): the code to the
current phone goes at once, its box is on the next page, the new number is
never typed twice, and no page says a code went where it didn't."""

# ruff: noqa: F811 - pytest fixtures imported by name

import datetime
import html

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts import phone_signin, twilio_verify
from accounts.models import PhoneCodeEvent, PhoneCodeEventKind, PhoneSignIn
from accounts.tests.test_phone_signin import (  # noqa: F401 - fixtures
    CODE,
    NUMBER,
    OTHER,
    _cool_down,
    _owner,
    _plant,
    _sign_in,
    fake,
    feature_on,
)
from community.tests.factories import enroll_totp, make_member
from core import phones
from core.scoping import system_access

pytestmark = pytest.mark.django_db

TYPED = "(215) 555-0143"
SETUP, RECHECK, CONFIRM = "mfa_phone_setup", "mfa_phone_reconfirm", "mfa_phone_confirm"


@pytest.fixture
def owner(client, fake, feature_on, monkeypatch):
    monkeypatch.setattr(twilio_verify, "live_portal", lambda: True)
    user = _owner()
    _plant(user)
    _sign_in(client, user)
    _cool_down()
    fake.sent.clear()
    return user


def _ask(client, number=TYPED, channel="sms"):
    return client.post(reverse(SETUP), {"number": number, "channel": channel}, follow=True)


def _number(user):
    with system_access("t"):
        return PhoneSignIn.objects.get(user=user)


def test_the_box_for_the_code_is_on_the_next_page(client, owner, fake):
    response = _ask(client)
    page = response.content.decode()
    assert response.redirect_chain[-1][0].startswith(reverse(RECHECK))
    assert fake.sent == [(NUMBER, "sms")]  # the current phone; never the new one yet
    assert 'name="code"' in page and "Step 1 of 2" in page
    assert _number(owner).number == NUMBER


def test_the_new_number_is_never_typed_twice(client, owner, fake):
    _ask(client, channel="call")
    _cool_down()
    next_url = reverse(SETUP)
    response = client.post(
        reverse(RECHECK), {"action": "verify", "code": CODE, "next": next_url}, follow=True
    )
    # Confirmed: the second code goes to the new number, and its box is next.
    assert response.redirect_chain[-1][0] == reverse(CONFIRM)
    assert fake.sent == [(NUMBER, "call"), (OTHER, "call")]
    page = response.content.decode()
    assert 'name="code"' in page and "ending in 0143" in page
    client.post(reverse(CONFIRM), {"code": CODE})
    row = _number(owner)
    assert row.number == OTHER and row.usable_number() == NUMBER  # still the 24-hour wait
    assert row.usable_from > timezone.now() + datetime.timedelta(hours=23)


def _confirm_first(client):
    return client.post(
        reverse(RECHECK), {"action": "verify", "code": CODE, "next": reverse(SETUP)}, follow=True
    )


def test_the_second_code_goes_at_once_after_the_first_is_confirmed(client, owner, fake):
    _ask(client)
    response = _confirm_first(client)  # no wait
    assert response.redirect_chain[-1][0] == reverse(CONFIRM)
    assert fake.sent == [(NUMBER, "sms"), (OTHER, "sms")]
    assert 'name="code"' in response.content.decode()


def test_the_wait_is_skipped_once_only(client, owner, fake):
    _ask(client)
    _confirm_first(client)
    page = _ask(client).content.decode()  # asking again at once: the wait stands
    assert phone_signin.WORDS["cooldown"] in html.unescape(page)
    assert len(fake.sent) == 2


def test_a_wrong_first_code_skips_no_wait(client, owner, fake):
    _ask(client)
    client.post(reverse(RECHECK), {"action": "verify", "code": "000000", "next": reverse(SETUP)})
    client.post(reverse(RECHECK), {"action": "send", "channel": "sms", "next": reverse(SETUP)})
    assert fake.sent == [(NUMBER, "sms")]


def test_the_hourly_limit_still_stops_the_second_code(client, owner, fake):
    _ask(client)
    with system_access("t"):
        for _ in range(2):
            PhoneCodeEvent.objects.create(
                user=owner,
                kind=PhoneCodeEventKind.SENT,
                at=timezone.now() - datetime.timedelta(minutes=30),
            )
    page = html.unescape(_confirm_first(client).content.decode())
    assert fake.sent == [(NUMBER, "sms")]
    assert "Too many codes were asked for" in page
    assert f'value="{phones.display(OTHER)}"' in page


def test_within_the_minute_the_number_waits_filled_in(client, owner, fake, monkeypatch):
    """Another code went out after the one just typed back (a sign-in on another
    device): the wait stands, and the new number is still filled in."""
    with system_access("t"):
        PhoneCodeEvent.objects.filter(user=owner).delete()  # room under the hourly limit
    _ask(client)
    real = phone_signin.check_reconfirm_code

    def confirmed_then_another_send(user, code, *, request):
        ok = real(user, code, request=request)
        with system_access("t"):
            PhoneCodeEvent.objects.create(
                user=user, kind=PhoneCodeEventKind.SENT, at=timezone.now()
            )
        return ok

    monkeypatch.setattr(phone_signin, "check_reconfirm_code", confirmed_then_another_send)
    response = client.post(
        reverse(RECHECK), {"action": "verify", "code": CODE, "next": reverse(SETUP)}, follow=True
    )
    page = response.content.decode()
    assert fake.sent == [(NUMBER, "sms")]  # the wait between two codes stands
    assert f'value="{phones.display(OTHER)}"' in page and "in a minute" in page
    assert "From your contact details" not in page
    _cool_down()
    response = _ask(client)
    assert response.redirect_chain[-1][0] == reverse(CONFIRM)
    assert fake.sent[-1] == (OTHER, "sms")


def test_the_send_a_code_answered_is_read_with_the_code(client, owner, fake, monkeypatch):
    """#474: a send from another device just after the check is never taken for it."""
    with system_access("t"):
        PhoneCodeEvent.objects.filter(user=owner).delete()
    _ask(client)
    with system_access("t"):
        mine = PhoneCodeEvent.objects.get(user=owner, kind=PhoneCodeEventKind.SENT)
    real = phone_signin._check

    def checked_then_another_send(user, *args, **kwargs):
        ok = real(user, *args, **kwargs)
        with system_access("t"):
            PhoneCodeEvent.objects.create(
                user=user, kind=PhoneCodeEventKind.SENT, at=timezone.now()
            )
        return ok

    monkeypatch.setattr(phone_signin, "_check", checked_then_another_send)
    client.post(reverse(RECHECK), {"action": "verify", "code": CODE, "next": "/me/"})
    assert client.session[phone_signin.ANSWERED_KEY] == mine.pk


def test_a_wrong_code_sends_nothing_to_the_new_number(client, owner, fake):
    _ask(client)
    _cool_down()
    response = client.post(
        reverse(RECHECK), {"action": "verify", "code": "000000", "next": reverse(SETUP)}
    )
    assert "work" in response.content.decode() and fake.sent == [(NUMBER, "sms")]
    assert _number(owner).number == NUMBER


def test_no_box_and_no_claim_when_the_code_did_not_go(client, owner, fake, monkeypatch):
    def refuse(to, channel):
        raise twilio_verify.VerifyError("test_number_missing")

    monkeypatch.setattr(fake, "start", refuse)
    page = _ask(client).content.decode()
    assert "no code was sent" in page
    assert 'name="code"' not in page and "sent a text" not in page


def test_an_old_send_is_not_claimed_again(client, owner, fake):
    _ask(client)
    session = client.session
    sent = session[phone_signin.RECONFIRM_SENT_KEY]
    session[phone_signin.RECONFIRM_SENT_KEY] = {**sent, "at": sent["at"] - 3600}
    session.save()
    page = client.get(reverse(RECHECK)).content.decode()
    assert 'name="code"' not in page and "sent a text" not in page


def test_a_number_that_is_not_one_is_refused_before_any_code(client, owner, fake):
    response = _ask(client, number="12")
    assert response.status_code == 200 and not response.redirect_chain
    assert 'role="alert"' in response.content.decode() and fake.sent == []


def test_off_the_live_portal_the_pages_say_the_test_phone_gets_it(
    client, owner, fake, monkeypatch, settings
):
    assert "test phone" not in _ask(client).content.decode()
    monkeypatch.setattr(twilio_verify, "live_portal", lambda: False)
    settings.TEST_SMS_NUMBER = "+12155550188"
    page = client.get(reverse(RECHECK)).content.decode()
    assert "codes go to the test phone" in page and "0188" not in page
    assert "to the test phone, which stands in for your" in page


def test_with_an_app_the_number_is_kept_through_the_check(client, fake, feature_on):
    user = _owner()
    _plant(user)
    enroll_totp(user)
    client.force_login(user)
    response = client.post(reverse(SETUP), {"number": TYPED, "channel": "sms"})
    assert response["Location"].startswith(reverse("mfa_reauthenticate"))
    assert fake.sent == []
    assert f'value="{phones.display(OTHER)}"' in client.get(reverse(SETUP)).content.decode()


def test_a_board_login_with_an_older_number_gets_no_dead_button(client, fake, feature_on):
    user = make_member(board=True)
    _plant(user)
    client.force_login(user)
    page = client.get(reverse("mfa_index")).content.decode()
    assert 'data-testid="phone-not-for-role"' in page and "Change number" not in page
    assert client.get(reverse(SETUP)).status_code == 404


def test_one_owners_kept_number_never_reaches_another(client, owner, fake):
    _ask(client)
    other = _owner()
    _plant(other, "+12155550166")
    client.logout()
    client.force_login(other)
    page = client.get(reverse(SETUP)).content.decode()
    assert OTHER not in page and phones.display(OTHER) not in page


def test_it_says_which_number_gets_the_code_and_what_to_do_without_it(client, owner, fake):
    """Owner 2026-12-22: "Make it clear that it's texting the original number and
    what to do if they don't have access to that number any more"."""
    setup = client.get(reverse(SETUP)).content.decode()
    assert "current number, ending in 0142" in setup
    page = _ask(client).content.decode()
    assert "ending in 0142, not the new one" in page and "0143" not in page
    assert NUMBER not in page
    assert 'data-testid="lost-number"' in page and "24 hours" in page
    # The way out works: signed out, straight to the recovery form.
    response = client.post(
        reverse("account_logout"), {"next": reverse("recovery_request")}, follow=True
    )
    assert response.redirect_chain[-1][0] == reverse("recovery_request")
    assert 'name="email"' in response.content.decode()


# --- The 0.160.0 review ------------------------------------------------------------------


def _verify(client, code=CODE):
    return client.post(
        reverse(RECHECK), {"action": "verify", "code": code, "next": reverse(SETUP)}, follow=True
    )


def test_someone_with_an_app_is_told_the_app_comes_first(client, fake, feature_on):
    user = _owner()
    _plant(user)
    enroll_totp(user)
    client.force_login(user)
    page = client.get(reverse(SETUP)).content.decode()
    assert "with your passkey or authenticator app" in page
    assert "send a code to your current number" not in page


def test_asking_for_another_code_keeps_the_new_number_as_long(client, owner, fake):
    _ask(client)
    session = client.session
    kept = session[phone_signin.CHANGE_KEY]
    session[phone_signin.CHANGE_KEY] = {**kept, "at": kept["at"] - 9 * 60}
    session.save()
    _cool_down()
    client.post(reverse(RECHECK), {"action": "send", "channel": "sms", "next": reverse(SETUP)})
    assert client.session[phone_signin.CHANGE_KEY]["at"] >= kept["at"]
    assert client.session[phone_signin.CHANGE_KEY]["number"] == OTHER


def test_a_board_login_is_never_signed_out_to_a_recovery_it_cannot_use(client, fake, feature_on):
    from accounts import recovery

    user = make_member(board=True, mfa=False)
    _plant(user)
    assert not recovery.eligible(user)
    client.force_login(user)
    page = client.get(reverse(RECHECK)).content.decode()
    assert "ask the board for a sign-in reset" in page and "Sign out and recover" not in page


def test_try_again_after_the_second_code_keeps_the_new_number(client, owner, fake):
    _ask(client)
    _cool_down()
    assert _verify(client).redirect_chain[-1][0] == reverse(CONFIRM)
    page = client.get(reverse(SETUP)).content.decode()
    assert f'value="{phones.display(OTHER)}"' in page


def test_an_abandoned_earlier_recheck_never_runs_instead(client, owner, fake):
    from allauth.account.internal.flows import reauthentication

    session = client.session
    session[reauthentication.STATE_SESSION_KEY] = {"callback": "left behind"}
    session.save()
    _ask(client)
    assert reauthentication.STATE_SESSION_KEY not in client.session
    _cool_down()
    assert _verify(client).redirect_chain[-1][0] == reverse(CONFIRM)
    assert fake.sent[-1] == (OTHER, "sms")
