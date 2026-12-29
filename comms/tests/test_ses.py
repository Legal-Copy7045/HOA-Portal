"""Amazon SES as the email relay (0.87.0), at parity with SMTP2Go: SigV4
signing (AWS's published example), raw SendEmail with the portal's own MIME
(branded HTML, the inline logo by Content-ID, reply-to, Bcc), every failure
as a short code with plain words, the keys and addresses never logged, only
the region's SES and SQS hosts and no redirects; delivery reports from the
SQS queue (stored, then deleted; a bad message never blocks the rest), the
trust rules, deduplication, the health check, System status (sandbox and
quota) and a switch of provider. A fake AWS replaces the transport: nothing
reaches the network."""

from __future__ import annotations

import base64
import datetime
import email
import json
import logging
from unittest import mock

import pytest
from django.core import mail
from django.core.mail import EmailMultiAlternatives, send_mail
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from comms import aws_sigv4, bounces, delivery, email_api, ses, smtp2go
from comms.models import EmailBounce, EmailDelivery, EmailProviderState, OutgoingEmail
from community import branding
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credential_checks, features, health
from core import email as portal_email
from core.logging import JsonFormatter
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

REGION = "us-east-1"
KEY_ID = "AKIA" + "TESTONLY00000000"  # nosec B105 - fictional
SECRET = "TESTONLY" + "s" * 32  # nosec B105 - fictional, 40 characters
QUEUE = f"https://sqs.{REGION}.amazonaws.com/" + "000000000000/portal-reports"
OWNER_EMAIL = "ses-owner@example.com"
SMTP2GO_KEY = "api-TESTONLY0123456789ABCDEFnotreal"  # nosec B105 - fictional


class FakeAws:
    """Answers like SES v2 and SQS's JSON protocol."""

    def __init__(self):
        self.calls: list[dict] = []
        self.queue: list[dict] = []  # {"ReceiptHandle", "Body"}
        self.status: dict[str, tuple[int, dict, dict]] = {}
        self.next_id = 0
        self.account = {
            "ProductionAccessEnabled": False,
            "SendingEnabled": True,
            "SendQuota": {"Max24HourSend": 200.0, "MaxSendRate": 1.0, "SentLast24Hours": 3.0},
        }

    def __call__(self, method, url, data, headers, timeout):
        target = headers.get("X-Amz-Target", "")
        op = target.rsplit(".", 1)[-1] if target else url.rsplit("/", 1)[-1]
        body = json.loads(data) if data else None
        self.calls.append(
            {"op": op, "method": method, "url": url, "body": body, "headers": headers,
             "timeout": timeout}
        )  # fmt: skip
        if op in self.status:
            status, got, answer = self.status[op]
            return status, got, json.dumps(answer).encode()
        if op == "outbound-emails":
            self.next_id += 1
            return 200, {}, json.dumps({"MessageId": self.mid(self.next_id)}).encode()
        if op == "account":
            return 200, {}, json.dumps(self.account).encode()
        if op == "ReceiveMessage":
            batch = self.queue[: body["MaxNumberOfMessages"]]
            return 200, {}, json.dumps({"Messages": batch}).encode()
        if op == "DeleteMessage":
            self.queue = [m for m in self.queue if m["ReceiptHandle"] != body["ReceiptHandle"]]
            return 200, {}, b"{}"
        if op == "GetQueueAttributes":
            attrs = {"ApproximateNumberOfMessages": str(len(self.queue))}
            return 200, {}, json.dumps({"Attributes": attrs}).encode()
        return 404, {}, b"{}"

    @staticmethod
    def mid(n: int) -> str:
        return f"0100018c{n:08d}-aaaa-bbbb-000000"

    def sent(self):
        return [c for c in self.calls if c["op"] == "outbound-emails"]

    def report(self, event: dict, *, sns=True, receipt=""):
        body = (
            json.dumps({"Type": "Notification", "Message": json.dumps(event)})
            if sns
            else (json.dumps(event))
        )
        receipt = receipt or f"r{len(self.queue) + 1}-{len(self.calls)}"
        self.queue.append({"ReceiptHandle": receipt, "Body": body})
        return receipt


@pytest.fixture
def fake(settings, monkeypatch):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_PROVIDER = "ses"
    settings.SES_REGION = REGION
    settings.SES_ACCESS_KEY_ID = KEY_ID
    settings.SES_SECRET_ACCESS_KEY = SECRET
    settings.SES_CONFIGURATION_SET = "portal-events"
    settings.SES_QUEUE_URL = QUEUE
    settings.SMTP2GO_API_KEY = ""
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.BOUNCE_RETURN_PATH = "bounces@example.org"  # ignored with SES
    fake = FakeAws()
    monkeypatch.setattr(ses, "transport", fake)
    monkeypatch.setattr(smtp2go, "transport", _no_network)
    mail.outbox = []
    return fake


def _no_network(*args, **kwargs):  # pragma: no cover - fails the test if reached
    raise AssertionError("SMTP2Go must not be called")


def _bounce(n, address, *, permanent=True, status="5.1.1", sent=None):
    sent = sent or timezone.now()
    return {
        "eventType": "Bounce",
        "mail": {"messageId": FakeAws.mid(n), "timestamp": sent.isoformat()},
        "bounce": {
            "bounceType": "Permanent" if permanent else "Transient",
            "timestamp": timezone.now().isoformat(),
            "bouncedRecipients": [{"emailAddress": address, "status": status}],
        },
    }


def _delivery(n, address):
    return {
        "eventType": "Delivery",
        "mail": {"messageId": FakeAws.mid(n)},
        "delivery": {"timestamp": timezone.now().isoformat(), "recipients": [address]},
    }


def _complaint(n, address):
    return {
        "notificationType": "Complaint",
        "mail": {"messageId": FakeAws.mid(n)},
        "complaint": {"complainedRecipients": [{"emailAddress": address}]},
    }


# --- Signing ------------------------------------------------------------------------------


def test_sigv4_matches_awss_published_example():
    """AWS's documented example (IAM ListUsers, 2015-08-30): the same
    signing key and signature, so the signer is the real algorithm."""
    example_secret = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEX" + "AMPLEKEY"  # AWS's public example
    headers = aws_sigv4.sign(
        "GET",
        "https://iam.amazonaws.com/?Action=ListUsers&Version=2010-05-08",
        {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
        b"",
        region="us-east-1",
        service="iam",
        key_id="AKIDEXAMPLE",
        secret=example_secret,
        now=datetime.datetime(2015, 8, 30, 12, 36, tzinfo=datetime.UTC),
    )
    assert aws_sigv4.signing_key(example_secret, "20150830", "us-east-1", "iam").hex() == (
        "c4afb1cc5771d871763a393e44b703571b55cc28424d1a5e86da6ed3c154a4b9"
    )
    assert headers["Authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/iam/aws4_request, "
        "SignedHeaders=content-type;host;x-amz-date, "
        "Signature=5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7"
    )
    assert headers["X-Amz-Date"] == "20150830T123600Z"


# --- Sending -------------------------------------------------------------------------------


def test_send_is_raw_signed_and_recorded(fake):
    with portal_email.mail_kind("notice"), portal_email.mail_about("meeting_notice", 7):
        assert send_mail("Hello", "Body text", "HOA <portal@example.org>", [OWNER_EMAIL]) == 1
    (call,) = fake.sent()
    assert call["url"] == f"https://email.{REGION}.amazonaws.com/v2/email/outbound-emails"
    assert call["method"] == "POST" and call["timeout"] == 15
    auth = call["headers"]["Authorization"]
    assert auth.startswith(f"AWS4-HMAC-SHA256 Credential={KEY_ID}/")
    assert f"/{REGION}/ses/aws4_request" in auth and SECRET not in auth
    body = call["body"]
    assert body["Destination"] == {"ToAddresses": [OWNER_EMAIL]}
    assert body["ConfigurationSetName"] == "portal-events"
    assert body["EmailTags"] == [{"Name": "kind", "Value": "notice"}]
    assert body["FromEmailAddress"] == "HOA <portal@example.org>"
    raw = email.message_from_bytes(base64.b64decode(body["Content"]["Raw"]["Data"]))
    assert raw["Subject"] == "Hello" and raw["To"] == OWNER_EMAIL
    assert bounces.read_ref(raw["X-Portal-Ref"]) is not None
    # The branded HTML (D117) beside the text, with the inline logo.
    assert raw.get_content_type() in ("multipart/related", "multipart/alternative")
    assert any(p.get_content_type() == "text/html" for p in raw.walk())
    with system_access("test"):
        row = OutgoingEmail.objects.get()
    assert row.provider == "ses" and row.provider_message_id == FakeAws.mid(1)
    assert row.about == "meeting_notice:7" and row.mail_kind == "notice"
    assert EmailProviderState.get().last_send_provider == "ses"


def _refuse_overrides(fake, monkeypatch, *, everything=False):
    """AWS without ses:ApplyTrackingConfigurationOverrides (or with wrong keys)."""

    def transport(method, url, data, headers, timeout):
        if url.endswith("/outbound-emails") and (everything or b"ConfigurationOverrides" in data):
            fake.calls.append({"op": "refused"})
            answer = {"message": "User is not authorized to perform this action"}
            return 403, {"x-amzn-errortype": "AccessDeniedException"}, json.dumps(answer).encode()
        return fake(method, url, data, headers, timeout)

    monkeypatch.setattr(ses, "transport", transport)


def test_every_send_asks_amazon_not_to_track_links_or_opens(fake):
    send_mail("Hello", "Body", None, [OWNER_EMAIL])
    assert fake.sent()[0]["body"]["ConfigurationOverrides"] == {
        "Tracking": {"ClickTrackingEnabled": "DISABLED", "OpenTrackingEnabled": "DISABLED"}
    }


def test_a_policy_without_the_tracking_permission_never_stops_email(
    fake, monkeypatch, client, django_capture_on_commit_callbacks
):
    """AWS refuses the whole send without the permission: sent again once without the
    override, which then rests for a day; the page names the permission."""
    _refuse_overrides(fake, monkeypatch)
    with django_capture_on_commit_callbacks(execute=True):
        assert send_mail("One", "Body", None, [OWNER_EMAIL]) == 1
    assert send_mail("Two", "Body", None, [OWNER_EMAIL]) == 1
    assert [c["op"] for c in fake.calls] == ["refused", "outbound-emails", "outbound-emails"]
    assert all("ConfigurationOverrides" not in c["body"] for c in fake.sent())
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = ops_page(client, "system_status").content.decode()
    assert "ses:ApplyTrackingConfigurationOverrides" in page
    # The hourly check says nothing about the permission (#515); a person's Test asks
    # again: the policy may have been changed.
    monkeypatch.setattr(ses, "transport", fake)
    ses.check_key()
    assert ses.tracking_refused()
    assert credential_checks.run_for_person("ses", {}).ok
    send_mail("Three", "Body", None, [OWNER_EMAIL])
    assert "ConfigurationOverrides" in fake.sent()[-1]["body"] and not ses.tracking_refused()


def test_wrong_keys_are_still_reported_as_wrong_keys(fake, monkeypatch):
    _refuse_overrides(fake, monkeypatch, everything=True)
    with pytest.raises(portal_email.EmailUnavailable) as caught:
        send_mail("One", "Body", None, [OWNER_EMAIL])
    assert caught.value.__cause__.code == "auth" and not ses.tracking_refused()


def test_the_raw_mime_keeps_the_inline_logo_reply_to_cc_and_bcc(fake):
    assert branding.email_logo() is not None
    msg = EmailMultiAlternatives(
        "S",
        "plain",
        None,
        [OWNER_EMAIL],
        cc=["cc@example.com"],
        bcc=["bcc@example.com"],
        reply_to=["board+abc123@example.org"],
    )
    msg.attach("letter.pdf", b"%PDF-1.4 test", "application/pdf")
    msg.send()
    body = fake.sent()[0]["body"]
    assert body["Destination"] == {
        "ToAddresses": [OWNER_EMAIL],
        "CcAddresses": ["cc@example.com"],
        "BccAddresses": ["bcc@example.com"],
    }
    raw_bytes = base64.b64decode(body["Content"]["Raw"]["Data"])
    raw = email.message_from_bytes(raw_bytes)
    assert raw["Reply-To"] == "board+abc123@example.org"
    assert "bcc@example.com" not in raw_bytes.decode(errors="replace")  # Bcc never in headers
    parts = list(raw.walk())
    assert any(p.get("Content-ID", "").strip("<>") == "site-logo" for p in parts)
    html = next(p for p in parts if p.get_content_type() == "text/html")
    assert "cid:site-logo" in html.get_payload(decode=True).decode()
    assert any(p.get_filename() == "letter.pdf" for p in parts)


def test_no_verp_sender_with_ses(fake):
    send_mail("S", "B", "portal@example.org", [OWNER_EMAIL])
    assert fake.sent()[0]["body"]["FromEmailAddress"] == "portal@example.org"


FAILURES = [
    (400, {"x-amzn-errortype": "MessageRejected"},
     {"message": "Email address is not verified. The following identities failed the check in "
                 "region US-EAST-1: ses-owner@example.com"}, "sandbox"),
    (400, {"x-amzn-errortype": "MailFromDomainNotVerifiedException"}, {"message": "x"}, "sender"),
    (400, {"x-amzn-errortype": "MessageRejected"}, {"message": "virus"}, "rejected"),
    (404, {"x-amzn-errortype": "NotFoundException"},
     {"message": "Configuration set <portal-events> does not exist."}, "config_set"),
    (403, {"x-amzn-errortype": "UnrecognizedClientException"}, {"message": "x"}, "auth"),
    (403, {"x-amzn-errortype": "AccessDeniedException"}, {"message": "x"}, "auth"),
    (403, {}, {"message": "The request signature we calculated does not match"}, "auth"),
    (400, {"x-amzn-errortype": "AccountSuspendedException"}, {"message": "x"}, "paused"),
    (400, {"x-amzn-errortype": "SendingPausedException"}, {"message": "x"}, "paused"),
    (400, {"x-amzn-errortype": "LimitExceededException"},
     {"message": "Daily message quota exceeded"}, "quota"),
    (429, {"x-amzn-errortype": "TooManyRequestsException"}, {"message": "x"}, "rate_limited"),
    (400, {"x-amzn-errortype": "Throttling"}, {"message": "Maximum sending rate exceeded"},
     "rate_limited"),
    (500, {}, {}, "server"),
    (503, {}, {}, "server"),
]  # fmt: skip


@pytest.mark.parametrize(("status", "headers", "answer", "code"), FAILURES)
def test_every_refused_send_is_a_friendly_error(fake, status, headers, answer, code):
    fake.status["outbound-emails"] = (status, headers, answer)
    with pytest.raises(portal_email.EmailUnavailable) as raised:
        send_mail("S", "B", None, [OWNER_EMAIL])
    assert EmailProviderState.get().last_send_failure == code
    ok, detail = health._email()
    assert not ok and ses.FAILURE_WORDS[code] in detail
    words = portal_email.send_failure_words(raised.value.__cause__)
    assert words == f"Amazon SES: {ses.FAILURE_WORDS[code]}" and OWNER_EMAIL not in words
    with system_access("test"):
        assert not OutgoingEmail.objects.exists()


@pytest.mark.parametrize("code", ["rate_limited", "server", "network"])
def test_throttling_and_outages_are_retried_like_smtp2go(code):
    assert ses.SesError(code).transient and smtp2go.Smtp2goError(code).transient
    for permanent in ("sandbox", "auth", "quota", "paused"):
        assert not ses.SesError(permanent).transient


def test_network_failure_and_an_unreadable_answer(fake, monkeypatch):
    def down(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(ses, "transport", down)
    with pytest.raises(ses.SesError) as raised:
        ses.account()
    assert raised.value.code == "network"
    monkeypatch.setattr(ses, "transport", lambda *a: (200, {}, b"<html>"))
    with pytest.raises(ses.SesError) as raised:
        ses.account()
    assert raised.value.code == "protocol"


def test_too_large_is_refused_before_any_call(fake, monkeypatch):
    monkeypatch.setattr(ses, "MAX_RAW_BYTES", 100)
    with pytest.raises(portal_email.EmailUnavailable):
        send_mail("S", "B" * 500, None, [OWNER_EMAIL])
    assert fake.sent() == [] and EmailProviderState.get().last_send_failure == "too_large"


def test_the_keys_bodies_and_addresses_are_never_logged(fake, caplog):
    caplog.set_level(logging.DEBUG)
    send_mail("Secret subject", "Secret body", None, [OWNER_EMAIL])
    fake.status["outbound-emails"] = (403, {}, {"message": f"denied {OWNER_EMAIL}"})
    with pytest.raises(portal_email.EmailUnavailable):
        send_mail("Secret subject", "Secret body", None, [OWNER_EMAIL])
    fake.status.clear()
    fake.report(_bounce(1, OWNER_EMAIL))
    delivery.pull()
    text = "\n".join(JsonFormatter().format(r) for r in caplog.records)
    assert caplog.records
    for secret in (SECRET, OWNER_EMAIL, "Secret subject", "Secret body"):
        assert secret not in text
    assert SECRET not in repr(ses.config()) and SECRET not in str(ses.SesError("auth", 403))
    assert OWNER_EMAIL not in repr(ses.QueueMessage("r", OWNER_EMAIL))


def test_only_the_regions_ses_and_sqs_hosts_and_no_redirects(fake):
    cfg = ses.config()
    assert ses._allowed(f"https://email.{REGION}.amazonaws.com/v2/email/account", cfg)
    assert ses._allowed(f"https://sqs.{REGION}.amazonaws.com/", cfg)
    for url in (
        f"http://email.{REGION}.amazonaws.com/v2/email/account",
        "https://email.eu-west-1.amazonaws.com/v2/email/account",
        "https://evil.example.org/v2/email/account",
        f"https://email.{REGION}.amazonaws.com.evil.example.org/",
        f"https://email.{REGION}.amazonaws.com:8443/",
        f"https://user@sqs.{REGION}.amazonaws.com/",
        f"https://s3.{REGION}.amazonaws.com/",
    ):
        assert not ses._allowed(url, cfg), url
    import urllib.error
    import urllib.request

    req = urllib.request.Request(f"https://email.{REGION}.amazonaws.com/v2/email/account")
    with pytest.raises(urllib.error.HTTPError, match="redirect refused"):
        ses._NoRedirect().redirect_request(req, None, 302, "Found", {}, "https://evil.example/")


@pytest.mark.parametrize(
    ("name", "value", "code"),
    [
        ("SES_REGION", "", "not_configured"),
        ("SES_REGION", "moon-1", "bad_region"),
        ("SES_ACCESS_KEY_ID", "not-a-key", "bad_key"),
        ("SES_SECRET_ACCESS_KEY", "short", "bad_secret"),
        ("SES_CONFIGURATION_SET", "bad name!", "bad_config_set"),
        ("SES_QUEUE_URL", "https://sqs.eu-west-1.amazonaws.com/000000000000/q", "bad_queue"),
        ("SES_QUEUE_URL", "https://evil.example.org/000000000000/q", "bad_queue"),
        ("SES_QUEUE_URL", f"http://sqs.{REGION}.amazonaws.com/000000000000/q", "bad_queue"),
    ],
)
def test_bad_or_missing_values_are_not_configured_and_nothing_is_called(
    fake, settings, name, value, code
):
    setattr(settings, name, value)
    assert ses.config().code == code
    with pytest.raises(portal_email.EmailUnavailable):
        send_mail("S", "B", None, [OWNER_EMAIL])
    assert fake.calls == []


def test_check_is_harmless_and_reports_sandbox_and_quota(fake, capsys):
    state = ses.check_key()
    assert state == {
        "production": False,
        "sending": True,
        "daily_quota": 200,
        "sent_24h": 3,
        "waiting": 0,
    }
    assert [c["op"] for c in fake.calls] == ["account", "GetQueueAttributes"]
    assert fake.calls[0]["method"] == "GET" and fake.calls[0]["body"] is None
    sqs = fake.calls[1]
    assert sqs["url"] == f"https://sqs.{REGION}.amazonaws.com/"
    assert sqs["headers"]["X-Amz-Target"] == "AmazonSQS.GetQueueAttributes"
    assert f"/{REGION}/sqs/aws4_request" in sqs["headers"]["Authorization"]
    assert sqs["body"]["QueueUrl"] == QUEUE
    call_command("check_ses")
    assert "sandbox" in capsys.readouterr().out
    assert not fake.sent()
    fake.status["account"] = (403, {"x-amzn-errortype": "AccessDeniedException"}, {})
    with pytest.raises(CommandError, match="AWS refused"):
        call_command("check_ses")


def test_the_keys_page_test_stores_the_account_state(fake):
    from core import credential_checks

    result = credential_checks.TESTERS["ses"]()
    assert result.ok and "sandbox" in result.words and "No email was sent" in result.words
    state = EmailProviderState.get()
    assert state.ses_production is False and state.ses_daily_quota == 200
    fake.status["GetQueueAttributes"] = (400, {"x-amzn-query-error": "QueueDoesNotExist"}, {})
    result = credential_checks.TESTERS["ses"]()
    assert not result.ok and result.code == "bad_queue"


# --- The report queue ----------------------------------------------------------------------


@pytest.fixture
def owner(fake):
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    return make_member(lots=[LotFactory()], email=OWNER_EMAIL)


def _send(fake, kind="notice") -> int:
    with portal_email.mail_kind(kind):
        send_mail("S", "B", None, [OWNER_EMAIL])
    return fake.next_id


def test_parse_reports_sns_envelopes_raw_delivery_and_ignored_kinds():
    now = timezone.now()
    events = ses.parse_report(
        json.dumps({"Type": "Notification", "Message": json.dumps(_bounce(1, "A@Example.com"))}),
        now=now,
    )
    assert [(e.kind, e.recipient, e.status) for e in events] == [("hard", "a@example.com", "5.1.1")]
    soft = ses.parse_report(json.dumps(_bounce(1, "a@example.com", permanent=False, status="")))
    assert [(e.kind, e.status) for e in soft] == [("soft", "4.0.0")]
    assert [e.kind for e in ses.parse_report(json.dumps(_complaint(1, "a@example.com")))] == [
        "spam"
    ]
    assert [e.kind for e in ses.parse_report(json.dumps(_delivery(1, "a@example.com")))] == [
        "delivered"
    ]
    reject = {"eventType": "Reject", "mail": {"messageId": FakeAws.mid(1)}, "reject": {}}
    (event,) = ses.parse_report(json.dumps(reject))
    assert event.kind == "rejected" and event.recipient == ""
    for ignored in ("Send", "Open", "Click", "DeliveryDelay", "RenderingFailure"):
        assert (
            ses.parse_report(json.dumps({"eventType": ignored, "mail": {"messageId": "x1"}})) == []
        )
    bad_id = json.dumps({"eventType": "Bounce", "mail": {"messageId": "<bad id>"}})
    for malformed in ("not json", "{}", json.dumps({"eventType": "Bounce"}), bad_id):
        assert ses.parse_report(malformed) is None
    assert "a@example.com" not in repr(events[0])


def test_reports_are_stored_once_then_deleted(fake, owner):
    n = _send(fake)
    delivered, bounced = _delivery(n, OWNER_EMAIL), _bounce(n, OWNER_EMAIL)
    fake.report(delivered)
    fake.report(bounced, sns=False)
    result = delivery.pull()
    assert result["state"] == "ok" and result["stored"] == 2 and result["hard"] == 1
    assert fake.queue == []  # deleted after storing
    ops = [c["op"] for c in fake.calls]
    assert ops.count("DeleteMessage") == 2 and ops.index("ReceiveMessage") < ops.index(
        "DeleteMessage"
    )
    receive = next(c for c in fake.calls if c["op"] == "ReceiveMessage")
    assert receive["body"]["MaxNumberOfMessages"] == 10 and receive["body"]["QueueUrl"] == QUEUE
    with system_access("test"):
        counts = (EmailDelivery.objects.count(), EmailBounce.objects.count())
    assert counts == (2, 1)
    # The same reports delivered again (SQS is at-least-once): nothing changes.
    fake.report(delivered)
    fake.report(bounced)
    again = delivery.pull()
    assert again["stored"] == 0 and fake.queue == []
    with system_access("test"):
        assert (EmailDelivery.objects.count(), EmailBounce.objects.count()) == counts


def test_a_hard_bounce_marks_the_address_and_asks_for_a_paper_copy(fake, owner):
    n = _send(fake, kind="notice")
    fake.report(_bounce(n, OWNER_EMAIL))
    delivery.pull()
    assert [r["address"] for r in bounces.bouncing(owner.person)] == [OWNER_EMAIL]
    assert bounces.paper_copies_needed()
    with system_access("test"):
        bounce = EmailBounce.objects.get()
    assert bounce.person_id == owner.person.pk and bounce.status == "5.1.1"


def test_a_complaint_counts_like_a_hard_bounce_and_a_transient_bounce_does_not(fake, owner):
    n = _send(fake)
    fake.report(_bounce(n, OWNER_EMAIL, permanent=False, status="4.2.2"))
    delivery.pull()
    assert bounces.bouncing(owner.person) == []
    fake.report(_complaint(n, OWNER_EMAIL))
    delivery.pull()
    assert len(bounces.bouncing(owner.person)) == 1


def test_a_reject_is_recorded_for_the_message_never_as_a_bounce(fake, owner):
    with portal_email.mail_about("meeting_notice", 9):
        send_mail("S", "B", None, [OWNER_EMAIL])
    reject = {"eventType": "Reject", "mail": {"messageId": FakeAws.mid(1)}, "reject": {}}
    fake.report(reject)
    assert delivery.pull()["stored"] == 1
    assert bounces.bouncing(owner.person) == []
    (row,) = delivery.status_for("meeting_notice:9")
    assert row["status"] == "bounced" and row["tracked"]


def test_forged_reports_for_another_message_or_recipient_change_nothing(fake, owner):
    """Only events for a message id the portal recorded for its own SES send,
    and only for one of that message's recipients, count."""
    n = _send(fake)
    victim = make_member(lots=[LotFactory()], email="victim@example.com")
    old = timezone.now() - datetime.timedelta(hours=2)  # past the B3 wait for unknown ids
    fake.report(_bounce(999, OWNER_EMAIL, sent=old))  # not a message the portal sent
    fake.report(_bounce(n, "victim@example.com"))  # not its recipient
    with system_access("test"):
        OutgoingEmail.objects.create(
            ref="t-smtp2go-1",
            provider="smtp2go",
            provider_message_id=FakeAws.mid(777),
            mail_kind="notice",
            address_hash=bounces.address_hash(OWNER_EMAIL),
            address_hashes=bounces.address_hash(OWNER_EMAIL),
        )
    fake.report(_bounce(777, OWNER_EMAIL, sent=old))  # an SMTP2Go send's id: not SES's
    result = delivery.pull()
    assert result["skipped"] == 3 and result["stored"] == 0
    assert fake.queue == []  # read and dropped, so they never block the queue
    assert bounces.bouncing(owner.person) == [] and bounces.bouncing(victim.person) == []


def test_a_bad_message_never_blocks_the_rest(fake, owner, monkeypatch):
    n = _send(fake)
    fake.queue.append({"ReceiptHandle": "junk", "Body": "not an SES report"})
    stuck = fake.report(_delivery(n, OWNER_EMAIL), receipt="stuck")
    fake.report(_bounce(n, OWNER_EMAIL))
    real_ingest = delivery.ingest
    seen = []

    def flaky(events, **kw):
        seen.append(events[0].kind)
        if events[0].kind == "delivered":
            raise RuntimeError("database hiccup")
        return real_ingest(events, **kw)

    monkeypatch.setattr(delivery, "ingest", flaky)
    monkeypatch.setattr(delivery, "QUEUE_BATCHES", 1)
    result = delivery.pull()
    assert result["state"] == "ok" and result["hard"] == 1 and result["skipped"] == 1
    assert [m["ReceiptHandle"] for m in fake.queue] == [stuck]  # comes back later
    assert seen == ["delivered", "hard"]


def test_a_bounce_that_could_not_be_taken_in_is_read_again(fake, owner, monkeypatch):
    fake.report(_bounce(_send(fake), OWNER_EMAIL))
    real = bounces.record
    monkeypatch.setattr(delivery, "QUEUE_BATCHES", 1)
    monkeypatch.setattr(bounces, "record", mock.Mock(side_effect=RuntimeError("hiccup")))
    delivery.pull()
    with system_access("test"):
        assert len(fake.queue) == 1 and not EmailDelivery.objects.exists()
    monkeypatch.setattr(bounces, "record", real)
    assert delivery.pull()["hard"] == 1 and fake.queue == []


def test_a_failed_read_shows_in_health_and_keeps_the_reports(fake, owner):
    _send(fake)
    fake.report(_bounce(1, OWNER_EMAIL))
    fake.status["ReceiveMessage"] = (403, {"x-amzn-query-error": "AccessDenied"}, {})
    assert delivery.pull()["state"] == "failed"
    state = EmailProviderState.get()
    assert state.last_pull_failure == "auth" and len(fake.queue) == 1
    ok, detail = delivery.health()
    assert not ok and "not being read" in detail and ses.FAILURE_WORDS["auth"] in detail


def test_the_account_is_read_at_most_hourly_for_system_status(fake, owner):
    delivery.pull()
    delivery.pull()
    assert [c["op"] for c in fake.calls].count("account") == 1
    state = EmailProviderState.get()
    assert state.ses_production is False and state.ses_daily_quota == 200
    later = timezone.now() + datetime.timedelta(hours=2)
    fake.account["ProductionAccessEnabled"] = True
    delivery.pull(now=later)
    assert EmailProviderState.get().ses_production is True


def test_a_failing_account_read_never_fails_the_report_read(fake, owner):
    fake.status["account"] = (500, {}, {})
    assert delivery.pull()["state"] == "ok"


def test_bounce_mailbox_is_not_needed_with_ses(fake):
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    assert bounces.health() is None
    status = bounces.setup_status()
    assert status["state"] == "not_needed" and "Amazon SES" in status["text"]


def test_the_read_is_audited_with_counts_and_the_provider_only(fake, owner):
    from audit.models import AuditEvent

    n = _send(fake)
    fake.report(_delivery(n, OWNER_EMAIL))
    delivery.pull()
    row = AuditEvent.objects.get(action="comms.delivery_read")
    assert row.metadata["provider"] == "ses" and row.metadata["stored"] == 1
    assert OWNER_EMAIL not in json.dumps(row.metadata)


def test_email_api_selects_ses(settings):
    settings.EMAIL_PROVIDER = "ses"
    assert email_api.selected() is ses and ses.selected() and not smtp2go.selected()
    assert portal_email.transport_backend() == "comms.ses.SesBackend"
    assert portal_email.provider_name() == "ses"


# --- Switching provider ------------------------------------------------------------------


def test_after_a_switch_the_previous_providers_reports_are_still_read(
    fake, owner, settings, monkeypatch
):
    """Switching from SES to SMTP2Go keeps reading SES's queue for 7 days after
    the last SES send, while its keys stay saved; nothing stored is lost."""
    n = _send(fake)
    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = SMTP2GO_KEY
    monkeypatch.setattr(smtp2go, "transport", lambda *a: (200, b'{"data": {"events": []}}'))
    assert delivery.providers_to_read() == ["smtp2go", "ses"]
    fake.report(_bounce(n, OWNER_EMAIL))
    result = delivery.pull()
    assert result["state"] == "ok" and result["tail"]["ses"]["stored"] == 1
    assert len(bounces.bouncing(owner.person)) == 1
    later = timezone.now() + datetime.timedelta(days=email_api.TAIL_DAYS, hours=1)
    assert delivery.providers_to_read(later) == ["smtp2go"]
    settings.EMAIL_PROVIDER = "smtp"
    assert delivery.providers_to_read() == ["ses"]
    settings.SES_SECRET_ACCESS_KEY = ""  # nosec B105 - the key removed
    assert delivery.providers_to_read() == []


def test_a_failing_tail_read_does_not_fail_the_chosen_providers_health(
    fake, owner, settings, monkeypatch
):
    _send(fake)
    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = SMTP2GO_KEY
    monkeypatch.setattr(smtp2go, "transport", lambda *a: (200, b'{"data": {"events": []}}'))
    fake.status["ReceiveMessage"] = (500, {}, {})
    result = delivery.pull()
    assert result["state"] == "ok" and result["tail"]["ses"]["state"] == "failed"
    assert EmailProviderState.get().last_pull_failure == ""
    assert delivery.health()[0] is True


# --- Pages ---------------------------------------------------------------------------------


def test_system_status_shows_ses_sandbox_quota_and_never_a_key(fake, owner, client):
    n = _send(fake)
    fake.report(_bounce(n, OWNER_EMAIL))
    delivery.pull()
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = ops_page(client, "system_status").content.decode()
    card = page.split('id="email"', 1)[1].split("</details>", 1)[0]
    assert "Amazon SES (HTTP API)" in card and "Sandbox" in card and "200 a day" in card
    assert "Bounces in the last 7 days</dt><dd>1" in card
    assert OWNER_EMAIL not in page and SECRET not in page


def test_setup_wizard_names_ses_and_its_sandbox_and_never_a_key(fake, client, settings):
    import html

    from core import credentials

    delivery.store_account({"production": False, "sending": True, "daily_quota": 200})
    client.force_login(make_member(board=True))
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    line = page.split('data-testid="setup-smtp2go"', 1)[1].split("</li>", 1)[0]
    assert "Configured" in line and "Amazon SES" in line and "sandbox" in line
    assert html.escape(credentials.EMAIL_API_COMPARISON) in line and SECRET not in page
    settings.EMAIL_PROVIDER = "smtp"
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    line = page.split('data-testid="setup-smtp2go"', 1)[1].split("</li>", 1)[0]
    assert "Not configured" in line and "SMTP2Go or Amazon SES" in line


# --- Security review fixes (0.87.0) -------------------------------------------------------


def test_a_report_that_arrives_before_the_send_is_recorded_is_kept_then_ingested(
    fake, owner, monkeypatch
):
    """B3: the send is recorded after SES accepted the batch, so an early hard
    bounce can be read first. It stays in the queue (it comes back after the
    visibility timeout) and is stored once the send is recorded."""
    monkeypatch.setattr(delivery, "QUEUE_BATCHES", 1)  # the fake has no visibility timeout
    early = _bounce(1, OWNER_EMAIL)
    fake.report(early)
    first = delivery.pull()
    assert first["kept"] == 1 and first["stored"] == 0 and len(fake.queue) == 1
    assert not [c for c in fake.calls if c["op"] == "DeleteMessage"]
    _send(fake)  # now recorded: MessageId 1, as the report names
    second = delivery.pull()
    assert second["stored"] == 1 and second["hard"] == 1 and fake.queue == []
    assert [r["address"] for r in bounces.bouncing(owner.person)] == [OWNER_EMAIL]


def test_an_unknown_report_older_than_an_hour_is_dropped(fake, owner, monkeypatch):
    monkeypatch.setattr(delivery, "QUEUE_BATCHES", 1)
    old = timezone.now() - datetime.timedelta(minutes=61)
    fake.report(_bounce(4242, OWNER_EMAIL, sent=old))
    result = delivery.pull()
    assert result["kept"] == 0 and result["skipped"] == 1 and fake.queue == []
    # A report that does not say when the message went is dropped too.
    no_time = _bounce(4243, OWNER_EMAIL)
    del no_time["mail"]["timestamp"]
    fake.report(no_time)
    assert delivery.pull()["kept"] == 0 and fake.queue == []


def test_a_report_dated_in_the_future_is_dropped_unread(fake, owner, monkeypatch):
    """0.87.0 review (low): a report whose mail.timestamp is more than five
    minutes ahead is deleted from the queue and stores nothing, for a message
    the portal knows or not; a small clock difference is still read."""
    monkeypatch.setattr(delivery, "QUEUE_BATCHES", 1)
    n = _send(fake)
    ahead = timezone.now() + datetime.timedelta(minutes=10)
    fake.report(_bounce(n, OWNER_EMAIL, sent=ahead))
    fake.report(_bounce(4244, OWNER_EMAIL, sent=ahead))
    result = delivery.pull()
    assert result["stored"] == 0 and result["kept"] == 0 and result["skipped"] == 2
    assert fake.queue == [] and bounces.bouncing(owner.person) == []
    assert len([c for c in fake.calls if c["op"] == "DeleteMessage"]) == 2
    fake.report(_bounce(n, OWNER_EMAIL, sent=timezone.now() + datetime.timedelta(minutes=2)))
    assert delivery.pull()["stored"] == 1


def test_an_impossible_timestamp_never_stops_the_queue(fake, owner, monkeypatch):
    """0.88.0 review B9: a well-formed but impossible mail.timestamp (Feb 30)
    reads as "does not say" instead of raising; the pull goes on."""
    monkeypatch.setattr(delivery, "QUEUE_BATCHES", 1)
    report = _bounce(4245, OWNER_EMAIL)
    report["mail"]["timestamp"] = "2026-02-30T10:00:00.000Z"
    report["bounce"]["timestamp"] = "2026-13-01T25:00:00.000Z"
    assert ses.report_sent_at(json.dumps(report)) is None
    assert ses.parse_report(json.dumps(report)) is not None
    fake.report(report)
    result = delivery.pull()
    assert result["stored"] == 0 and fake.queue == []


def test_a_not_spam_complaint_is_not_marked_as_spam(fake, owner):
    n = _send(fake)
    complaint = _complaint(n, OWNER_EMAIL)
    complaint["complaint"]["complaintFeedbackType"] = "not-spam"
    assert ses.parse_report(json.dumps(complaint)) == []
    fake.report(complaint)
    result = delivery.pull()
    assert result["stored"] == 0 and fake.queue == []
    assert bounces.bouncing(owner.person) == []


def test_the_secret_never_appears_in_a_django_error_report(fake, monkeypatch):
    """A crash while signing shows no secret in Django's error report
    (sensitive_variables on the signer and the config)."""
    import sys

    from django.views.debug import ExceptionReporter

    def boom(*args, **kwargs):
        raise RuntimeError("signing failed")

    monkeypatch.setattr(aws_sigv4.hmac, "new", boom)
    try:
        ses.account()
    except RuntimeError:
        info = sys.exc_info()
    text = ExceptionReporter(None, *info).get_traceback_text()
    assert "signing failed" in text and SECRET not in text and KEY_ID not in text
