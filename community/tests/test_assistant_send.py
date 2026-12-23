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
        side_effect=lambda q, ps, pages, **_k: fake_answer(
            passages=[next(p["id"] for p in ps if p["label"].endswith("5.1(c)"))]
        ),
    ):
        return client.post(reverse("assistant_ask"), {"question": question})


def test_an_answer_offers_to_send_the_question_to_the_board(client, on, owner):
    client.force_login(owner)
    html = _post_question(client).content.decode()
    assert 'data-testid="assistant-send"' in html
    assert reverse("assistant_send", args=[1]) in html


def test_the_send_page_shows_what_goes_with_the_conversation_ticked(client, on, owner):
    # Included by default (owner 2026-12-18: "acorn convo should be included by default").
    client.force_login(owner)
    _post_question(client)
    page = client.get(reverse("assistant_send", args=[1]))
    html = page.content.decode()
    assert page.status_code == 200
    assert "Can I put in a fence?" in html
    box = html.split('data-testid="assistant-send-include"')[0].rsplit("<input", 1)[1]
    assert "checked" in box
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
    assert "My conversation with the AI help assistant" in made.description
    assert "Q: Can I put in a fence?" in made.description
    assert "Q: How tall may a fence be?" in made.description
    assert "front wall of the house" in made.description
    event = AuditEvent.objects.get(action="assistant.sent_to_board")
    assert event.metadata["conversation"] is True
    assert "fence" not in str(event.metadata)


def test_a_question_about_acorns_look_offers_no_send_link(client, on, owner):
    """Release 0.132.0 review BUG-005: nothing for the board in it."""
    client.force_login(owner)
    html = client.post(reverse("assistant_ask"), {"question": "Why do you look like that?"})
    assert 'data-testid="assistant-send"' not in html.content.decode()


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


def test_the_daily_purge_deletes_ended_sessions_with_their_conversation():
    """The conversation kept for sending lives in the session; the daily
    purge deletes ended sessions, so it never outlives the sign-in by more
    than a day (0.131.0 review EXP-001)."""
    import datetime

    from django.contrib.sessions.backends.db import SessionStore
    from django.contrib.sessions.models import Session
    from django.utils import timezone

    from community.assistant_views import HISTORY_KEY

    ended, live = SessionStore(), SessionStore()
    for store in (ended, live):
        store[HISTORY_KEY] = [{"n": 1, "q": "Can I paint my door?", "a": "Yes."}]
        store.create()
    Session.objects.filter(session_key=ended.session_key).update(
        expire_date=timezone.now() - datetime.timedelta(minutes=1)
    )
    assistant.purge()
    assert not Session.objects.filter(session_key=ended.session_key).exists()
    assert Session.objects.filter(session_key=live.session_key).exists()


def test_a_message_over_the_limit_is_refused_not_cut(owner):
    """0.131.0 review EXP-003: the server refuses a message over 2,000 characters."""
    with pytest.raises(assistant.AssistantError):
        assistant.send_to_board("x" * (assistant.MAX_SEND + 1), [], lot=None, actor=owner)


def test_when_no_questions_are_kept_nothing_is_kept_for_sending(client, on, owner):
    """Aikido PR 217: with assistant.keep_days 0 the session keeps no
    conversation, and the answer offers the plain Ask the board link."""
    from community import rules
    from community.assistant_views import HISTORY_KEY

    real = rules.rule

    def no_keeping(key, *a, **kw):
        return "0" if key == "assistant.keep_days" else real(key, *a, **kw)

    client.force_login(owner)
    with mock.patch.object(rules, "rule", side_effect=no_keeping):
        page = _post_question(client)
    html = page.content.decode()
    assert 'data-testid="assistant-send"' not in html
    assert 'data-testid="assistant-ask-board"' in html
    assert HISTORY_KEY not in client.session
    assert client.get(reverse("assistant_send", args=[1])).status_code == 404


def test_the_send_page_is_never_stored_by_the_browser(client, on, owner):
    client.force_login(owner)
    _post_question(client)
    page = client.get(reverse("assistant_send", args=[1]))
    assert "no-store" in page["Cache-Control"] and "private" in page["Cache-Control"]


def test_a_long_conversation_drops_whole_older_exchanges_and_says_so():
    """Aikido PR 217: never cut mid-way; the request says what was left out."""
    exchanges = [{"n": i, "q": f"Question {i}?" + "q" * 480, "a": "a" * 1500} for i in range(6)]
    kept, left = assistant.fit_conversation("m" * assistant.MAX_SEND, exchanges)
    assert left > 0 and kept == exchanges[left:]
    text = "m" * assistant.MAX_SEND + assistant.conversation_text(kept, left)
    assert len(text) <= assistant.SEND_LIMIT
    assert f"{left} earlier question" in text
    assert kept[-1]["q"] in text


def _no_keeping():
    from community import rules

    real = rules.rule

    def no_keeping(key, *a, **kw):
        return "0" if key == "assistant.keep_days" else real(key, *a, **kw)

    return mock.patch.object(rules, "rule", side_effect=no_keeping)


def test_switching_to_keep_no_questions_drops_a_kept_conversation_on_send(client, on, owner):
    """0.132.0 Aikido low: the send page checks the board's choice again."""
    from community.assistant_views import HISTORY_KEY

    client.force_login(owner)
    _post_question(client)
    assert HISTORY_KEY in client.session
    with _no_keeping():
        assert client.get(reverse("assistant_send", args=[1])).status_code == 404
        assert client.post(reverse("assistant_send", args=[1]), {"message": "x"}).status_code == 404
    assert HISTORY_KEY not in client.session
    assert not OwnerRequest.objects.unscoped("test").exists()


def test_a_question_about_acorns_look_still_clears_a_conversation_when_none_is_kept(
    client, on, owner
):
    """0.132.0 Aikido low: the about-me answer no longer returns before the clean-up."""
    from community.assistant_views import HISTORY_KEY

    client.force_login(owner)
    _post_question(client)
    assert HISTORY_KEY in client.session
    with _no_keeping():
        client.post(reverse("assistant_ask"), {"question": "Why do you look like that?"})
    assert HISTORY_KEY not in client.session


# Inside Acorn's panel (owner 2026-12-18: "do we need a page or could it be done from the Acorn
# window?" and "the button is huge").


def test_the_panel_gets_the_send_form_as_a_fragment_with_cancel(client, on, owner):
    client.force_login(owner)
    _post_question(client)
    page = client.get(reverse("assistant_send", args=[1]), HTTP_X_ASSISTANT="1")
    html = page.content.decode()
    assert page.status_code == 200 and "<html" not in html
    assert "data-assistant-send-form" in html and 'data-testid="assistant-send-cancel"' in html
    box = html.split('data-testid="assistant-send-include"')[0].rsplit("<input", 1)[1]
    assert "checked" in box
    assert 'rows="2"' in html
    assert "no-store" in page["Cache-Control"]


def test_sending_from_the_panel_says_sent_with_a_link(client, on, owner):
    client.force_login(owner)
    _post_question(client)
    reply = client.post(
        reverse("assistant_send", args=[1]),
        {"message": "Can my fence be 6 feet?", "include": "1"},
        HTTP_X_ASSISTANT="1",
    )
    made = OwnerRequest.objects.unscoped("test").get()
    html = reply.content.decode()
    assert reply.status_code == 200 and 'data-testid="assistant-sent"' in html
    assert reverse("request_detail", args=[made.pk]) in html
    assert "no-store" in reply["Cache-Control"]
    assert made.requested_by == owner and "Can I put in a fence?" in made.description


def test_the_panel_script_opens_the_form_in_place_and_buttons_are_normal_size():
    from pathlib import Path

    from django.conf import settings

    js = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()
    css = Path(settings.BASE_DIR, "static/css/site.css").read_text()
    assert "function openSend(link)" in js and '"X-Assistant": "1"' in js
    assert "[data-assistant-send-form]" in js and "[data-assistant-send-cancel]" in js
    # A fallback visit stays on this site (Aikido PR 238).
    assert "function sameSite(url)" in js and "window.location.href = link" not in js
    assert ".assistant-send-actions > button, .assistant-send-actions > .btn { width: auto;" in css


def test_a_conversation_from_other_access_is_neither_shown_nor_sent(client, on, owner):
    """Catch-up 0.174: an answer given while someone sat on the board quotes what the
    board may read. Once the seat ends it is not offered to send any more."""
    client.force_login(owner)
    _post_question(client)
    shown = client.get(reverse("assistant_send", args=[1])).content.decode()
    assert "front wall of the house" in shown
    with mock.patch("community.assistant_views._access", return_value="other access"):
        page = client.get(reverse("assistant_send", args=[1]), follow=True)
        assert "front wall of the house" not in page.content.decode()
        # The next answer gets a number of its own: a form opened before never sends it.
        _post_question(client)
        assert client.get(reverse("assistant_send", args=[1])).status_code == 404
        assert client.get(reverse("assistant_send", args=[2])).status_code == 200
