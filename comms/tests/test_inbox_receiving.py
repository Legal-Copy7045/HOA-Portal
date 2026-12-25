"""The association inbox, part 1 (receiving, 0.70.0): reply codes, the
three-part match, safe reading of hostile mail, attachments, noise, the
reader against a fake IMAP server (no network, fictional mail only), junk,
blocking, purge and retention, health, and who may see and act.

Spec: docs/claude/inbox-spec.md; contract: docs/claude/inbox.md."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.storage import default_storage
from django.core.mail import EmailMessage
from django.http import Http404
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox, inbox_match, inbox_parse, inbox_reader, inbox_receive
from comms.models import (
    InboundAttachment,
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxAuth,
    InboxBlockedSender,
    InboxHold,
    InboxPollState,
    InboxReplyCode,
    InboxState,
    InboxTopicAddress,
    InboxTopicKind,
    ThreadMessage,
)
from comms.tests.fake_imap import FakeMailbox
from community import services as community
from community.models import Account, CommunityProfile, Person, Role
from community.tests.factories import LotFactory, UserFactory, enroll_totp, make_member
from core import features, policy
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from operations import services as operations
from operations.models import OwnerRequest

pytestmark = pytest.mark.django_db

DOMAIN = "oakcreek.example"
REPLY = f"board@{DOMAIN}"
OWNER_ADDR = "pat.owner@mail.example"
OTHER_ADDR = "sam.neighbor@mail.example"
AUTH_OK = (
    "mx.mailhost.example; spf=pass smtp.mailfrom={d}; dkim=pass header.d={d}; "
    "dmarc=pass header.from={d}"
)


# --- Fixtures --------------------------------------------------------------------------------


@pytest.fixture
def setup(settings, monkeypatch):
    from core import credential_checks

    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    settings.INBOX_IMAP_HOST = "imap.mailhost.example"
    settings.INBOX_IMAP_PORT = 993
    settings.INBOX_IMAP_USER = REPLY
    settings.INBOX_IMAP_PASSWORD = "fictional-password"  # nosec B105 (test only)
    settings.INBOX_IMAP_FOLDER = "INBOX"
    settings.INBOX_REPLY_ADDRESS = REPLY
    settings.INBOX_AUTHSERV_ID = "mx.mailhost.example"
    features.set_feature(inbox.FEATURE, True, actor=SYSTEM)
    lot, other_lot = LotFactory(), LotFactory()
    owner = make_member(lots=[lot], email=OWNER_ADDR)
    other = make_member(lots=[other_lot], email=OTHER_ADDR)
    req = operations.submit_request(
        lot=lot,
        request_type="maintenance",
        subject="Broken fence",
        description="The fence by the pond is down.",
        actor=owner,
    )
    other_req = operations.submit_request(
        lot=other_lot,
        request_type="maintenance",
        subject="Street light",
        description="Out since Tuesday.",
        actor=other,
    )
    with system_access("test"):
        arc_topic = InboxTopicAddress.objects.create(
            local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
        )
        InboxTopicAddress.objects.create(local_part="finance", kind=InboxTopicKind.FINANCE)
    return {
        "lot": lot,
        "owner": owner,
        "owner_person": owner.person,
        "other": other,
        "req": req,
        "other_req": other_req,
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "arc_topic": arc_topic,
    }


def raw_email(
    *,
    to=REPLY,
    sender=OWNER_ADDR,
    subject="Re: your request",
    body="Thanks, the fence is still down.",
    auth="ok",
    message_id="<m1@mail.example>",
    in_reply_to="",
    headers="",
    content_type="text/plain; charset=utf-8",
    extra_auth_below="",
) -> bytes:
    domain = sender.rpartition("@")[2]
    lines = []
    if auth == "ok":
        lines.append(f"Authentication-Results: {AUTH_OK.format(d=domain)}")
    elif auth == "fail":
        lines.append(
            f"Authentication-Results: mx.mailhost.example; spf=fail smtp.mailfrom={domain}; "
            f"dkim=none; dmarc=fail header.from={domain}"
        )
    lines += [
        "Received: from mail.example by mx.mailhost.example; Thu, 03 Dec 2026 10:00:01 -0500",
        f"Delivered-To: {to}",
        f"From: Pat Owner <{sender}>",
        f"To: {to}",
        f"Subject: {subject}",
        "Date: Thu, 03 Dec 2026 10:00:00 -0500",
        f"Message-ID: {message_id}",
    ]
    if extra_auth_below:
        lines.append(f"Authentication-Results: {extra_auth_below}")
    if in_reply_to:
        lines += [f"In-Reply-To: {in_reply_to}", f"References: {in_reply_to}"]
    if headers:
        lines += headers.strip().split("\n")
    lines += ["MIME-Version: 1.0", f"Content-Type: {content_type}", ""]
    return ("\r\n".join(lines) + "\r\n" + body).encode()


def receive(raw: bytes, now=None):
    """Classify, match and store one message as the reader does."""
    parsed = inbox_parse.parse(raw, trusted_authserv_id="mx.mailhost.example")
    with system_access("test"):
        route = inbox_match.classify(parsed)
    if route.skip:
        return None
    match = inbox_match.match(parsed, route, now=now)
    email, _new = inbox_receive.store(parsed, raw, route, match, now=now)
    return email


def code_for(w, person=None, req=None) -> str:
    return inbox.issue_reply_code(person or w["owner_person"], "request", (req or w["req"]).pk)


def thread_messages(req):
    with system_access("test"):
        return list(ThreadMessage.objects.filter(subject_kind="request", subject_id=req.pk))


# --- Reply codes -----------------------------------------------------------------------------


def test_reply_code_is_random_twelve_characters_once_per_person_and_thread(setup):
    w = setup
    code = code_for(w)
    assert len(code) == 12 and inbox.CODE_RE.match(code)
    assert code_for(w) == code  # the same person and thread: the same code
    other_code = inbox.issue_reply_code(w["other"].person, "request", w["req"].pk)
    assert other_code != code
    assert inbox.reply_address(w["owner_person"], "request", w["req"].pk) == (
        f"board+{code}@{DOMAIN}"
    )
    with system_access("test"):
        row = InboxReplyCode.objects.get(code=code)
    with pytest.raises(AppendOnlyError):
        row.save()


def test_code_in_reads_only_the_reply_address(setup):
    code = code_for(setup)
    assert inbox.code_in(f"board+{code}@{DOMAIN}") == code
    assert inbox.code_in(f"BOARD+{code.upper()}@{DOMAIN.upper()}") == code
    assert inbox.code_in(f"board+{code}@elsewhere.example") == ""
    assert inbox.code_in(f"arc+{code}@{DOMAIN}") == ""
    assert inbox.code_in(f"board+short@{DOMAIN}") == ""


# --- The three-part match --------------------------------------------------------------------


def test_a_checked_reply_from_the_known_address_lands_on_its_thread(setup):
    w = setup
    email = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}"))
    assert email.thread_message_id and email.state == InboxState.ON_THREAD
    assert email.auth == InboxAuth.CHECKED
    message = ThreadMessage.objects.get(pk=email.thread_message_id)
    assert message.author == w["owner"] and not message.internal
    assert message.inbound_email_id == email.pk and message.added_by_id is None
    assert message.body == "Thanks, the fence is still down."
    with system_access("test"):
        action = InboxAction.objects.get(email=email)
    assert action.kind == InboxActionKind.ADD_TO_ITEM and action.thread_message == message
    event = AuditEvent.objects.get(action="inbox.add_to_thread")
    assert event.metadata["automatic"] is True and OWNER_ADDR not in str(event.metadata)


def test_a_faked_sender_never_lands_on_a_thread(setup):
    w = setup
    # Same From address and a valid code, but the receiving server could not
    # confirm the sender.
    email = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}", auth="fail"))
    assert email.thread_message_id is None and email.hold == InboxHold.NOT_CHECKED
    assert email.auth == InboxAuth.NOT_CHECKED
    assert thread_messages(w["req"]) == []


def test_a_forged_authentication_header_from_the_sender_counts_for_nothing(setup):
    w = setup
    forged = AUTH_OK.format(d="mail.example")
    # The receiving server's own header failed; the sender's passing one
    # (even with the server's name) lower down never counts.
    email = receive(
        raw_email(to=f"board+{code_for(w)}@{DOMAIN}", auth="fail", extra_auth_below=forged)
    )
    assert email.hold == InboxHold.NOT_CHECKED
    # No header from the receiving server; the sender added one under its own name.
    email = receive(
        raw_email(
            to=f"board+{code_for(w)}@{DOMAIN}",
            auth="none",
            message_id="<m3@mail.example>",
            extra_auth_below=forged.replace("mx.mailhost.example", "mx.mail.example"),
        )
    )
    assert email.hold == InboxHold.NOT_CHECKED
    # Below the first Received line and no proof the provider stamps its own:
    # not read at all (security review 0.71.0).
    assert email.auth_reason == inbox_parse.REASON_NOT_FOUND
    # A topmost header from some other server's name is not trusted either.
    raw = raw_email(
        to=f"board+{code_for(w)}@{DOMAIN}",
        auth="none",
        message_id="<m2@mail.example>",
        headers=f"X-Dummy: 1\nAuthentication-Results: {forged.replace('mx.mailhost', 'evil')}",
    )
    parsed = inbox_parse.parse(raw, trusted_authserv_id="mx.mailhost.example")
    assert not parsed.auth.checked


def test_a_forwarded_reply_from_someone_else_goes_to_the_inbox(setup):
    w = setup
    raw = raw_email(to=f"board+{code_for(w)}@{DOMAIN}", sender="friend@other.example")
    email = receive(raw)
    assert email.hold == InboxHold.UNKNOWN_SENDER and email.thread_message_id is None
    # The code's owner is not recorded as the sender (CodeRabbit sweep).
    with system_access("t"):
        assert list(email.people.values_list("person", flat=True)) == []


def test_another_owners_code_links_only_the_real_sender(setup):
    w = setup
    email = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}", sender=OTHER_ADDR))
    with system_access("t"):
        linked = set(email.people.values_list("person__email", flat=True))
    assert OWNER_ADDR not in linked


def test_another_owners_code_is_refused(setup):
    w = setup
    # The other owner writes with a code issued to the first owner.
    email = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}", sender=OTHER_ADDR))
    assert email.hold == InboxHold.UNKNOWN_SENDER
    assert thread_messages(w["req"]) == []


def test_a_code_from_another_thread_is_refused(setup, tagging):
    w = setup
    # The code says request A; the email replies to a portal email about B.
    from core.email import mail_about

    with mail_about(inbox.thread_about("request"), w["other_req"].pk):
        EmailMessage("x", "y", None, [OWNER_ADDR]).send()
    message_id = mail.outbox[-1].extra_headers["Message-ID"]
    email = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}", in_reply_to=message_id))
    assert email.hold == InboxHold.NO_MATCH
    assert thread_messages(w["req"]) == [] and thread_messages(w["other_req"]) == []


def test_an_unknown_code_matches_nothing(setup):
    email = receive(raw_email(to=f"board+abcdefghjkmn@{DOMAIN}"))
    assert email.hold == InboxHold.NO_MATCH


@pytest.fixture
def tagging(settings):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    mail.outbox = []
    return settings


def test_a_reply_without_a_code_matches_by_message_id(setup, tagging):
    w = setup
    from core.email import mail_about

    with mail_about(inbox.thread_about("request"), w["req"].pk):
        EmailMessage("New message", "Open the portal.", None, [OWNER_ADDR]).send()
    message_id = mail.outbox[-1].extra_headers["Message-ID"]
    email = receive(raw_email(to=REPLY, in_reply_to=message_id))
    assert email.thread_message_id is not None and email.outgoing_id is not None


def test_a_forged_message_id_token_matches_nothing(setup, tagging):
    w = setup
    from core.email import mail_about

    with mail_about(inbox.thread_about("request"), w["req"].pk):
        EmailMessage("New message", "Open the portal.", None, [OWNER_ADDR]).send()
    message_id = mail.outbox[-1].extra_headers["Message-ID"]
    ref = mail.outbox[-1].extra_headers["X-Portal-Ref"]
    forged = message_id.replace(ref, ref[:-16] + "0" * 16)  # a broken signature
    assert forged != message_id
    email = receive(raw_email(to=REPLY, in_reply_to=forged))
    assert email.thread_message_id is None


def test_replies_to_vote_emails_are_held(setup, tagging):
    from core.email import mail_about

    with mail_about("ballot", 5):
        EmailMessage("Your ballot", "Vote in the portal.", None, [OWNER_ADDR]).send()
    message_id = mail.outbox[-1].extra_headers["Message-ID"]
    email = receive(raw_email(to=REPLY, in_reply_to=message_id, body="I vote yes"))
    assert email.hold == InboxHold.VOTE_REPLY and email.thread_message_id is None


def test_view_only_contacts_and_former_owners_are_held(setup):
    w = setup
    viewer = UserFactory(email="viewer@mail.example")
    person = community.record_person(display_name="Viewer", actor=SYSTEM)
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(user=viewer, email="viewer@mail.example")
        account = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
    person.refresh_from_db()
    enroll_totp(viewer)
    community.add_account_contact(account, person=person, kind="view_only", actor=SYSTEM)
    code = inbox.issue_reply_code(person, "request", w["req"].pk)
    email = receive(raw_email(to=f"board+{code}@{DOMAIN}", sender="viewer@mail.example"))
    assert email.hold == InboxHold.CANNOT_POST


def test_a_person_without_a_login_is_held(setup):
    w = setup
    person = community.record_person(display_name="No Login", actor=SYSTEM)
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(email="nologin@mail.example")
    person.refresh_from_db()
    code = inbox.issue_reply_code(person, "request", w["req"].pk)
    email = receive(raw_email(to=f"board+{code}@{DOMAIN}", sender="nologin@mail.example"))
    assert email.hold == InboxHold.CANNOT_POST


def test_a_board_member_replying_by_email_posts_a_public_reply(setup):
    """D185 (0.86.0): "a reply is a reply and should be seen by all" (it was
    an internal note from 0.70.0 to 0.85.0)."""
    w = setup
    board = w["board"]
    code = inbox.issue_reply_code(board.person, "request", w["req"].pk)
    email = receive(raw_email(to=f"board+{code}@{DOMAIN}", sender=board.email))
    message = ThreadMessage.objects.get(pk=email.thread_message_id)
    assert message.author == board and not message.internal and message.as_board


def test_at_most_twenty_an_hour_from_one_sender_reach_threads(setup):
    w = setup
    to = f"board+{code_for(w)}@{DOMAIN}"
    for n in range(inbox.RATE_PER_HOUR):
        assert receive(raw_email(to=to, message_id=f"<r{n}@mail.example>")).thread_message_id
    held = receive(raw_email(to=to, message_id="<r-last@mail.example>"))
    assert held.hold == InboxHold.RATE_LIMIT


def test_a_reply_after_the_item_closed_is_added_and_marked(setup):
    w = setup
    with system_access("test"):
        OwnerRequest.objects.filter(pk=w["req"].pk).update(state="closed")
    email = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}"))
    assert email.thread_message_id and email.after_closed


# --- What is imported ------------------------------------------------------------------------


def test_only_the_reply_address_and_listed_topics_are_imported(setup):
    assert receive(raw_email(to=f"random@{DOMAIN}")) is None
    assert receive(raw_email(to=f"acr@{DOMAIN}", message_id="<t1@x>")) is None  # a typo
    assert receive(raw_email(to="board@elsewhere.example", message_id="<t2@x>")) is None
    topic = receive(raw_email(to=f"arc@{DOMAIN}", message_id="<t3@x>", subject="New shed"))
    assert topic.topic_kind == InboxTopicKind.ARC and topic.hold == InboxHold.TOPIC
    general = receive(raw_email(to=REPLY, message_id="<t4@x>", subject="A question"))
    assert general.topic_kind == InboxTopicKind.GENERAL and general.hold == InboxHold.TOPIC


def test_unknown_senders_go_to_other_email(setup):
    email = receive(raw_email(to=f"arc@{DOMAIN}", sender="promo@shop.example"))
    assert email.hold == InboxHold.OTHER


def test_blocked_senders_and_domains_are_not_imported(setup):
    w = setup
    inbox_receive.block_sender("promo@shop.example", w["board"])
    assert receive(raw_email(sender="promo@shop.example")) is None
    inbox_receive.block_sender("@spam.example", w["board"])
    assert receive(raw_email(sender="anyone@spam.example", message_id="<b2@x>")) is None
    assert receive(raw_email(sender="anyone@sub.spam.example", message_id="<b3@x>"))
    event = AuditEvent.objects.filter(action="inbox.blocked").first()
    assert "spam.example" not in str(event.metadata) and event.metadata["domain"] is True


def test_known_owners_vendors_and_own_domain_cannot_be_blocked(setup):
    w = setup
    for value in (OWNER_ADDR, "@mail.example", f"x@{DOMAIN}"):
        with pytest.raises(inbox.InboxError):
            inbox_receive.block_sender(value, w["board"])
    from operations.models import Vendor

    Vendor.objects.create(name="Fence Co", email="office@fenceco.example")
    with pytest.raises(inbox.InboxError):
        inbox_receive.block_sender("office@fenceco.example", w["board"])
    with system_access("test"):
        assert not InboxBlockedSender.objects.exists()


def test_who_may_block_and_unblock(setup):
    w = setup
    manager = make_member(roles=[Role.MANAGER])
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    auditor = make_member(roles=[Role.AUDITOR])
    for user in (reviewer, auditor, w["owner"]):
        with pytest.raises(PermissionDenied):
            inbox_receive.block_sender("a@junk.example", user)
    block = inbox_receive.block_sender("a@junk.example", manager)
    with pytest.raises(PermissionDenied):
        inbox_receive.unblock_sender(block, manager)  # the block list is the board's
    inbox_receive.unblock_sender(block, w["board"])
    assert receive(raw_email(sender="a@junk.example"))


# --- Duplicates and noise --------------------------------------------------------------------


def test_the_same_email_twice_is_kept_once(setup):
    w = setup
    raw = raw_email(to=f"board+{code_for(w)}@{DOMAIN}")
    first = receive(raw)
    again = receive(raw)
    assert first.pk == again.pk
    with system_access("test"):
        assert InboundEmail.objects.count() == 1
    assert len(thread_messages(w["req"])) == 1


@pytest.mark.parametrize(
    "headers,subject",
    [
        ("Auto-Submitted: auto-replied", "Re: your request"),
        ("X-Autoreply: yes", "Re: your request"),
        ("", "Out of Office: back Monday"),
        ("", "Automatic reply: away"),
        ("Precedence: auto_reply", "Re: your request"),
    ],
)
def test_auto_replies_are_filed_without_a_thread_message(setup, headers, subject):
    w = setup
    email = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}", headers=headers, subject=subject))
    assert email.state == InboxState.FILED and email.noise == "auto_reply"
    assert email.thread_message_id is None and thread_messages(w["req"]) == []


def test_bounces_are_filed(setup):
    raw = raw_email(
        sender="mailer-daemon@mx.mailhost.example",
        content_type='multipart/report; report-type=delivery-status; boundary="b"',
        body="--b\r\nContent-Type: text/plain\r\n\r\nDelivery failed\r\n--b--\r\n",
    )
    email = receive(raw)
    assert email.state == InboxState.FILED and email.noise == "bounce"


# --- Content made harmless -------------------------------------------------------------------


HTML_BODY = """<html><head><style>p{color:red}</style><script>alert(1)</script></head>
<body><p>Hello <b>board</b>,</p><p>See <a href="https://evil.example/x">this page</a>
and <a href="javascript:alert(2)">click</a>.</p>
<img src="https://tracker.example/pixel.gif" width=1 height=1>
<blockquote>old text</blockquote></body></html>"""


def test_html_remote_images_and_links_are_made_harmless(setup):
    raw = raw_email(content_type="text/html; charset=utf-8", body=HTML_BODY)
    parsed = inbox_parse.parse(raw)
    assert "<" not in parsed.text and "script" not in parsed.text and "alert" not in parsed.text
    assert "color:red" not in parsed.text and "tracker.example" not in parsed.text
    assert "this page (https://evil.example/x)" in parsed.text  # plain text, not a link
    assert "javascript" not in parsed.text
    assert parsed.text.startswith("Hello board,")


def test_control_and_direction_characters_are_removed():
    raw = raw_email(body="Pay \u202eexe.pdf now\u0007\u200b please")
    parsed = inbox_parse.parse(raw)
    assert "\u202e" not in parsed.text and "\u0007" not in parsed.text
    assert "\u200b" not in parsed.text


@pytest.mark.parametrize(
    "body",
    [
        "Yes, Tuesday works.\n\nOn Mon, Dec 1, 2026 at 9:00 AM Board <board@x> wrote:\n"
        "> Can we visit?",
        "Yes, Tuesday works.\n\n-----Original Message-----\nFrom: Board\nSent: Monday\n",
        "Yes, Tuesday works.\n\nFrom: Board <board@x>\nSent: Monday\nTo: Pat\nSubject: visit",
        "Yes, Tuesday works.\n-- \nPat Owner\n555 Fictional Lane",
        "Yes, Tuesday works.\n\nSent from my iPhone",
        "Yes, Tuesday works.\n> quoted\n> more",
    ],
)
def test_quotes_and_signatures_are_trimmed(body):
    assert inbox_parse.parse(raw_email(body=body)).text == "Yes, Tuesday works."


def test_trimming_never_leaves_nothing():
    assert inbox_parse.parse(raw_email(body="> only a quote")).text == "> only a quote"


def test_encrypted_mail_is_kept_unopened(setup):
    raw = raw_email(
        content_type='multipart/encrypted; protocol="application/pgp-encrypted"; boundary="b"',
        body="--b\r\nContent-Type: application/pgp-encrypted\r\n\r\nVersion: 1\r\n--b--\r\n",
    )
    email = receive(raw)
    assert email.encrypted and email.text == inbox_parse.ENCRYPTED


# --- Attachments -----------------------------------------------------------------------------

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _with_attachment(filename: str, ctype: str, data: bytes, text: str = "Photo attached."):
    import base64

    encoded = base64.b64encode(data).decode()
    body = (
        "--b\r\nContent-Type: text/plain\r\n\r\n"
        f"{text}\r\n--b\r\nContent-Type: {ctype}\r\nContent-Transfer-Encoding: base64\r\n"
        f'Content-Disposition: attachment; filename="{filename}"\r\n\r\n{encoded}\r\n--b--\r\n'
    )
    return raw_email(content_type='multipart/mixed; boundary="b"', body=body)


def test_a_clean_attachment_is_stored_privately_and_scanned(setup):
    email = receive(_with_attachment("fence.png", "image/png", PNG))
    with system_access("test"):
        attachment = InboundAttachment.objects.get(email=email)
    assert not attachment.quarantined and attachment.content_type == "image/png"
    assert attachment.file.name.startswith("inbox/attachments/")
    assert "fence" in attachment.original_filename


def test_a_bad_attachment_is_quarantined_and_never_served(setup):
    email = receive(_with_attachment("invoice.exe", "application/octet-stream", b"MZ\x90\x00"))
    with system_access("test"):
        attachment = InboundAttachment.objects.get(email=email)
    assert attachment.quarantined and attachment.quarantine_reason == "type"
    assert not attachment.file and not inbox_receive.downloadable(attachment)


def test_an_infected_attachment_is_quarantined(setup, monkeypatch):
    from documents import scanning
    from documents.models import ScanResult

    monkeypatch.setattr(
        scanning, "scan", lambda f: scanning.ScanOutcome(ScanResult.INFECTED, "clamd")
    )
    email = receive(_with_attachment("fence.png", "image/png", PNG))
    with system_access("test"):
        attachment = InboundAttachment.objects.get(email=email)
    assert attachment.quarantined and attachment.quarantine_reason == "infected"
    assert not attachment.file and not inbox_receive.downloadable(attachment)
    assert email.text == "Photo attached."  # the email itself is kept


def test_attachments_only_email_is_kept(setup):
    import base64

    body = (
        "--b\r\nContent-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n"
        'Content-Disposition: attachment; filename="a.png"\r\n\r\n'
        f"{base64.b64encode(PNG).decode()}\r\n--b--\r\n"
    )
    email = receive(raw_email(content_type='multipart/mixed; boundary="b"', body=body))
    assert email.text == inbox_parse.ATTACHMENTS_ONLY and email.attachments_only


def test_attachments_over_the_limit_are_not_kept(monkeypatch):
    monkeypatch.setattr(inbox_parse, "MAX_ATTACHMENT_BYTES", 100)
    parsed = inbox_parse.parse(_with_attachment("big.png", "image/png", PNG + b"\x00" * 200))
    assert parsed.attachments == [] and parsed.attachments_dropped == 1


# --- The reader against a fake mailbox --------------------------------------------------------


def test_the_reader_imports_moves_and_deletes_nothing(setup):
    w = setup
    box = FakeMailbox()
    box.deliver(raw_email(to=f"board+{code_for(w)}@{DOMAIN}"))  # a reply
    box.deliver(raw_email(to=f"someone@{DOMAIN}", message_id="<n1@x>"))  # not for the portal
    box.deliver(raw_email(to=REPLY, message_id="<n2@x>", headers="X-Spam-Flag: YES"))
    result = inbox_reader.poll(factory=box.factory())
    assert result["state"] == "ok" and result["read"] == 3 and result["landed"] == 1
    assert result["imported"] == 1 and result["skipped"] == 2
    assert len(box.folders["Portal imported"]) == 1
    assert len(box.folders["INBOX"]) == 2  # left where they were
    assert not any(flags for _raw, flags in box.folders["INBOX"].values())  # not even marked read
    assert not box.deleted_anything()
    # The next read does not read them again.
    again = inbox_reader.poll(factory=box.factory())
    assert again["read"] == 0
    event = AuditEvent.objects.filter(action="inbox.read").first()
    assert event.metadata["landed"] == 1 and OWNER_ADDR not in str(event.metadata)


def test_without_move_the_reader_copies_and_only_marks_read(setup):
    box = FakeMailbox(move=False)
    box.deliver(raw_email(to=REPLY))
    inbox_reader.poll(factory=box.factory())
    assert len(box.folders["Portal imported"]) == 1
    assert box.folders["INBOX"][1][1] == {"\\Seen"}
    assert not box.deleted_anything()


def test_a_wrong_password_fails_the_read_and_the_health_check(setup):
    box = FakeMailbox(password="other")  # nosec B106 (fictional)
    result = inbox_reader.poll(factory=box.factory())
    assert result["state"] == "failed" and result["code"] == "auth"
    later = timezone.now() + datetime.timedelta(minutes=31)
    ok, words = inbox_reader.health(now=later)
    assert not ok and "re-enter the password" in words
    assert "manage.py" not in words and ".sh" not in words  # D117


def test_health_is_green_after_a_read_and_red_after_thirty_minutes(setup):
    box = FakeMailbox()
    inbox_reader.poll(factory=box.factory())
    assert inbox_reader.health()[0]
    assert not inbox_reader.health(now=timezone.now() + datetime.timedelta(minutes=31))[0]


def test_health_is_hidden_while_off_and_not_connected(settings):
    settings.INBOX_IMAP_HOST = ""
    assert inbox_reader.health() is None


def test_junk_deleted_in_the_inbox_moves_to_trash(setup, django_capture_on_commit_callbacks):
    w = setup
    box = FakeMailbox()
    box.deliver(raw_email(sender="promo@shop.example", message_id="<junk1@shop.example>"))
    inbox_reader.poll(factory=box.factory())
    with system_access("test"):
        email = InboundEmail.objects.get(message_id="junk1@shop.example")
    assert email.hold == InboxHold.OTHER
    original = email.original.name
    with django_capture_on_commit_callbacks(execute=True):
        inbox_receive.delete_junk(email, w["board"])
    assert inbox.current_state(email) == InboxState.JUNK_DELETED
    assert not default_storage.exists(original)
    inbox_reader.poll(factory=box.factory())
    assert len(box.folders["Trash"]) == 1 and not box.folders["Portal imported"]
    assert not box.deleted_anything()
    event = AuditEvent.objects.get(action="inbox.junk_deleted")
    assert "shop.example" not in str(event.metadata)


def test_records_cannot_be_deleted(setup):
    w = setup
    on_thread = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}"))
    from_known = receive(raw_email(to=f"arc@{DOMAIN}", message_id="<k2@x>"))
    for email in (on_thread, from_known):
        with pytest.raises(inbox.InboxError):
            inbox_receive.delete_junk(email, w["board"])
    junk = receive(raw_email(sender="promo@shop.example", message_id="<k3@x>"))
    for user in (make_member(roles=[Role.AUDITOR]), make_member(roles=[Role.ARC_REVIEWER])):
        with pytest.raises(PermissionDenied):
            inbox_receive.delete_junk(junk, user)


def test_the_connection_test_sends_to_a_fresh_code_and_each_topic(setup):
    mail.outbox = []
    result = inbox_reader.send_connection_test()
    assert result["sent"] == 3
    sent_to = sorted(m.to[0] for m in mail.outbox)
    assert f"arc@{DOMAIN}" in sent_to and f"finance@{DOMAIN}" in sent_to
    code_address = next(a for a in sent_to if a.startswith("board+"))
    assert inbox.CODE_RE.match(code_address.split("+")[1].split("@")[0])
    # Only two of them come back: the health check names the missing one.
    box = FakeMailbox()
    for message in mail.outbox:
        if message.to[0] != f"finance@{DOMAIN}":
            box.deliver(
                message.message()
                .as_bytes()
                .replace(b"To: ", b"Delivered-To: " + message.to[0].encode() + b"\r\nTo: ", 1)
            )
    inbox_reader.poll(factory=box.factory())
    with system_access("test"):
        assert not InboundEmail.objects.exists()  # test mail is never imported
    assert len(box.folders["Portal imported"]) == 2
    later = timezone.now() + datetime.timedelta(minutes=31)
    state = InboxPollState.get()
    state.last_success_at = later
    state.save()
    ok, words = inbox_reader.health(now=later)
    assert not ok and f"finance@{DOMAIN}" in words and "arc@" not in words


def test_the_board_is_told_once_a_day_while_the_inbox_fails(setup):
    box = FakeMailbox(password="other")  # nosec B106 (fictional)
    inbox_reader.poll(factory=box.factory())
    later = timezone.now() + datetime.timedelta(minutes=40)
    mail.outbox = []
    assert inbox_reader.daily(now=later)["alerted"]
    alerts = [m for m in mail.outbox if "Association inbox not working" in m.subject]
    assert alerts and "manage.py" not in alerts[0].body
    assert not inbox_reader.daily(now=later + datetime.timedelta(hours=2))["alerted"]


# --- Who sees and who acts -------------------------------------------------------------------


def test_scoping_board_manager_auditor_see_all_arc_reviewers_the_arc_tab_owners_nothing(setup):
    w = setup
    arc = receive(raw_email(to=f"arc@{DOMAIN}", message_id="<s1@x>"))
    finance = receive(raw_email(to=f"finance@{DOMAIN}", message_id="<s2@x>"))
    other = receive(raw_email(to=f"arc@{DOMAIN}", sender="x@shop.example", message_id="<s3@x>"))
    everyone = {arc.pk, finance.pk, other.pk}
    for user in (w["board"], make_member(roles=[Role.MANAGER]), make_member(roles=[Role.AUDITOR])):
        assert set(InboundEmail.objects.for_user(user).values_list("pk", flat=True)) == everyone
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    assert set(InboundEmail.objects.for_user(reviewer).values_list("pk", flat=True)) == {arc.pk}
    for user in (w["owner"], w["other"]):
        assert not InboundEmail.objects.for_user(user).exists()
        assert not InboxAction.objects.for_user(user).exists()
        assert not InboundAttachment.objects.for_user(user).exists()
        assert not InboxReplyCode.objects.for_user(user).exists()


def test_policy_entries():
    can = policy.PERMISSIONS
    assert can["inbox.view"] == {policy.BOARD, policy.MANAGER, policy.AUDITOR, policy.ARC_REVIEWER}
    assert policy.AUDITOR not in can["inbox.act"] and policy.OWNER not in can["inbox.view"]
    assert can["inbox.junk"] == {policy.BOARD, policy.MANAGER}
    assert can["inbox.purge"] == can["inbox.purge_approve"] == {policy.BOARD}
    assert can["inbox.save_address_approve"] == {policy.BOARD}
    assert policy.MANAGER not in can["inbox.configure"]


def test_adding_held_mail_to_a_thread(setup):
    w = setup
    held = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}", auth="fail"))
    for user in (w["owner"], make_member(roles=[Role.AUDITOR])):
        with pytest.raises(PermissionDenied):
            inbox_receive.add_to_thread(held, user)
    with pytest.raises(inbox.InboxError):
        inbox_receive.add_to_thread(held, w["board"])  # not checked: needs confirming
    message = inbox.add_to_thread(held, w["board"], confirmed=True)
    assert message.author == w["owner"] and message.added_by == w["board"]
    assert message.inbound_email_id == held.pk and not message.internal
    assert inbox.current_state(held) == InboxState.ON_THREAD
    with system_access("test"):
        action = InboxAction.objects.filter(email=held).first()
    assert action.kind == InboxActionKind.CONFIRM_ADD and action.actor == w["board"]
    with pytest.raises(inbox.InboxError):
        inbox.add_to_thread(held, w["board"], confirmed=True)  # only once


def test_adding_to_a_thread_out_of_scope_is_404(setup):
    w = setup
    email = receive(raw_email(to=f"arc@{DOMAIN}", message_id="<o1@x>"))
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    with pytest.raises(Http404):
        inbox_receive.add_to_thread(email, reviewer, kind="request", subject_id=w["req"].pk)


def test_a_board_member_cannot_add_email_to_their_own_matter(setup):
    w = setup
    board_owner = make_member(board=True, lots=[w["lot"]])
    email = receive(raw_email(to=REPLY, message_id="<own@x>"))
    with pytest.raises(inbox.InboxError):
        inbox_receive.add_to_thread(email, board_owner, kind="request", subject_id=w["req"].pk)


def test_filing(setup):
    w = setup
    email = receive(raw_email(to=REPLY, message_id="<f1@x>"))
    with pytest.raises(PermissionDenied):
        inbox.file_email(email, make_member(roles=[Role.AUDITOR]))
    inbox.file_email(email, make_member(roles=[Role.MANAGER]))
    assert inbox.current_state(email) == InboxState.FILED
    assert AuditEvent.objects.filter(action="inbox.filed").exists()
    with pytest.raises(inbox.InboxError):
        inbox.file_email(email, w["board"])


def test_inbound_records_are_append_only(setup):
    email = receive(raw_email(to=REPLY))
    with pytest.raises(AppendOnlyError):
        email.save()
    with pytest.raises(AppendOnlyError):
        email.delete()
    with system_access("test"), pytest.raises(AppendOnlyError):
        InboundEmail.objects.filter(pk=email.pk).update(subject="changed")


# --- Stored originals ------------------------------------------------------------------------


def _old_email(days: int, message_id: str):
    raw = raw_email(to=REPLY, message_id=message_id)
    parsed = inbox_parse.parse(raw)
    parsed.date = timezone.now() - datetime.timedelta(days=days)
    with system_access("test"):
        route = inbox_match.classify(parsed)
    match = inbox_match.match(parsed, route)
    # Imported then too: purges go by the portal's import time (0.70.0 S4).
    return inbox_receive.store(parsed, raw, route, match, now=parsed.date)[0]


def test_purge_removes_originals_never_the_records(setup):
    w = setup
    old = _old_email(400, "<old@x>")
    new = _old_email(10, "<new@x>")
    assert inbox_receive.original_kept(old) and default_storage.exists(old.original.name)
    with pytest.raises(PermissionDenied):
        inbox_receive.purge_originals(6, make_member(roles=[Role.MANAGER]))
    action = inbox_receive.purge_originals(6, w["board"])
    assert action.kind == InboxActionKind.PURGE_ORIGINALS and action.count == 1
    assert not default_storage.exists(old.original.name) and not inbox_receive.original_kept(old)
    assert default_storage.exists(new.original.name) and inbox_receive.original_kept(new)
    with system_access("test"):
        assert InboundEmail.objects.get(pk=old.pk).text == "Thanks, the fence is still down."
    event = AuditEvent.objects.get(action="inbox.purged")
    assert event.metadata["count"] == 1 and event.metadata["months"] == 6


def test_purge_at_high_needs_a_second_board_member(setup, high_security_level):
    w = setup
    old = _old_email(400, "<old2@x>")
    proposal = inbox_receive.purge_originals(6, w["board"])
    assert proposal.kind == InboxActionKind.PURGE_PROPOSE
    assert default_storage.exists(old.original.name)
    from operations.tests.vendor_helpers import fresh_request

    with pytest.raises(inbox.InboxError):
        inbox_receive.approve_purge(proposal, w["board"], request=fresh_request(w["board"]))
    done = inbox_receive.approve_purge(proposal, w["board2"], request=fresh_request(w["board2"]))
    assert done.answers == proposal and not default_storage.exists(old.original.name)
    with pytest.raises(inbox.InboxError):  # answered once
        inbox_receive.approve_purge(proposal, w["board2"], request=fresh_request(w["board2"]))


def test_purge_needs_a_fresh_second_factor(setup, rf):
    w = setup
    request = rf.post("/")
    request.user = w["board"]
    request.session = {}
    with pytest.raises(inbox.InboxError):
        inbox_receive.purge_originals(6, w["board"], request=request)


def test_retention_follows_the_keeping_period(setup):
    profile = CommunityProfile.get()
    assert profile.inbox_keep_originals_months == 24
    old = _old_email(800, "<r-old@x>")
    recent = _old_email(300, "<r-new@x>")
    assert inbox_receive.retention() == 1
    assert not inbox_receive.original_kept(old) and inbox_receive.original_kept(recent)
    profile.inbox_keep_originals_months = 6
    profile.save()
    assert inbox_receive.retention() == 1
    assert not inbox_receive.original_kept(recent)
    assert inbox_receive.retention() == 0


def test_keeping_period_is_between_6_and_84_months():
    from django.core.exceptions import ValidationError

    profile = CommunityProfile.get()
    for bad in (5, 85):
        profile.inbox_keep_originals_months = bad
        with pytest.raises(ValidationError):
            profile.full_clean()


# --- Settings and connection -----------------------------------------------------------------


def test_board_name_is_the_company_or_the_board():
    assert inbox.board_name() == "The board"
    profile = CommunityProfile.get()
    profile.management_company_name = "Brightside Community Management"
    profile.save()
    assert inbox.board_name() == "Brightside Community Management"


def test_the_inbox_key_card_follows_the_email_key_rule():
    from core import credentials

    service = credentials.BY_KEY["inbox"]
    assert service.approval and service.feature == "inbox"
    assert "INBOX_IMAP_PASSWORD" in credentials.WORKER_ONLY
    assert service.field("INBOX_IMAP_PASSWORD").secret
    assert set(service.endpoint) == {"INBOX_IMAP_HOST", "INBOX_IMAP_PORT", "INBOX_IMAP_USER"}


def test_only_port_993_is_read(setup, settings):
    settings.INBOX_IMAP_PORT = 143
    cfg = inbox_reader.config()
    assert not cfg.configured and "993" in cfg.problem


def test_the_inbox_feature_is_off_by_default():
    assert not features.enabled("inbox")


def test_nothing_is_read_while_the_feature_is_off(setup):
    from comms.tasks import poll_inbox

    features.set_feature(inbox.FEATURE, False, actor=SYSTEM)
    assert poll_inbox(timestamp=0) == {"state": "off"}


# --- 0.70.0 security review fixes (S1 to S5) -------------------------------------------------

LONG_DOMAIN = ".".join(["a" * 60] * 5) + ".example"  # 313 characters, every label valid
LONG_SENDER = f"pat@{LONG_DOMAIN}"


def test_s1_an_over_long_address_is_no_usable_sender():
    assert len(LONG_SENDER) > 254
    assert inbox_parse.normalize_address(LONG_SENDER) == ""
    assert inbox_parse.normalize_address(f"pat@{'b' * 64}.example") == ""  # label over 63
    assert inbox_parse.normalize_address(OWNER_ADDR) == OWNER_ADDR


def test_s1_an_over_long_sender_is_kept_held_and_unmatched(setup):
    email = receive(raw_email(sender=LONG_SENDER, message_id="<long1@x>"))
    assert email is not None and email.sender_address == ""
    assert email.state == InboxState.INBOX and email.hold
    assert default_storage.exists(email.original.name)


def test_s1_an_over_long_sender_does_not_stop_the_reader(setup):
    box = FakeMailbox()
    box.deliver(raw_email(sender=LONG_SENDER, message_id="<long2@x>"))
    box.deliver(raw_email(to=REPLY, message_id="<after-long@x>"))
    result = inbox_reader.poll(factory=box.factory())
    assert result["state"] == "ok" and result["imported"] == 2
    assert InboxPollState.get().last_uid == 2


def test_s1_a_message_whose_store_raises_still_advances_last_uid(setup, monkeypatch, caplog):
    from django.db import DataError

    real = inbox_receive.store

    def store(parsed, raw, *args, **kwargs):
        if parsed.message_id == "bad@x":
            raise DataError("value too long")
        return real(parsed, raw, *args, **kwargs)

    monkeypatch.setattr(inbox_receive, "store", store)
    box = FakeMailbox()
    box.deliver(raw_email(to=REPLY, message_id="<bad@x>"))
    box.deliver(raw_email(to=REPLY, message_id="<good@x>"))
    result = inbox_reader.poll(factory=box.factory())
    assert result["state"] == "ok" and result["failed"] == 1 and result["imported"] == 1
    assert InboxPollState.get().last_uid == 2
    assert len(box.folders["INBOX"]) == 1 and not box.deleted_anything()  # left where it was
    assert inbox_reader.poll(factory=box.factory())["read"] == 0  # never read again
    logged = " ".join(r.getMessage() + str(r.__dict__) for r in caplog.records)
    assert "inbox.message_failed" in logged and OWNER_ADDR not in logged
    assert AuditEvent.objects.filter(action="inbox.read").first().metadata["failed"] == 1


def test_s1_an_email_not_kept_leaves_no_stored_original(setup, monkeypatch):
    from django.db import DataError

    written = []
    real_save = default_storage.save

    def save(name, content, *args, **kwargs):
        name = real_save(name, content, *args, **kwargs)
        written.append(name)
        return name

    monkeypatch.setattr(default_storage, "save", save)

    def refuse(self, *args, **kwargs):
        raise DataError("value too long")

    monkeypatch.setattr(InboundEmail, "save", refuse)
    with pytest.raises(DataError):
        receive(raw_email(to=REPLY, message_id="<orphan@x>"))
    assert written and not any(default_storage.exists(n) for n in written)


def test_s2_a_hand_linked_owner_is_never_the_writer(setup):
    from comms import inbox_ui

    w = setup
    manager = make_member(roles=[Role.MANAGER])
    email = receive(raw_email(sender="stranger@else.example", message_id="<hl1@x>"))
    assert email.auth == InboxAuth.CHECKED
    inbox_ui.link_person(email, w["owner_person"], manager)
    assert not inbox_receive.may_write_as(email, w["owner_person"])
    message = inbox_receive.add_to_thread(
        email, manager, kind="request", subject_id=w["req"].pk, person=w["owner_person"]
    )
    assert message.author == manager and message.internal
    assert message.body.startswith(inbox_receive.STAFF_ADDED)
    assert all(m.author != w["owner"] for m in thread_messages(w["req"]))


def test_s2_an_unchecked_email_from_an_unknown_address_is_a_staff_note(setup):
    w = setup
    code = code_for(w)
    # A reply code names the owner, but the address is not theirs and the
    # mail server could not confirm it.
    email = receive(
        raw_email(
            to=f"board+{code}@{DOMAIN}",
            sender="pat.other@else.example",
            auth="fail",
            message_id="<uc1@x>",
        )
    )
    assert email.thread_message_id is None
    message = inbox_receive.add_to_thread(
        email, w["board"], kind="request", subject_id=w["req"].pk, confirmed=True
    )
    assert message.author == w["board"] and message.internal


def test_s2_adding_out_of_scope_is_still_404(setup):
    from comms import inbox_ui

    w = setup
    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    email = receive(raw_email(to=f"arc@{DOMAIN}", message_id="<s2scope@x>"))
    with pytest.raises(Http404):
        inbox_ui.add_to_item(
            email, reviewer, kind="request", subject_id=w["other_req"].pk, confirmed=True
        )


def _auth_raw(results: str, sender="pat@mail.example") -> bytes:
    return (
        f"Authentication-Results: mx.mailhost.example; {results}\r\n"
        "Received: from mail.example by mx.mailhost.example; Thu, 03 Dec 2026 10:00:01 -0500\r\n"
        f"From: Pat <{sender}>\r\nTo: {REPLY}\r\nSubject: Hi\r\nMessage-ID: <a1@x>\r\n\r\nHello"
    ).encode()


def _checked(results: str) -> bool:
    parsed = inbox_parse.parse(_auth_raw(results), trusted_authserv_id="mx.mailhost.example")
    return parsed.auth.checked


def test_s3_dmarc_pass_needs_the_from_domain():
    assert not _checked("dmarc=pass")
    assert not _checked("dmarc=pass header.from=other.example")
    assert _checked("dmarc=pass header.from=mail.example")


def test_s3_comments_are_removed_before_reading_the_results():
    assert inbox_parse.strip_comments("a (b (c; d) e) f").split() == ["a", "f"]
    # A pass hidden inside a comment never counts.
    assert not _checked(
        "dmarc=fail (reason; dmarc=pass header.from=mail.example) header.from=x.example"
    )
    assert not _checked("spf=pass (dkim=pass header.d=mail.example) smtp.mailfrom=mail.example")
    assert _checked("dmarc=pass (p=none (nested; x)) header.from=mail.example")


def test_s4_a_backdated_email_after_a_purge_is_purged_later(setup):
    w = setup
    inbox_receive.purge_originals(6, w["board"])  # nothing to purge yet
    raw = raw_email(to=REPLY, message_id="<backdated@x>")
    parsed = inbox_parse.parse(raw)
    parsed.date = timezone.now() - datetime.timedelta(days=400)  # a backdated Date header
    with system_access("test"):
        route = inbox_match.classify(parsed)
    email = inbox_receive.store(parsed, raw, route, inbox_match.match(parsed, route))[0]
    # Imported after the purge: still kept, and the page says so truthfully.
    assert default_storage.exists(email.original.name) and inbox_receive.original_kept(email)
    later = timezone.now() + datetime.timedelta(days=30 * 31)
    assert inbox_receive.retention(now=later) >= 1
    assert not default_storage.exists(email.original.name)
    assert not inbox_receive.original_kept(email)


def test_s5_purge_at_high_is_a_delayed_action(
    setup, high_security_level, django_capture_on_commit_callbacks
):
    from core import delayed
    from core.models import DelayedAction
    from operations.tests.vendor_helpers import fresh_request

    w = setup
    old = _old_email(400, "<s5a@x>")
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        proposal = inbox_receive.purge_originals(6, w["board"], request=fresh_request(w["board"]))
    pending = DelayedAction.objects.get(kind=inbox_receive.PURGE_KIND)
    assert delayed.state(pending).state == delayed.WAITING_AGREEMENT
    assert any("Notice: Purge stored original emails" in m.subject for m in mail.outbox)
    assert any(i.title == pending.summary for i in delayed.board_items(w["board2"]))
    assert not any(i.title == pending.summary for i in delayed.board_items(w["board"]))
    event = AuditEvent.objects.get(action="inbox.purge_proposed")
    assert event.metadata["delayed_id"] == pending.pk
    assert all(isinstance(v, (int, str, bool)) for v in event.metadata.values())
    # The proposer never approves their own purge, by either way in.
    with pytest.raises(inbox.InboxError):
        inbox_receive.approve_purge(proposal, w["board"], request=fresh_request(w["board"]))
    with pytest.raises(delayed.DelayedError):
        delayed.agree(pending, actor=w["board"], request=fresh_request(w["board"]))
    # A second board member needs a fresh check.
    with pytest.raises(inbox.InboxError):
        inbox_receive.approve_purge(proposal, w["board2"])
    assert default_storage.exists(old.original.name)
    done = inbox_receive.approve_purge(proposal, w["board2"], request=fresh_request(w["board2"]))
    assert done.answers_id == proposal.pk and done.actor == w["board2"]
    assert not default_storage.exists(old.original.name)
    assert delayed.state(pending).state == delayed.APPLIED


def test_s5_a_purge_nobody_agreed_to_lapses(
    setup, high_security_level, django_capture_on_commit_callbacks
):
    from core import delayed
    from core.models import DelayedAction
    from operations.tests.vendor_helpers import fresh_request

    w = setup
    old = _old_email(400, "<s5b@x>")
    proposal = inbox_receive.purge_originals(6, w["board"], request=fresh_request(w["board"]))
    pending = DelayedAction.objects.get(kind=inbox_receive.PURGE_KIND)
    assert delayed.apply_due(now=timezone.now() + datetime.timedelta(days=6)) == 0
    assert delayed.state(pending).is_open
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        delayed.apply_due(now=timezone.now() + datetime.timedelta(days=8))
    assert delayed.state(pending).state == delayed.CANCELLED
    assert any("Expired: Purge stored original emails" in m.subject for m in mail.outbox)
    assert AuditEvent.objects.filter(action="delayed.expired").exists()
    with pytest.raises(inbox.InboxError):
        inbox_receive.approve_purge(proposal, w["board2"], request=fresh_request(w["board2"]))
    assert default_storage.exists(old.original.name)
    assert not any(i.title == pending.summary for i in delayed.board_items(w["board2"]))


def test_s5_purge_audit_fields_are_listed():
    from audit import actions
    from comms import (
        inbox_audit,  # noqa: F401  registers the inbox actions (run first in a worker, 0.124.0 CI)
    )

    spec = actions.ACTIONS
    assert "delayed_id" in spec["inbox.purge_proposed"].metadata_fields
    assert spec["delayed.expired"].metadata_fields == {"kind", "delayed_id"}
    assert "failed" in spec["inbox.read"].metadata_fields
    assert "staff_filed" in spec["inbox.new_item"].metadata_fields


def test_bulk_mail_filed_at_import_is_deleted_to_trash(setup, django_capture_on_commit_callbacks):
    """Owner report 2026-12-04 (0.71.0): marketing mail is filed at import
    and can be deleted from Filed; it goes to the mailbox's Trash."""
    w = setup
    box = FakeMailbox()
    box.deliver(
        raw_email(
            sender="news@shop.example",
            subject="Winter sale",
            message_id="<bulk1@shop.example>",
            headers="Precedence: bulk",
        )
    )
    inbox_reader.poll(factory=box.factory())
    with system_access("test"):
        email = InboundEmail.objects.get(message_id="bulk1@shop.example")
    assert email.state == InboxState.FILED and email.noise and not email.hold
    assert inbox_receive.filed_automatically(email) and inbox_receive.deletable(email)
    with django_capture_on_commit_callbacks(execute=True):
        inbox_receive.delete_junk(email, w["board"])
    assert inbox.current_state(email) == InboxState.JUNK_DELETED
    inbox_reader.poll(factory=box.factory())
    assert len(box.folders["Trash"]) == 1
    assert not box.deleted_anything()


def test_an_auto_reply_from_a_known_owner_is_a_record(setup):
    w = setup
    email = receive(
        raw_email(to=f"board+{code_for(w)}@{DOMAIN}", headers="Auto-Submitted: auto-replied")
    )
    assert inbox_receive.filed_automatically(email)
    assert not inbox_receive.deletable(email)
    with pytest.raises(inbox.InboxError):
        inbox_receive.delete_junk(email, w["board"])
