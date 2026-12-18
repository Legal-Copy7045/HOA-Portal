"""Sending a question to the board from Acorn (D-ASSISTANT-SEND, owner
2026-12-18): when an answer doesn't help, the person sends their question to the
board as their own "Ask the board" request, and only if they tick it, this
conversation too. They see what goes before they press Send; the AI sends
nothing. Only the person's own session can send its conversation. Gemini is
faked throughout: no network."""

# ruff: noqa: F811  (the fixtures come from test_assistant)
from __future__ import annotations

from unittest import mock

import pytest
from django.test import Client
from django.urls import reverse

from audit.models import AuditEvent
from community import assistant
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant import ai_key, board, fake_answer, on, owner  # noqa: F401
from operations.models import OwnerRequest

pytestmark = pytest.mark.django_db


def _post_question(client, question="Can I put in a fence?"):
    with mock.patch(
        "core.ai.answer_question",
        side_effect=lambda q, ps, pages: fake_answer(
            passages=[next(p["id"] for p in ps if p["label"].endswith("5.1(c)"))]
        ),
    ):
        return client.post(reverse("assistant_ask"), {"question": question})


def test_an_answer_offers_to_send_the_question_to_the_board(client, on, owner):
    client.force_login(owner)
    html = _post_question(client).content.decode()
    assert 'data-testid="assistant-send"' in html
    assert reverse("assistant_send", args=[1]) in html


def test_the_send_page_shows_what_goes_with_the_conversation_unticked(client, on, owner):
    client.force_login(owner)
    _post_question(client)
    page = client.get(reverse("assistant_send", args=[1]))
    html = page.content.decode()
    assert page.status_code == 200
    assert "Can I put in a fence?" in html
    box = html.split('data-testid="assistant-send-include"')[0].rsplit("<input", 1)[1]
    assert "checked" not in box
    assert 'data-testid="assistant-send-conversation"' in html
    assert "front wall of the house" in html


def test_sending_without_the_conversation_sends_only_the_message(client, on, owner):
    client.force_login(owner)
    _post_question(client)
    reply = client.post(reverse("assistant_send", args=[1]), {"message": "Can my fence be 6 feet?"})
    made = OwnerRequest.objects.unscoped("test").get()
    assert reply.status_code == 302 and reply["Location"] == reverse(
        "request_detail", args=[made.pk]
    )
    assert made.requested_by == owner
    assert made.subject.startswith(assistant.SEND_SUBJECT)
    assert made.description == "Can my fence be 6 feet?"
    event = AuditEvent.objects.get(action="assistant.sent_to_board")
    assert event.metadata == {"request_id": made.pk, "conversation": False}
    assert AuditEvent.objects.filter(action="request.submitted").count() == 1
    # The request is the person's own: they can open it.
    assert client.get(reverse("request_detail", args=[made.pk])).status_code == 200


def test_sending_with_the_conversation_adds_the_questions_and_answers(client, on, owner):
    client.force_login(owner)
    _post_question(client)
    _post_question(client, "How tall may a fence be?")
    client.post(
        reverse("assistant_send", args=[2]),
        {"message": "Can my fence be 6 feet?", "include": "1"},
    )
    made = OwnerRequest.objects.unscoped("test").get()
    assert made.description.startswith("Can my fence be 6 feet?")
    assert "My conversation with Acorn" in made.description
    assert "Q: Can I put in a fence?" in made.description
    assert "Q: How tall may a fence be?" in made.description
    assert "front wall of the house" in made.description
    event = AuditEvent.objects.get(action="assistant.sent_to_board")
    assert event.metadata["conversation"] is True
    assert "fence" not in str(event.metadata)


def test_an_empty_message_is_refused(client, on, owner):
    client.force_login(owner)
    _post_question(client)
    page = client.post(reverse("assistant_send", args=[1]), {"message": "  "})
    assert page.status_code == 200 and b"assistant-send-error" in page.content
    assert not OwnerRequest.objects.unscoped("test").exists()


def test_only_ones_own_session_can_send_its_conversation(client, on, owner):
    client.force_login(owner)
    _post_question(client)
    assert client.get(reverse("assistant_send", args=[9])).status_code == 404
    other = Client()
    other.force_login(make_member(lots=[LotFactory(street_address="7 Beta Road")]))
    assert other.get(reverse("assistant_send", args=[1])).status_code == 404
    assert other.post(reverse("assistant_send", args=[1]), {"message": "x"}).status_code == 404
    assert not OwnerRequest.objects.unscoped("test").exists()


def test_someone_with_no_home_gets_no_send_link(client, on):
    homeless = make_member(lots=[])
    assert not assistant.can_send_to_board(homeless)
    client.force_login(homeless)
    html = _post_question(client).content.decode()
    assert 'data-testid="assistant-send"' not in html
    assert client.get(reverse("assistant_send", args=[1])).status_code in (403, 404)


def test_who_may_not_open_the_send_page(client, on):
    client.force_login(make_member(roles=["sysadmin"]))
    assert client.get(reverse("assistant_send", args=[1])).status_code == 403


def test_a_board_member_sees_the_sent_question_in_requests(client, on, owner):
    client.force_login(owner)
    _post_question(client)
    client.post(reverse("assistant_send", args=[1]), {"message": "Can my fence be 6 feet?"})
    made = OwnerRequest.objects.unscoped("test").get()
    board_client = Client()
    board_client.force_login(on)
    assert board_client.get(reverse("request_detail", args=[made.pk])).status_code == 200
