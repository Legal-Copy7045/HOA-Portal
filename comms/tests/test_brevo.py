"""Brevo as the email relay (0.87.0), at parity with SMTP2Go: sending over its
HTTP API with the ``api-key`` header, every failure as a short code with
plain words, the key and addresses never logged, only api.brevo.com and no
redirects, the inline logo by its absolute address, the pull of delivery
reports (cursor, paging, deduplication), forged reports refused, the health
check, System status, the set-up wizard and a switch of provider that keeps
reading the previous provider's reports. A fake Brevo replaces the transport:
nothing reaches the network."""

from __future__ import annotations

import datetime
import html
import json
import logging
import urllib.parse

import pytest
from django.core import mail
from django.core.mail import EmailMultiAlternatives, send_mail
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from comms import bounces, brevo, delivery, email_api, smtp2go
from comms.models import EmailBounce, EmailDelivery, EmailProviderState, OutgoingEmail
from community import branding
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import email as portal_email
from core import features, health
from core.logging import JsonFormatter
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

KEY = "xkeysib-" + "TESTONLY0123456789abcdef-notreal"  # nosec B105 - fictional test value
SMTP2GO_KEY = "api-TESTONLY0123456789ABCDEFnotreal"  # nosec B105 - fictional test value
OWNER_EMAIL = "brevo-owner@example.com"


class FakeBrevo:
    """Answers like Brevo's v3 API. ``events`` is the transactional event log."""

    def __init__(self):
        self.calls: list[dict] = []
        self.events: list[dict] = []
        self.status: dict[str, tuple[int, dict]] = {}
        self.next_id = 0

    def __call__(self, url, data, headers, timeout, method="POST"):
        path, _, query = url.split("/v3/", 1)[1].partition("?")
        params = dict(urllib.parse.parse_qsl(query))
        body = json.loads(data) if data else None
        self.calls.append(
            {"url": url, "path": path, "method": method, "body": body, "params": params,
             "headers": headers, "timeout": timeout}
        )  # fmt: skip
        if path in self.status:
            status, answer = self.status[path]
            return status, json.dumps(answer).encode()
        if path == "smtp/email" and method == "POST":
            self.next_id += 1
            return 201, json.dumps(
                {"messageId": f"<20261208.{self.next_id:06d}@smtp-relay.mailin.fr>"}
            ).encode()
        if path == "smtp/statistics/events" and method == "GET":
            offset, limit = int(params.get("offset") or 0), int(params.get("limit") or 2500)
            return 200, json.dumps({"events": self.events[offset : offset + limit]}).encode()
        if path == "account" and method == "GET":
            return 200, json.dumps({"email": "someone@example.org", "plan": []}).encode()
        return 404, b'{"code": "document_not_found", "message": "not found"}'

    def sent(self):
        return [c for c in self.calls if c["path"] == "smtp/email"]

    def reads(self):
        return [c for c in self.calls if c["path"] == "smtp/statistics/events"]


@pytest.fixture
def fake(settings, monkeypatch):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_PROVIDER = "brevo"
    settings.BREVO_API_KEY = KEY
    settings.SMTP2GO_API_KEY = ""
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.BOUNCE_RETURN_PATH = "bounces@example.org"  # ignored with Brevo
    fake = FakeBrevo()
    monkeypatch.setattr(brevo, "transport", fake)
    monkeypatch.setattr(smtp2go, "transport", _no_network)
    mail.outbox = []
    return fake


def _no_network(*args, **kwargs):  # pragma: no cover - fails the test if reached
    raise AssertionError("SMTP2Go must not be called")


def _mid(n: int) -> str:
    return f"<20261208.{n:06d}@smtp-relay.mailin.fr>"


def _event(n, event, recipient, minutes=1, **extra):
    at = timezone.now() - datetime.timedelta(minutes=minutes)
    return {"messageId": _mid(n), "event": event, "email": recipient, "date": at.isoformat(),
            **extra}  # fmt: skip


# --- Sending -------------------------------------------------------------------------------


def test_send_goes_to_brevo_with_the_key_header_and_is_recorded(fake):
    with portal_email.mail_kind("notice"), portal_email.mail_about("meeting_notice", 7):
        assert send_mail("Hello", "Body text", "HOA <portal@example.org>", [OWNER_EMAIL]) == 1
    (call,) = fake.sent()
    assert call["url"] == "https://api.brevo.com/v3/smtp/email" and call["method"] == "POST"
    assert call["headers"]["api-key"] == KEY and call["timeout"] == 15
    body = call["body"]
    assert body["to"] == [{"email": OWNER_EMAIL}] and body["subject"] == "Hello"
    assert body["textContent"] == "Body text"
    assert body["sender"] == {"email": "portal@example.org", "name": "HOA"}
    assert bounces.read_ref(body["headers"]["X-Portal-Ref"]) is not None
    assert "X-Portal-Kind" not in body["headers"] and "From" not in body["headers"]
    assert body["tags"] == ["portal", "notice"]
    with system_access("test"):
        row = OutgoingEmail.objects.get()
    assert row.provider == "brevo"
    assert row.provider_message_id == "20261208.000001@smtp-relay.mailin.fr"  # no <>
    assert row.about == "meeting_notice:7" and row.mail_kind == "notice"
    assert row.address_hash == bounces.address_hash(OWNER_EMAIL)
    state = EmailProviderState.get()
    assert state.last_send_at is not None and state.last_send_provider == "brevo"


def test_html_alternative_attachments_reply_to_cc_and_bcc(fake):
    msg = EmailMultiAlternatives(
        "S",
        "plain",
        None,
        [OWNER_EMAIL],
        cc=["cc@example.com"],
        bcc=["bcc@example.com"],
        reply_to=["board+abc123@example.org"],
    )
    msg.attach_alternative("<p>html</p>", "text/html")
    msg.attach("letter.pdf", b"%PDF-1.4 test", "application/pdf")
    msg.send()
    body = fake.sent()[0]["body"]
    assert body["htmlContent"].startswith("<p>html</p>") and body["textContent"] == "plain"
    assert body["attachment"] == [{"name": "letter.pdf", "content": "JVBERi0xLjQgdGVzdA=="}]
    # The per-recipient board+<code>@ reply address (D171) is Brevo's replyTo.
    assert body["replyTo"] == {"email": "board+abc123@example.org"}
    assert body["cc"] == [{"email": "cc@example.com"}]
    assert body["bcc"] == [{"email": "bcc@example.com"}]
    assert "Reply-To" not in body.get("headers", {})


def test_the_inline_logo_goes_by_its_absolute_address(fake):
    """Brevo's attachments carry no Content-ID: the HTML names the portal's
    own copy of the logo instead, and no inline part is sent."""
    assert branding.email_logo() is not None
    send_mail("S", "B", None, [OWNER_EMAIL])
    body = fake.sent()[0]["body"]
    assert "cid:" not in body["htmlContent"]
    assert branding.email_logo()["url"].replace("&", "&amp;") in body["htmlContent"]
    assert "attachment" not in body


def test_no_verp_sender_with_brevo(fake):
    send_mail("S", "B", "portal@example.org", [OWNER_EMAIL])
    assert fake.sent()[0]["body"]["sender"] == {"email": "portal@example.org"}


FAILURES = [
    (400, {"code": "invalid_parameter", "message": "sender is invalid / inactive"}, "sender"),
    (400, {"code": "invalid_parameter", "message": "something else"}, "rejected"),
    (401, {"code": "unauthorized", "message": "Key not found"}, "auth"),
    (
        401,
        {
            "code": "unauthorized",
            "message": "We have detected you are using an unrecognised IP address 192.0.2.1",
        },
        "ip_blocked",
    ),
    (402, {"code": "not_enough_credits", "message": "not enough credits"}, "credits"),
    (403, {"code": "permission_denied", "message": "denied"}, "auth"),
    (413, {}, "too_large"),
    (429, {"code": "too_many_requests"}, "rate_limited"),
    (500, {}, "server"),
    (503, {}, "server"),
]


@pytest.mark.parametrize(("status", "answer", "code"), FAILURES)
def test_every_refused_send_is_a_friendly_error_with_plain_words(fake, status, answer, code):
    fake.status["smtp/email"] = (status, answer)
    with pytest.raises(portal_email.EmailUnavailable) as raised:
        send_mail("S", "B", None, [OWNER_EMAIL])
    assert EmailProviderState.get().last_send_failure == code
    ok, detail = health._email()
    assert not ok and brevo.FAILURE_WORDS[code] in detail
    words = portal_email.send_failure_words(raised.value.__cause__)
    assert words == f"Brevo: {brevo.FAILURE_WORDS[code]}"
    assert OWNER_EMAIL not in words
    with system_access("test"):
        assert not OutgoingEmail.objects.exists()


@pytest.mark.parametrize("code", ["rate_limited", "server", "network"])
def test_rate_limits_and_outages_are_retried_like_smtp2go(code):
    """The same retry rules as SMTP2Go: these codes are transient (the worker's
    EMAIL_RETRY tries again on EmailUnavailable), the others are not."""
    assert brevo.BrevoError(code).transient and smtp2go.Smtp2goError(code).transient
    assert not brevo.BrevoError("auth").transient


def test_network_failure_and_an_unreadable_answer(fake, monkeypatch):
    def down(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(brevo, "transport", down)
    with pytest.raises(brevo.BrevoError) as raised:
        brevo.check_key()
    assert raised.value.code == "network"
    monkeypatch.setattr(brevo, "transport", lambda *a, **k: (200, b"<html>not json"))
    with pytest.raises(brevo.BrevoError) as raised:
        brevo.check_key()
    assert raised.value.code == "protocol"


def test_too_large_attachments_are_refused_before_any_call(fake, monkeypatch):
    monkeypatch.setattr(brevo, "MAX_ATTACHMENTS_BYTES", 10)
    msg = EmailMultiAlternatives("S", "plain", None, [OWNER_EMAIL])
    msg.attach("big.pdf", b"x" * 20, "application/pdf")
    with pytest.raises(portal_email.EmailUnavailable):
        msg.send()
    assert fake.sent() == []
    assert EmailProviderState.get().last_send_failure == "too_large"


def test_the_key_bodies_and_addresses_are_never_logged(fake, caplog):
    caplog.set_level(logging.DEBUG)
    send_mail("Secret subject", "Secret body", None, [OWNER_EMAIL])
    fake.status["smtp/email"] = (401, {"code": "unauthorized", "message": OWNER_EMAIL})
    with pytest.raises(portal_email.EmailUnavailable):
        send_mail("Secret subject", "Secret body", None, [OWNER_EMAIL])
    fake.status.clear()
    fake.events = [_event(1, "hardBounces", OWNER_EMAIL)]
    delivery.pull()
    text = "\n".join(JsonFormatter().format(r) for r in caplog.records)
    assert caplog.records
    for secret in (KEY, OWNER_EMAIL, "Secret subject", "Secret body"):
        assert secret not in text
    assert KEY not in repr(brevo.config()) and KEY not in str(brevo.BrevoError("auth", 401))


def test_only_api_brevo_com_https_and_no_redirects(fake, settings):
    assert brevo._allowed("https://api.brevo.com/v3/smtp/email")
    for url in (
        "http://api.brevo.com/v3/smtp/email",
        "https://evil.example.org/v3/smtp/email",
        "https://api.brevo.com.evil.example.org/v3/smtp/email",
        "https://api.brevo.com:8443/v3/smtp/email",
        "https://user@api.brevo.com/v3/smtp/email",
        "https://api.brevo.com/v2/smtp/email",
        "https://api.sendinblue.com/v3/smtp/email",
    ):
        assert not brevo._allowed(url), url
    handler = brevo._NoRedirect()
    import urllib.error
    import urllib.request

    req = urllib.request.Request("https://api.brevo.com/v3/account")
    with pytest.raises(urllib.error.HTTPError, match="redirect refused"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example.org/")


def test_no_key_a_bad_key_or_an_smtp_key_is_not_configured(fake, settings):
    settings.BREVO_API_KEY = ""
    assert brevo.config().code == "not_configured"
    settings.BREVO_API_KEY = "xsmtpsib-" + "TESTONLY0123456789abcdef-notreal"
    assert brevo.config().code == "smtp_key"
    settings.BREVO_API_KEY = "not-a-key"
    assert brevo.config().code == "bad_key"
    with pytest.raises(portal_email.EmailUnavailable):
        send_mail("S", "B", None, [OWNER_EMAIL])
    assert fake.calls == []


def test_check_key_is_harmless_and_the_command_works(fake, capsys):
    assert brevo.check_key() == {"ok": True}
    (call,) = fake.calls
    assert call["method"] == "GET" and call["url"] == "https://api.brevo.com/v3/account"
    assert call["body"] is None
    call_command("check_brevo")
    assert "accepted the key" in capsys.readouterr().out
    assert not fake.sent()
    fake.status["account"] = (401, {"code": "unauthorized", "message": "Key not found"})
    with pytest.raises(CommandError, match="refused the API key"):
        call_command("check_brevo")


def test_the_keys_page_test_uses_the_harmless_call(fake):
    from core import credential_checks

    result = credential_checks.TESTERS["brevo"]()
    assert result.ok and "no email was sent" in result.words
    fake.status["account"] = (401, {"code": "unauthorized"})
    result = credential_checks.TESTERS["brevo"]()
    assert not result.ok and result.code == "auth"
    assert not fake.sent()


# --- Reading delivery reports ---------------------------------------------------------


def _cursor_an_hour_ago():
    """The next read covers the last hour (a first read starts 24 hours back
    and reads six hours at a time)."""
    state = EmailProviderState.get()
    state.brevo_cursor_at = timezone.now() - datetime.timedelta(hours=1)
    state.save()


@pytest.fixture
def owner(fake):
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    _cursor_an_hour_ago()
    return make_member(lots=[LotFactory()], email=OWNER_EMAIL)


def _send(fake, kind="notice") -> int:
    with portal_email.mail_kind(kind):
        send_mail("S", "B", None, [OWNER_EMAIL])
    return fake.next_id


@pytest.mark.parametrize(
    ("raw", "kind", "status"),
    [
        ({"event": "delivered"}, "delivered", ""),
        ({"event": "hardBounces", "reason": "550 5.1.1 no such user"}, "hard", "5.1.1"),
        ({"event": "hardBounce"}, "hard", "5.0.0"),
        ({"event": "softBounces", "reason": "452 mailbox full"}, "soft", "4.0.0"),
        ({"event": "softBounce"}, "soft", "4.0.0"),
        ({"event": "bounces", "reason": "550 rejected"}, "hard", "5.0.0"),
        ({"event": "blocked"}, "hard", "5.0.0"),
        ({"event": "invalid"}, "hard", "5.0.0"),
        ({"event": "spam"}, "spam", ""),
        ({"event": "unsubscribed"}, "unsub", ""),
        ({"event": "opened"}, None, ""),
        ({"event": "clicks"}, None, ""),
        ({"event": "requests"}, None, ""),
        ({"event": "deferred"}, None, ""),
        ({"event": "error"}, None, ""),
        ({"event": "loadedByProxy"}, None, ""),
    ],
)
def test_event_names_are_normalized(raw, kind, status):
    event = brevo.normalize_event({"messageId": "<abc.1@x>", "email": "x@example.com", **raw})
    if kind is None:
        assert event is None
    else:
        assert event.kind == kind and event.status == status and event.email_id == "abc.1@x"
        assert "x@example.com" not in repr(event)


def test_malformed_events_are_ignored():
    assert brevo.normalize_event("nonsense") is None
    assert brevo.normalize_event({"event": "delivered", "email": "x@example.com"}) is None
    assert brevo.normalize_event({"event": "delivered", "messageId": "<bad id>"}) is None


def test_pull_reads_days_pages_by_offset_keeps_the_window_and_is_idempotent(
    fake, owner, monkeypatch
):
    monkeypatch.setattr(brevo, "EVENTS_LIMIT", 2)
    n = _send(fake)
    state = EmailProviderState.get()
    state.brevo_cursor_at = None  # a first read: 24 hours back, six hours at a time
    state.save()
    fake.events = [
        _event(n, "delivered", OWNER_EMAIL, minutes=60 * 21),
        _event(n, "opened", OWNER_EMAIL, minutes=60 * 21 - 1),
        _event(n, "hardBounces", OWNER_EMAIL, minutes=60 * 20, reason="550 5.1.1"),
        _event(n, "softBounces", OWNER_EMAIL, minutes=60 * 30),  # before the window
        _event(n, "softBounces", OWNER_EMAIL, minutes=5),  # after it: the next reads
    ]
    now = timezone.now()
    result = delivery.pull(now=now)
    assert result["state"] == "ok" and result["stored"] == 2 and result["pages"] == 3
    reads = fake.reads()
    first = reads[0]["params"]
    assert reads[0]["method"] == "GET" and reads[0]["body"] is None
    start, end = now - datetime.timedelta(hours=24), now - datetime.timedelta(hours=18)
    assert first["startDate"] == (start - datetime.timedelta(days=1)).date().isoformat()
    assert first["endDate"] == (end + datetime.timedelta(days=1)).date().isoformat()
    assert first["sort"] == "asc" and first["limit"] == str(brevo.EVENTS_LIMIT)
    assert [r["params"]["offset"] for r in reads] == ["0", "2", "4"]
    state = EmailProviderState.get()
    assert state.brevo_cursor_at == end and state.cursor_at is None
    assert state.last_pull_success_at == now
    with system_access("test"):
        counts = (EmailDelivery.objects.count(), EmailBounce.objects.count())
    assert counts == (2, 1)
    # The same window again (the overlap re-reads it): nothing changes.
    state.brevo_cursor_at = None
    state.save()
    again = delivery.pull(now=now)
    assert again["stored"] == 0 and again["bounces"] == 0
    with system_access("test"):
        assert (EmailDelivery.objects.count(), EmailBounce.objects.count()) == counts


def test_a_hard_bounce_marks_the_address_and_asks_for_a_paper_copy(fake, owner):
    n = _send(fake, kind="notice")
    fake.events = [_event(n, "hardBounces", OWNER_EMAIL, reason="550 5.1.1 unknown")]
    delivery.pull()
    assert [r["address"] for r in bounces.bouncing(owner.person)] == [OWNER_EMAIL]
    assert bounces.paper_copies_needed()
    with system_access("test"):
        bounce = EmailBounce.objects.get()
    assert bounce.person_id == owner.person.pk and bounce.status == "5.1.1"


@pytest.mark.parametrize("event", ["spam", "unsubscribed", "blocked", "invalid"])
def test_complaints_unsubscribes_blocked_and_invalid_mark_the_address(fake, owner, event):
    n = _send(fake, kind="statement")
    fake.events = [_event(n, event, OWNER_EMAIL)]
    delivery.pull()
    assert len(bounces.bouncing(owner.person)) == 1


def test_a_soft_bounce_does_not_mark_the_address(fake, owner):
    n = _send(fake)
    fake.events = [_event(n, "softBounces", OWNER_EMAIL)]
    delivery.pull()
    assert bounces.bouncing(owner.person) == []


def test_forged_events_for_another_message_or_recipient_are_ignored(fake, owner):
    """Only events for a message id the portal recorded for its own Brevo send,
    and only for one of that message's recipients, count."""
    n = _send(fake)
    victim = make_member(lots=[LotFactory()], email="victim@example.com")
    fake.events = [
        _event(999, "hardBounces", OWNER_EMAIL),  # not a message the portal sent
        _event(n, "hardBounces", "victim@example.com"),  # not its recipient
    ]
    result = delivery.pull()
    assert result["skipped"] == 2 and result["stored"] == 0
    assert bounces.bouncing(owner.person) == [] and bounces.bouncing(victim.person) == []


def test_an_smtp2go_message_id_is_not_trusted_for_brevo_reports(fake, owner):
    """An id recorded for an SMTP2Go send never matches a Brevo report."""
    with system_access("test"):
        OutgoingEmail.objects.create(
            ref="t-smtp2go-1",
            provider="smtp2go",
            provider_message_id="20261208.000777@smtp-relay.mailin.fr",
            mail_kind="notice",
            address_hash=bounces.address_hash(OWNER_EMAIL),
            address_hashes=bounces.address_hash(OWNER_EMAIL),
        )
    fake.events = [_event(777, "hardBounces", OWNER_EMAIL)]
    assert delivery.pull()["skipped"] == 1
    assert bounces.bouncing(owner.person) == []


def test_a_failed_pull_keeps_the_cursor_and_shows_in_health(fake, owner):
    fake.status["smtp/statistics/events"] = (401, {"code": "unauthorized"})
    before = EmailProviderState.get().brevo_cursor_at
    assert delivery.pull()["state"] == "failed"
    state = EmailProviderState.get()
    assert state.brevo_cursor_at == before and state.last_pull_failure == "auth"
    ok, detail = delivery.health()
    assert not ok and "not being read" in detail and brevo.FAILURE_WORDS["auth"] in detail


def test_health_before_the_first_read_and_after_a_good_one(fake, owner):
    ok, detail = delivery.health()
    assert ok and "Brevo" in detail
    delivery.pull()
    ok, detail = delivery.health()
    assert ok and detail.startswith("Last read")
    from core import provider_checks

    assert provider_checks._email_api_on()


def test_bounce_mailbox_is_not_needed_with_brevo(fake):
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    assert bounces.health() is None
    status = bounces.setup_status()
    assert status["state"] == "not_needed" and "Brevo" in status["text"]


def test_the_pull_task_runs_with_brevo(fake, settings):
    from comms.tasks import poll_email_activity

    assert poll_email_activity(0)["state"] == "ok"
    settings.EMAIL_PROVIDER = "smtp"
    assert poll_email_activity(0) == {"state": "off"}


def test_the_read_is_audited_with_counts_and_the_provider_only(fake, owner):
    from audit.models import AuditEvent

    n = _send(fake)
    fake.events = [_event(n, "delivered", OWNER_EMAIL)]
    delivery.pull()
    row = AuditEvent.objects.get(action="comms.delivery_read")
    assert row.metadata["provider"] == "brevo" and row.metadata["stored"] == 1
    assert OWNER_EMAIL not in json.dumps(row.metadata)


# --- Switching provider ------------------------------------------------------------------


def test_after_a_switch_the_previous_providers_reports_are_still_read(
    fake, owner, settings, monkeypatch
):
    """Switching from Brevo to SMTP2Go keeps reading Brevo's reports for the
    messages already sent (7 days after the last one, while its key is
    saved); nothing stored is lost."""
    n = _send(fake)
    fake.events = [_event(n, "delivered", OWNER_EMAIL, minutes=3)]
    delivery.pull()
    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = SMTP2GO_KEY
    smtp_calls = []

    def fake_smtp2go(url, data, headers, timeout):
        smtp_calls.append(url)
        return 200, b'{"data": {"events": []}}'

    monkeypatch.setattr(smtp2go, "transport", fake_smtp2go)
    assert delivery.providers_to_read() == ["smtp2go", "brevo"]
    fake.events.append(_event(n, "hardBounces", OWNER_EMAIL, minutes=1))
    result = delivery.pull()
    assert result["state"] == "ok" and result["tail"]["brevo"]["stored"] == 1
    assert smtp_calls and smtp_calls[0].startswith("https://api.smtp2go.com/v3/activity/search")
    assert len(bounces.bouncing(owner.person)) == 1
    with system_access("test"):
        assert EmailDelivery.objects.count() == 2
    # A week after the last Brevo send, Brevo is no longer read.
    later = timezone.now() + datetime.timedelta(days=email_api.TAIL_DAYS, hours=1)
    assert delivery.providers_to_read(later) == ["smtp2go"]
    # Plain SMTP chosen: the tail is still read.
    settings.EMAIL_PROVIDER = "smtp"
    assert delivery.providers_to_read() == ["brevo"]
    assert delivery.pull()["tail"]["brevo"]["state"] == "ok"
    # The old key removed: nothing to read it with.
    settings.BREVO_API_KEY = ""
    assert delivery.providers_to_read() == []


def test_a_failing_tail_read_does_not_fail_the_chosen_providers_health(
    fake, owner, settings, monkeypatch
):
    _send(fake)
    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = SMTP2GO_KEY
    monkeypatch.setattr(smtp2go, "transport", lambda *a: (200, b'{"data": {"events": []}}'))
    fake.status["smtp/statistics/events"] = (500, {})
    before = EmailProviderState.get().brevo_cursor_at
    result = delivery.pull()
    assert result["state"] == "ok" and result["tail"]["brevo"]["state"] == "failed"
    state = EmailProviderState.get()
    assert state.last_pull_failure == "" and state.brevo_cursor_at == before
    assert delivery.health()[0] is True


def test_email_api_selects_the_chosen_provider(settings):
    settings.EMAIL_PROVIDER = "brevo"
    assert email_api.selected() is brevo and brevo.selected() and not smtp2go.selected()
    assert portal_email.transport_backend() == "comms.brevo.BrevoBackend"
    assert portal_email.provider_name() == "brevo"
    settings.EMAIL_PROVIDER = "smtp2go"
    assert email_api.selected() is smtp2go
    settings.EMAIL_PROVIDER = "smtp"
    assert email_api.selected() is None


# --- Pages ---------------------------------------------------------------------------------


def test_system_status_shows_brevo_and_never_the_key(fake, owner, client):
    n = _send(fake)
    fake.events = [_event(n, "hardBounces", OWNER_EMAIL)]
    delivery.pull()
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = client.get(reverse("system_status")).content.decode()
    card = page.split('id="email"', 1)[1].split("</section>", 1)[0]
    assert "Brevo (HTTP API)" in card and "Not yet" not in card
    assert "Bounces in the last 7 days</dt><dd>1" in card
    assert OWNER_EMAIL not in page and KEY not in page


def test_setup_wizard_names_brevo_compares_the_two_and_never_the_key(fake, client, settings):
    from core import credentials

    client.force_login(make_member(board=True))
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    line = page.split('data-testid="setup-smtp2go"', 1)[1].split("</li>", 1)[0]
    assert "Configured" in line and "Brevo" in line and KEY not in page
    assert html.escape(credentials.EMAIL_API_COMPARISON) in line
    assert "$" not in credentials.EMAIL_API_COMPARISON  # no prices quoted as fact
    settings.EMAIL_PROVIDER = "smtp"
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    line = page.split('data-testid="setup-smtp2go"', 1)[1].split("</li>", 1)[0]
    assert "Not configured" in line and "SMTP2Go or Brevo" in line
