"""The two narrow exceptions to test-system mail (D-TESTMAIL-INBOX, owner
2026-12-04, to D163).

1. The association inbox's connection test reaches the inbox addresses
   unredirected, and only it: marked in-process by send_connection_test, the
   current test token, one To, no Cc/Bcc/Reply-To, a reply or topic address at
   the reply address's domain, the fixed text, no attachment. Lookalikes go to
   testers as before.
2. Reply-To is kept only when it is the portal's own reply address with a
   well-formed code (the inbox on); the email itself still goes only to the
   tester. A tester's reply on someone else's code is held, never posted."""

from __future__ import annotations

import logging

import pytest
from django.core import mail
from django.core.mail import EmailMessage

from audit.models import AuditEvent
from comms import inbox, inbox_reader, testmail
from comms.models import InboxHold, InboxPollState, InboxTopicAddress, InboxTopicKind, Tester
from comms.tests.test_inbox_receiving import (  # noqa: F401 (the fixture)
    DOMAIN,
    OTHER_ADDR,
    OWNER_ADDR,
    code_for,
    raw_email,
    receive,
    setup,
    thread_messages,
)
from community.tests.factories import make_member
from core import features
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

FALLBACK = "fallback-inbox@example.com"
TESTER = "bob.tester@example.com"


@pytest.fixture
def test_system(settings, setup):  # noqa: F811 (the imported fixture)
    """The POC with demo data and the inbox connected (as in the inbox tests)."""
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = FALLBACK
    with system_access("test"):
        InboxTopicAddress.objects.create(local_part="records", kind=InboxTopicKind.RECORDS)
        InboxTopicAddress.objects.create(local_part="board", kind=InboxTopicKind.GENERAL)
    tester = make_member(board=True, email=TESTER)
    Tester.objects.create(email=TESTER, label="Bob")
    assert testmail.active()
    setup["tester"] = tester
    return setup


def _sent_to() -> list[str]:
    return sorted(a.lower() for m in mail.outbox for a in m.recipients())


def _token() -> str:
    return InboxPollState.get().test_token


def _test_message(to=None, **kwargs) -> EmailMessage:
    headers = kwargs.pop("headers", None) or {inbox_reader.TEST_HEADER: _token()}
    return EmailMessage(
        kwargs.pop("subject", inbox_reader.TEST_SUBJECT),
        kwargs.pop("body", inbox_reader.TEST_BODY),
        None,
        to or [f"arc@{DOMAIN}"],
        headers=headers,
        **kwargs,
    )


def _send_marked(message) -> None:
    mail.outbox = []
    with testmail.inbox_connection_test():
        message.send()


def _redirected() -> bool:
    """The message went the normal test-system way: to the fallback, marked TEST."""
    return _sent_to() == [FALLBACK] and mail.outbox[0].subject.startswith("[TEST]")


# --- 1. The connection test ----------------------------------------------------------------


def test_the_connection_test_reaches_the_inbox_addresses_unredirected(test_system):
    mail.outbox = []
    result = inbox_reader.send_connection_test()
    assert result == {"ok": True, "sent": 4}
    sent = _sent_to()
    assert f"arc@{DOMAIN}" in sent and f"finance@{DOMAIN}" in sent and f"records@{DOMAIN}" in sent
    code_address = next(a for a in sent if a.startswith("board+"))
    assert inbox.CODE_RE.match(code_address.split("+")[1].split("@")[0])
    assert FALLBACK not in sent and TESTER not in sent
    for message in mail.outbox:
        assert len(message.recipients()) == 1 and not message.cc and not message.bcc
        assert not message.reply_to
        assert message.subject == inbox_reader.TEST_SUBJECT  # no [TEST], no banner
        assert message.body == inbox_reader.TEST_BODY
        assert message.extra_headers[inbox_reader.TEST_HEADER] == _token()


def test_the_flag_is_set_only_by_the_connection_test():
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    users = []
    for path in root.rglob("*.py"):
        if "tests" in path.parts or ".venv" in path.parts or path.name == "testmail.py":
            continue
        if "inbox_connection_test(" in path.read_text(encoding="utf-8", errors="ignore"):
            users.append(path.relative_to(root).as_posix())
    assert users == ["comms/inbox_reader.py"]
    assert "inbox_connection_test" in __import__("inspect").getsource(
        inbox_reader.send_connection_test
    )
    assert not testmail._inbox_test.get()


def test_a_marked_test_with_the_current_token_passes(test_system):
    inbox_reader.send_connection_test()
    _send_marked(_test_message())
    assert _sent_to() == [f"arc@{DOMAIN}"]


def test_an_old_or_wrong_token_is_redirected(test_system):
    inbox_reader.send_connection_test()
    old = _token()
    inbox_reader.send_connection_test()  # a new test: a new token
    _send_marked(_test_message(headers={inbox_reader.TEST_HEADER: old}))
    assert _redirected()
    _send_marked(_test_message(headers={inbox_reader.TEST_HEADER: "0" * 32}))
    assert _redirected()
    _send_marked(_test_message(headers={inbox_reader.TEST_HEADER: ""}))
    assert _redirected()


def test_no_token_at_all_is_redirected(test_system):
    with system_access("test"):
        InboxPollState.objects.update(test_token="")  # nosec B106 (no token: the test)
    _send_marked(_test_message(headers={inbox_reader.TEST_HEADER: ""}))
    assert _redirected()


def test_the_header_without_the_flag_is_redirected(test_system):
    inbox_reader.send_connection_test()
    mail.outbox = []
    _test_message().send()  # any other code path: the right header, no mark
    assert _redirected()


@pytest.mark.parametrize(
    "change",
    [
        {"to": [f"arc@{DOMAIN}", f"finance@{DOMAIN}"]},
        {"cc": [f"finance@{DOMAIN}"]},
        {"bcc": [OWNER_ADDR]},
        {"reply_to": [f"arc@{DOMAIN}"]},
        {"to": [f"arc@{DOMAIN}.evil.example"]},
        {"to": ["arc@elsewhere.example"]},
        {"to": [OWNER_ADDR]},
        {"to": [TESTER]},
        {"to": [f"nosuchtopic@{DOMAIN}"]},
        {"to": [f"board+short@{DOMAIN}"]},
        {"to": [f"arc+{inbox.new_code()}@{DOMAIN}"]},
        {"subject": "Association inbox test!"},
        {"body": inbox_reader.TEST_BODY + " Click here."},
    ],
)
def test_lookalikes_are_redirected(test_system, change):
    inbox_reader.send_connection_test()
    _send_marked(_test_message(**change))
    assert set(_sent_to()) <= {FALLBACK, TESTER}
    assert all(m.subject.startswith("[TEST]") for m in mail.outbox)


def test_an_inactive_topic_is_redirected(test_system):
    inbox_reader.send_connection_test()
    with system_access("test"):
        InboxTopicAddress.objects.filter(local_part="records").update(active=False)
    _send_marked(_test_message(to=[f"records@{DOMAIN}"]))
    assert _redirected()


def test_an_attachment_or_html_part_or_extra_header_is_redirected(test_system):
    inbox_reader.send_connection_test()
    message = _test_message()
    message.attach("note.txt", "fictional", "text/plain")
    _send_marked(message)
    assert _redirected()
    html = _test_message()
    html.content_subtype = "html"
    _send_marked(html)
    assert _redirected()
    extra = _test_message(headers={inbox_reader.TEST_HEADER: _token(), "Resent-To": OWNER_ADDR})
    _send_marked(extra)
    assert _redirected()


def test_off_a_test_system_the_connection_test_is_unchanged(settings, setup):  # noqa: F811
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    assert not testmail.active()
    mail.outbox = []
    assert inbox_reader.send_connection_test()["sent"] == 3
    assert all(m.subject == inbox_reader.TEST_SUBJECT for m in mail.outbox)


def test_logs_and_audit_carry_no_address(test_system, caplog):
    caplog.set_level(logging.DEBUG)
    mail.outbox = []
    inbox_reader.send_connection_test()
    _send_marked(_test_message(to=[OWNER_ADDR]))
    text = " ".join(
        f"{r.getMessage()} {r.__dict__}" for r in caplog.records if r.name.startswith("comms")
    ).lower()
    assert "testmail.inbox_test_sent" in text
    for address in (DOMAIN, OWNER_ADDR, TESTER, FALLBACK):
        assert address not in text
    for event in AuditEvent.objects.filter(action="inbox.connection_tested"):
        assert DOMAIN not in str(event.metadata)


# --- 2. The portal's own Reply-To ----------------------------------------------------------


def _send_with_reply_to(reply_to, **kwargs):
    mail.outbox = []
    message = EmailMessage(
        "About your request", "Body", None, [OWNER_ADDR], reply_to=reply_to, **kwargs
    )
    message.send()
    assert _sent_to() == [FALLBACK]  # the email itself still goes only to the tester side
    return mail.outbox[0]


def test_the_portal_reply_address_is_kept(test_system):
    address = f"board+{code_for(test_system)}@{DOMAIN}"
    message = _send_with_reply_to([address])
    assert message.reply_to == [address]
    assert message.body.startswith(testmail.BANNER_LINE)  # the banner unchanged
    assert message.subject == "[TEST] About your request"
    assert "reply-to" not in {k.lower() for k in message.extra_headers}


@pytest.mark.parametrize(
    "reply_to",
    [
        [OWNER_ADDR],
        [f"arc@{DOMAIN}"],
        [f"board@{DOMAIN}"],
        [f"board+{'a' * 12}@{DOMAIN}", f"board+{'b' * 12}@{DOMAIN}"],
        [f"board+{'a' * 12}@{DOMAIN}.evil.example"],
        [f"board+{'a' * 12}@evil-{DOMAIN}"],
        [f"board+short@{DOMAIN}"],
        [f"board+{'a' * 12}\r\nBcc: x@evil.example@{DOMAIN}"],
        [f"Board <board+{'a' * 12}@{DOMAIN}>"],
    ],
)
def test_any_other_reply_to_is_removed(test_system, reply_to):
    assert _send_with_reply_to(reply_to).reply_to == []


def test_reply_to_is_removed_with_the_inbox_off(test_system):
    features.set_feature(inbox.FEATURE, False, actor=SYSTEM)
    address = f"board+{code_for(test_system)}@{DOMAIN}"
    assert _send_with_reply_to([address]).reply_to == []


def test_cc_and_bcc_are_still_removed_with_a_kept_reply_to(test_system):
    address = f"board+{code_for(test_system)}@{DOMAIN}"
    message = _send_with_reply_to([address], cc=[OTHER_ADDR], bcc=["someone@other.example"])
    assert message.cc == [] and message.bcc == [] and message.reply_to == [address]
    assert message.recipients() == [FALLBACK]


def test_a_testers_reply_on_someone_elses_code_is_held(test_system):
    w = test_system
    # The tester got the owner's email (with the owner's code) and replies.
    email = receive(raw_email(to=f"board+{code_for(w)}@{DOMAIN}", sender=TESTER))
    assert email.hold == InboxHold.UNKNOWN_SENDER and email.thread_message_id is None
    assert not [m for m in thread_messages(w["req"]) if m.author_id == w["tester"].pk]
