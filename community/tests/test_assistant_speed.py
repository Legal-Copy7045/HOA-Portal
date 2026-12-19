"""A quicker Acorn (owner 2026-12-18: "is there an improvement we can make to make him
quicker?", then "yes do both, but make the thinking concept something tunable in the portal
settings").

D-ASSISTANT-THINKING: the board sets how hard the model thinks (``assistant.thinking``), sent
in the form each model accepts. D-ASSISTANT-QUICK: a short, clear question about the person's
own records is answered by the portal at once, with no AI call, and the documents are one tap
away. All data is fictional."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.urls import reverse

from community import assistant, assistant_mine, rules, setup
from community.models import AssistantQuestion, AssistantUse
from community.tests.factories import LotFactory, make_member
from core import ai, features
from core.policy import SYSTEM
from ledger import services as ledger_services

pytestmark = pytest.mark.django_db
JS = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()


@pytest.fixture(autouse=True)
def everyday():
    from community import acorn_looks

    plain = acorn_looks.Today(acorn_looks.EVERYDAY, "everyday")
    with mock.patch("community.acorn_looks.today", return_value=plain):
        yield


@pytest.fixture
def lot():
    return LotFactory(street_address="7 Lakeview Court")


@pytest.fixture
def owner(lot):
    return make_member(lots=[lot])


@pytest.fixture
def on():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


# --- D-ASSISTANT-THINKING ----------------------------------------------------------------


def test_the_board_sets_how_hard_acorn_thinks_in_the_help_assistant_settings():
    spec = rules.REGISTRY["assistant.thinking"]
    assert spec.group == "Help assistant" and spec.default == "least"
    assert [k for k, _ in spec.choices] == list(assistant.THINKING_LEVELS)
    assert "quickest" in dict(spec.choices)["least"]
    # The setup wizard shows the Help assistant group (CLAUDE.md: every setting in the wizard).
    step = next(s for s in setup.STEPS if "Help assistant" in s.groups)
    assert "assistant.thinking" in {r.key for r in setup.rules_for(step.key)}


@pytest.mark.parametrize(
    "model,level,expected",
    [
        ("gemini-flash-lite-latest", "least", {"thinkingLevel": "minimal"}),
        ("gemini-3.5-flash-lite", "least", {"thinkingLevel": "minimal"}),
        ("gemini-3.5-flash-lite", "medium", {"thinkingLevel": "medium"}),
        ("gemini-4-flash", "least", {"thinkingLevel": "low"}),
        ("gemini-3.8-flash", "least", {"thinkingLevel": "low"}),
        ("gemini-2.5-flash-lite", "least", {"thinkingBudget": 0}),
        ("gemini-2.5-flash-lite", "high", {"thinkingBudget": 8192}),
        ("gemini-2.5-pro", "least", {"thinkingBudget": 128}),
        ("gemini-2.0-flash", "least", None),
        ("gemini-3.5-flash-lite", "google", None),
        ("gemini-3.5-flash-lite", "", None),
    ],
)
def test_each_model_gets_the_thinking_setting_in_the_form_it_takes(model, level, expected):
    assert ai.thinking_config(model, level) == expected


class _Reply:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n):
        return self.body


OK = {
    "candidates": [{"content": {"parts": [{"text": '{"found": false}'}]}, "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 5},
}


def _error(code):
    return ai.urllib.error.HTTPError("https://example.invalid", code, "no", {}, None)


def _call(replies, *, thinking="least", model="gemini-flash-lite-latest"):
    sent = []

    def fake_open(req, timeout):
        sent.append((req.full_url, json.loads(req.data)))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return _Reply(reply)

    with (
        mock.patch.object(ai, "api_key", return_value="TESTONLY-gemini"),
        mock.patch.object(ai, "current_model", return_value=model),
        mock.patch.object(ai.urllib.request, "urlopen", side_effect=fake_open),
        mock.patch.object(ai, "_sleep"),
    ):
        result = ai.answer_question("How tall can a fence be?", [], [], thinking=thinking)
    return result, sent


def test_the_setting_goes_to_google_and_the_first_busy_fallback_gets_a_level():
    result, sent = _call([_error(503)] * 3 + [OK])
    assert result == {"found": False}
    first, last = sent[0][1]["generationConfig"], sent[-1][1]["generationConfig"]
    assert first["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert "gemini-3.1-flash-lite" in sent[-1][0]
    assert last["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert first["maxOutputTokens"] == ai.ASSISTANT_MAX_OUTPUT


def test_each_busy_fallback_gets_its_own_thinking_form():
    """3.1 Flash-Lite takes a level; 2.5 Flash-Lite takes a budget."""
    result, sent = _call([_error(503)] * 4 + [OK])
    assert result == {"found": False}
    by_model = [(url, body["generationConfig"]["thinkingConfig"]) for url, body in sent]
    assert "gemini-3.1-flash-lite" in by_model[3][0]
    assert by_model[3][1] == {"thinkingLevel": "minimal"}
    assert "gemini-2.5-flash-lite" in by_model[4][0]
    assert by_model[4][1] == {"thinkingBudget": 0}


def test_googles_default_sends_no_thinking_setting_and_more_thinking_gets_more_room():
    _result, sent = _call([OK], thinking="google")
    assert "thinkingConfig" not in sent[0][1]["generationConfig"]
    _result, sent = _call([OK], thinking="high")
    config = sent[0][1]["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "high"}
    assert config["maxOutputTokens"] == ai.THINKING_OUTPUT["high"]


def test_a_model_that_refuses_the_setting_is_asked_once_more_without_it():
    result, sent = _call([_error(400), OK])
    assert result == {"found": False} and len(sent) == 2
    assert "thinkingConfig" in sent[0][1]["generationConfig"]
    assert "thinkingConfig" not in sent[1][1]["generationConfig"]
    # A 400 with nothing to drop is not retried.
    with pytest.raises(ai.AIError):
        _call([_error(400), OK], thinking="google")


def test_ask_sends_the_boards_setting(on, owner):
    with (
        mock.patch.object(assistant, "thinking", return_value="medium"),
        mock.patch.object(assistant, "find", return_value=[mock.Mock()]),
        mock.patch.object(assistant, "with_amendments", side_effect=lambda ps: []),
        mock.patch("core.ai.answer_question", return_value={"found": False}) as asked,
    ):
        assistant.ask("Can I paint my front door purple?", actor=owner)
    assert asked.call_args.kwargs["thinking"] == "medium"


def test_the_setting_is_read_and_anything_unknown_is_the_quickest():
    with mock.patch("community.rules.rule", return_value="high"):
        assert assistant.thinking() == "high"
    with mock.patch("community.rules.rule", return_value="anything else"):
        assert assistant.thinking() == "least"
    with mock.patch("community.rules.rule", return_value=None):
        assert assistant.thinking() == "least"


# --- D-ASSISTANT-QUICK ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "question,intent",
    [
        ("What's my balance?", "balance"),
        ("what is my current balance", "balance"),
        ("How much do I owe?", "balance"),
        ("Hi, what do I owe", "balance"),
        ("What\u2019s my payment method?", "payment_method"),
        ("Am I on autopay?", "payment_method"),
        ("Show me my latest statement please", "statement"),
        ("Are my statements emailed?", "statement_delivery"),
        ("What's my lot number?", "my_home"),
        ("What's the status of my ARC request?", "my_arc"),
        ("When is the next board meeting?", "next_meeting"),
    ],
)
def test_clear_questions_about_my_own_records_are_recognised(question, intent):
    assert assistant_mine.quick_intent(question) == intent


@pytest.mark.parametrize(
    "question",
    [
        "Can my balance be paid in installments?",
        "Why is my balance so high?",
        "What happens if I don't pay my balance?",
        "Tell me about assessments",
        "What's my neighbor's balance?",
        "What is my balance? And can I build a fence?",
        "my balance is wrong",
    ],
)
def test_anything_more_than_a_plain_question_still_goes_the_usual_way(question):
    assert assistant_mine.quick_intent(question) is None


def test_a_clear_question_is_answered_at_once_without_the_ai(client, on, owner, lot):
    ledger_services.post_charge(
        lot=lot, kind="other_charge", amount_cents=12345, description="Test charge", actor=SYSTEM
    )
    client.force_login(owner)
    with (
        mock.patch("core.ai.answer_question") as never,
        mock.patch("core.ai_usage.usable", return_value=False),  # even with the AI away
    ):
        html = client.post(reverse("assistant_ask"), {"question": "What's my balance?"})
    html = html.content.decode()
    assert not never.called
    assert "$123.45" in html and 'data-testid="assistant-found"' in html
    # With the AI away there are no documents to see more of (catch-up review SIR-009).
    assert 'data-testid="assistant-more-ask"' not in html
    assert not AssistantUse.objects.filter(user=owner).exists()  # no question used
    assert AssistantQuestion.objects.get().outcome == "mine"  # kept for the board, no name
    assert "data-assistant-feedback" not in html
    # With the AI up, "See more from the governing documents" is offered under it.
    with mock.patch("core.ai.answer_question") as never:
        html = client.post(reverse("assistant_ask"), {"question": "What's my balance?"})
    html = html.content.decode()
    assert not never.called
    assert 'data-testid="assistant-more-ask"' in html
    assert "See more from the governing documents" in html
    assert 'name="documents" value="1"' in html


def test_see_more_asks_the_documents_and_shows_them_unfolded(client, on, owner, lot):
    from community import docread
    from community.tests.test_assistant import _txt
    from community.tests.test_assistant_context import DECLARATION, _fake

    ledger_services.post_charge(
        lot=lot, kind="other_charge", amount_cents=12345, description="Test charge", actor=SYSTEM
    )
    board = make_member(board=True, lots=[LotFactory(street_address="5 Lakeview Court")])
    docread.upload("declaration", _txt(DECLARATION, "d.txt"), actor=board)
    fake, _sent = _fake(intent="balance")
    client.force_login(owner)
    with mock.patch("core.ai.answer_question", side_effect=fake) as asked:
        html = client.post(
            reverse("assistant_ask"), {"question": "What's my balance?", "documents": "1"}
        ).content.decode()
    assert asked.called
    assert 'data-testid="assistant-more" open' in html
    assert 'data-testid="assistant-quote"' in html
    assert 'data-testid="assistant-more-ask"' not in html


def test_nothing_more_in_the_documents_is_said_plainly(client, on, owner, lot):
    client.force_login(owner)
    with mock.patch(
        "core.ai.answer_question",
        return_value={"found": False, "summary": "", "passages": [], "intent": "balance"},
    ):
        html = client.post(
            reverse("assistant_ask"), {"question": "What's my balance?", "documents": "1"}
        ).content.decode()
    assert 'data-testid="assistant-no-more"' in html


def test_the_quick_path_shows_only_my_own_figures(client, on, owner, lot):
    other = LotFactory(street_address="9 Lakeview Court")
    make_member(lots=[other])
    ledger_services.post_charge(
        lot=other, kind="other_charge", amount_cents=98765, description="Test", actor=SYSTEM
    )
    for person in (owner, make_member()):
        client.force_login(person)
        with mock.patch("core.ai.answer_question") as never:
            html = client.post(reverse("assistant_ask"), {"question": "How much do I owe?"})
        assert not never.called
        assert "987.65" not in html.content.decode()


def test_without_permission_the_question_goes_the_usual_way(on, owner):
    with (
        mock.patch.object(assistant_mine, "answer", return_value=None) as portal,
        mock.patch("core.ai.answer_question", return_value={"found": False}) as asked,
    ):
        assistant.ask("What's my balance?", actor=owner)
    assert portal.called and asked.called


def test_the_panel_asks_again_through_the_question_box_with_the_documents():
    assert "[data-assistant-more]" in JS
    assert 'name: "documents", value: "1"' in JS
    assert "post(form, extra)" in JS
