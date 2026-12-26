"""Catch-up part 44, the association inbox and lost files (#688)."""

import base64
import re
from unittest import mock

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from comms import inbox_parse, inbox_reader, inbox_receive
from comms.models import InboxPollState
from comms.tests.fake_imap import FakeMailbox
from comms.tests.test_inbox_receiving import (  # noqa: F401
    DOMAIN,
    REPLY,
    code_for,
    raw_email,
    receive,
    setup,
    thread_messages,
)
from community.tests.factories import make_member
from core.scoping import system_access
from documents import scan_queue
from documents import services as docs
from documents.models import ScanResult
from documents.tests.helpers import pdf
from documents.tests.test_scan_queue import _document, _scanner, clamd  # noqa: F401

pytestmark = pytest.mark.django_db

TEXT = "Content-Type: text/plain; charset=utf-8\r\n\r\n"
HTML = "Content-Type: text/html; charset=utf-8\r\n\r\n"
PHOTO = (
    'Content-Type: image/jpeg; name="IMG_{n}.jpg"\r\nContent-Disposition: inline; '
    'filename="IMG_{n}.jpg"\r\nContent-Transfer-Encoding: base64\r\n\r\n'
    + base64.b64encode(b"\xff\xd8\xff\xe0" + b"x" * 40).decode()
)
ATTACHED = (
    "Content-Type: message/rfc822\r\nContent-Disposition: attachment\r\n\r\n"
    "From: Sam Neighbor <sam@n.example>\r\nSubject: fine\r\nMIME-Version: 1.0\r\n"
    + TEXT
    + "I admit it and will pay the fine."
)
ON_WROTE = "On Thu, Dec 3, 2026 at 9:00 AM The board <board@oakcreek.example> wrote:\r\n"

CODE = "abcdefghjkmn"
STOP = f"mailto:board+{CODE}@example.org?subject=STOP"


def _multi(kind, parts, **kw):
    body = "".join(f"--B\r\n{p}\r\n" for p in parts) + "--B--\r\n"
    return raw_email(body=body, content_type=f'multipart/{kind}; boundary="B"', **kw)


def _reply(w, kind, parts):
    return _multi(kind, parts, to=f"board+{code_for(w)}@{DOMAIN}")


def _posted(w) -> str:
    return thread_messages(w["req"])[0].body


# --- The words of an email -------------------------------------------------------------------


def test_words_after_a_photo_in_the_message_are_kept(setup):  # noqa: F811
    parts = [TEXT + "Here is the fence:", PHOTO.format(n=1), TEXT + "Do NOT send the crew."]
    receive(_reply(setup, "mixed", parts))
    assert "Here is the fence:" in _posted(setup) and "Do NOT send the crew." in _posted(setup)


def test_a_blank_plain_part_does_not_hide_the_words(setup):  # noqa: F811
    receive(_reply(setup, "alternative", [TEXT + " \r\n", HTML + "<p>I accept.</p>"]))
    assert _posted(setup) == "I accept."


def test_both_versions_of_one_message_are_not_posted_twice():
    parsed = inbox_parse.parse(
        _multi("alternative", [TEXT + "I accept.", HTML + "<p>I accept.</p>"])
    )
    assert parsed.text == "I accept."


def test_an_attached_email_never_becomes_the_senders_words(setup):  # noqa: F811
    receive(_reply(setup, "mixed", [HTML + "<p>I disagree, see attached.</p>", ATTACHED]))
    message = thread_messages(setup["req"])[0]
    assert message.author == setup["owner"]
    assert "I disagree" in message.body and "I admit it" not in message.body
    assert inbox_parse.EMAIL_ATTACHED in message.body  # and the thread says it was there


def test_an_attached_email_alone_is_said_on_a_thread(setup):  # noqa: F811
    receive(_reply(setup, "mixed", [ATTACHED]))
    assert _posted(setup) == inbox_parse.EMAIL_ATTACHED


def test_an_attached_email_with_a_file_and_a_reply_address_shows_neither_as_the_senders():
    inner = (
        f"From: a@x.example\r\nSubject: Fwd\r\nContent-Type: multipart/mixed; boundary=I\r\n\r\n"
        f"--I\r\nContent-Type: text/plain\r\n\r\nStop: {STOP}\r\n--I\r\n"
        "Content-Type: application/pdf; name=a.pdf\r\n"
        "Content-Disposition: attachment; filename=a.pdf\r\n\r\nx\r\n--I--\r\n"
    )
    out = inbox_parse.parse(_multi("mixed", ["Content-Type: message/rfc822\r\n\r\n" + inner]))
    assert out.text == inbox_parse.EMAIL_ATTACHED and out.attachments
    assert "Stop:" in out.forwarded and CODE not in out.forwarded


def test_new_mail_shows_the_attached_email_under_its_own_writer():
    parsed = inbox_parse.parse(_multi("mixed", [TEXT + "Please see this.", ATTACHED]))
    assert parsed.text == "Please see this.\n\n" + inbox_parse.EMAIL_ATTACHED
    assert parsed.forwarded.startswith("Please see this.")
    assert "From: Sam Neighbor <sam@n.example>" in parsed.forwarded
    assert "I admit it" in parsed.forwarded


@pytest.mark.parametrize(
    "below",
    [
        "> May we enter the yard on Friday?\r\n\r\nNo, please do not enter.\r\n",
        "> Hello,\r\n> May we enter the yard on Friday?\r\n"
        "No, please do not enter.\r\n> Thanks\r\n",
    ],
)
def test_answers_between_and_under_the_quoted_lines_are_kept(setup, below):  # noqa: F811
    receive(
        raw_email(to=f"board+{code_for(setup)}@{DOMAIN}", body="Hi,\r\n\r\n" + ON_WROTE + below)
    )
    body = _posted(setup)
    assert "No, please do not enter." in body and "May we enter the yard" in body
    assert "wrote:" not in body and "Thanks" not in body


def test_the_quoted_emails_footer_is_not_kept_with_an_answer():
    quoted = "> May we enter the yard?\n> \n> -- \n> Oak Creek\n> Stop these: https://x.example/s\n"
    kept = inbox_parse.trim("On Thu, Dec 3, 2026 The board wrote:\n" + quoted + "\nPlease don't.")
    assert "May we enter" in kept and "Please don't." in kept
    assert "Stop these" not in kept and "Oak Creek" not in kept


@pytest.mark.parametrize(
    "quoted",
    [
        # The closing of ``thread_people.outside_email`` as a mail program quotes it.
        "> May we enter the yard?\n> \n> To answer, reply to this email. Your reply is added.\n"
        f"> To stop emails from this conversation, reply with STOP, or use this link: {STOP}\n"
        "> \n> -- \n> Oak Creek\n",
        f"> May we enter the yard?\n> or use this link: {STOP}\n",
    ],
    ids=["closing", "link"],
)
def test_a_persons_private_reply_address_never_shows_on_the_conversation(quoted):
    kept = inbox_parse.trim("On Thu, Dec 3, 2026 The board wrote:\n" + quoted + "\nPlease don't.")
    assert "May we enter" in kept and "Please don't." in kept and CODE not in kept


def test_an_address_with_a_plus_of_ones_own_stays():
    for own in ("pat+news@example.org", "pat+neighborhood@example.org"):
        assert own in inbox_parse.trim(f"Write to {own} please.")


def test_one_limit_covers_all_the_text_of_an_email(monkeypatch):
    monkeypatch.setattr(inbox_parse, "MAX_HTML", 40)
    msg = _multi("mixed", ["Content-Type: text/html\r\n\r\n<p>" + "a" * 30 + "</p>"] * 5)
    assert inbox_parse.parse(msg).text.count("a") <= 40


def test_a_quote_with_nothing_under_it_is_still_cut():
    text = f"Yes, fine.\n\n{ON_WROTE.strip()}\n> May we enter?\n>\n> The board\n"
    assert inbox_parse.trim(text) == "Yes, fine."
    under = f"Yes, fine.\n\n{ON_WROTE.strip()}\n> May we enter?\n\n-- \nPat\n555-0100"
    assert inbox_parse.trim(under) == "Yes, fine."


# --- Files -----------------------------------------------------------------------------------


def test_files_over_the_limit_are_named_on_the_email_page(setup, client):  # noqa: F811
    photos = [PHOTO.format(n=i) for i in range(23)]
    email = receive(_multi("mixed", [TEXT + "All 23 photos.", *photos]))
    with system_access("t"):
        assert email.attachments.filter(quarantine_reason="over_limit").count() == 3
        assert email.attachments.count() == 23
    client.force_login(setup["board"])
    page = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))
    assert text.count("Not kept: over the 20 files or 15 MB") >= 3
    assert "IMG_22.jpg" in text


def test_a_lost_file_does_not_stop_the_other_scans(clamd):  # noqa: F811
    board = make_member(board=True)
    lost, good = _document(board), _document(board)
    lost.file.storage.delete(lost.file.name)
    with (
        mock.patch("core.health.scanner_version", return_value={"answering": True}),
        _scanner(ScanResult.CLEAN),
    ):
        assert scan_queue.sweep(limit=1) == 1  # the lost one doesn't use up the turn
    with system_access("t"):
        assert good.scans.first().result == ScanResult.CLEAN
        assert lost.scans.first().result != ScanResult.CLEAN


def test_a_lost_library_file_is_a_plain_page_and_no_download(client):
    board = make_member(board=True)
    doc = docs.create_document(
        title="Rules", category="policies", visibility="owners", actor=board, file=pdf()
    )
    version = doc.versions.get()
    version.file.storage.delete(version.file.name)
    client.force_login(board)
    r = client.get(reverse("document_download", args=[doc.pk]), follow=True)
    assert r.status_code == 200 and "its stored copy is missing" in r.content.decode()
    assert not AuditEvent.objects.filter(action="document.downloaded").exists()


# --- Reading the mailbox ---------------------------------------------------------------------


def test_another_mailbox_with_the_same_number_is_read_from_its_start(
    setup,  # noqa: F811
    settings,
):
    old = FakeMailbox()
    for i in range(5):
        old.deliver(raw_email(to=REPLY, message_id=f"<o{i}@x>"))
    assert inbox_reader.poll(factory=old.factory())["imported"] == 5
    settings.INBOX_IMAP_HOST = "imap.other.example"
    settings.INBOX_IMAP_USER = "board2@oakcreek.example"
    new = FakeMailbox()
    new.uidvalidity = old.uidvalidity
    new.deliver(raw_email(to=REPLY, message_id="<n1@x>", body="Urgent: water leak"))
    assert inbox_reader.poll(factory=new.factory())["imported"] == 1


def test_the_place_kept_before_this_release_is_kept(setup):  # noqa: F811
    box = FakeMailbox(move=False)
    box.deliver(raw_email(to=REPLY, message_id="<a@x>"))
    inbox_reader.poll(factory=box.factory())
    # As the release before kept it: the number alone.
    InboxPollState.objects.update(uid_validity=str(box.uidvalidity))
    assert inbox_reader.poll(factory=box.factory())["read"] == 0
    state = InboxPollState.get()
    assert state.last_uid and state.uid_validity.startswith(f"{box.uidvalidity}.")


def test_a_worker_stopped_before_the_notice_tells_the_board_once(
    setup,  # noqa: F811
    monkeypatch,
):
    box = FakeMailbox()
    box.deliver(raw_email(to=f"board+{code_for(setup)}@{DOMAIN}"))
    told = []

    def dead(*_a, **_k):
        raise SystemExit

    monkeypatch.setattr(inbox_receive, "_notify", dead)
    with pytest.raises(SystemExit):
        inbox_reader.poll(factory=box.factory())
    monkeypatch.setattr(inbox_receive, "_notify", lambda *a, **k: told.append(1))
    inbox_reader.poll(factory=box.factory())
    InboxPollState.objects.update(last_uid=0)  # read once more, all of it
    inbox_reader.poll(factory=box.factory())
    assert len(thread_messages(setup["req"])) == 1
    assert told == [1]


def test_a_connection_test_sent_during_a_read_is_kept(setup):  # noqa: F811
    box = FakeMailbox()
    box.deliver(raw_email(to=REPLY))
    make = box.factory()
    sent = {}

    def factory(*a, **k):
        inbox_reader.send_connection_test()
        sent["token"] = InboxPollState.get().test_token
        return make(*a, **k)

    inbox_reader.poll(factory=factory)
    assert InboxPollState.get().test_token == sent["token"]
