"""Held messages kept and released (D178, owner 2026-12-08: "it should show
what's waiting to be sent, and give options to not send any/all/some items
waiting to be sent"; comms/mailhold_release.py).

While the pre-launch message hold is on, each held message's content is kept,
sealed (never in the clear, never for sign-in mail or phone codes). Opening
mail is a review: Send none, all or selected; the chosen ones go out
through their normal channels after the recipient is checked again; each
gets an append-only outcome and its payload is cleared; audit and the
board's summary carry counts only."""

from __future__ import annotations

import datetime
import json
import time
from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.mail import EmailMessage, EmailMultiAlternatives
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import mailhold, mailhold_release, push, sms
from comms.models import (
    HeldMessage,
    HeldOutcome,
    HeldPayload,
    HeldRelease,
    MailHold,
    PushSubscription,
)
from community.models import ContactProfile, Role
from community.tests.factories import LotFactory, make_member
from core import email as core_email
from core.append_only import AppendOnlyError
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def production(settings):
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    return settings


@pytest.fixture
def people():
    board = make_member(board=True, email="board.one@example.com")
    sysadmin = make_member(roles=[Role.SYSADMIN], email="sys.admin@example.com")
    owner = make_member(lots=[LotFactory()], email="owner.a@example.com")
    other = make_member(lots=[LotFactory()], email="owner.b@example.com")
    manager = make_member(roles=[Role.MANAGER], email="manager.m@example.com")
    return {
        "board": board,
        "sysadmin": sysadmin,
        "owner": owner,
        "other": other,
        "manager": manager,
    }


def fresh_request(user):
    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


def _fresh_client(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def _send(*to, kind="board", about=("arc_decision", 7), subject="Subject", html=None):
    with core_email.mail_kind(kind), core_email.mail_about(*about):
        message = EmailMultiAlternatives(subject, "Body text", None, list(to))
        if html:
            message.attach_alternative(html, "text/html")
        message.attach("note.txt", b"fictional attachment", "text/plain")
        return message.send()


def _decide(user, choice="none", selected=()):
    with mock.patch("comms.mailhold_release._queue") as queued:
        release = mailhold_release.decide(
            actor=user, request=fresh_request(user), choice=choice, selected=selected
        )
    return release, queued


def _decide_and_run(user, choice="all", selected=()):
    _decide(user, choice, selected)
    release = HeldRelease.objects.get()
    mail.outbox.clear()
    with mock.patch("comms.notify.mail_board") as told:
        mailhold_release.run(release.pk)
    return release, told


def _outcomes():
    return {o.held_id: (o.outcome, o.reason) for o in HeldOutcome.objects.all()}


def _consent(user, **fields):
    with system_access("test"):
        ContactProfile.objects.update_or_create(person=user.person, defaults=fields)


# --- Keeping --------------------------------------------------------------------------------


def test_a_held_email_is_kept_sealed_with_its_content(production, people):
    _send("owner.a@example.com", subject="Your ARC decision", html="<p>Body</p>")
    held = HeldMessage.objects.get()
    payload = HeldPayload.objects.unscoped("test").get(held=held)
    assert payload.kept and payload.person_id == people["owner"].person.pk
    assert payload.source == "arc_decision:7"
    # Never in the clear: neither the address nor the subject is in the row.
    raw = bytes(payload.body) + bytes(payload.summary)
    assert b"owner.a@example.com" not in raw and b"ARC decision" not in raw
    assert bytes(payload.body).startswith(b"SP1\x00")  # sealed to the worker
    content = mailhold_release.open_body(payload)
    assert content["to"] == "owner.a@example.com"
    assert content["subject"] == "Your ARC decision"
    assert content["alternatives"] == [["<p>Body</p>", "text/html"]]
    assert content["attachments"][0]["name"] == "note.txt"
    assert mailhold_release.open_summary(payload)["subject"] == "Your ARC decision"


def test_web_cannot_open_the_kept_content(production, people, settings):
    _send("owner.a@example.com")
    payload = HeldPayload.objects.unscoped("test").get()
    settings.CREDENTIALS_KEK = ""  # web holds no root key (D-KEYS)
    with pytest.raises(Exception):  # noqa: B017 - credentials.Unreadable
        mailhold_release.open_body(payload)
    assert mailhold_release.open_summary(payload)["subject"] == "Subject"


def test_one_payload_per_held_recipient(production, people):
    _send("owner.a@example.com", "owner.b@example.com", "board.one@example.com")
    assert HeldMessage.objects.count() == 2
    payloads = HeldPayload.objects.unscoped("test").all()
    assert sorted(mailhold_release.open_body(p)["to"] for p in payloads) == [
        "owner.a@example.com",
        "owner.b@example.com",
    ]


def test_sign_in_mail_is_counted_but_never_kept(production, people):
    with core_email.signin_mail():
        EmailMessage("Your sign-in code", "123456", None, ["owner.a@example.com"]).send()
    payload = HeldPayload.objects.unscoped("test").get()
    assert not payload.kept and payload.reason == "signin"
    assert bytes(payload.body) == b"" and bytes(payload.summary) == b""


def test_a_phone_code_is_never_kept(production, people):
    assert mailhold.holds_code(people["owner"])
    payload = HeldPayload.objects.unscoped("test").get()
    assert (payload.held.channel, payload.kept, payload.reason) == ("code", False, "signin")


def test_nothing_is_kept_without_the_servers_keys(production, people, settings):
    settings.CREDENTIALS_PUBLIC_KEY = ""
    settings.CREDENTIALS_KEK = ""
    _send("owner.a@example.com")
    payload = HeldPayload.objects.unscoped("test").get()
    assert not payload.kept and payload.reason == "keys"
    assert bytes(payload.body) == b""


def test_a_held_text_is_kept(production, people):
    _consent(people["owner"], sms_number="+12155550123", sms_opt_in=True)
    with mock.patch.object(sms, "provider", wraps=sms.provider):
        out = mailhold.wrap_sms(sms.SmsProvider())
        assert out.send("+12155550123", "Water off Tuesday").ok is False
    payload = HeldPayload.objects.unscoped("test").get()
    assert payload.person_id == people["owner"].person.pk
    assert mailhold_release.open_body(payload) == {
        "v": 1,
        "to": "+12155550123",
        "body": "Water off Tuesday",
        "urgent": False,
    }


def test_a_confirmation_code_text_is_never_kept(production, people):
    out = mailhold.wrap_sms(sms.SmsProvider())
    with mailhold.for_login(people["owner"]):
        out.send("+12155550199", "your code is 123456")
    payload = HeldPayload.objects.unscoped("test").get()
    assert not payload.kept and payload.reason == "signin"


def test_a_held_push_is_kept_per_login(production, people):
    ids = [people["owner"].pk, people["board"].pk]
    assert mailhold.hold_push(ids, path="/news/", title="News") == [people["board"].pk]
    payload = HeldPayload.objects.unscoped("test").get()
    assert payload.user_id == people["owner"].pk
    assert mailhold_release.open_body(payload)["path"] == "/news/"


def test_held_live_paper_keeps_its_mailing(production, people):
    with (
        mailhold.paper_context(42, category_id=None, receipt=False, double_sided=True),
        pytest.raises(mailhold.MailHoldError),
    ):
        mailhold.refuse_paper(live=True, service="postgrid")
    payload = HeldPayload.objects.unscoped("test").get()
    assert payload.source == "mailing:42"
    assert mailhold_release.open_body(payload) == {
        "v": 1,
        "mailing_id": 42,
        "category_id": None,
        "receipt": False,
        "double_sided": True,
    }


def test_print_mail_send_names_its_mailing_for_the_hold():
    import inspect

    from comms import print_mail

    assert "mailhold.paper_context(" in inspect.getsource(print_mail.send)


def test_the_hold_still_holds_while_on(production, people):
    """D178 keeps the content; it never lets anything through while on."""
    _send("owner.a@example.com")
    assert mail.outbox == []
    assert mailhold.hold_push([people["owner"].pk], path="/x/", title="t") == []
    assert MailHold.get().on is True


# --- Deciding -------------------------------------------------------------------------------


def test_send_none_discards_everything_and_clears_payloads(production, people):
    _send("owner.a@example.com")
    _send("owner.b@example.com")
    release, queued = _decide(people["board"], "none")
    queued.assert_not_called()
    assert MailHold.get().on is False
    assert release.chosen == 0 and release.discarded == 2
    assert set(_outcomes().values()) == {("discarded", "not_chosen")}
    assert HeldPayload.objects.unscoped("test").count() == 0
    assert HeldMessage.objects.count() == 2  # the count rows stay
    assert mail.outbox == []


def test_send_all_sends_each_after_the_recheck(production, people):
    _send("owner.a@example.com", subject="ARC decision")
    _send("owner.b@example.com", subject="ARC decision")
    _release, told = _decide_and_run(people["board"], "all")
    assert sorted(a for m in mail.outbox for a in m.recipients()) == [
        "owner.a@example.com",
        "owner.b@example.com",
    ]
    sent = mail.outbox[0]
    assert sent.subject == "ARC decision"
    assert any(isinstance(a, tuple) and a[0] == "note.txt" for a in sent.attachments), (
        sent.attachments
    )
    assert set(_outcomes().values()) == {("released", "")}
    assert HeldPayload.objects.unscoped("test").count() == 0
    told.assert_called_once()
    body = told.call_args.kwargs["body"]
    assert "sent: 2" in body and "owner.a@example.com" not in body


def test_send_selected_sends_only_the_ticked(production, people):
    _send("owner.a@example.com")
    _send("owner.b@example.com")
    first = HeldMessage.objects.order_by("id").first()
    release, _told = _decide_and_run(people["board"], "selected", [str(first.pk)])
    assert release.chosen == 1 and release.discarded == 1
    assert [a for m in mail.outbox for a in m.recipients()] == ["owner.a@example.com"]
    outcomes = _outcomes()
    assert outcomes[first.pk] == ("released", "")
    assert sorted(outcomes.values()) == [("discarded", "not_chosen"), ("released", "")]


def test_selected_with_nothing_ticked_is_refused(production, people):
    _send("owner.a@example.com")
    with pytest.raises(mailhold_release.ReleaseError):
        _decide(people["board"], "selected", [])
    assert MailHold.get().on is True and not HeldRelease.objects.exists()


def test_sign_in_mail_is_never_released_even_with_send_all(production, people):
    with core_email.signin_mail():
        EmailMessage("Your code", "123456", None, ["owner.a@example.com"]).send()
    release, _queued = _decide(people["board"], "all")
    assert release.chosen == 0
    assert list(_outcomes().values()) == [("discarded", "signin")]


def test_a_recipient_no_longer_current_is_skipped(production, people):
    from community.models import Ownership

    _send("owner.a@example.com")
    with system_access("test"):
        ownership = Ownership.objects.get(person=people["owner"].person)
        Ownership.objects.filter(pk=ownership.pk).update(end_date=ownership.start_date)
    _decide_and_run(people["board"], "all")
    assert mail.outbox == []
    assert list(_outcomes().values()) == [("skipped", "not_current")]


def test_a_changed_address_is_skipped(production, people):
    _send("owner.a@example.com")
    user = people["owner"]
    user.email = "owner.new@example.com"
    user.save(update_fields=["email"])
    with system_access("test"):
        person = user.person
        person.email = "owner.new@example.com"
        person.save(update_fields=["email"])
    _decide_and_run(people["board"], "all")
    assert mail.outbox == []
    assert list(_outcomes().values()) == [("skipped", "address_changed")]


def test_an_official_notice_sent_whatever_the_choice_is_released_whatever_the_choice(
    production, people
):
    """Review 2026-12-28 C7: an ARC decision goes to its applicant whatever
    their delivery choice, so the release does not ask for it either. An owner
    communication, emailed because of the choice, still needs it
    (test_fr_messages_hold_release.py)."""
    _consent(people["owner"], electronic_notice_consent=False)
    _consent(people["other"], electronic_notice_consent=True)
    _send("owner.a@example.com", kind="notice")
    _send("owner.b@example.com", kind="notice")
    _decide_and_run(people["board"], "all")
    assert sorted(a for m in mail.outbox for a in m.recipients()) == [
        "owner.a@example.com",
        "owner.b@example.com",
    ]
    assert sorted(_outcomes().values()) == [("released", ""), ("released", "")]


def test_a_text_is_released_only_with_consent_and_the_same_number(production, people):
    _consent(people["owner"], sms_number="+12155550123", sms_opt_in=True)
    out = mailhold.wrap_sms(sms.SmsProvider())
    out.send("+12155550123", "Water off Tuesday")
    _consent(people["owner"], sms_opt_in=False)
    sent = []
    with mock.patch.object(sms.SmsProvider, "send", side_effect=lambda to, body: sent.append(to)):
        _decide_and_run(people["board"], "all")
    assert sent == []
    assert list(_outcomes().values()) == [("skipped", "no_consent")]


@pytest.mark.parametrize(
    "body,choices,goes",
    [
        ("Your contact details changed.", {"sms_payments": True}, True),
        ("Your contact details changed.", {}, False),
        ("{site} urgent: water off.", {"sms_payments": True}, False),
        ("{site} urgent: water off.", {"sms_opt_in": True}, True),
    ],
    ids=["alert-payments", "alert-none", "urgent-payments", "urgent-chosen"],
)
def test_a_held_text_follows_the_switch_it_belongs_to(
    production, people, settings, body, choices, goes
):
    """SIR-004: account alerts go to anyone with texts on, urgent notices only
    to those who chose them."""
    _consent(
        people["owner"],
        sms_number="+12155550123",
        sms_verified_at=timezone.now(),
        **{"sms_opt_in": False, **choices},
    )
    out = mailhold.wrap_sms(sms.SmsProvider())
    out.send("+12155550123", body.format(site=settings.SITE_NAME))
    sent = []

    def _sent(to, body):
        sent.append(to)
        return sms.SendResult(ok=True)

    with mock.patch.object(sms.SmsProvider, "send", side_effect=_sent):
        _decide_and_run(people["board"], "all")
    assert bool(sent) is goes


def test_a_push_is_released_to_a_current_device(production, people):
    mailhold.hold_push([people["owner"].pk], path="/news/", title="News")
    PushSubscription.objects.create(
        user=people["owner"], endpoint="https://push.example.com/x", p256dh="k", auth="a"
    )
    with mock.patch.object(push, "deliver", return_value={"sent": 1}) as delivered:
        _decide_and_run(people["board"], "all")
    delivered.assert_called_once_with([people["owner"].pk], title="News", path="/news/")
    assert list(_outcomes().values()) == [("released", "")]


def test_a_push_without_a_device_now_is_skipped(production, people):
    mailhold.hold_push([people["owner"].pk], path="/news/", title="News")
    _decide_and_run(people["board"], "all")
    assert list(_outcomes().values()) == [("skipped", "no_device")]


def test_paper_is_queued_again_through_the_service(production, people):
    with (
        mailhold.paper_context(42, receipt=True, double_sided=False),
        pytest.raises(mailhold.MailHoldError),
    ):
        mailhold.refuse_paper(live=True, service="postgrid")
    _decide_and_run(people["board"], "all")
    assert list(_outcomes().values()) == [("skipped", "paper_refused")]  # no mailing 42


def test_switching_the_hold_on_again_stops_the_sending(production, people):
    _send("owner.a@example.com")
    _decide(people["board"], "all")
    mailhold.switch_on(actor=people["board"])
    release = HeldRelease.objects.get()
    mail.outbox.clear()
    mailhold_release.run(release.pk)
    assert "owner.a@example.com" not in [a for m in mail.outbox for a in m.recipients()]
    assert list(_outcomes().values()) == [("skipped", "hold_on")]


def test_a_run_twice_never_sends_twice(production, people):
    _send("owner.a@example.com")
    release, _told = _decide_and_run(people["board"], "all")
    count = len(mail.outbox)
    with mock.patch("comms.notify.mail_board"):
        mailhold_release.run(release.pk)
    assert len(mail.outbox) == count == 1
    assert AuditEvent.objects.filter(action="comms.held_mail_released").count() == 1


def test_outcomes_and_the_decision_are_append_only(production, people):
    _send("owner.a@example.com")
    release, _queued = _decide(people["board"], "none")
    outcome = HeldOutcome.objects.get()
    with pytest.raises(AppendOnlyError):
        outcome.save()
    with pytest.raises(AppendOnlyError):
        HeldOutcome.objects.all().delete()
    with pytest.raises(AppendOnlyError):
        release.save()


def test_audit_rows_carry_counts_only(production, people):
    _send("owner.a@example.com", subject="Private subject")
    _decide_and_run(people["board"], "all")
    decided = AuditEvent.objects.get(action="comms.held_mail_decided")
    assert decided.metadata == {"choice": "all", "chosen": 1, "discarded": 0}
    released = AuditEvent.objects.get(action="comms.held_mail_released")
    assert released.metadata == {"released": 1, "skipped": 0, "discarded": 0}
    for event in AuditEvent.objects.all():
        text = json.dumps(event.metadata)
        assert "owner.a" not in text and "Private subject" not in text


@pytest.mark.parametrize("who", ["sysadmin", "manager", "owner"])
def test_only_a_board_member_decides(production, people, who):
    _send("owner.a@example.com")
    with pytest.raises(PermissionDenied):
        mailhold.switch_off(actor=people[who], request=fresh_request(people[who]), choice="all")
    assert MailHold.get().on is True and not HeldOutcome.objects.exists()


def test_deciding_needs_a_fresh_check(production, people):
    _send("owner.a@example.com")
    with pytest.raises(mailhold_release.ReleaseError):
        mailhold.switch_off(actor=people["board"], request=None, choice="all")
    assert MailHold.get().on is True


# --- The review ------------------------------------------------------------------------------


def test_the_review_groups_items_and_warns(production, people):
    _send("owner.a@example.com", subject="First")
    _send("owner.a@example.com", subject="Second")
    with core_email.signin_mail():
        EmailMessage("Code", "1", None, ["owner.b@example.com"]).send()
    old = HeldMessage.objects.order_by("id").first()
    from django.utils import timezone

    HeldMessage.objects.filter(pk=old.pk).update(
        held_at=timezone.now() - timezone.timedelta(days=20)
    )
    MailHold.objects.filter(pk=1).update(since=timezone.now() - timezone.timedelta(days=30))
    review = mailhold_release.review()
    assert review["signin"] == 1 and review["sendable"] == 2
    (group,) = review["groups"]
    first = next(i for i in group.items if i.id == old.pk)
    assert first.name == people["owner"].person.display_name and "owner" in first.role
    assert first.subject == "First"
    assert any("days ago" in w for w in first.warnings)
    assert any("later message" in w for w in first.warnings)


def test_the_review_page_by_role(client, production, people):
    _send("owner.a@example.com", subject="Visible subject")
    _fresh_client(client, people["board"])
    page = client.get(reverse("mail_hold_open")).content.decode()
    assert "Visible subject" in page and 'data-testid="held-item"' in page
    for who in ("sysadmin", "manager", "owner"):
        _fresh_client(client, people[who])
        assert client.get(reverse("mail_hold_open")).status_code == 403
        assert client.post(reverse("mail_hold_open"), {"choice": "all"}).status_code == 403


def test_the_pages_send_selected_end_to_end(
    client, production, people, django_capture_on_commit_callbacks
):
    _send("owner.a@example.com")
    _send("owner.b@example.com")
    first = HeldMessage.objects.order_by("id").first()
    _fresh_client(client, people["board"])
    shown = mailhold_release.review()["shown"]
    confirm = client.post(
        reverse("mail_hold_open"), {"choice": "selected", "held": [first.pk], "shown": shown}
    )
    assert "1 held message will be sent" in confirm.content.decode()
    with (
        mock.patch("comms.mailhold_release._queue") as queued,
        django_capture_on_commit_callbacks(execute=True),
    ):
        done = client.post(
            reverse("mail_hold_open"),
            {"choice": "selected", "held": [first.pk], "step": "confirm", "shown": shown},
        )
    assert done.status_code == 302
    queued.assert_called_once()
    release = HeldRelease.objects.get()
    assert release.chosen_ids == [first.pk]


def test_select_all_in_a_group_works_without_javascript(client, production, people):
    _send("owner.a@example.com")
    _send("owner.b@example.com")
    _fresh_client(client, people["board"])
    review = mailhold_release.review()
    key = review["groups"][0].key
    confirm = client.post(
        reverse("mail_hold_open"),
        {"choice": "selected", "group": key, "shown": review["shown"]},
    )
    assert "2 held messages will be sent" in confirm.content.decode()


def test_the_sending_panel_shows_counts_by_role(client, production, people):
    _send("owner.a@example.com")
    _decide_and_run(people["board"], "all")
    for who in ("board", "manager", "sysadmin"):
        client.force_login(people[who])
        page = client.get(reverse("mail_hold_release_status")).content.decode()
        assert "1 sent" in page and "owner.a" not in page
    client.force_login(people["owner"])
    assert client.get(reverse("mail_hold_release_status")).status_code == 403


# --- Review 0.85.0 finding 4: the decision is about what the review showed -------------------


def test_the_review_page_posts_back_the_messages_it_showed(client, production, people):
    _send("owner.a@example.com")
    _send("owner.b@example.com")
    ids = sorted(HeldMessage.objects.values_list("pk", flat=True))
    _fresh_client(client, people["board"])
    page = client.get(reverse("mail_hold_open")).content.decode()
    assert f'name="shown" value="{mailhold_release.shown_value(ids)}"' in page
    confirm = client.post(
        reverse("mail_hold_open"), {"choice": "all", "shown": mailhold_release.shown_value(ids)}
    ).content.decode()
    assert f'name="shown" value="{mailhold_release.shown_value(ids)}"' in confirm


def test_the_page_says_mail_for_people_not_on_the_register_can_only_be_skipped(
    client, production, people
):
    _fresh_client(client, people["board"])
    page = client.get(reverse("mail_hold_open")).content.decode()
    assert 'data-testid="mail-hold-not-on-register"' in page
    assert "aren't on the register" in page and "skipped" in page


@pytest.mark.parametrize("step", ["", "confirm"])
@pytest.mark.parametrize("choice", ["none", "all"])
def test_a_message_held_after_the_review_means_reviewing_again(
    client, production, people, step, choice
):
    _send("owner.a@example.com")
    shown = mailhold_release.review()["shown"]
    _fresh_client(client, people["board"])
    _send("owner.b@example.com")  # held while the board member reads the page
    data = {"choice": choice, "shown": shown}
    if step:
        data["step"] = step
    with mock.patch("comms.mailhold_release._queue") as queued:
        response = client.post(reverse("mail_hold_open"), data, follow=True)
    assert "More messages arrived: review again." in response.content.decode()
    assert MailHold.get().on is True
    assert not HeldRelease.objects.exists() and not HeldOutcome.objects.exists()
    assert HeldPayload.objects.unscoped("test").count() == 2
    queued.assert_not_called()
    assert not AuditEvent.objects.filter(action="comms.held_mail_decided").exists()


def test_a_post_without_the_list_is_refused_while_messages_wait(client, production, people):
    _send("owner.a@example.com")
    _fresh_client(client, people["board"])
    response = client.post(
        reverse("mail_hold_open"), {"choice": "all", "step": "confirm"}, follow=True
    )
    assert "More messages arrived: review again." in response.content.decode()
    assert MailHold.get().on is True and not HeldRelease.objects.exists()


def test_decide_refuses_a_changed_waiting_set_and_writes_nothing(production, people):
    _send("owner.a@example.com")
    shown = [m.pk for m in HeldMessage.objects.all()]
    _send("owner.b@example.com")
    with pytest.raises(mailhold_release.ReleaseError, match="More messages arrived"):
        _decide_with(people["board"], "all", shown=shown)
    assert MailHold.get().on is True and not HeldRelease.objects.exists()
    assert not AuditEvent.objects.filter(action="comms.held_mail_decided").exists()
    # A tampered list (an id that never waited) reads as a changed one too.
    every = list(HeldMessage.objects.values_list("pk", flat=True))
    with pytest.raises(mailhold_release.ReleaseError, match="More messages arrived"):
        _decide_with(people["board"], "none", shown=[*every, 999999])


def test_send_all_sends_exactly_the_messages_shown(production, people):
    _send("owner.a@example.com")
    _send("owner.b@example.com")
    shown = sorted(HeldMessage.objects.values_list("pk", flat=True))
    release, queued = _decide_with(people["board"], "all", shown=shown)
    assert release.chosen_ids == shown
    assert queued.call_count == 0  # queued once the decision commits
    event = AuditEvent.objects.get(action="comms.held_mail_decided")
    assert event.actor_id == people["board"].pk and event.metadata["chosen"] == 2


def _decide_with(user, choice, *, shown, selected=()):
    with mock.patch("comms.mailhold_release._queue") as queued:
        release = mailhold_release.decide(
            actor=user,
            request=fresh_request(user),
            choice=choice,
            selected=selected,
            shown=shown,
        )
    return release, queued


# --- Expiry (review 0.85.0 L3, owner 2026-12-08: about 60 days) -------------------------------


def _age(held_id: int, days: int) -> None:
    from django.utils import timezone

    when = timezone.now() - timezone.timedelta(days=days)
    MailHold.objects.filter(pk=1).update(since=when - timezone.timedelta(days=1))
    HeldMessage.objects.filter(pk=held_id).update(held_at=when)


def _two_held(old_days=61, young_days=59):
    _send("owner.a@example.com", subject="Private old subject")
    _send("owner.b@example.com", subject="Private young subject")
    old, young = HeldMessage.objects.order_by("id")
    _age(young.pk, young_days)
    _age(old.pk, old_days)
    return old, young


def test_the_limit_is_sixty_days():
    assert mailhold_release.EXPIRE_DAYS == 60


def test_a_message_held_over_sixty_days_expires_and_a_younger_one_is_kept(production, people):
    old, young = _two_held()
    assert mailhold_release.expire_old() == 1
    outcome = HeldOutcome.objects.get(held=old)
    assert (outcome.outcome, outcome.reason) == ("expired", "age")
    assert outcome.release_id is None and outcome.decided_by_id is None
    assert not HeldPayload.objects.unscoped("test").filter(held=old).exists()  # the content is gone
    assert HeldPayload.objects.unscoped("test").filter(held=young).exists()
    assert not HeldOutcome.objects.filter(held=young).exists()
    assert HeldMessage.objects.count() == 2  # the count rows stay
    assert MailHold.get().on is True  # the hold itself is untouched
    event = AuditEvent.objects.get(action="comms.held_mail_expired")
    assert event.metadata == {"expired": 1, "days": 60} and event.actor_id is None


def test_expiry_runs_from_the_maintenance_job(production, people):
    from comms import tasks

    _two_held()
    with mock.patch.object(mailhold_release, "resume_stalled", return_value=0):
        assert tasks.resume_held_mail(timestamp=0) == 1
    assert HeldOutcome.objects.filter(outcome="expired").count() == 1


def test_expiry_is_idempotent(production, people):
    _two_held()
    assert mailhold_release.expire_old() == 1
    assert mailhold_release.expire_old() == 0
    assert HeldOutcome.objects.filter(outcome="expired").count() == 1
    assert AuditEvent.objects.filter(action="comms.held_mail_expired").count() == 1


def test_nothing_to_expire_writes_nothing(production, people):
    _send("owner.a@example.com")
    assert mailhold_release.expire_old() == 0
    assert not HeldOutcome.objects.exists()
    assert not AuditEvent.objects.filter(action="comms.held_mail_expired").exists()


def test_opening_mail_after_expiry_never_sends_the_expired_one(production, people):
    old, young = _two_held()
    mailhold_release.expire_old()
    review = mailhold_release.review()
    assert review["ids"] == [young.pk]
    release, _told = _decide_and_run(people["board"], "all")
    assert release.chosen_ids == [young.pk]
    assert [m.to for m in mail.outbox] == [["owner.b@example.com"]]
    assert _outcomes()[old.pk] == ("expired", "age")
    assert _outcomes()[young.pk] == ("released", "")


def test_expiry_leaves_messages_the_worker_is_sending(production, people):
    old, _young = _two_held(old_days=61, young_days=61)
    with mock.patch("comms.mailhold_release._queue"):
        mailhold_release.decide(
            actor=people["board"],
            request=fresh_request(people["board"]),
            choice="selected",
            selected=[old.pk],
        )
    assert mailhold_release.expire_old() == 0  # the other one was discarded by the decision
    release = HeldRelease.objects.get()
    mail.outbox.clear()
    with mock.patch("comms.notify.mail_board"):
        mailhold_release.run(release.pk)
    assert _outcomes()[old.pk] == ("released", "")
    assert mailhold_release.progress(release)["finished"]


def test_expiry_waits_for_the_hold_row_lock(production, people):
    """The same lock as a board member's decision: expiry under it sees
    the decision's outcomes, never a half-made one."""
    from comms.models import MailHold as Row

    _two_held()
    calls = []
    real = Row.objects.select_for_update

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return real(*args, **kwargs)

    with mock.patch.object(Row.objects, "select_for_update", side_effect=spy):
        mailhold_release.expire_old()
    assert calls, "expiry takes the MailHold row lock decide takes"


def test_expired_outcomes_are_append_only(production, people):
    old, _young = _two_held()
    mailhold_release.expire_old()
    outcome = HeldOutcome.objects.get(held=old)
    with pytest.raises(AppendOnlyError):
        outcome.save()
    with pytest.raises(AppendOnlyError):
        HeldOutcome.objects.filter(pk=outcome.pk).delete()
    from django.db import connection, transaction
    from django.db.utils import DatabaseError

    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
        cur.execute("UPDATE comms_heldoutcome SET outcome = 'released' WHERE id = %s", [outcome.pk])


def test_expiry_audit_and_logs_carry_no_personal_data(production, people, caplog):
    _two_held()
    with caplog.at_level("INFO"):
        mailhold_release.expire_old()
    event = AuditEvent.objects.get(action="comms.held_mail_expired")
    text = json.dumps(event.metadata) + caplog.text
    for secret in ("owner.a", "owner.b", "Private old subject", "Private young subject"):
        assert secret not in text
    assert set(event.metadata) == {"expired", "days"}


def test_the_review_page_shows_the_oldest_age_and_the_limit(client, production, people):
    _two_held(old_days=40, young_days=3)
    review = mailhold_release.review()
    assert review["oldest_days"] == 40 and review["expire_days"] == 60
    _fresh_client(client, people["board"])
    page = client.get(reverse("mail_hold_open")).content.decode()
    assert 'data-testid="mail-hold-oldest"' in page and "held 40 days ago" in page
    assert "over 60 days old are discarded automatically" in page
    settings_page = client.get(reverse("mail_hold")).content.decode()
    assert "over 60 days is discarded automatically" in settings_page


def test_the_review_with_nothing_waiting_shows_no_age(client, production, people):
    assert mailhold_release.review()["oldest_days"] is None


# --- A home sold while its letter was held (Aikido #18, owner 2026-12-16) -------------------


def _sold_mailing(kind, *, same_day=False):
    from comms.models import Mailing
    from community import services as community
    from community.models import Ownership
    from community.tests.factories import LotFactory, PersonFactory, days_ago
    from core.policy import SYSTEM

    sold, kept = LotFactory(), LotFactory()
    seller, stays = PersonFactory(), PersonFactory()
    community.record_ownership(person=seller, lot=sold, start_date=days_ago(400), actor=SYSTEM)
    community.record_ownership(person=stays, lot=kept, start_date=days_ago(400), actor=SYSTEM)
    with system_access("t"):
        mailing = Mailing.objects.create(
            kind=kind,
            subject="Notice",
            body="b",
            audience="paper",
            groups=[
                {"lot": sold.pk, "people": [seller.pk]},
                {"lot": kept.pk, "people": [stays.pk]},
            ],
            homes_count=2,
            letters_count=2,
            letter_date=days_ago(0 if same_day else 3),
            created_at=timezone.now() - datetime.timedelta(minutes=1 if same_day else 3 * 24 * 60),
        )
        sale = days_ago(0 if same_day else 1)
        Ownership.objects.filter(person=seller, lot=sold).update(end_date=sale)
    buyer = PersonFactory()
    community.record_ownership(person=buyer, lot=sold, start_date=sale, actor=SYSTEM)
    return mailing, sold, kept, seller, stays, buyer


def test_a_held_notice_made_before_a_same_day_sale_goes_to_the_buyer(people):
    """0.118 Aikido PR comment: a sale recorded later on the day the notice
    was made still counts as a sale during the hold."""
    from comms import mailhold_release

    mailing, sold, _kept, _seller, _stays, buyer = _sold_mailing("meeting", same_day=True)
    out = mailhold_release._for_owners_now(mailing, actor=make_member(board=True))
    assert out.pk != mailing.pk
    assert {"lot": sold.pk, "people": [buyer.pk]} in out.groups


def test_a_held_notice_for_a_sold_home_goes_to_its_owners_now(people):
    from comms import mailhold_release

    mailing, sold, kept, _seller, stays, buyer = _sold_mailing("meeting")
    board = make_member(board=True)
    out = mailhold_release._for_owners_now(mailing, actor=board)
    assert out.pk != mailing.pk
    assert out.groups == [
        {"lot": sold.pk, "people": [buyer.pk]},
        {"lot": kept.pk, "people": [stays.pk]},
    ]
    assert AuditEvent.objects.filter(action="mailing.owners_changed_on_release").exists()


def test_a_held_statement_for_a_sold_home_is_left_out(people):
    from comms import mailhold_release

    mailing, _sold, kept, _seller, stays, _buyer = _sold_mailing("statement")
    out = mailhold_release._for_owners_now(mailing, actor=make_member(board=True))
    assert out.groups == [{"lot": kept.pk, "people": [stays.pk]}]
    assert out.letters_count == 1 and out.homes_count == 1


def test_a_held_letter_to_a_former_owner_is_released_as_made(people):
    """0.118 review BUG-001/EXP-003: a letter made for someone who no longer
    owned the home then (a former owner's collection letter, a forwarding
    address) is not a sale during the hold."""
    from comms import mailhold_release
    from comms.models import Mailing

    mailing, sold, _kept, seller, _stays, _buyer = _sold_mailing("letter")
    with system_access("t"):
        later = Mailing.objects.create(
            **{
                f.name: getattr(mailing, f.name)
                for f in Mailing._meta.concrete_fields
                if f.name not in ("id", "groups", "created_at")
            },
            groups=[{"lot": sold.pk, "people": [seller.pk], "address": "9 Forwarding Rd"}],
        )
    assert mailhold_release._for_owners_now(later, actor=None) == later


def test_a_held_combined_mailing_for_a_sold_home_is_not_remade(people):
    from comms import mailhold_release

    mailing, *_ = _sold_mailing("combined")
    assert mailhold_release._for_owners_now(mailing, actor=None) is None


def test_a_held_mailing_with_the_same_owners_is_released_as_it_is(people):
    from comms import mailhold_release
    from comms.models import Mailing

    mailing, *_ = _sold_mailing("meeting")
    with system_access("t"):
        whole = Mailing.objects.create(
            **{
                f.name: getattr(mailing, f.name)
                for f in Mailing._meta.concrete_fields
                if f.name not in ("id", "groups")
            },
            groups=[mailing.groups[1]],
        )
    assert mailhold_release._for_owners_now(whole, actor=None) == whole


def test_a_held_reminder_of_something_decided_is_not_sent(production, people, monkeypatch):
    """D-STILL-NEEDED: "check whether the reminder is needed", also when the hold opens."""
    from arc import signoffs

    monkeypatch.setattr(signoffs, "reminder_needed", lambda args, user=None: args != ["7"])
    _send("owner.a@example.com", about=("arc_signoff", 7), subject="Please review")
    _send("owner.b@example.com", about=("arc_signoff", 8), subject="Please review")
    _decide_and_run(people["board"], "all")
    assert [a for m in mail.outbox for a in m.recipients()] == ["owner.b@example.com"]
    assert set(_outcomes().values()) == {("skipped", "not_needed"), ("released", "")}


def test_a_held_reminder_is_asked_about_its_own_reader(production, people, monkeypatch):
    """Whoever voted meanwhile is not told their vote is needed; the others are."""
    from arc import review_emails

    voted = people["owner"]
    monkeypatch.setattr(review_emails, "reminder_needed", lambda args, user=None: user != voted)
    _send("owner.a@example.com", about=("arc_review_due", "7.1.3"), subject="Your vote")
    _send("owner.b@example.com", about=("arc_review_due", "7.1.3"), subject="Your vote")
    _decide_and_run(people["board"], "all")
    assert [a for m in mail.outbox for a in m.recipients()] == ["owner.b@example.com"]


def test_a_held_push_reminder_of_something_done_is_skipped(production, people):
    from core import reminders

    gone = reminders.ref("event", 999999)
    mailhold.hold_push([people["owner"].pk], path="/news/", title="Tomorrow", reminder=gone)
    with mock.patch.object(push, "deliver") as delivered:
        _decide_and_run(people["board"], "all")
    delivered.assert_not_called()
    assert list(_outcomes().values()) == [("skipped", "not_needed")]
