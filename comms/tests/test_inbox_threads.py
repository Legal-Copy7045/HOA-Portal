"""Association inbox, part 2 (0.70.0): replies on threads.

Reply addresses on thread emails (``board+<code>@``), "The board has replied"
emails with a button to the reply and never its text, one board voice ("The
board" or the management company's name) wherever owners look, the writer's
name on the board side only, emailed replies marked "sent by email" with
"Email checked" / "Email not checked" for the board, "Confirm and add to the
thread" for held mail, replies after an item closed back in My items, and
every held case staying held. Fictional data only (docs/claude/inbox-spec.md).
"""

from __future__ import annotations

import inspect
import itertools

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from comms import inbox, threads
from comms.models import (
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxAuth,
    InboxHold,
    InboxState,
    ThreadMessage,
)
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

WRITER = "Jordan Quill"  # a fictional board member's name
COMPANY = "Brightside Community Management"
REPLY_BASE = "board@oakcreek.example"
_seq = itertools.count(1)


# --- Set-up ---------------------------------------------------------------------------------


@pytest.fixture
def inbox_on(monkeypatch):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="inbox", defaults={"enabled": True})
    from core import credentials

    real = credentials.get

    def fake(name, *args, **kwargs):
        if name == "INBOX_REPLY_ADDRESS":
            return REPLY_BASE
        return real(name, *args, **kwargs)

    monkeypatch.setattr(credentials, "get", fake)


@pytest.fixture
def add_to_thread_ready(monkeypatch):
    """Part 1 builds ``add_to_thread``; until its branch is merged this
    stands in for it with the contract's behaviour (docs/claude/inbox.md),
    through ``threads.post_from_email``. Once part 1 is merged the real one
    runs and these tests check it too."""
    from comms import inbox_receive

    if "NotImplementedError" not in inspect.getsource(inbox_receive.add_to_thread):
        return

    def add(
        email, actor, *, kind=None, subject_id=None, person=None, confirmed=False, request=None
    ):
        if email.auth != InboxAuth.CHECKED and not confirmed:
            raise inbox.InboxError("Not checked.")
        kind = kind or email.subject_kind
        subject_id = subject_id or email.subject_id
        person = person or email.reply_code.person
        obj = threads._model(kind).objects.unscoped("test").get(pk=subject_id)
        try:
            message = threads.post_from_email(
                kind,
                obj,
                author=person.user,
                body=email.text,
                inbound_email=email,
                added_by=None if actor is SYSTEM else actor,
            )
        except threads.ThreadError as exc:
            raise inbox.InboxError(str(exc)) from exc
        with system_access("test"):
            InboxAction.objects.create(
                email=email,
                kind=InboxActionKind.CONFIRM_ADD if confirmed else InboxActionKind.ADD_TO_ITEM,
                actor=None if actor is SYSTEM else actor,
                state=InboxState.ON_THREAD,
                subject_kind=kind,
                subject_id=subject_id,
                thread_message=message,
            )
        return message

    monkeypatch.setattr(inbox_receive, "add_to_thread", add)


@pytest.fixture
def w():
    lot = LotFactory(street_address="12 Finch Court")
    other_lot = LotFactory(street_address="14 Finch Court")
    owner = make_member(lots=[lot])
    other_owner = make_member(lots=[other_lot])
    board = make_member(board=True)
    with system_access("test"):
        board.person.display_name = WRITER
        board.person.save()
    from operations import services as ops

    req = ops.submit_request(
        lot=lot, request_type="maintenance", subject="Gate squeaks", description="x", actor=owner
    )
    return {
        "lot": lot,
        "owner": owner,
        "other_owner": other_owner,
        "board": board,
        "req": req,
    }


def _email(
    *,
    person,
    kind="request",
    subject_id,
    auth=InboxAuth.CHECKED,
    hold="",
    text="Thanks",
    state=InboxState.INBOX,
    after_closed=False,
):
    code = inbox.issue_reply_code(person, kind, subject_id)
    n = next(_seq)
    with system_access("test"):
        return InboundEmail.objects.create(
            dedupe=f"dedupe-{n}-{subject_id}",
            message_id=f"<m{n}@mail.example>",
            sender_address=(person.user.email if person.user_id else person.email)
            or "someone@mail.example",
            sender_name="",
            sender_hash=f"h{n}",
            to_address=f"board+{code}@oakcreek.example",
            text=text,
            received_at=timezone.now(),
            auth=auth,
            state=state,
            hold=hold,
            reply_code=inbox.code_record(code),
            subject_kind=kind,
            subject_id=subject_id,
            after_closed=after_closed,
        )


def _page(client, user, req):
    client.force_login(user)
    response = client.get(reverse("request_detail", args=[req.pk]))
    assert response.status_code == 200
    return response.content.decode()


# --- One board voice ------------------------------------------------------------------------


def test_owner_sees_the_board_and_board_sees_the_writer(client, w):
    threads.post("request", w["req"], body="We will fix it Monday.", actor=w["board"])
    owner_page = _page(client, w["owner"], w["req"])
    assert "The board" in owner_page and "We will fix it Monday." in owner_page
    assert WRITER not in owner_page
    board_page = _page(client, w["board"], w["req"])
    assert "Sent as the board · written by you" in board_page
    other_board = make_member(board=True)
    assert f"Sent as the board · written by {WRITER}" in _page(client, other_board, w["req"])


def test_management_company_name_is_the_one_voice(client, w, django_capture_on_commit_callbacks):
    profile = CommunityProfile.get()
    profile.management_company_name = COMPANY
    profile.save()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Booked a contractor.", actor=w["board"])
    owner_page = _page(client, w["owner"], w["req"])
    assert COMPANY in owner_page and WRITER not in owner_page
    (msg,) = [m for m in mail.outbox if w["owner"].email in m.to]
    assert f"{COMPANY} has replied to your request #{w['req'].pk}" in msg.subject
    assert WRITER not in msg.subject + msg.body
    board_page = _page(client, w["board"], w["req"])
    assert f"Your reply goes to the owner as <strong>{COMPANY}</strong>" in board_page
    assert f"Sent as {COMPANY} · written by you" in board_page


def test_reply_box_says_how_the_reply_is_signed(client, w):
    page = _page(client, w["board"], w["req"])
    assert "Your reply goes to the owner as <strong>The board</strong>" in page
    owner_page = _page(client, w["owner"], w["req"])
    assert "Your reply goes to the owner as" not in owner_page


def test_manager_reply_reaches_the_owner_as_the_board(client, w):
    manager = make_member(roles=[Role.MANAGER])
    threads.post("request", w["req"], body="On it.", actor=manager)
    page = _page(client, w["owner"], w["req"])
    assert "The board" in page and manager.person.display_name not in page
    assert "the management company" not in page


def test_message_is_stored_with_its_writer_and_voice(w):
    message = threads.post("request", w["req"], body="Noted.", actor=w["board"])
    assert message.author_id == w["board"].pk and message.as_board is True
    owner_msg = threads.post("request", w["req"], body="Thanks.", actor=w["owner"])
    assert owner_msg.as_board is False


def test_owner_never_sees_a_board_members_name_in_any_email(
    w, inbox_on, django_capture_on_commit_callbacks
):
    from operations.services import OWNER_REQUEST

    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Reply one.", actor=w["board"])
        OWNER_REQUEST.apply(w["req"], "ask_owner", actor=w["board"], note="Photo please")
        threads.notify_owner_side("request", w["req"], exclude=w["board"], event="ask_owner")
    owner_mail = [m for m in mail.outbox if w["owner"].email in m.to]
    assert len(owner_mail) >= 2
    for m in owner_mail:
        text = m.subject + m.body + "".join(a[0] for a in getattr(m, "alternatives", []))
        assert WRITER not in text and w["board"].email not in text
        assert "Reply one." not in text and "Photo please" not in text


# --- "The board has replied" email ---------------------------------------------------------


def test_board_reply_email_has_a_button_to_the_reply_and_no_text(
    w, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        message = threads.post("request", w["req"], body="Secret detail 42", actor=w["board"])
    (msg,) = [m for m in mail.outbox if w["owner"].email in m.to]
    assert msg.subject.endswith(f"The board has replied to your request #{w['req'].pk}")
    assert "Secret detail 42" not in msg.body
    link = reverse("request_detail", args=[w["req"].pk]) + f"#msg-{message.pk}"
    lines = [line.strip() for line in msg.body.splitlines()]
    assert any(line.endswith(link) and line.startswith("http") for line in lines)
    from core import email_html

    blocks = email_html.blocks_from_text(msg.body)
    assert any(b.kind == "button" and b.url.endswith(link) for b in blocks)


def test_internal_notes_never_go_out(w, inbox_on, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Internal only 77", internal=True, actor=w["board"])
    assert not [m for m in mail.outbox if w["owner"].email in m.to]
    assert all("Internal only 77" not in m.body for m in mail.outbox)


def test_internal_notes_are_never_shown_to_the_owner(client, w):
    threads.post("request", w["req"], body="Internal only 77", internal=True, actor=w["board"])
    assert "Internal only 77" not in _page(client, w["owner"], w["req"])


# --- Reply addresses -----------------------------------------------------------------------


def test_thread_emails_carry_each_persons_own_reply_address(
    w, inbox_on, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Hello", actor=w["board"])
        threads.post("request", w["req"], body="Thanks", actor=w["owner"])
    (to_owner,) = [m for m in mail.outbox if w["owner"].email in m.to]
    code = inbox.issue_reply_code(w["owner"].person, "request", w["req"].pk)
    assert to_owner.reply_to == [f"board+{code}@oakcreek.example"]
    (to_board,) = [m for m in mail.outbox if w["board"].email in m.to]
    board_code = inbox.issue_reply_code(w["board"].person, "request", w["req"].pk)
    assert to_board.reply_to == [f"board+{board_code}@oakcreek.example"]
    assert code != board_code


def test_thread_emails_are_sent_about_their_thread(
    w, inbox_on, monkeypatch, django_capture_on_commit_callbacks
):
    """Each thread email goes out inside ``mail_about(thread_about(kind),
    pk)``, so a reply without a code still finds its thread by message ID."""
    import contextlib

    from core import email as core_email

    seen = []

    @contextlib.contextmanager
    def spy(area, pk):
        seen.append((area, pk))
        yield

    monkeypatch.setattr(core_email, "mail_about", spy)
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Hello", actor=w["board"])
    assert ("thread.request", w["req"].pk) in seen
    assert inbox.thread_of_about(f"thread.request:{w['req'].pk}") == inbox.Thread(
        "request", w["req"].pk
    )


def test_no_reply_address_while_the_inbox_is_off(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Hello", actor=w["board"])
    (msg,) = [m for m in mail.outbox if w["owner"].email in m.to]
    assert msg.reply_to == []


def test_another_owners_reply_code_is_refused(w, inbox_on, add_to_thread_ready):
    """A code works only with the person it was issued to: the other owner
    cannot post on this thread, and their own code points to no thread of
    theirs here."""
    code = inbox.issue_reply_code(w["owner"].person, "request", w["req"].pk)
    record = inbox.code_record(code)
    assert record.person_id == w["owner"].person.pk
    assert inbox.code_in(f"board+{code}@oakcreek.example") == code
    other = inbox.issue_reply_code(w["other_owner"].person, "request", w["req"].pk)
    assert other != code
    with pytest.raises(threads.ThreadError):
        threads.post_from_email(
            "request",
            w["req"],
            author=w["other_owner"],
            body="Not mine",
            inbound_email=_email(person=w["other_owner"].person, subject_id=w["req"].pk),
        )
    assert not ThreadMessage.objects.filter(body="Not mine").exists()


# --- Emailed replies on the thread ---------------------------------------------------------


def test_emailed_reply_is_marked_for_everyone_and_checked_for_the_board(
    client, w, inbox_on, add_to_thread_ready, django_capture_on_commit_callbacks
):
    email = _email(person=w["owner"].person, subject_id=w["req"].pk, text="Gate still squeaks")
    with django_capture_on_commit_callbacks(execute=True):
        inbox.add_to_thread(email, SYSTEM)
    owner_page = _page(client, w["owner"], w["req"])
    assert "Gate still squeaks" in owner_page and "Sent by email" in owner_page
    assert "Email checked" not in owner_page
    board_page = _page(client, w["board"], w["req"])
    assert "Sent by email" in board_page and "Email checked" in board_page
    assert w["owner"].email in board_page
    # The board hears of it (never its text).
    board_mail = [m for m in mail.outbox if w["board"].email in m.to]
    assert board_mail and all("Gate still squeaks" not in m.body for m in board_mail)


def test_emailed_attachments_only_reply_is_kept(w, inbox_on):
    email = _email(person=w["owner"].person, subject_id=w["req"].pk, text="")
    message = threads.post_from_email(
        "request", w["req"], author=w["owner"], body="", inbound_email=email
    )
    assert message.body == "(attachments only)"


def test_board_members_own_emailed_reply_lands_under_their_name(
    client, w, inbox_on, django_capture_on_commit_callbacks
):
    email = _email(person=w["board"].person, subject_id=w["req"].pk, text="Fixed today")
    with django_capture_on_commit_callbacks(execute=True):
        message = threads.post_from_email(
            "request", w["req"], author=w["board"], body=email.text, inbound_email=email
        )
    assert message.as_board is True
    owner_page = _page(client, w["owner"], w["req"])
    assert "Fixed today" in owner_page and WRITER not in owner_page
    other_board = make_member(board=True)
    assert f"written by {WRITER}" in _page(client, other_board, w["req"])
    (msg,) = [m for m in mail.outbox if w["owner"].email in m.to]
    assert "The board has replied" in msg.subject and "Fixed today" not in msg.body


def test_emailed_reply_audit_carries_no_text_or_address(w, inbox_on):
    from audit.models import AuditEvent

    email = _email(person=w["owner"].person, subject_id=w["req"].pk, text="Private words")
    threads.post_from_email(
        "request", w["req"], author=w["owner"], body=email.text, inbound_email=email
    )
    event = AuditEvent.objects.filter(action="thread.message_posted").order_by("-id").first()
    assert event.metadata["via_email"] is True
    assert "Private words" not in str(event.metadata) and "@" not in str(event.metadata)


# --- Held mail: "Confirm and add to the thread" -------------------------------------------


def test_not_checked_mail_is_held_and_can_be_confirmed(client, w, inbox_on, add_to_thread_ready):
    email = _email(
        person=w["owner"].person,
        subject_id=w["req"].pk,
        auth=InboxAuth.NOT_CHECKED,
        hold=InboxHold.NOT_CHECKED,
        text="Unconfirmed words",
    )
    assert "Unconfirmed words" not in _page(client, w["owner"], w["req"])
    page = _page(client, w["board"], w["req"])
    assert "Confirm and add to the thread" in page
    url = reverse("thread_email_confirm", args=["request", w["req"].pk, email.pk])
    response = client.post(url)
    assert response.status_code == 302
    assert inbox.current_state(email) == InboxState.ON_THREAD
    message = ThreadMessage.objects.get(inbound_email=email)
    assert message.added_by_id == w["board"].pk and message.author_id == w["owner"].pk
    board_page = _page(client, w["board"], w["req"])
    assert "Sender not confirmed by the mail server · added by you" in board_page
    assert "Email not checked" in board_page
    other_board = make_member(board=True)
    assert f"Sender not confirmed by the mail server · added by {WRITER}" in _page(
        client, other_board, w["req"]
    )
    owner_page = _page(client, w["owner"], w["req"])
    assert "Unconfirmed words" in owner_page and "Sent by email" in owner_page
    assert "not confirmed" not in owner_page and WRITER not in owner_page


def test_owner_cannot_confirm_held_mail(client, w, inbox_on, add_to_thread_ready):
    email = _email(
        person=w["owner"].person,
        subject_id=w["req"].pk,
        auth=InboxAuth.NOT_CHECKED,
        hold=InboxHold.NOT_CHECKED,
    )
    client.force_login(w["owner"])
    url = reverse("thread_email_confirm", args=["request", w["req"].pk, email.pk])
    assert client.post(url).status_code == 404
    client.force_login(w["other_owner"])
    assert client.post(url).status_code == 404
    assert inbox.current_state(email) == InboxState.INBOX


def test_auditor_reads_but_cannot_confirm(client, w, inbox_on, add_to_thread_ready):
    auditor = make_member(roles=[Role.AUDITOR])
    email = _email(
        person=w["owner"].person,
        subject_id=w["req"].pk,
        auth=InboxAuth.NOT_CHECKED,
        hold=InboxHold.NOT_CHECKED,
    )
    client.force_login(auditor)
    url = reverse("thread_email_confirm", args=["request", w["req"].pk, email.pk])
    assert client.post(url).status_code in (403, 404)
    assert inbox.current_state(email) == InboxState.INBOX


def test_board_member_cannot_confirm_mail_on_their_own_matter(
    client, w, inbox_on, add_to_thread_ready
):
    from operations import services as ops

    member = make_member(board=True, lots=[w["lot"]])
    req = ops.submit_request(
        lot=w["lot"], request_type="maintenance", subject="Own", description="x", actor=member
    )
    email = _email(
        person=member.person,
        subject_id=req.pk,
        auth=InboxAuth.NOT_CHECKED,
        hold=InboxHold.NOT_CHECKED,
    )
    with pytest.raises(threads.ThreadError):
        threads.confirm_held_email("request", req, email, actor=member)
    assert inbox.current_state(email) == InboxState.INBOX


HELD_STAYS = [
    InboxHold.CANNOT_POST,
    InboxHold.VOTE_REPLY,
    InboxHold.UNKNOWN_SENDER,
    InboxHold.RATE_LIMIT,
    InboxHold.NO_MATCH,
]


@pytest.mark.parametrize("hold", HELD_STAYS)
def test_every_other_held_case_stays_held(client, w, inbox_on, add_to_thread_ready, hold):
    email = _email(person=w["owner"].person, subject_id=w["req"].pk, hold=hold, text="Held words")
    page = _page(client, w["board"], w["req"])
    assert "Confirm and add to the thread" not in page
    with pytest.raises(threads.ThreadError):
        threads.confirm_held_email("request", w["req"], email, actor=w["board"])
    client.force_login(w["board"])
    client.post(reverse("thread_email_confirm", args=["request", w["req"].pk, email.pk]))
    assert inbox.current_state(email) == InboxState.INBOX
    assert not ThreadMessage.objects.filter(inbound_email=email).exists()
    assert "Held words" not in _page(client, w["owner"], w["req"])


def test_vote_replies_are_held_with_replies_cannot_vote_or_answer(client, w, inbox_on):
    _email(person=w["owner"].person, subject_id=w["req"].pk, hold=InboxHold.VOTE_REPLY)
    assert InboxHold.VOTE_REPLY.label == "Replies cannot vote or answer"
    assert "Replies cannot vote or answer" in _page(client, w["board"], w["req"])
    assert inbox.is_vote_about("ballot:3") and inbox.is_vote_about("neighbor_ack:2")


# --- Who may post by email: view-only, tenant, former owner -------------------------------


def _contact(lot, kind):
    from community import services as community
    from community.models import Account, Person
    from community.tests.factories import UserFactory, enroll_totp

    user = UserFactory()
    person = community.record_person(display_name=f"{kind} contact", actor=SYSTEM)
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(user=user)
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    enroll_totp(user)
    community.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    user.refresh_from_db()
    return user


@pytest.mark.parametrize("kind", ["view_only", "tenant"])
def test_view_only_and_tenant_replies_never_land(w, inbox_on, kind):
    contact = _contact(w["lot"], kind)
    email = _email(person=contact.person, subject_id=w["req"].pk)
    with pytest.raises(threads.ThreadError):
        threads.post_from_email(
            "request", w["req"], author=contact, body="From a contact", inbound_email=email
        )
    assert not ThreadMessage.objects.filter(body="From a contact").exists()


def test_former_owner_reply_never_lands(w, inbox_on):
    from community import services as community
    from community.models import Ownership

    with system_access("test"):
        ownership = Ownership.objects.get(person=w["owner"].person, lot=w["lot"])
    community.end_ownership(ownership, actor=SYSTEM)
    email = _email(person=w["owner"].person, subject_id=w["req"].pk)
    with pytest.raises(threads.ThreadError):
        threads.post_from_email(
            "request", w["req"], author=w["owner"], body="Old home", inbound_email=email
        )
    assert not ThreadMessage.objects.filter(body="Old home").exists()


# --- A reply after the item closed ---------------------------------------------------------


def test_reply_after_closed_shows_again_in_my_items_until_answered(
    client, w, inbox_on, add_to_thread_ready
):
    from core.my_items import items_for

    email = _email(
        person=w["owner"].person, subject_id=w["req"].pk, after_closed=True, text="Still broken"
    )
    inbox.add_to_thread(email, SYSTEM)
    titles = [i.title for i in items_for(w["board"])]
    assert any(t.startswith("Reply after the item closed") for t in titles)
    page = _page(client, w["owner"], w["req"])
    assert "Reply after the item closed" in page
    # An owner never gets the board's item.
    assert not any(i.title.startswith("Reply after the item closed") for i in items_for(w["owner"]))
    threads.post("request", w["req"], body="Looking again.", internal=True, actor=w["board"])
    assert not any(i.title.startswith("Reply after the item closed") for i in items_for(w["board"]))


def test_reply_after_closed_is_not_shown_while_the_inbox_is_off(w, add_to_thread_ready):
    from core.my_items import items_for

    email = _email(person=w["owner"].person, subject_id=w["req"].pk, after_closed=True)
    threads.post_from_email(
        "request", w["req"], author=w["owner"], body="Late", inbound_email=email
    )
    assert not any(i.title.startswith("Reply after") for i in items_for(w["board"]))


def test_reply_after_closed_skips_the_board_members_own_matter(w, inbox_on):
    from core.my_items import items_for
    from operations import services as ops

    member = make_member(board=True, lots=[w["lot"]])
    req = ops.submit_request(
        lot=w["lot"], request_type="maintenance", subject="Own", description="x", actor=member
    )
    email = _email(person=member.person, subject_id=req.pk, after_closed=True)
    threads.post_from_email("request", req, author=member, body="Late", inbound_email=email)
    titles = [i.title for i in items_for(member)]
    assert not any(f"#{req.pk}" in t and t.startswith("Reply after") for t in titles)
    assert any(f"#{req.pk}" in i.title for i in items_for(w["board"]) if "Reply after" in i.title)
