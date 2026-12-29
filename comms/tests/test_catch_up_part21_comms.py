"""Catch-up part 21, texts, mailings and voting emails: nothing said that isn't so
(#461, #466, #470, #475, #481, #482, #490). Fake services; fictional data only."""

import datetime
import http.client
import urllib.error
from unittest import mock

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from comms import document_send, mailhold, mailhold_release, papermail, postgrid, service_send, sms
from comms import texts as text_messages
from comms.models import HeldPayload, SmsVerification, UrgentNotice
from comms.tests import test_document_send as sending
from comms.tests import test_text_choices as choices
from comms.tests.test_mailhold_release import people, production  # noqa: F401
from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401
from comms.tests.test_print_mail_progress import _everyone
from comms.tests.test_sms import fake, sms_on  # noqa: F401
from core.models import FeatureSetting

pytestmark = pytest.mark.django_db

choice_w, dues = choices.w, choices.dues
letter_w, service = sending.w, sending.service


# --- Codes by text ---------------------------------------------------------------------------


def _twilio(settings):
    settings.SMS_PROVIDER = "twilio"
    settings.SMS_ACCOUNT_SID = "ACtest"
    settings.SMS_AUTH_TOKEN = "test-token"  # nosec B105 - not a real token
    settings.SMS_FROM = "+12155550100"
    settings.SMS_API_BASE = "https://api.twilio.example"
    return sms.TwilioProvider()


@pytest.mark.parametrize(
    "error,reason",
    [
        (TimeoutError("read timed out"), "no_answer"),
        (ConnectionResetError(), "no_answer"),
        (http.client.RemoteDisconnected("closed"), "no_answer"),
        (urllib.error.URLError(TimeoutError("connect timed out")), ""),
        (urllib.error.URLError(ConnectionRefusedError()), ""),
    ],
)
def test_an_answer_that_never_came_is_not_called_unsent(settings, error, reason):
    provider = _twilio(settings)
    with mock.patch("urllib.request.OpenerDirector.open", side_effect=error):
        result = provider.send("+12155550123", "x")
    assert result.ok is False and result.reason == reason
    assert "no code was sent" not in sms.REFUSED_WORDS["no_answer"]


def test_a_code_for_the_test_phone_itself_went_to_the_number_given():
    inner = mock.Mock(available=True)
    inner.name = "fake"
    inner.send.return_value = sms.SendResult(ok=True)
    box = sms.TestBoxProvider(inner, "+12155550111")
    assert box.send("+12155550111", "x").redirected is False
    assert box.send("+12155550122", "x").redirected is True


def test_an_answer_is_still_shown_when_the_board_switched_texts_off(client, choice_w, sms_on):  # noqa: F811
    client.force_login(choice_w["owner"])
    FeatureSetting.objects.filter(key="sms").update(enabled=False)
    response = client.post(reverse("sms_start"), {"opt_in": "on", "number": "215-555-0123"})
    assert response["Location"] == reverse("my_profile")
    assert "switched off" in str(next(iter(get_messages(response.wsgi_request))))
    assert sms.NOTE_KEY not in client.session


def test_no_number_is_confirmed_once_the_board_switched_texts_off(client, choice_w, fake, sms_on):  # noqa: F811
    sms.start_verification(user=choice_w["owner"], number=choices.NUMBER)
    code = fake.code_for("+12155550123")
    FeatureSetting.objects.filter(key="sms").update(enabled=False)
    client.force_login(choice_w["owner"])
    response = client.post(reverse("sms_verify"), {"code": code})
    assert response["Location"] == reverse("my_profile")
    assert SmsVerification.objects.unscoped("t").get().used_at is None


def test_stopping_and_asking_for_a_code_take_turns(choice_w, fake, sms_on, monkeypatch):  # noqa: F811
    """A code asked for just before the stop is ended by it, whichever finishes first."""
    order = []
    real = sms.lock
    monkeypatch.setattr(sms, "lock", lambda kind, key: (order.append((kind, key)), real(kind, key)))
    sms.start_verification(user=choice_w["owner"], number=choices.NUMBER)
    sms.stop(user=choice_w["owner"])
    mine = ("comms_sms_code_user", str(choice_w["owner"].pk))
    assert order.count(mine) == 2
    assert not SmsVerification.objects.unscoped("t").filter(used_at__isnull=True).exists()


# --- Reminder texts --------------------------------------------------------------------------


def test_no_reminder_goes_after_the_board_switched_them_off(choice_w, fake, sms_on, dues):  # noqa: F811
    choices._choose(choice_w["owner"], choices.NUMBER, fake, dues=True)
    fake.sent.clear()
    assert text_messages.queue_dues_reminders(choices.FIXED_DAY) == 1
    choices._rule("texts.dues_reminder_days", "0")
    assert text_messages.send_queued(choices._at(10)) == {"sent": 0, "failed": 0, "skipped": 1}
    assert fake.sent == []


def test_a_long_batch_stops_when_the_evening_comes(choice_w, fake, sms_on, monkeypatch):  # noqa: F811
    choices._choose(choice_w["owner"], choices.NUMBER, fake, payments=True)
    fake.sent.clear()
    choices._event(choice_w["owner"])
    choices._rows().update(expires_at=timezone.now() + datetime.timedelta(days=2))
    hours = iter([True, False])
    monkeypatch.setattr(text_messages, "daytime", lambda at: next(hours, False))
    assert text_messages.send_queued()["sent"] == 0
    assert fake.sent == [] and choices._rows().get().state == "queued"


def test_a_monthly_charge_is_not_called_monthly_twice():
    from community import terms

    with mock.patch("community.terms.charge_term", return_value=terms.parse("Monthly dues")):
        words = text_messages.compose("dues_due", due=datetime.date(2027, 4, 1))
    assert "monthly monthly" not in words.lower() and "monthly dues" in words.lower()


def test_an_urgent_text_is_counted_in_the_month_it_was_sent(choice_w):
    now = timezone.now()
    UrgentNotice.objects.create(
        message="Water off",
        link_path="/",
        sent_by=choice_w["board"],
        sent_count=3,
        created_at=now - datetime.timedelta(days=40),
        finished_at=now,
    )
    assert text_messages.sent_this_month(now)["urgent"] == 3


def test_a_held_urgent_text_stays_urgent_when_the_community_is_renamed(
    production,  # noqa: F811
    people,  # noqa: F811
    settings,
):
    out = mailhold.wrap_sms(sms.SmsProvider())
    out.send("+12155550123", f"{settings.SITE_NAME} urgent: water off.")
    settings.SITE_NAME = "Another Name"
    kept = mailhold_release.open_body(HeldPayload.objects.unscoped("test").get())
    assert kept["urgent"] is True and sms.is_urgent(kept["body"]) is False


# --- Letters ---------------------------------------------------------------------------------


def _all_refused(monkeypatch):
    """PostGrid asks to slow down for every letter from the second on."""
    real, asked = postgrid.create_letter, []

    def slow(**kwargs):
        asked.append(1)
        if len(asked) > 1:
            raise postgrid.PostGridError("rate_limited")
        return real(**kwargs)

    monkeypatch.setattr(postgrid, "create_letter", slow)
    return real


def test_a_letter_refused_on_every_try_is_not_called_unanswered(postgrid_w, monkeypatch):  # noqa: F811
    w = postgrid_w
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    _all_refused(monkeypatch)
    for attempt in range(service_send.MAX_ATTEMPTS - 1):
        with pytest.raises(service_send.SendInterrupted):
            service_send.run(send.pk, attempt=attempt)
    service_send.run(send.pk, attempt=service_send.MAX_ATTEMPTS - 1)
    end = service_send.end_step(send)
    assert end.kind == "failed" and "unresolved" not in end.result


def test_a_worker_stopped_while_asking_again_is_not_taken_for_a_refusal(
    postgrid_w,  # noqa: F811
    monkeypatch,
):
    w = postgrid_w
    mailing = _everyone(w)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    _all_refused(monkeypatch)
    with pytest.raises(service_send.SendInterrupted):
        service_send.run(send.pk, attempt=0)
    monkeypatch.setattr(postgrid, "create_letter", mock.Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        service_send.run(send.pk, attempt=1)
    # The next try is refused, but the one before it may have been taken.
    slow = mock.Mock(side_effect=postgrid.PostGridError("rate_limited"))
    monkeypatch.setattr(postgrid, "create_letter", slow)
    service_send.run(send.pk, attempt=service_send.MAX_ATTEMPTS - 1)
    assert len(service_send.end_step(send).result["unresolved"]) == 1


@pytest.mark.parametrize("closed_as", ["mailed", "not_sent"])
def test_a_document_mailed_before_is_asked_about(client, letter_w, closed_as):
    w = letter_w
    client.force_login(w["board"])
    page = client.get(w["page"]).content.decode()
    assert "data-send-check" in page and "already sent by paper mail" not in page
    document_send.send(
        "violation_notice",
        str(w["v"].pk),
        channel=document_send.MAIL,
        mail_class=document_send.FIRST_CLASS,
        actor=w["board"],
    )
    page = client.get(w["page"]).content.decode()
    assert "already in Paper mail and not mailed yet: this makes another copy." in page
    mailing = sending._mailing()
    if closed_as == "mailed":
        papermail.record_mailed(mailing, actor=w["board"], mailed_on=timezone.localdate())
        page = client.get(w["page"]).content.decode()
        assert "already sent by paper mail: this sends it again." in page
    else:  # not sent: nothing was mailed, so nothing to ask about
        papermail.record_mailed(mailing, actor=w["board"], discard=True)
        page = client.get(w["page"]).content.decode()
        assert "sends it again" not in page and "makes another copy" not in page


def test_someone_who_may_mail_only_once_is_not_asked_to_send_again(letter_w, monkeypatch):
    """An ARC reviewer's second send is refused, so the page says who can send it."""
    w = letter_w
    doc = document_send.load("violation_notice", str(w["v"].pk), w["board"])
    monkeypatch.setattr(document_send, "_mailed_before", lambda d: "sent")
    assert document_send.offer(w["board"], doc)["can_mail"] is True
    monkeypatch.setattr(document_send, "can", lambda user, permission, *a, **k: False)
    monkeypatch.setattr(document_send, "may_send", lambda user, d: True)
    monkeypatch.setattr(document_send, "may_mail", lambda user, d: True)
    offered = document_send.offer(w["board"], doc)
    assert offered["can_mail"] is False and offered["mail_by_others"] is True


def test_a_refusal_whose_reason_is_cut_off_is_still_a_refusal(settings):
    body = mock.Mock()
    body.read.side_effect = TimeoutError("read timed out")
    error = urllib.error.HTTPError("https://texts.example", 400, "Bad", {}, body)
    with mock.patch("urllib.request.OpenerDirector.open", side_effect=error):
        result = _twilio(settings).send("+12155550123", "x")
    assert result.ok is False and result.reason == ""


def test_a_delivery_check_cut_off_is_no_error(settings):
    provider = _twilio(settings)
    cut = http.client.IncompleteRead(b"{")
    with mock.patch("urllib.request.OpenerDirector.open", side_effect=cut):
        assert provider.refusal("SM1") is None
        assert provider.check_account() is False


@pytest.mark.parametrize(
    ("state", "words"),
    [
        ({"pending": True}, "is with the mail service, or may be"),
        ({"to_check": {"left": ["x"]}}, "is with the mail service, or may be"),
        ({"none_sent": True}, "not mailed yet: this makes another copy."),
    ],
)
def test_a_letter_the_mail_service_has_is_not_called_waiting(
    client, letter_w, monkeypatch, state, words
):
    from comms import print_mail, service_send

    w = letter_w
    document_send.send(
        "violation_notice",
        str(w["v"].pk),
        channel=document_send.MAIL,
        mail_class=document_send.FIRST_CLASS,
        actor=w["board"],
    )
    for name in ("pending", "to_check"):
        monkeypatch.setattr(service_send, name, lambda m, n=name: state.get(n))
    monkeypatch.setattr(print_mail, "none_sent", lambda m: state.get("none_sent", False))
    client.force_login(w["board"])
    assert words in client.get(w["page"]).content.decode()
