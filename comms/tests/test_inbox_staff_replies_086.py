"""D185 (0.86.0, owner 2026-12-08): "A reply is a reply and should be seen by
all". A staff member's emailed reply on a thread posts as a reply the owner
sees, only when the receiving mail server confirmed the sender and the sender
address is one the portal knows for that very staff member; otherwise it is
held for that staff member to confirm in the portal, never posted by itself.
Internal notes only through the portal. Fictional data only."""

from __future__ import annotations

import pytest
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from comms import inbox, inbox_receive, inbox_staff_reply, threads
from comms.models import (
    InboxAction,
    InboxActionKind,
    InboxHold,
    InboxState,
    ThreadMessage,
)
from comms.tests.test_inbox_receiving import (  # noqa: F401 - the fixture
    DOMAIN,
    OWNER_ADDR,
    raw_email,
    receive,
    setup,
)
from community import services as community
from community.models import BoardSeat, Role
from community.tests.factories import days_ago, make_member
from core import my_items
from core.policy import SYSTEM
from core.scoping import system_access
from operations import services as operations
from operations.models import OwnerRequest

pytestmark = pytest.mark.django_db

BOARD_ADDR = "jordan.quill@mail.example"


@pytest.fixture
def w(setup):  # noqa: F811 - the receiving tests' set-up
    board = make_member(board=True, email=BOARD_ADDR)
    return {**setup, "staff": board}


def _code(person, req) -> str:
    return inbox.issue_reply_code(person, "request", req.pk)


def _reply(w, *, sender=BOARD_ADDR, auth="ok", message_id="<s1@mail.example>", raw=None, req=None):
    req = req or w["req"]
    to = f"board+{_code(w['staff'].person, req)}@{DOMAIN}"
    return receive(raw or raw_email(to=to, sender=sender, auth=auth, message_id=message_id))


def _messages(req):
    with system_access("test"):
        return list(ThreadMessage.objects.filter(subject_kind="request", subject_id=req.pk))


def _events(action):
    return list(AuditEvent.objects.filter(action=action).order_by("id"))


# --- Lands as a public reply -----------------------------------------------------------------


def test_checked_reply_from_the_staff_members_known_address_posts_for_everyone(
    w, client, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        email = _reply(w)
    assert email.state == InboxState.ON_THREAD and email.hold == InboxHold.NONE
    (message,) = _messages(w["req"])
    assert message.author == w["staff"]
    assert message.internal is False and message.as_board is True
    # The owner sees it, and is told "The board has replied" (never the text).
    client.force_login(w["owner"])
    page = client.get(reverse("request_detail", args=[w["req"].pk])).content.decode()
    assert "Thanks, the fence is still down." in page
    owner_mail = [m for m in mail.outbox if OWNER_ADDR in m.to]
    assert owner_mail and "The board has replied" in owner_mail[0].subject
    assert "fence is still down" not in owner_mail[0].body
    # The response clock stops, as for a reply typed on the page.
    w["req"].refresh_from_db()
    assert w["req"].first_response_at is not None
    (event,) = _events("inbox.staff_reply_posted")
    assert event.metadata == {
        "email_id": email.pk,
        "kind": "request",
        "object_id": w["req"].pk,
        "message_id": message.pk,
    }
    assert BOARD_ADDR not in str(event.metadata)


def test_a_manager_and_an_arc_reviewer_reply_the_same_way(w):
    manager = make_member(roles=[Role.MANAGER], email="casey.manager@mail.example")
    code = _code(manager.person, w["req"])
    email = receive(raw_email(to=f"board+{code}@{DOMAIN}", sender="casey.manager@mail.example"))
    (message,) = _messages(w["req"])
    assert email.state == InboxState.ON_THREAD and not message.internal


# --- Held for the staff member ---------------------------------------------------------------


def _held(email, reason):
    assert email.hold == InboxHold.STAFF_CONFIRM and email.state == InboxState.INBOX
    assert email.thread_message_id is None
    event = _events("inbox.staff_reply_held")[-1]
    assert event.metadata["email_id"] == email.pk and event.metadata["reason"] == reason
    assert "@" not in str(event.metadata)


def test_spoofed_sender_failing_the_server_check_is_held(w):
    email = _reply(w, auth="fail")
    _held(email, "not_checked")
    assert _messages(w["req"]) == []


def test_no_authentication_result_is_held(w):
    _held(_reply(w, auth="none"), "not_checked")


@pytest.mark.parametrize(
    "lookalike",
    [
        "jordan.quill@mai1.example",  # one letter changed
        "jordan.quill@mail.example.co",  # another ending
        "jordan.quiII@mail.example",  # look-alike letters
        "jordan.quill+board@mail.example",  # a tag the portal does not know
    ],
)
def test_look_alike_addresses_are_held_even_when_checked(w, lookalike):
    _held(_reply(w, sender=lookalike), "unknown_sender")
    assert _messages(w["req"]) == []


def test_display_name_tricks_count_for_nothing(w):
    to = f"board+{_code(w['staff'].person, w['req'])}@{DOMAIN}"
    raw = raw_email(to=to, sender="evil@attacker.example").replace(
        b"From: Pat Owner <evil@attacker.example>",
        f'From: "Jordan Quill <{BOARD_ADDR}>" <evil@attacker.example>'.encode(),
    )
    email = _reply(w, raw=raw)
    _held(email, "unknown_sender")
    assert email.sender_address == "evil@attacker.example"


def test_a_forwarded_copy_replied_to_by_someone_else_is_held(w):
    email = _reply(w, sender="friend@other.example")
    _held(email, "unknown_sender")


def test_more_than_twenty_an_hour_is_held(w):
    for n in range(inbox.RATE_PER_HOUR):
        assert _reply(w, message_id=f"<rate{n}@mail.example>").thread_message_id
    _held(_reply(w, message_id="<rate-last@mail.example>"), "rate_limit")


def test_a_former_staff_member_never_posts(w):
    with system_access("test"):
        seat = BoardSeat.objects.get(person=w["staff"].person, term_end__isnull=True)
    community.end_board_seat(seat, reason="resigned", ended_on=days_ago(1), actor=SYSTEM)
    email = _reply(w)
    assert email.thread_message_id is None
    assert email.hold != InboxHold.NONE
    assert _messages(w["req"]) == []
    # Nor from My items: they are not staff today.
    assert inbox_staff_reply.my_items(w["staff"]) == []


def test_staff_reply_on_their_own_matter_is_the_owner_side(w):
    """D65: on their own request a board member is the owner side: their
    emailed reply lands as an owner's message, never "as the board"."""
    member = make_member(board=True, lots=[w["lot"]], email="own.matter@mail.example")
    req = operations.submit_request(
        lot=w["lot"], request_type="general", subject="Mine", description="x", actor=member
    )
    code = inbox.issue_reply_code(member.person, "request", req.pk)
    email = receive(raw_email(to=f"board+{code}@{DOMAIN}", sender="own.matter@mail.example"))
    (message,) = _messages(req)
    assert email.state == InboxState.ON_THREAD
    assert message.author == member and not message.internal and message.as_board is False
    assert not _events("inbox.staff_reply_posted")


def test_staff_on_a_co_owners_private_request_cannot_post_by_email(w):
    member = make_member(board=True, lots=[w["lot"]], email="co.owner@mail.example")
    code = inbox.issue_reply_code(member.person, "request", w["req"].pk)
    email = receive(raw_email(to=f"board+{code}@{DOMAIN}", sender="co.owner@mail.example"))
    assert email.hold == InboxHold.CANNOT_POST
    assert _messages(w["req"]) == []


# --- Confirming in the portal ----------------------------------------------------------------


def test_held_reply_is_in_the_staff_members_my_items_only(w):
    email = _reply(w, auth="fail")
    items = [i for i in my_items.items_for(w["staff"]) if i.area == "Inbox"]
    assert any(reverse("inbox_staff_reply", args=[email.pk]) == i.url for i in items)
    for other in (w["board"], w["board2"]):
        assert not [
            i
            for i in my_items.items_for(other)
            if i.url == reverse("inbox_staff_reply", args=[email.pk])
        ]


def test_only_that_staff_member_opens_the_confirm_page(w, client):
    email = _reply(w, auth="fail")
    url = reverse("inbox_staff_reply", args=[email.pk])
    auditor = make_member(roles=[Role.AUDITOR])
    manager = make_member(roles=[Role.MANAGER])
    for user in (w["board"], manager, auditor, w["owner"], w["other"]):
        client.force_login(user)
        response = client.get(url)
        assert response.status_code in (403, 404), user
        client.post(url, {"do": "reply"})
    assert _messages(w["req"]) == []
    client.force_login(w["staff"])
    page = client.get(url).content.decode()
    assert "Confirm your emailed reply" in page
    assert "could not confirm that it really came from you" in page
    assert "Thanks, the fence is still down." in page


def test_confirm_posts_the_reply_for_everyone_and_is_audited(
    w, client, django_capture_on_commit_callbacks
):
    email = _reply(w, auth="fail")
    client.force_login(w["staff"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("inbox_staff_reply", args=[email.pk]), {"do": "reply"})
    assert response.status_code == 302
    (message,) = _messages(w["req"])
    assert message.author == w["staff"] and not message.internal and message.as_board
    assert message.added_by == w["staff"]
    assert inbox.current_state(email) == InboxState.ON_THREAD
    with system_access("test"):
        assert InboxAction.objects.filter(email=email, kind=InboxActionKind.STAFF_REPLY).exists()
    (event,) = _events("inbox.staff_reply_confirmed")
    assert event.metadata["internal"] is False and event.metadata["message_id"] == message.pk
    assert [m for m in mail.outbox if OWNER_ADDR in m.to]
    # Gone from My items; a second post is 404.
    assert not inbox_staff_reply.my_items(w["staff"])
    assert (
        client.post(reverse("inbox_staff_reply", args=[email.pk]), {"do": "reply"}).status_code
        == 404
    )


def test_there_is_no_internal_note_choice(w, client):
    """Review M1: internal notes only in the portal's note box."""
    email = _reply(w, auth="fail")
    client.force_login(w["staff"])
    page = client.get(reverse("inbox_staff_reply", args=[email.pk])).content.decode()
    assert "Post as an internal note" not in page
    client.post(reverse("inbox_staff_reply", args=[email.pk]), {"do": "note"})
    assert _messages(w["req"]) == []
    assert inbox.current_state(email) == InboxState.INBOX


def _visible(user, email) -> bool:
    from comms.models import InboundEmail

    return InboundEmail.objects.for_user(user).filter(pk=email.pk).exists()


def test_a_waiting_staff_reply_is_hidden_from_everyone_else(w, client):
    """Review M1: the auditor, other board members and the manager see neither
    the row nor its text while it waits for its staff member."""
    email = _reply(w, auth="fail", message_id="<hidden@mail.example>")
    auditor = make_member(roles=[Role.AUDITOR])
    manager = make_member(roles=[Role.MANAGER])
    assert _visible(w["staff"], email)
    for other in (w["board"], w["board2"], auditor, manager):
        assert not _visible(other, email)
        client.force_login(other)
        assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 404
        listing = client.get(reverse("inbox") + "?view=held").content.decode()
        assert "fence is still down" not in listing
    # After "Not from me" the board can sort it.
    inbox_staff_reply.not_mine(email, w["staff"])
    assert _visible(w["board"], email)


def test_an_email_that_became_an_internal_note_is_hidden_from_the_auditor(w, client):
    """Review M1: the email's text and files follow its internal note."""
    email = _reply(w, sender="friend@other.example")
    inbox_staff_reply.not_mine(email, w["staff"])
    message = inbox_receive.add_to_thread(email, w["board"], confirmed=True)
    assert message.internal
    auditor = make_member(roles=[Role.AUDITOR])
    assert not _visible(auditor, email)
    client.force_login(auditor)
    assert client.get(reverse("inbox_email", args=[email.pk])).status_code == 404
    assert _visible(w["board2"], email)


def test_an_address_shared_with_someone_else_never_auto_posts(w):
    """Review M2: a staff member's login address that another person also
    has (a shared household address) is held as shared_address."""
    from community.models import ContactMethodKind

    community.add_contact_method(
        w["owner_person"], kind=ContactMethodKind.EMAIL, value=BOARD_ADDR, actor=SYSTEM
    )
    _held(_reply(w), "shared_address")
    assert _messages(w["req"]) == []


def test_an_address_someone_else_added_for_the_staff_member_never_auto_posts(w):
    """Review M2: a contact method (e.g. the manager added it) is not their
    own confirmed login address."""
    from community.models import ContactMethodKind

    community.add_contact_method(
        w["staff"].person, kind=ContactMethodKind.EMAIL, value="jq.home@mail.example", actor=SYSTEM
    )
    _held(_reply(w, sender="jq.home@mail.example"), "shared_address")


def test_only_the_reply_codes_person_confirms(w):
    """Review L1: the reply code's person first; an outgoing email naming
    someone else never lets them confirm or disown it."""
    email = _reply(w, auth="fail")
    assert not inbox_staff_reply.held_for(w["board"]).filter(pk=email.pk).exists()
    assert inbox_staff_reply.person_of(email) == w["staff"].person
    from django.http import Http404

    with pytest.raises(Http404):
        inbox_staff_reply.not_mine(email, w["board"])
    with pytest.raises(Http404):
        inbox_staff_reply.confirm(email, w["board"])
    assert _messages(w["req"]) == [] and inbox.current_state(email) == InboxState.INBOX


def test_more_than_one_sender_is_never_checked(w):
    """Review L3: two From headers, or two addresses in From."""
    to = f"board+{_code(w['staff'].person, w['req'])}@{DOMAIN}"
    raw = raw_email(to=to, sender=BOARD_ADDR).replace(
        f"From: Pat Owner <{BOARD_ADDR}>".encode(),
        f"From: Jordan <{BOARD_ADDR}>, Eve <eve@attacker.example>".encode(),
    )
    _held(_reply(w, raw=raw), "several_senders")
    raw2 = raw_email(to=to, sender=BOARD_ADDR, message_id="<two@mail.example>").replace(
        f"From: Pat Owner <{BOARD_ADDR}>".encode(),
        f"From: Jordan <{BOARD_ADDR}>\r\nFrom: Eve <eve@attacker.example>".encode(),
    )
    _held(_reply(w, raw=raw2), "several_senders")
    assert _messages(w["req"]) == []


def test_not_from_me_leaves_it_in_the_inbox_and_never_posts(w, client):
    email = _reply(w, sender="friend@other.example")
    client.force_login(w["staff"])
    client.post(reverse("inbox_staff_reply", args=[email.pk]), {"do": "not_mine"})
    assert _messages(w["req"]) == []
    assert inbox.current_state(email) == InboxState.INBOX
    assert not inbox_staff_reply.my_items(w["staff"])
    (event,) = _events("inbox.staff_reply_not_mine")
    assert event.metadata["email_id"] == email.pk
    # Now another board member may sort it, as their own internal note only.
    message = inbox_receive.add_to_thread(email, w["board"], confirmed=True)
    assert message.author == w["board"] and message.internal
    assert message.body.startswith("(Received by email and added by staff")


def test_nobody_else_posts_a_waiting_staff_reply(w):
    email = _reply(w, auth="fail")
    with pytest.raises(inbox.InboxError):
        inbox_receive.add_to_thread(email, w["board"], confirmed=True)
    with pytest.raises(threads.ThreadError):
        threads.confirm_held_email("request", w["req"], email, actor=w["board"])
    assert _messages(w["req"]) == []


def test_confirm_refused_once_no_longer_staff(w, client):
    email = _reply(w, auth="fail")
    with system_access("test"):
        seat = BoardSeat.objects.get(person=w["staff"].person, term_end__isnull=True)
    community.end_board_seat(seat, reason="resigned", ended_on=days_ago(1), actor=SYSTEM)
    with pytest.raises(Exception):  # noqa: B017 - 404 or refusal, never a post
        inbox_staff_reply.confirm(email, w["staff"])
    assert _messages(w["req"]) == []


def test_staff_inbox_add_never_writes_in_a_staff_members_name(w):
    """An older hold (before 0.86.0) from a staff member, added by another
    board member: the actor's own internal note, never the staff member's."""
    code = _code(w["staff"].person, w["req"])
    email = receive(
        raw_email(to=f"board+{code}@{DOMAIN}", sender=BOARD_ADDR, message_id="<old@mail.example>")
    )
    # It landed (checked, known). Make an equivalent legacy hold by hand.
    assert email.state == InboxState.ON_THREAD
    from comms.tests.test_inbox_threads import _email

    legacy = _email(
        person=w["staff"].person,
        subject_id=w["req"].pk,
        auth="not_checked",
        hold=InboxHold.NOT_CHECKED,
    )
    message = inbox_receive.add_to_thread(legacy, w["board"], confirmed=True)
    assert message.author == w["board"] and message.internal


# --- What staff are told ---------------------------------------------------------------------


def test_thread_emails_to_staff_say_a_reply_is_seen_by_everyone(
    w, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="More detail", actor=w["owner"])
    staff_mail = [m for m in mail.outbox if BOARD_ADDR in m.to]
    assert staff_mail
    assert threads.STAFF_REPLY_NOTE in staff_mail[0].body
    assert "seen by everyone on it" in staff_mail[0].body
    assert "Internal notes can only be written in the portal" in staff_mail[0].body
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Reply", actor=w["board"])
    owner_mail = [m for m in mail.outbox if OWNER_ADDR in m.to]
    assert owner_mail and threads.STAFF_REPLY_NOTE not in owner_mail[0].body


def test_an_emailed_staff_reply_moves_the_request_to_in_progress(w):
    """Owner 2026-12-08: a staff reply, typed or emailed, moves it on; the
    email itself decides nothing else."""
    _reply(w)
    with system_access("test"):
        assert OwnerRequest.objects.get(pk=w["req"].pk).state == "in_progress"


# --- Security review follow-ups (0.86.0) ------------------------------------------------------


def test_bounce_times_are_the_portals_clock_never_the_senders_date(w):
    """Review L4: the outside-code bounce check (``thread_people._bouncing``)
    compares ``EmailBounce.received_at``, which ``bounces.record`` sets from
    the portal's clock, never from the report's own date."""
    import datetime

    from django.utils import timezone

    from comms import bounces
    from comms.models import EmailBounce

    old = timezone.now() - datetime.timedelta(days=400)
    parsed = bounces.Parsed(
        address_hash="",
        addr16="",
        kind="hard",
        status="5.1.1",
        mail_kind="",
        sent_at=old,
        dedupe="review-l4",
    )
    before = timezone.now()
    bounces.record([parsed], known={})
    with system_access("test"):
        row = EmailBounce.objects.get(dedupe="review-l4")
    assert row.received_at >= before and row.sent_at == old


# --- 0.86.0 release review B3: a held reply is released, never stuck ---------------------


def _later(monkeypatch, days: float):
    import datetime

    from django.utils import timezone

    now = timezone.now() + datetime.timedelta(days=days)
    monkeypatch.setattr(timezone, "now", lambda: now)


def test_a_held_reply_is_released_to_the_board_after_three_days(w, client, monkeypatch):
    email = _reply(w, auth="fail", message_id="<late@mail.example>")
    assert not _visible(w["board"], email)
    _later(monkeypatch, 2.9)
    assert not _visible(w["board"], email) and inbox_staff_reply.my_items(w["staff"])
    _later(monkeypatch, 3.1)
    # Released: the board's Held replies, marked as having waited for them.
    assert _visible(w["board"], email)
    assert not inbox_staff_reply.waits_for_its_staff_member(email)
    assert inbox_staff_reply.waited_for(email) == w["staff"].person.display_name
    assert inbox_staff_reply.my_items(w["staff"]) == []
    client.force_login(w["board"])
    page = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert 'data-testid="staff-waited"' in page
    assert f"Waited for {w['staff'].person.display_name}" in page
    # Sorted by another board member: their own internal note, never posted
    # as the staff member's reply.
    message = inbox_receive.add_to_thread(email, w["board"], confirmed=True)
    assert message.author == w["board"] and message.internal


def test_a_held_reply_is_released_once_its_staff_member_is_no_longer_staff(w):
    email = _reply(w, auth="fail", message_id="<gone@mail.example>")
    assert not _visible(w["board"], email)
    with system_access("test"):
        seat = BoardSeat.objects.get(person=w["staff"].person, term_end__isnull=True)
    community.end_board_seat(seat, reason="resigned", ended_on=days_ago(1), actor=SYSTEM)
    assert _visible(w["board"], email)
    assert inbox_staff_reply.waited_for(email) == w["staff"].person.display_name
    assert _messages(w["req"]) == []  # never posted by itself


def test_an_answered_held_reply_is_not_marked_as_waiting():
    """A reply its staff member said is not theirs is an ordinary held reply."""
    from comms.models import InboundEmail

    assert inbox_staff_reply.waited_for(InboundEmail(hold=InboxHold.NONE)) == ""


def test_an_arc_reviewer_never_sees_an_arc_email_that_became_a_request_note(w):
    """0.86.0 release review (C1): the ARC reviewer's Inbox scope applies the
    board side's filters: email to the ARC topic whose words became an internal
    note on an owner request (which a reviewer may not read) is hidden."""
    from django.utils import timezone

    from comms.models import InboundEmail, InboxTopicKind

    reviewer = make_member(roles=[Role.ARC_REVIEWER])
    with system_access("test"):
        email = InboundEmail.objects.create(
            dedupe="dedupe-arc-note",
            message_id="<arc-note@mail.example>",
            sender_address="neighbor@mail.example",
            sender_name="",
            sender_hash="h-arc-note",
            to_address=f"arc@{DOMAIN}",
            text="About the fence",
            received_at=timezone.now(),
            topic_kind=InboxTopicKind.ARC,
        )
    assert InboundEmail.objects.for_user(reviewer).filter(pk=email.pk).exists()
    with system_access("test"):
        ThreadMessage.objects.create(
            subject_kind="request",
            subject_id=w["req"].pk,
            author=w["board"],
            body="Note from the email",
            internal=True,
            inbound_email=email,
        )
    assert not InboundEmail.objects.for_user(reviewer).filter(pk=email.pk).exists()
    assert InboundEmail.objects.for_user(w["board2"]).filter(pk=email.pk).exists()
