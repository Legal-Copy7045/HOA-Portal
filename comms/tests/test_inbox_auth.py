"""The mail provider's sender check (0.71.0 fix): the topmost
Authentication-Results header wherever it sits among Received lines, trusted
only by the provider's authserv-id, or for Microsoft 365 by its own form and
Exchange Online's stamps. Synthetic headers only (fictional domains)."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.utils import timezone

from comms import inbox_parse, inbox_reader
from comms.models import InboxPollState

SENDER = "pat.owner@owners.example"
D = "owners.example"
TO = "board@oakcreek.example"


def _message(headers: list[str], sender: str = SENDER) -> bytes:
    lines = [
        *headers,
        f"From: Pat Owner <{sender}>",
        f"To: {TO}",
        "Subject: Re: the fence",
        "Date: Thu, 03 Dec 2026 10:00:00 -0500",
        "Message-ID: <a1@owners.example>",
        "MIME-Version: 1.0",
        "Content-Type: text/plain; charset=utf-8",
        "",
        "Thanks.",
    ]
    return "\r\n".join(lines).encode()


def gmail(top: str | None, *, below: list[str] = ()) -> bytes:
    """As Gmail and Google Workspace deliver: Google's verdict sits below its
    own internal Received and ARC lines."""
    headers = [
        f"Delivered-To: {TO}",
        "Received: by 2002:a05:7300:1234 with SMTP id abc; Thu, 3 Dec 2026 07:00:02 -0800",
        "X-Received: by 2002:a17:90b:1 with SMTP id xyz; Thu, 03 Dec 2026 07:00:02 -0800",
        "ARC-Seal: i=1; a=rsa-sha256; t=1; cv=none; d=google.com; s=arc-20240605; b=AAAA",
        "ARC-Message-Signature: i=1; a=rsa-sha256; d=google.com; s=arc-20240605; b=BBBB",
        "ARC-Authentication-Results: i=1; mx.google.com; dkim=pass header.i=@owners.example",
        f"Return-Path: <{SENDER}>",
        "Received: from mail.owners.example (mail.owners.example. [192.0.2.10]) by "
        "mx.google.com with ESMTPS id q1; Thu, 03 Dec 2026 07:00:01 -0800",
        "Received-SPF: pass (google.com: domain of pat.owner@owners.example designates "
        "192.0.2.10 as permitted sender) client-ip=192.0.2.10;",
    ]
    if top is not None:
        headers.append(f"Authentication-Results: {top}")
    headers += [
        "Received: from laptop by mail.owners.example; Thu, 03 Dec 2026 07:00:00 -0800",
        *below,
    ]
    return _message(headers)


GMAIL_PASS = (
    f"mx.google.com; dkim=pass header.i=@{D} header.s=s1 header.b=abcd; "
    f"spf=pass (google.com: domain of {SENDER} designates 192.0.2.10 as permitted sender) "
    f"smtp.mailfrom={SENDER}; dmarc=pass (p=NONE sp=NONE dis=NONE) header.from={D}"
)

MS_STAMPS = [
    "X-MS-Exchange-Organization-AuthAs: Anonymous",
    "X-MS-Exchange-Organization-AuthSource: BN1PEPF00004682.namprd05.prod.outlook.com",
]


def m365(top: str | None, *, stamps=MS_STAMPS, below: list[str] = ()) -> bytes:
    """As Microsoft 365 (Exchange Online) delivers: several internal Received
    hops above its verdict, which has no authserv-id."""
    headers = [
        "Received: from SA1PR05MB1234.namprd05.prod.outlook.com (2603:10b6::1) by "
        "SN6PR05MB5678.namprd05.prod.outlook.com with HTTPS; Thu, 3 Dec 2026 15:00:03 +0000",
        "Received: from BN1PEPF00004682.namprd05.prod.outlook.com (2603:10b6::2) by "
        "SA1PR05MB1234.outlook.office365.com (2603:10b6::3) with Microsoft SMTP Server; "
        "Thu, 3 Dec 2026 15:00:02 +0000",
    ]
    if top is not None:
        headers.append(f"Authentication-Results: {top}")
    headers += [
        f"Received-SPF: Pass ({D}: domain of {D} designates 192.0.2.10 as permitted sender)",
        "Received: from mail.owners.example (192.0.2.10) by "
        "BN1PEPF00004682.mail.protection.outlook.com (10.167.243.1) with Microsoft SMTP "
        "Server; Thu, 3 Dec 2026 15:00:01 +0000",
        *below,
        *stamps,
        "X-MS-Exchange-Organization-Network-Message-Id: 0f0f0f0f-0000-4000-8000-000000000000",
    ]
    return _message(headers)


MS_PASS = (
    f"spf=pass (sender IP is 192.0.2.10) smtp.mailfrom={D}; dkim=pass (signature was "
    f"verified) header.d={D};dmarc=pass action=none header.from={D};compauth=pass reason=100"
)

GOOGLE = inbox_parse.authserv_for("imap.gmail.com")
MICROSOFT = inbox_parse.authserv_for("outlook.office365.com")


def auth(raw: bytes, trusted: str) -> inbox_parse.Auth:
    return inbox_parse.parse(raw, trusted_authserv_id=trusted).auth


# --- Provider defaults ------------------------------------------------------------------------


def test_known_provider_defaults_and_the_configured_id_wins():
    assert GOOGLE == "mx.google.com"
    assert MICROSOFT == inbox_parse.MICROSOFT_365
    assert inbox_parse.authserv_for("eur.outlook.com") == inbox_parse.MICROSOFT_365
    assert inbox_parse.authserv_for("imap.mailhost.example") == "imap.mailhost.example"
    assert inbox_parse.authserv_for("imap.gmail.com", "MX.Other.Example.") == "mx.other.example"
    # The Microsoft rule never matches an authserv-id by name.
    assert not inbox_parse.trusted_authserv("outlook.com", inbox_parse.MICROSOFT_365)


def test_the_reader_uses_the_provider_default_when_no_id_is_set(settings, monkeypatch):
    from core import credential_checks

    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    settings.INBOX_IMAP_HOST = "imap.gmail.com"
    settings.INBOX_IMAP_PORT = 993
    settings.INBOX_IMAP_USER = TO
    settings.INBOX_IMAP_PASSWORD = "fictional-password"  # nosec B105 (test only)
    settings.INBOX_REPLY_ADDRESS = TO
    settings.INBOX_AUTHSERV_ID = ""
    assert inbox_reader.config().authserv_id == "mx.google.com"
    settings.INBOX_IMAP_HOST = "outlook.office365.com"
    assert inbox_reader.config().authserv_id == inbox_parse.MICROSOFT_365
    settings.INBOX_AUTHSERV_ID = "mx.custom.example"
    assert inbox_reader.config().authserv_id == "mx.custom.example"


# --- Gmail and Google Workspace ---------------------------------------------------------------


def test_genuine_gmail_mail_is_checked_below_googles_own_received_lines():
    result = auth(gmail(GMAIL_PASS), GOOGLE)
    assert result.checked and result.detail == "spf=pass dkim=pass dmarc=pass"


def test_gmail_a_forged_pass_lower_down_never_counts():
    forged = f"Authentication-Results: mx.google.com; spf=pass; dmarc=pass header.from={D}"
    failing = f"mx.google.com; spf=fail smtp.mailfrom={D}; dmarc=fail header.from={D}"
    assert not auth(gmail(failing, below=[forged]), GOOGLE).checked
    # Google's own header missing: the sender's one under another name is topmost.
    other = f"Authentication-Results: mx.owners.example; dmarc=pass header.from={D}"
    result = auth(gmail(None, below=[other]), GOOGLE)
    assert not result.checked and result.detail == inbox_parse.NOT_PROVIDER
    # Nothing at all.
    assert auth(gmail(None), GOOGLE).detail == inbox_parse.NO_RESULT


def test_gmail_dmarc_fail_and_a_misaligned_from_are_not_checked():
    fail = (
        f"mx.google.com; dkim=pass header.i=@{D}; spf=pass smtp.mailfrom={D}; "
        f"dmarc=fail header.from={D}"
    )
    assert not auth(gmail(fail), GOOGLE).checked
    misaligned = GMAIL_PASS.replace(f"header.from={D}", "header.from=elsewhere.example")
    assert not auth(gmail(misaligned), GOOGLE).checked


def test_gmail_verdict_is_not_trusted_for_another_provider():
    result = auth(gmail(GMAIL_PASS), "imap.mailhost.example")
    assert not result.checked and result.detail == inbox_parse.NOT_PROVIDER
    # The Microsoft form (no authserv-id) is never accepted for other providers.
    assert not auth(gmail(MS_PASS), "imap.mailhost.example").checked
    assert not auth(gmail(MS_PASS), GOOGLE).checked


# --- Microsoft 365 ----------------------------------------------------------------------------


def test_genuine_microsoft_365_mail_is_checked():
    result = auth(m365(MS_PASS), MICROSOFT)
    assert result.checked and result.detail == "spf=pass dkim=pass dmarc=pass"


def test_microsoft_365_needs_both_of_exchanges_own_stamps():
    assert not auth(m365(MS_PASS, stamps=[]), MICROSOFT).checked
    assert not auth(m365(MS_PASS, stamps=MS_STAMPS[:1]), MICROSOFT).checked
    assert not auth(m365(MS_PASS, stamps=MS_STAMPS[1:]), MICROSOFT).checked
    internal = ["X-MS-Exchange-Organization-AuthAs: Internal", MS_STAMPS[1]]
    assert not auth(m365(MS_PASS, stamps=internal), MICROSOFT).checked
    elsewhere = [MS_STAMPS[0], "X-MS-Exchange-Organization-AuthSource: mx.outlook.com.evil.example"]
    assert not auth(m365(MS_PASS, stamps=elsewhere), MICROSOFT).checked


def test_microsoft_365_a_forged_pass_lower_down_never_counts():
    failing = (
        f"spf=fail (sender IP is 192.0.2.66) smtp.mailfrom={D}; dkim=none; "
        f"dmarc=fail action=quarantine header.from={D};compauth=fail reason=000"
    )
    forged = f"Authentication-Results: {MS_PASS}"
    assert not auth(m365(failing, below=[forged]), MICROSOFT).checked
    # A topmost header with an authserv-id is not Microsoft's form.
    named = f"Authentication-Results: mx.google.com; {MS_PASS}"
    result = auth(m365(None, below=[named]), MICROSOFT)
    assert not result.checked and result.detail == inbox_parse.NOT_PROVIDER


def test_microsoft_365_dmarc_fail_and_a_misaligned_from_are_not_checked():
    fail = MS_PASS.replace("dmarc=pass action=none", "dmarc=fail action=oreject")
    assert not auth(m365(fail), MICROSOFT).checked
    misaligned = MS_PASS.replace(f"header.from={D}", "header.from=elsewhere.example")
    assert not auth(m365(misaligned), MICROSOFT).checked
    # bestguesspass (no DMARC record) is not a DMARC pass; DKIM and SPF decide.
    guess = MS_PASS.replace("dmarc=pass action=none", "dmarc=bestguesspass action=none")
    assert auth(m365(guess), MICROSOFT).checked
    assert not auth(
        m365(guess.replace(f"header.d={D}", "header.d=other.example")), MICROSOFT
    ).checked


def test_residual_risk_a_provider_that_adds_no_verdict():
    """Documented residual risk: when the provider adds no header of its own,
    a sender's header with the provider's exact name (or, on Microsoft 365, in
    Microsoft's form while Exchange's stamps are present) is the topmost and
    counts. Every provider here always adds its verdict to internet mail, so
    this needs the provider to skip its own check."""
    forged = f"Authentication-Results: {GMAIL_PASS}"
    assert auth(gmail(None, below=[forged]), GOOGLE).checked
    assert auth(m365(None, below=[f"Authentication-Results: {MS_PASS}"]), MICROSOFT).checked


# --- Plain words ------------------------------------------------------------------------------


def test_the_reason_in_plain_words():
    assert inbox_parse.auth_reason("no result") == "Your mail provider's check was not found"
    assert inbox_parse.auth_reason("") == "Your mail provider's check was not found"
    assert (
        inbox_parse.auth_reason("result not from the mail server")
        == "The check was not from your mail provider"
    )
    assert inbox_parse.auth_reason("spf=fail dmarc=fail") == "The sender's domain failed its check"


# --- The connection test says whether it came back checked ------------------------------------


@pytest.fixture
def inbox_on(settings, monkeypatch):
    from comms import inbox
    from core import credential_checks, features
    from core.policy import SYSTEM

    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    settings.INBOX_IMAP_HOST = "imap.mailhost.example"
    settings.INBOX_IMAP_PORT = 993
    settings.INBOX_IMAP_USER = TO
    settings.INBOX_IMAP_PASSWORD = "fictional-password"  # nosec B105 (test only)
    settings.INBOX_IMAP_FOLDER = "INBOX"
    settings.INBOX_REPLY_ADDRESS = TO
    settings.INBOX_AUTHSERV_ID = "mx.mailhost.example"
    features.set_feature(inbox.FEATURE, True, actor=SYSTEM)


def _return_tests(box, verdict: str | None):
    for message in mail.outbox:
        raw = message.message().as_bytes()
        top = b""
        if verdict:
            top = b"Authentication-Results: " + verdict.encode() + b"\r\n"
        box.deliver(
            top
            + b"Received: by mx.mailhost.example; Thu, 3 Dec 2026 10:00:00 -0500\r\n"
            + raw.replace(b"To: ", b"Delivered-To: " + message.to[0].encode() + b"\r\nTo: ", 1)
        )


@pytest.mark.django_db
@pytest.mark.parametrize("checked", [True, False])
def test_the_health_check_says_whether_the_test_email_came_back_checked(inbox_on, checked):
    from comms.tests.fake_imap import FakeMailbox

    mail.outbox = []
    inbox_reader.send_connection_test()
    sender_domain = mail.outbox[0].from_email.rpartition("@")[2].rstrip(">")
    verdict = (
        f"mx.mailhost.example; spf=pass smtp.mailfrom={sender_domain}; "
        f"dmarc=pass header.from={sender_domain}"
        if checked
        else None
    )
    box = FakeMailbox()
    _return_tests(box, verdict)
    inbox_reader.poll(factory=box.factory())
    state = InboxPollState.get()
    assert state.test_auth == ("checked" if checked else "not_checked")
    ok, words = inbox_reader.health(now=timezone.now() + datetime.timedelta(minutes=1))
    assert ok
    if checked:
        assert "came back checked" in words
    else:
        assert "came back Not checked" in words
        assert "Your mail provider's check was not found" in words
        assert "Keys and connections" in words
    # A new test starts afresh.
    inbox_reader.send_connection_test()
    assert InboxPollState.get().test_auth == ""
