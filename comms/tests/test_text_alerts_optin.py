"""D44: text alerts are an opt-in under Phone on My profile: off by default,
never pre-ticked, a texted code still required, unticking stops them at once,
and nothing about texts shows while the feature is off."""

# ruff: noqa: F811 - pytest fixtures imported by name

import json
from unittest import mock

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from comms import sms
from comms.models import SmsVerification
from comms.tests.test_sms import (  # noqa: F401 - fixtures
    _opt_in,
    _profile,
    _Response,
    fake,
    sms_on,
    w,
)
from core.models import FeatureSetting

pytestmark = pytest.mark.django_db

LABEL = "Receive text alerts (urgent community notices only)"


def _texts(page: str) -> str:
    return page[page.index('id="texts"') : page.index('id="choices"')]


def test_checkbox_is_off_by_default_and_never_preticked(client, w, fake, sms_on):
    client.force_login(w["owner"])
    page = client.get(reverse("my_profile")).content.decode()
    texts = _texts(page)
    assert LABEL in texts
    assert 'name="opt_in">' in texts and "checked" not in texts
    assert "Message and data rates may apply" in texts and "Reply STOP" in texts
    # The number field only shows once the box is ticked (static/js/forms.js).
    assert 'data-show-if="opt_in=on"' in texts and "Send me a code" in texts
    assert page.index("<h3>Phone</h3>") < page.index('id="texts"')
    # The last of the four sections, beside Mailing address on a computer.
    assert page.index("<h3>Mailing address</h3>") < page.index('id="texts"')


def test_a_code_is_not_sent_unless_the_box_is_ticked(client, w, fake, sms_on):
    client.force_login(w["owner"])
    client.post(reverse("sms_start"), {"number": "215-555-0123"})
    assert fake.sent == []
    profile = _profile(w["owner"])
    assert profile is None or not profile.sms_opt_in


def test_opting_in_needs_the_texted_code(client, w, fake, sms_on):
    client.force_login(w["owner"])
    client.post(reverse("sms_start"), {"opt_in": "on", "number": "215-555-0123"})
    assert len(fake.sent) == 1
    profile = _profile(w["owner"])
    assert profile is None or not profile.sms_opt_in  # not yet: code first
    code = fake.code_for("+12155550123")
    client.post(reverse("sms_verify"), {"code": code})
    profile = _profile(w["owner"])
    assert profile.sms_opt_in and profile.sms_verified_at
    page = client.get(reverse("my_profile")).content.decode()
    texts = _texts(page)
    assert "ending in 0123" in texts and "Choose which texts you get" in texts


def test_unticking_turns_texts_off_at_once_and_is_audited(client, w, fake, sms_on):
    _opt_in(w["owner"], "215-555-0123", fake)
    client.force_login(w["owner"])
    # Saved still ticked: nothing changes.
    client.post(reverse("sms_stop"), {"opt_in": "on"})
    assert _profile(w["owner"]).sms_opt_in
    client.post(reverse("sms_stop"), {})
    profile = _profile(w["owner"])
    assert not profile.sms_opt_in and profile.sms_number == ""
    assert AuditEvent.objects.filter(action="sms.opted_out", metadata={"by": "owner"}).exists()


def test_nothing_about_texts_when_the_feature_is_off(client, w, fake):
    client.force_login(w["owner"])
    page = client.get(reverse("my_profile")).content.decode()
    assert LABEL not in page and 'id="texts"' not in page and "Text alerts" not in page
    FeatureSetting.objects.create(key="sms", enabled=False)
    page = client.get(reverse("my_profile")).content.decode()
    assert LABEL not in page and 'id="texts"' not in page


def test_adding_a_phone_never_signs_up_for_texts(client, w, fake, sms_on):
    client.force_login(w["owner"])
    client.post(
        reverse("my_profile"),
        {"section": "phone_add", "phone_type": "mobile", "number": "215-555-0123"},
    )
    assert fake.sent == []
    profile = _profile(w["owner"])
    assert not profile.sms_opt_in and profile.sms_number == ""


# --- Owner 2026-12-22: the box for the code is the next thing seen, and the page
# never says a code was sent when it wasn't -----------------------------------------------


def _start(client, number="215-555-0123"):
    return client.post(reverse("sms_start"), {"opt_in": "on", "number": number}, follow=True)


def _details_open(page: str) -> bool:
    return 'id="contact-details" open' in page


def test_the_code_box_is_open_and_first_after_asking(client, w, fake, sms_on):
    client.force_login(w["owner"])
    assert not _details_open(client.get(reverse("my_profile")).content.decode())
    response = _start(client)
    assert response.redirect_chain[-1][0].endswith("#texts")
    page = response.content.decode()
    texts = _texts(page)
    assert _details_open(page) and "We sent a 6-digit code" in texts
    assert texts.index('name="code"') < texts.index("Receive text alerts")
    # The answer shows once; the box stays while the code works.
    page = client.get(reverse("my_profile")).content.decode()
    assert "We sent a 6-digit code" not in page and _details_open(page) and 'name="code"' in page


def test_a_wrong_code_says_so_beside_the_box(client, w, fake, sms_on):
    client.force_login(w["owner"])
    _start(client)
    wrong = "000000" if fake.code_for("+12155550123") != "000000" else "111111"
    page = client.post(reverse("sms_verify"), {"code": wrong}, follow=True).content.decode()
    assert "doesn&#x27;t match" in _texts(page) and 'name="code"' in page and _details_open(page)


@pytest.mark.parametrize(
    "reason,words",
    [
        ("", "so no code was sent"),
        ("held", "not open to the community yet"),
        ("no_test_phone", "This is a test system"),
    ],
)
def test_a_text_that_did_not_go_shows_no_box(client, w, fake, sms_on, monkeypatch, reason, words):
    monkeypatch.setattr(fake, "send", lambda to, body: sms.SendResult(ok=False, reason=reason))
    client.force_login(w["owner"])
    page = _start(client).content.decode()
    assert words in _texts(page) and 'name="code"' not in page and _details_open(page)
    # It still counts toward the hourly limit.
    assert SmsVerification.objects.for_user(w["owner"]).count() == 1
    assert not AuditEvent.objects.filter(action="sms.code_sent").exists()


@pytest.mark.parametrize("reason", ["unregistered", "undelivered"])
def test_a_text_the_phone_company_refused_shows_no_box(
    client, w, fake, sms_on, monkeypatch, reason
):
    """Twilio accepts the text first and says a moment later it was refused."""
    answers = iter(["", reason])
    monkeypatch.setattr(sms, "DELIVERY_WAIT_SECONDS", 0)
    monkeypatch.setattr(fake, "send", lambda to, body: sms.SendResult(ok=True, ref="SM1"))
    monkeypatch.setattr(fake, "refusal", lambda ref: next(answers))
    client.force_login(w["owner"])
    page = _start(client).content.decode()
    assert "No code is on its way" in page or "no code is on its way" in page
    assert 'name="code"' not in page


def test_a_code_sent_to_the_test_phone_says_so(client, w, fake, sms_on, monkeypatch):
    monkeypatch.setattr(fake, "send", lambda to, body: sms.SendResult(ok=True, redirected=True))
    client.force_login(w["owner"])
    texts = _texts(_start(client).content.decode())
    assert "went to the test phone" in texts and 'name="code"' in texts


def test_the_number_changes_without_turning_texts_off(client, w, fake, sms_on):
    _opt_in(w["owner"], "215-555-0123", fake)
    client.force_login(w["owner"])
    assert "Change the number" in client.get(reverse("my_profile")).content.decode()
    texts = _texts(_start(client, "215-555-0124").content.decode())
    assert "Code for your number ending in 0124" in texts and "ending in 0123" in texts
    profile = _profile(w["owner"])
    assert profile.sms_number == "+12155550123" and profile.sms_opt_in  # the old one still works
    client.post(reverse("sms_verify"), {"code": fake.code_for("+12155550124")})
    assert _profile(w["owner"]).sms_number == "+12155550124"


@pytest.mark.parametrize(
    "answer,expected",
    [
        ({"status": "undelivered", "error_code": 30034}, "unregistered"),
        ({"status": "failed", "error_code": 30006}, "undelivered"),
        ({"status": "sent", "error_code": None}, ""),
        ({"status": "delivered", "error_code": None}, None),
    ],
)
def test_twilio_is_asked_what_became_of_the_text(settings, answer, expected):
    settings.SMS_PROVIDER = "twilio"
    settings.SMS_ACCOUNT_SID = "ACtest"
    settings.SMS_AUTH_TOKEN = "test-token"  # nosec B105 - not a real token
    settings.SMS_FROM = "+12155550100"
    settings.SMS_API_BASE = "https://api.twilio.example"
    response = _Response(json.dumps(answer).encode())
    with mock.patch("urllib.request.OpenerDirector.open", return_value=response) as opened:
        assert sms.TwilioProvider().refusal("SM1") == expected
    url = opened.call_args.args[0].full_url
    assert url == "https://api.twilio.example/2010-04-01/Accounts/ACtest/Messages/SM1.json"


def test_stopping_texts_ends_a_waiting_change_of_number(client, w, fake, sms_on):
    _opt_in(w["owner"], "215-555-0123", fake)
    client.force_login(w["owner"])
    _start(client, "215-555-0124")
    client.post(reverse("sms_stop"), {})
    assert 'name="code"' not in client.get(reverse("my_profile")).content.decode()
    client.post(reverse("sms_verify"), {"code": fake.code_for("+12155550124")})
    profile = _profile(w["owner"])
    assert not profile.sms_opt_in and profile.sms_number == ""


def test_the_hourly_limit_is_counted_under_a_lock_released_before_the_send(
    w, fake, sms_on, monkeypatch
):
    steps = []
    monkeypatch.setattr(sms, "lock", lambda name, key: steps.append(name))
    send = fake.send
    monkeypatch.setattr(fake, "send", lambda to, body: (steps.append("send"), send(to, body))[1])
    sms.start_verification(user=w["owner"], number="215-555-0123")
    assert steps == ["comms_sms_code_user", "comms_sms_code_number", "send"]
