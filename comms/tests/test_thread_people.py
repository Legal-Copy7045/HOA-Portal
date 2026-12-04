"""Replies to several people on a thread (0.73.0, D-MULTI-REPLY, owner
2026-12-04): who may add people, where each gets what (portal notice for
members, the text by plain email for everyone else, one email each), outside
addresses' own reply codes (wrong address, wrong thread, revoked, lapsed),
who said what and Anonymous mode ("Another Homeowner") on pages and in
emails, own matters, the participant's conversation page and its scoping,
testers-only mail on a test system (D163), append-only records and audit
without addresses. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import thread_anonymity, thread_people, threads
from comms.models import (
    InboxHold,
    ThreadAnonymity,
    ThreadDelivery,
    ThreadDeliveryHow,
    ThreadMessage,
    ThreadOutsideCode,
    ThreadParticipant,
)
from comms.tests.test_inbox_receiving import (  # noqa: F401 (the fixture)
    DOMAIN,
    OTHER_ADDR,
    OWNER_ADDR,
    raw_email,
    receive,
    setup,
)
from community.models import Role
from community.tests.factories import LotFactory, PersonFactory, make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access
from operations import services as operations

pytestmark = pytest.mark.django_db

OUTSIDE = "casey.contractor@builder.example"
OUTSIDE2 = "drew.surveyor@survey.example"
OWNER_NAME = "Pat Quinlan"  # fictional
OTHER_NAME = "Sam Ostrander"  # fictional
WRITER = "Jordan Quill"  # a fictional board member


@pytest.fixture
def w(setup):  # noqa: F811 (the imported fixture)
    with system_access("test"):
        for user, name in (
            (setup["owner"], OWNER_NAME),
            (setup["other"], OTHER_NAME),
            (setup["board"], WRITER),
        ):
            user.person.display_name = name
            user.person.save()
    setup["manager"] = make_member(roles=[Role.MANAGER])
    return setup


def _reply(w, *, actor=None, body="We will look at the fence.", people=(), outside="", **kw):
    return thread_people.reply(
        "request",
        w["req"],
        body=body,
        person_ids=[p.pk for p in people],
        outside_text=outside,
        confirm_outside=kw.pop("confirm_outside", bool(outside)),
        actor=actor or w["board"],
        **kw,
    )


def _sent(callbacks):
    return list(mail.outbox)


def _page(client, user, req):
    client.force_login(user)
    response = client.get(reverse("request_detail", args=[req.pk]))
    assert response.status_code == 200
    return response.content.decode()


def _code(w, address=OUTSIDE) -> ThreadOutsideCode:
    with system_access("test"):
        return ThreadOutsideCode.objects.get(address=address, subject_id=w["req"].pk)


def _all_text(message) -> str:
    """Every header and the body of one sent email."""
    msg = message.message()
    return "\n".join(f"{k}: {v}" for k, v in msg.items()) + "\n" + message.body


# --- Who may do it ---------------------------------------------------------------------------


def test_policy_board_and_manager_add_people_only_the_board_decides_anonymity():
    from core import policy

    can = {a: set(g) for a, g in policy.PERMISSIONS.items()}
    assert can["thread.recipients"] == {policy.BOARD, policy.MANAGER}
    assert can["thread.anonymous"] == {policy.BOARD}


def test_an_owner_cannot_reply_to_several_people(w):
    with pytest.raises(PermissionDenied):
        _reply(w, actor=w["owner"], people=[w["other"].person])


def test_the_manager_can_add_people(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, actor=w["manager"], people=[w["other"].person])
    assert thread_people.is_participant("request", w["req"].pk, w["other"])


def test_own_matter_is_refused(w):
    """A board member who owns the home asks another board member (D65)."""
    w["board"].person  # noqa: B018
    owner_board = make_member(board=True, lots=[w["lot"]])
    with pytest.raises(threads.ThreadError):
        _reply(w, actor=owner_board, people=[w["other"].person])
    with pytest.raises(threads.ThreadError):
        thread_anonymity.turn_on("request", w["req"], actor=owner_board)


def test_people_out_of_the_actors_scope_are_refused(w):
    with pytest.raises(threads.ThreadError):
        thread_people.reply(
            "request",
            w["req"],
            body="x",
            person_ids=[999999],
            actor=w["board"],
        )


# --- Delivery: portal members --------------------------------------------------------------


def test_all_portal_members_get_the_portal_notice_never_the_text(
    w, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        message = _reply(w, body="Secret words 4471", people=[w["other"].person])
    to_other = [m for m in mail.outbox if m.to == [OTHER_ADDR]]
    assert len(to_other) == 1
    assert "Secret words 4471" not in _all_text(to_other[0])
    assert reverse("thread_conversation", args=["request", w["req"].pk]) in to_other[0].body
    # The owner gets the usual "The board has replied" notice, once.
    assert len([m for m in mail.outbox if m.to == [OWNER_ADDR]]) == 1
    for m in mail.outbox:
        assert "Secret words 4471" not in _all_text(m)
        assert len(m.to) == 1 and not m.cc and not m.bcc
    with system_access("test"):
        deliveries = list(ThreadDelivery.objects.filter(message=message))
    assert [d.how for d in deliveries] == [ThreadDeliveryHow.PORTAL_NOTICE]


def test_a_participant_reads_and_answers_on_the_conversation_page(
    client, w, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, body="Can you check the shared fence?", people=[w["other"].person])
    client.force_login(w["other"])
    # The item itself stays out of their scope.
    assert client.get(reverse("request_detail", args=[w["req"].pk])).status_code == 404
    url = reverse("thread_conversation", args=["request", w["req"].pk])
    page = client.get(url).content.decode()
    assert "Can you check the shared fence?" in page and "Broken fence" not in page
    threads.post("request", w["req"], body="Internal 5512", internal=True, actor=w["board"])
    assert "Internal 5512" not in client.get(url).content.decode()
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(url, {"body": "Yes, it leans on my side."})
    assert response.status_code == 302
    with system_access("test"):
        mine = ThreadMessage.objects.filter(author=w["other"], subject_id=w["req"].pk).get()
    assert not mine.internal and not mine.as_board


def test_a_third_owner_and_a_former_participant_get_404(
    client, w, django_capture_on_commit_callbacks
):
    third = make_member(lots=[LotFactory()])
    client.force_login(third)
    url = reverse("thread_conversation", args=["request", w["req"].pk])
    assert client.get(url).status_code == 404
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, people=[w["other"].person])
    with system_access("test"):
        row = ThreadParticipant.objects.get(person=w["other"].person)
    thread_people.end_participant("request", w["req"], row.pk, actor=w["board"])
    client.force_login(w["other"])
    assert client.get(url).status_code == 404
    with pytest.raises(threads.ThreadError):
        threads.post("request", w["req"], body="still here?", actor=w["other"])


def test_the_item_owner_is_sent_to_the_item_page(client, w):
    client.force_login(w["owner"])
    response = client.get(reverse("thread_conversation", args=["request", w["req"].pk]))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("request_detail", args=[w["req"].pk]))


# --- Delivery: outside addresses -----------------------------------------------------------


def test_outside_addresses_get_the_text_by_plain_email_one_each(
    w, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        message = _reply(
            w,
            body="The fence crew comes Tuesday.",
            people=[w["other"].person],
            outside=f"{OUTSIDE}, {OUTSIDE2}",
        )
    outside = [m for m in mail.outbox if m.to in ([OUTSIDE], [OUTSIDE2])]
    assert len(outside) == 2
    for m in outside:
        assert "The fence crew comes Tuesday." in m.body
        assert len(m.to) == 1 and not m.cc and not m.bcc
        text = _all_text(m)
        other = OUTSIDE2 if m.to == [OUTSIDE] else OUTSIDE
        assert other not in text and OWNER_ADDR not in text and OTHER_ADDR not in text
        assert WRITER not in text  # the board voice, never the writer
        code = _code(w, m.to[0])
        assert m.reply_to == [f"board+{code.code}@{DOMAIN}"]
    # Members on a mixed thread keep the portal notice.
    to_other = [m for m in mail.outbox if m.to == [OTHER_ADDR]]
    assert to_other and "The fence crew comes Tuesday." not in to_other[0].body
    with system_access("test"):
        hows = sorted(d.how for d in ThreadDelivery.objects.filter(message=message))
    assert hows == ["email_text", "email_text", "portal_notice"]
    event = AuditEvent.objects.get(action="thread.recipients_added")
    assert OUTSIDE not in str(event.metadata) and "fence crew" not in str(event.metadata)
    assert event.metadata["outside"] == 2
    assert len(event.metadata["address_hashes"].split(",")) == 2


def test_later_messages_carry_a_short_quote_of_the_one_before(
    w, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, body="First words.", outside=OUTSIDE)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Second words.", actor=w["owner"])
    (m,) = [m for m in mail.outbox if m.to == [OUTSIDE]]
    assert m.body.startswith(f"{OWNER_NAME} wrote:")
    assert "Second words." in m.body and "> First words." in m.body


def test_internal_notes_never_reach_outside_people(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Board only 8812", internal=True, actor=w["board"])
    assert not [m for m in mail.outbox if m.to == [OUTSIDE]]


def test_outside_needs_the_tick_a_valid_address_and_the_inbox(w, settings):
    with pytest.raises(threads.ThreadError, match="Tick the box"):
        _reply(w, outside=OUTSIDE, confirm_outside=False)
    for bad in ("not-an-address", f"someone@{DOMAIN}", "a@b@c.example", "x" * 250 + "@a.example"):
        with pytest.raises(threads.ThreadError):
            _reply(w, outside=bad)
    with pytest.raises(threads.ThreadError, match="at most"):
        _reply(w, outside=", ".join(f"p{i}@mail.example" for i in range(11)))
    settings.INBOX_REPLY_ADDRESS = ""
    with pytest.raises(threads.ThreadError, match="Association inbox"):
        _reply(w, outside=OUTSIDE)
    with system_access("test"):
        assert not ThreadOutsideCode.objects.exists()


def test_a_typed_address_of_someone_in_people_adds_that_person(
    w, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OTHER_ADDR)
    assert thread_people.is_participant("request", w["req"].pk, w["other"])
    with system_access("test"):
        assert not ThreadOutsideCode.objects.exists()


def test_a_person_without_a_login_gets_the_text_and_their_own_code(
    w, django_capture_on_commit_callbacks
):
    no_login = PersonFactory(display_name="Robin Oakes", email="robin.oakes@mail.example")
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, body="Words for Robin.", people=[no_login], confirm_outside=True)
    (m,) = [m for m in mail.outbox if m.to == ["robin.oakes@mail.example"]]
    assert "Words for Robin." in m.body
    code = _code(w, "robin.oakes@mail.example")
    assert code.person == no_login


# --- Outside reply codes ---------------------------------------------------------------------


def _outside_reply(w, code, *, sender=OUTSIDE, n=1, auth="ok", now=None, body="On it."):
    return receive(
        raw_email(
            to=f"board+{code.code}@{DOMAIN}",
            sender=sender,
            body=body,
            auth=auth,
            message_id=f"<outside{n}-{code.pk}@mail.example>",
        ),
        now=now,
    )


def test_an_outside_reply_lands_marked_from_outside(client, w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE, outside_name="Fence crew")
    code = _code(w)
    with django_capture_on_commit_callbacks(execute=True):
        email = _outside_reply(w, code, body="Tuesday at 9 works.")
    assert email.thread_message_id and email.outside_code_id == code.pk
    message = ThreadMessage.objects.get(pk=email.thread_message_id)
    assert message.author_id is None and message.outside_code_id == code.pk
    assert not message.internal and message.as_board is False
    owner_page = _page(client, w["owner"], w["req"])
    assert "Fence crew" in owner_page and "From outside" in owner_page
    assert OUTSIDE not in owner_page
    board_page = _page(client, w["board"], w["req"])
    assert OUTSIDE in board_page and "Tuesday at 9 works." in board_page


def test_an_outside_code_from_another_address_is_held(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE)
    email = _outside_reply(w, _code(w), sender=OUTSIDE2)
    assert email.thread_message_id is None and email.hold == InboxHold.UNKNOWN_SENDER


def test_an_outside_code_works_for_its_own_thread_only(w, django_capture_on_commit_callbacks):
    other_req = w["other_req"]
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE)
        thread_people.reply(
            "request",
            other_req,
            body="x",
            outside_text=OUTSIDE,
            confirm_outside=True,
            actor=w["board"],
        )
    with system_access("test"):
        a = ThreadOutsideCode.objects.get(subject_id=w["req"].pk)
        b = ThreadOutsideCode.objects.get(subject_id=other_req.pk)
    assert a.code != b.code
    email = _outside_reply(w, a)
    assert (email.subject_kind, email.subject_id) == ("request", w["req"].pk)
    with system_access("test"):
        assert not ThreadMessage.objects.filter(
            subject_id=other_req.pk, outside_code__isnull=False
        ).exists()
    # A person's own code is never an outside code and the other way round.
    assert thread_people.outside_code_record("abcdefghijkm") is None


def test_a_revoked_outside_code_lands_nowhere_and_gets_no_more_mail(
    w, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE)
    code = _code(w)
    thread_people.revoke_code("request", w["req"], code.pk, actor=w["board"])
    email = _outside_reply(w, code)
    assert email.thread_message_id is None and email.hold == InboxHold.NO_MATCH
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="After revoke", actor=w["owner"])
    assert not [m for m in mail.outbox if m.to == [OUTSIDE]]
    meta = AuditEvent.objects.get(action="thread.outside_revoked").metadata
    assert OUTSIDE not in str(meta)


def test_an_outside_code_lapses_after_its_last_email(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE)
    code = _code(w)
    later = timezone.now() + datetime.timedelta(days=thread_people.OUTSIDE_CODE_DAYS + 1)
    assert not thread_people.code_valid(code, later)
    email = _outside_reply(w, code, now=later)
    assert email.thread_message_id is None and email.hold == InboxHold.NO_MATCH


def test_an_unchecked_outside_reply_is_held_then_confirmed(
    client, w, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE)
    email = _outside_reply(w, _code(w), auth="fail", body="Unconfirmed 3391")
    assert email.hold == InboxHold.NOT_CHECKED
    assert "Unconfirmed 3391" not in _page(client, w["owner"], w["req"])
    client.force_login(w["board"])
    url = reverse("thread_email_confirm", args=["request", w["req"].pk, email.pk])
    assert client.post(url).status_code == 302
    message = ThreadMessage.objects.get(body="Unconfirmed 3391")
    assert message.outside_code_id and not message.internal


# --- Who said what and Anonymous mode --------------------------------------------------------


@pytest.fixture
def two_homeowners(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, body="Board asks both.", people=[w["other"].person], outside=OUTSIDE)
        threads.post("request", w["req"], body="Owner words 1001", actor=w["owner"])
        threads.post("request", w["req"], body="Neighbor words 2002", actor=w["other"])
    return w


def test_homeowners_see_who_said_what(client, two_homeowners):
    w = two_homeowners
    page = _page(client, w["owner"], w["req"])
    assert OTHER_NAME in page and "Another Homeowner" not in page


def test_anonymous_mode_hides_other_homeowners_everywhere(
    client, two_homeowners, django_capture_on_commit_callbacks
):
    w = two_homeowners
    thread_anonymity.turn_on("request", w["req"], actor=w["board"])
    owner_page = _page(client, w["owner"], w["req"])
    assert OTHER_NAME not in owner_page and "Another Homeowner" in owner_page
    assert "You" in owner_page  # their own messages stay theirs
    client.force_login(w["other"])
    conversation = client.get(
        reverse("thread_conversation", args=["request", w["req"].pk])
    ).content.decode()
    assert OWNER_NAME not in conversation and "Another Homeowner" in conversation
    # The board side still sees names.
    board_page = _page(client, w["board"], w["req"])
    assert OTHER_NAME in board_page and OWNER_NAME in board_page
    # Outside emails: the body, the quote and every header.
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        threads.post("request", w["req"], body="Owner again 3003", actor=w["owner"])
    (m,) = [m for m in mail.outbox if m.to == [OUTSIDE]]
    text = _all_text(m)
    assert OWNER_NAME not in text and OTHER_NAME not in text
    assert m.body.startswith("Another Homeowner wrote:")
    assert "Earlier message (Another Homeowner" in m.body
    for sent in mail.outbox:
        assert OWNER_NAME not in _all_text(sent) and OTHER_NAME not in _all_text(sent)


def test_switching_off_never_reveals_what_was_written_while_on(client, two_homeowners):
    w = two_homeowners
    thread_anonymity.turn_on("request", w["req"], actor=w["board"])
    threads.post("request", w["req"], body="Said while anonymous", actor=w["other"])
    thread_anonymity.turn_off("request", w["req"], actor=w["board"])
    later = timezone.now() + datetime.timedelta(seconds=5)
    with system_access("test"):
        ThreadMessage.objects.create(
            subject_kind="request",
            subject_id=w["req"].pk,
            author=w["other"],
            body="Said after",
            as_board=False,
            created_at=later,
        )
    rows = thread_anonymity.rows_for("request", w["req"].pk)
    with system_access("test"):
        during = ThreadMessage.objects.get(body="Said while anonymous")
        after = ThreadMessage.objects.get(body="Said after")
    assert thread_people.writer_label(during, viewer=w["owner"], rows=rows) == "Another Homeowner"
    assert thread_people.writer_label(after, viewer=w["owner"], rows=rows) == OTHER_NAME


def test_the_manager_never_decides_anonymous_mode(w):
    with pytest.raises(PermissionDenied):
        thread_anonymity.turn_on("request", w["req"], actor=w["manager"])


def test_at_high_a_second_board_member_agrees_to_switch_off(w, high_security_level):
    from core import delayed

    thread_anonymity.turn_on("request", w["req"], actor=w["board"])
    proposal = thread_anonymity.turn_off("request", w["req"], actor=w["board"])
    assert not isinstance(proposal, ThreadAnonymity)
    assert thread_anonymity.is_on("request", w["req"].pk)
    with pytest.raises(delayed.DelayedError):
        delayed.agree(proposal, actor=w["board"])
    delayed.agree(proposal, actor=w["board2"])
    assert not thread_anonymity.is_on("request", w["req"].pk)
    row = ThreadAnonymity.objects.unscoped("test").order_by("-id").first()
    assert row.agreed_by == w["board2"] and row.actor == w["board"]
    assert AuditEvent.objects.filter(action="thread.anonymous_off").exists()


def test_switching_is_audited_with_ids_only(w):
    thread_anonymity.turn_on("request", w["req"], actor=w["board"])
    event = AuditEvent.objects.get(action="thread.anonymous_on")
    assert set(event.metadata) == {"kind", "object_id", "row_id"}


# --- Test systems (D163) and records ---------------------------------------------------------


def test_on_a_test_system_outside_mail_still_goes_to_testers_only(
    w, settings, django_capture_on_commit_callbacks
):
    from comms import testmail
    from comms.models import Tester

    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = "fallback-inbox@example.com"
    make_member(board=True, email="bob.tester@example.com")
    Tester.objects.create(email="bob.tester@example.com", label="Bob")
    assert testmail.active()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, body="Only testers see this.", outside=OUTSIDE)
    sent_to = {a.lower() for m in mail.outbox for a in m.recipients()}
    assert OUTSIDE not in sent_to
    assert sent_to <= {"bob.tester@example.com", "fallback-inbox@example.com"}


def test_sent_records_are_append_only(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE, people=[w["other"].person])
    with system_access("test"):
        delivery = ThreadDelivery.objects.first()
        code = ThreadOutsideCode.objects.first()
        participant = ThreadParticipant.objects.first()
    for row in (delivery, code, participant):
        with pytest.raises(AppendOnlyError):
            row.save()
        with pytest.raises(AppendOnlyError):
            row.delete()


def test_owners_reach_none_of_the_records_through_scoping(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        _reply(w, outside=OUTSIDE, people=[w["other"].person])
    for model in (ThreadDelivery, ThreadOutsideCode, ThreadParticipant):
        assert not model.objects.for_user(w["owner"]).exists()
        assert not model.objects.for_user(w["other"]).exists()


# --- Pages -----------------------------------------------------------------------------------


def test_reply_many_page_for_board_and_404_for_another_owners_item(client, w):
    page = _page(client, w["board"], w["req"])
    assert "Reply to several people" in page and "Turn on Anonymous mode" in page
    owner_page = _page(client, w["owner"], w["req"])
    assert "Reply to several people" not in owner_page
    assert "Turn on Anonymous mode" not in owner_page
    client.force_login(w["other"])
    for name, kwargs in (
        ("thread_reply_many", {}),
        ("thread_anonymous", {}),
        ("thread_outside_revoke", {"code_id": 1}),
        ("thread_participant_end", {"participant_id": 1}),
    ):
        url = reverse(name, kwargs={"kind": "request", "pk": w["req"].pk, **kwargs})
        assert client.post(url, {"body": "x", "people": [w["other"].person.pk]}).status_code == 404


def test_manager_page_has_no_anonymous_switch(client, w):
    page = _page(client, w["manager"], w["req"])
    assert "Reply to several people" in page and "Turn on Anonymous mode" not in page


def test_reply_many_through_the_page(client, w, django_capture_on_commit_callbacks):
    client.force_login(w["board"])
    url = reverse("thread_reply_many", args=["request", w["req"].pk])
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            url,
            {
                "body": "Page words",
                "people": [w["other"].person.pk],
                "outside": OUTSIDE,
                "confirm_outside": "on",
            },
        )
    assert response.status_code == 302
    assert thread_people.is_participant("request", w["req"].pk, w["other"])
    assert _code(w).address == OUTSIDE
    board_page = _page(client, w["board"], w["req"])
    assert "People added to this conversation" in board_page and OUTSIDE in board_page


def test_owner_operations_requests_unaffected(w):
    """A new request from the neighbor is not opened to the requester."""
    req = operations.submit_request(
        lot=w["other_req"].lot,
        request_type="maintenance",
        subject="Mailbox",
        description="Leaning.",
        actor=w["other"],
    )
    assert not thread_people.is_participant("request", req.pk, w["owner"])
