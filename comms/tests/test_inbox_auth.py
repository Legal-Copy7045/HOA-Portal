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
from comms.tests.test_inbox_receiving import setup  # noqa: F401 (the shared fixture)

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


def auth(raw: bytes, trusted: str, *, stamps: bool = False) -> inbox_parse.Auth:
    return inbox_parse.parse(raw, trusted_authserv_id=trusted, provider_stamps=stamps).auth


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
    result = auth(gmail(GMAIL_PASS), "imap.mailhost.example", stamps=True)
    assert not result.checked and result.detail == inbox_parse.NOT_PROVIDER
    # Without the connection test's evidence, a header below Received is not read at all.
    result = auth(gmail(GMAIL_PASS), "imap.mailhost.example")
    assert not result.checked and result.detail == inbox_parse.NO_RESULT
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
    # The daily test keeps the last result until its own email comes back, so
    # mail read meanwhile is judged as before (owner 2026-12-04).
    inbox_reader.send_connection_test(keep_evidence=True)
    assert InboxPollState.get().test_auth == ("checked" if checked else "not_checked")
    # A check of the connection (run when it is saved, perhaps for another
    # provider) clears it: evidence never carries over (review IA-1).
    inbox_reader.send_connection_test()
    assert InboxPollState.get().test_auth == ""


# --- Public suffixes: never trust a whole country's suffix ------------------------------------


@pytest.mark.parametrize(
    ("trusted", "good", "forged"),
    [
        ("mail.example.co.uk", "mx.example.co.uk", "mx.attacker.co.uk"),
        ("imap.example.com.au", "mx1.example.com.au", "mx.attacker.com.au"),
    ],
)
def test_a_host_under_a_multi_label_public_suffix_trusts_only_its_own_domain(trusted, good, forged):
    assert inbox_parse.trusted_authserv(good, trusted)
    assert not inbox_parse.trusted_authserv(forged, trusted)
    suffix = ".".join(trusted.split(".")[-2:])
    assert not inbox_parse.trusted_authserv(suffix, trusted)
    # The parsed message too: a verdict from another .co.uk / .com.au name is not checked.
    top = f"{forged}; spf=pass smtp.mailfrom={D}; dmarc=pass header.from={D}"
    raw = _message([f"Authentication-Results: {top}", "Received: by mx; Thu, 3 Dec 2026"])
    assert auth(raw, trusted).detail == inbox_parse.NOT_PROVIDER


def test_a_registrable_domain_under_a_public_suffix_trusts_only_itself():
    assert inbox_parse.trusted_authserv("example.co.uk", "example.co.uk")
    assert not inbox_parse.trusted_authserv("attacker.co.uk", "example.co.uk")
    assert not inbox_parse.trusted_authserv("co.uk", "example.co.uk")
    assert not inbox_parse.trusted_authserv("mx.other.example", "example.com")
    assert not inbox_parse.trusted_authserv("com", "example.com")


def test_public_suffixes_come_from_the_public_suffix_list():
    """0.77.0 (owner 2026-12-05): the Public Suffix List decides, not a shape rule."""
    # A real short domain is a base like any other now ...
    assert inbox_parse.trusted_authserv("mx2.abc.de", "mx1.abc.de")
    assert not inbox_parse.trusted_authserv("mx.attacker.de", "mx1.abc.de")
    # ... while a longer public suffix, and a private one such as a hosting
    # platform's, is never trusted as a base.
    # (``*.kawasaki.jp``: every name directly under it is a public suffix.)
    assert inbox_parse.trusted_authserv("mx.foo.kawasaki.jp", "mx.foo.kawasaki.jp")
    assert not inbox_parse.trusted_authserv("mx2.foo.kawasaki.jp", "mx.foo.kawasaki.jp")
    assert not inbox_parse.trusted_authserv("attacker.github.io", "mail.github.io")
    assert inbox_parse._looks_public_suffix("co.uk")
    assert inbox_parse._looks_public_suffix("github.io")
    assert not inbox_parse._looks_public_suffix("example.co.uk")
    assert inbox_parse._looks_public_suffix("not a domain")


# --- Hostinger (the owner's provider) ---------------------------------------------------------

HOSTINGER = inbox_parse.authserv_for("imap.hostinger.com")


def hostinger(top: str | None, *, below: list[str] = ()) -> bytes:
    """Hostinger's inbound shape as assumed (not confirmed from a real message):
    its MX (mx1/mx2.hostinger.com) adds its verdict, then the mailbox server
    adds a Received line above it on delivery."""
    headers = [
        "Return-Path: <pat.owner@owners.example>",
        "Received: from mx1.hostinger.com by mailbox.hostinger.com with LMTP; "
        "Thu, 03 Dec 2026 15:00:02 +0000",
    ]
    if top is not None:
        headers.append(f"Authentication-Results: {top}")
    headers += [
        "Received: from mail.owners.example (mail.owners.example [192.0.2.10]) by "
        "mx1.hostinger.com with ESMTPS; Thu, 03 Dec 2026 15:00:01 +0000",
        *below,
    ]
    return _message(headers)


HOSTINGER_PASS = (
    f"mx1.hostinger.com; dkim=pass header.d={D} header.s=s1; "
    f"spf=pass smtp.mailfrom={SENDER}; dmarc=pass header.from={D}"
)


def test_hostinger_default_trusts_its_own_servers():
    """Once its connection test showed it stamps inbound mail (``stamps``)."""
    assert HOSTINGER == "imap.hostinger.com"
    assert auth(hostinger(HOSTINGER_PASS), HOSTINGER, stamps=True).checked
    mx2 = HOSTINGER_PASS.replace("mx1.hostinger.com", "mx2.hostinger.com")
    assert auth(hostinger(mx2), HOSTINGER, stamps=True).checked
    # Another provider's name, a forged pass lower down, and a DMARC fail.
    other = HOSTINGER_PASS.replace("mx1.hostinger.com", "mx.hostinger.com.evil.example")
    assert not auth(hostinger(other), HOSTINGER, stamps=True).checked
    failing = f"mx1.hostinger.com; spf=fail smtp.mailfrom={D}; dmarc=fail header.from={D}"
    forged = f"Authentication-Results: {HOSTINGER_PASS}"
    assert not auth(hostinger(failing, below=[forged]), HOSTINGER, stamps=True).checked


def hostinger_real(top: str | None, *, below: list[str] = ()) -> bytes:
    """Hostinger's inbound shape as seen on a real message (owner
    2026-12-04, names and addresses here fictional): the inbound server
    writes its verdict as <region>-smtpin<n>.hostinger.io at the very top,
    above its own Received line."""
    headers = ["Return-Path: <pat.owner@owners.example>", "Delivered-To: board@oakcreek.example"]
    if top is not None:
        headers.append(f"Authentication-Results: {top}")
    headers += [
        "Received: from mail.owners.example (mail.owners.example [192.0.2.10]) by "
        "de-fra-smtpin3.hostinger.io (mx.hostinger.com) with ESMTPS; "
        "Thu, 03 Dec 2026 15:00:01 +0000",
        *below,
    ]
    return _message(headers)


HOSTINGER_IO_PASS = (
    f"de-fra-smtpin3.hostinger.io; dkim=pass header.d={D} header.s=s1; "
    f'arc=pass ("example:s=a:i=1"); dmarc=pass (policy=none) header.from={D}; '
    f"spf=pass (de-fra-smtpin3.hostinger.io: domain of {SENDER} designates 192.0.2.10 "
    f"as permitted sender) smtp.mailfrom={SENDER}"
)


def test_hostinger_real_shape_is_checked_without_any_setting():
    """Owner 2026-12-04: every email showed Not checked because Hostinger's
    inbound servers stamp under hostinger.io, not hostinger.com."""
    assert auth(hostinger_real(HOSTINGER_IO_PASS), HOSTINGER).checked
    other_region = HOSTINGER_IO_PASS.replace("de-fra-smtpin3", "us-bos-smtpin1")
    assert auth(hostinger_real(other_region), HOSTINGER).checked
    assert inbox_parse.trusted_authserv("hostinger.io", HOSTINGER)


@pytest.mark.parametrize(
    "authserv",
    ["mx.hostinger.io.evil.example", "hostinger.io.example", "evilhostinger.io", "hostinger.co"],
)
def test_hostinger_io_trust_is_only_under_that_exact_domain(authserv):
    lie = HOSTINGER_IO_PASS.replace("de-fra-smtpin3.hostinger.io;", f"{authserv};", 1)
    assert not auth(hostinger_real(lie), HOSTINGER).checked
    assert not inbox_parse.trusted_authserv(authserv, HOSTINGER)


def test_hostinger_io_trust_is_never_given_to_another_provider():
    assert not inbox_parse.trusted_authserv("de-fra-smtpin3.hostinger.io", "mail.mailhost.example")
    assert not inbox_parse.trusted_authserv("de-fra-smtpin3.hostinger.io", "mx.google.com")


def test_hostinger_io_failing_or_forged_lower_is_not_checked():
    failing = f"de-fra-smtpin3.hostinger.io; spf=fail smtp.mailfrom={D}; dmarc=fail header.from={D}"
    forged = f"Authentication-Results: {HOSTINGER_IO_PASS}"
    assert not auth(hostinger_real(failing, below=[forged]), HOSTINGER).checked
    # Hostinger added nothing: a sender's header below its Received never counts.
    assert not auth(hostinger_real(None, below=[forged]), HOSTINGER).checked


def test_a_forged_header_on_a_message_the_provider_did_not_stamp_never_counts():
    """Security review 0.71.0: a provider that adds no Authentication-Results
    of its own (to any message, or to this one) leaves the sender's forged
    header topmost. Unless the provider is known to stamp every message
    (Gmail, Microsoft 365) or its connection test came back with its own
    header, only a header above the first Received line counts."""
    forged = f"Authentication-Results: {HOSTINGER_PASS}"
    assert not auth(hostinger(None, below=[forged]), HOSTINGER).checked
    # The provider's own header where Hostinger puts it is not trusted either
    # until the connection test has shown that it stamps.
    assert not auth(hostinger(HOSTINGER_PASS), HOSTINGER).checked
    # Any other provider by its IMAP host: the same.
    generic = "mail.mailhost.example"
    lie = HOSTINGER_PASS.replace("mx1.hostinger.com", "mx.mailhost.example")
    plain = _message(
        [
            "Received: from relay.owners.example by mx.mailhost.example; "
            "Thu, 03 Dec 2026 15:00:01 +0000",
            f"Authentication-Results: {lie}",
        ]
    )
    assert not auth(plain, generic).checked
    # Above the first Received line (the receiving server's own place) it counts.
    on_top = _message(
        [
            f"Authentication-Results: {lie}",
            "Received: from relay.owners.example by mx.mailhost.example; "
            "Thu, 03 Dec 2026 15:00:01 +0000",
        ]
    )
    assert auth(on_top, generic).checked


@pytest.mark.parametrize(
    ("detail", "stamps"),
    [
        ("", False),
        (inbox_parse.NO_RESULT, False),
        (inbox_parse.NOT_PROVIDER, False),
        ("spf=pass dkim=pass dmarc=pass", True),
        ("spf=fail dmarc=fail", True),
    ],
)
def test_provider_stamps_comes_only_from_the_test_email_carrying_its_header(detail, stamps):
    state = InboxPollState(test_auth="checked" if detail else "", test_auth_detail=detail)
    assert inbox_reader.provider_stamps(state) is stamps


def test_the_connection_test_email_is_read_wherever_the_provider_put_its_header():
    """The evidence itself: the portal's test email (its token checked by the
    reader) is read with the provider's header below its own Received line."""
    raw = hostinger(HOSTINGER_PASS).replace(
        b"From: Pat Owner", b"X-Portal-Inbox-Test: tok123\r\nFrom: Pat Owner", 1
    )
    parsed = inbox_parse.parse(raw, trusted_authserv_id=HOSTINGER)
    assert parsed.test_token and parsed.auth.checked


@pytest.mark.django_db
def test_a_checked_coded_reply_through_hostinger_lands_on_its_thread(settings, setup):  # noqa: F811
    """End to end through the reader: IMAP host imap.hostinger.com, no
    authserv-id set, Hostinger's verdict below its own Received line."""
    from comms.models import InboundEmail, InboxAuth, InboxState, ThreadMessage
    from comms.tests import test_inbox_receiving as r
    from comms.tests.fake_imap import FakeMailbox
    from core.scoping import system_access

    w = setup
    settings.INBOX_IMAP_HOST = "imap.hostinger.com"
    settings.INBOX_AUTHSERV_ID = ""
    # The connection test came back carrying Hostinger's own header.
    state = InboxPollState.get()
    state.test_auth, state.test_auth_detail = "checked", "spf=pass dkim=pass dmarc=pass"
    state.save()
    reply_to = f"board+{r.code_for(w)}@{r.DOMAIN}"
    domain = r.OWNER_ADDR.rpartition("@")[2]
    top = (
        f"mx1.hostinger.com; dkim=pass header.d={domain}; spf=pass smtp.mailfrom={domain}; "
        f"dmarc=pass header.from={domain}"
    )
    raw = r.raw_email(to=reply_to, auth="none", message_id="<hg1@mail.example>")
    raw = (
        b"Received: from mx1.hostinger.com by mailbox.hostinger.com with LMTP; "
        b"Thu, 03 Dec 2026 15:00:02 +0000\r\n" + f"Authentication-Results: {top}\r\n".encode() + raw
    )
    box = FakeMailbox()
    box.deliver(raw)
    inbox_reader.poll(factory=box.factory())
    with system_access("test"):
        email = InboundEmail.objects.get(message_id="hg1@mail.example")
        message = ThreadMessage.objects.get(pk=email.thread_message_id)
    assert email.auth == InboxAuth.CHECKED and email.state == InboxState.ON_THREAD
    assert message.author == w["owner"] and message.added_by_id is None


@pytest.mark.django_db
def test_the_daily_test_keeps_the_evidence_and_a_connection_check_clears_it(inbox_on):
    # Security review IA-1: the daily job keeps provider_stamps' evidence; the
    # check that runs when the connection is saved starts again.
    state = InboxPollState.get()
    state.test_auth, state.test_auth_detail = "checked", "spf=pass dkim=pass dmarc=pass"
    state.save()
    assert inbox_reader.provider_stamps(InboxPollState.get())
    inbox_reader.daily(now=timezone.now())
    assert inbox_reader.provider_stamps(InboxPollState.get())
    inbox_reader.send_connection_test()
    assert not inbox_reader.provider_stamps(InboxPollState.get())
