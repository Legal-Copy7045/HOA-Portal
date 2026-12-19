"""Acorn, the help assistant's mascot (D-ACORN, owner 2026-12-18).

The name is visual only: "Ask Acorn" on the button, the Help tile and the page, "Hi, I'm
Acorn" in the panel, the drawing beside every answer. The drawing's colours are defined
once per page, and it moves only at three moments (hello, thinking, a happy bounce),
never at rest and never with reduced motion turned on. All data is fictional."""

from __future__ import annotations

import re
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.urls import reverse

from community import acorn_lines, assistant, docread
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant import DECLARATION, _txt, fake_answer
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

CSS = Path(settings.BASE_DIR, "static/css/site.css").read_text()
JS = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()


@pytest.fixture(autouse=True)
def everyday():
    """These tests are about Acorn himself: his everyday look, whatever the day and hour
    (his holiday and night looks: test_acorn_looks.py)."""
    from community import acorn_looks

    plain = acorn_looks.Today(acorn_looks.EVERYDAY, "everyday")
    with mock.patch("community.acorn_looks.today", return_value=plain):
        yield


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="7 Hillcrest Way")])


@pytest.fixture
def on():
    board = make_member(board=True, lots=[LotFactory(street_address="5 Hillcrest Way")])
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        docread.upload("declaration", _txt(DECLARATION, "d.txt"), actor=board)
        yield board


def _acorn_css() -> str:
    start = CSS.index("/* Acorn, the assistant's mascot")
    return CSS[start : CSS.index("@media (prefers-reduced-motion: reduce) { .acorn-m", start) + 200]


def test_the_button_and_panel_say_ask_acorn_with_one_set_of_colours(client, on, owner):
    client.force_login(owner)
    page = client.get(reverse("my_lot")).content.decode()
    assert "Ask Acorn" in page and "Hi, I&#x27;m Acorn" in page
    assert "Ask a question</span>" not in page
    # Button and panel header each carry the drawing; its colours are drawn once.
    assert page.count("data-acorn>") >= 2
    assert page.count('id="acorn-nut"') == 1
    defs_at = page.index('class="acorn-defs"')
    assert defs_at < page.index('id="assistant-panel"'), "colours sit outside the hidden panel"
    # The drawing is decorative: the words beside it name the assistant.
    for svg in re.findall(r"<svg class=\"acorn-m\"[^>]*>", page):
        assert 'aria-hidden="true"' in svg and 'focusable="false"' in svg


def test_the_page_has_its_own_colours_and_the_new_name(client, on, owner):
    client.force_login(owner)
    page = client.get(reverse("assistant")).content.decode()
    assert "<h1>Ask Acorn</h1>" in page
    assert page.count('id="acorn-nut"') == 1  # the floating button is not on its own page
    assert "data-acorn>" in page  # beside the introduction


def test_every_answer_has_acorn_beside_it_and_the_panel_a_thinking_row(client, on, owner):
    client.force_login(owner)
    panel = client.get(reverse("assistant") + "?panel=1").content.decode()
    assert "data-assistant-thinking" in panel
    assert any(line.replace("'", "&#x27;") in panel for line in acorn_lines.THINKING)
    assert 'id="acorn-thinking-lines"' in panel
    # The conversation scrolls between the header and the box; Latest brings back the newest.
    assert 'class="assistant-scroll"' in panel and "data-assistant-latest hidden" in panel
    assert "data-assistant-failed" in panel
    assert any(line.replace("'", "&#x27;") in panel for line in acorn_lines.BUSY)
    assert 'data-testid="assistant-intro"' in panel  # his welcome (test_acorn_welcome.py)
    with mock.patch(
        "core.ai.answer_question",
        side_effect=lambda q, ps, pages, **_k: fake_answer(
            passages=[next(p["id"] for p in ps if p["label"].endswith("5.1(c)"))]
        ),
    ):
        said = client.post(reverse("assistant_ask"), {"question": "Can I put in a fence?"})
    html = said.content.decode()
    assert said.status_code == 200
    assert "data-acorn-answer" in html and 'data-testid="assistant-answer"' in html


def test_help_tile_uses_the_line_acorn_icon(client, on, owner):
    client.force_login(owner)
    page = client.get(reverse("help")).content.decode()
    tile = page[page.index('data-testid="help-tile-assistant"') :][:600]
    assert "Ask Acorn" in tile and "#acorn" in tile
    sprite = Path(settings.BASE_DIR, "static/img/icons.svg").read_text()
    assert '<symbol id="acorn"' in sprite


def test_acorn_moves_only_at_its_three_moments_and_never_with_reduced_motion():
    css = _acorn_css()
    # Every looping animation belongs to the thinking moment; hello and happy play once.
    for rule in re.findall(r"([^{}]+)\{[^{}]*animation:[^;{}]*infinite", css):
        assert ".is-thinking" in rule, rule
    for moment in (".is-hello", ".is-happy"):
        assert moment in css
        assert re.search(re.escape(moment) + r" [^{]+\{ animation: [^;]* 1; \}", css), moment
    still = "{ .acorn-m, .acorn-m * { animation: none !important; } }"
    assert "@media (prefers-reduced-motion: reduce) " + still in css
    # The script sets the moments: hello on open, thinking while waiting, happy on arrival.
    assert '"is-hello"' in JS and '"is-happy"' in JS and '"is-thinking"' in JS
    assert "setInterval" not in JS


def test_messages_name_acorn_not_the_assistant(client, on, owner):
    client.force_login(owner)
    from core import ai

    with mock.patch("core.ai.answer_question", side_effect=ai.AIError("down")):
        said = client.post(reverse("assistant_ask"), {"question": "Can I put in a fence?"})
    html = said.content.decode()
    assert 'data-testid="assistant-busy"' in html
    assert any(line.replace("'", "&#x27;") in html for line in acorn_lines.BUSY)
    assert "The assistant can" not in html
    templates = Path(settings.BASE_DIR, "templates/community/assistant")
    for f in templates.glob("*.html"):
        assert "The assistant " not in f.read_text(), f.name


def test_the_panel_floats_in_the_corner_with_the_question_box_at_the_bottom():
    panel = CSS[CSS.index(".assistant-panel { position: fixed;") :].split("\n", 1)[0]
    assert "height: min(70vh, 720px)" in panel and "bottom: 24px" in panel and "top: 0" not in panel
    # The loaded inside fills the panel; the conversation scrolls, the form stays below it.
    inner = ".assistant-panel > [data-assistant-inner] { flex: 1; min-height: 0; display: flex;"
    assert inner in CSS
    assert ".assistant-body { flex: 1; min-height: 0; overflow: auto;" in CSS
    assert ".assistant-latest[hidden] { display: none; }" in CSS
    for hook in ("data-assistant-latest", "is-started", "visualViewport", "showFrom"):
        assert hook in JS, hook
    # Full screen on a phone.
    assert ".assistant-panel { inset: 0; width: 100%; height: 100%; height: 100dvh;" in CSS


def test_acorn_has_a_few_friendly_lines_for_each_case_each_with_a_next_step():
    assert set(acorn_lines.SETS) == {
        "away",
        "busy",
        "not_found",
        "limit_day",
        "limit_month",
        "off_topic",
        "serious",  # D-ACORN-DAFT: plain words, a few of them
    }
    for kind, lines in acorn_lines.SETS.items():
        assert len(lines) >= 2 and len(set(lines)) == len(lines), kind
        for line in lines:
            assert line.endswith((".", "?", "!")), line
            # Never a joke about money owed, fines or legal matters (owner 2026-12-18).
            for word in ("owe", "fine", "late fee", "lien", "lawyer", "legal", "debt", "collect"):
                assert word not in line.lower(), (kind, line)
    # Each points to what to do next: try again, come back, or ask the board.
    nexts = ("try", "again", "ask the board", "the board", "tomorrow", "next month", "back")
    for kind in ("busy", "not_found", "limit_day", "limit_month"):
        for line in acorn_lines.SETS[kind]:
            assert any(n in line.lower() for n in nexts), line
    picked = {acorn_lines.line("busy") for _ in range(200)}
    assert len(picked) > 1, "the lines rotate"


def test_documents_silent_and_off_topic_questions_get_their_own_lines(client, on, owner):
    client.force_login(owner)
    with mock.patch(
        "core.ai.answer_question",
        side_effect=lambda q, ps, pages, **_k: fake_answer(found=False, passages=[]),
    ):
        silent = client.post(reverse("assistant_ask"), {"question": "How tall can a fence be?"})
    html = silent.content.decode()
    assert 'data-testid="assistant-not-found"' in html
    assert any(line.replace("'", "&#x27;") in html for line in acorn_lines.options("not_found"))
    with mock.patch("core.ai.answer_question") as never:
        away = client.post(reverse("assistant_ask"), {"question": "Zzyzx qwerty plover?"})
    never.assert_not_called()
    html = away.content.decode()
    assert 'data-testid="assistant-off-topic"' in html
    assert any(line.replace("'", "&#x27;") in html for line in acorn_lines.options("off_topic"))


def test_used_up_questions_get_a_friendly_line_with_the_count(on, owner):
    from community import assistant

    with mock.patch.object(assistant, "uses", return_value={"today": 10, "month": 10}):
        words = assistant.used_up_words(owner)
    assert words.startswith("You've asked ") and "questions today." in words
    assert any(line in words for line in acorn_lines.LIMIT_DAY)
    with mock.patch.object(assistant, "uses", return_value={"today": 1, "month": 999}):
        words = assistant.used_up_words(owner)
    assert any(line in words for line in acorn_lines.LIMIT_MONTH)


def test_money_fine_and_legal_questions_get_a_plain_sentence_not_a_joke(client, on, owner):
    """0.131.0 review BUG-002: no playful line on a fine, lien or money owed."""
    client.force_login(owner)
    with mock.patch(
        "core.ai.answer_question",
        side_effect=lambda q, ps, pages, **_k: fake_answer(found=False, passages=[]),
    ):
        reply = client.post(
            reverse("assistant_ask"),
            {"question": "Can the association put a lien on a fence fine?"},
        )
    html = reply.content.decode()
    assert any(line.replace("'", "&#x27;") in html for line in acorn_lines.SERIOUS_NOT_FOUND)
    assert not any(line.replace("'", "&#x27;") in html for line in acorn_lines.options("not_found"))
    assert not any(line.replace("'", "&#x27;") in html for line in acorn_lines.options("off_topic"))


def test_try_again_shows_only_when_the_ai_is_briefly_down():
    """0.131.0 review BUG-001: the month's AI allowance used up or no key is not
    "try again in a minute"."""
    from core import ai_usage

    with mock.patch.object(ai_usage, "only_briefly_down", return_value=False):
        assert acorn_lines.unavailable() in acorn_lines.AWAY
    with mock.patch.object(ai_usage, "only_briefly_down", return_value=True):
        assert acorn_lines.unavailable() in acorn_lines.BUSY


def test_acorn_can_answer_why_he_looks_like_he_does(on, owner):
    """Owner 2026-12-18: "If someone asks acorn why he looks like he does or has
    turkey feathers for example, he should answer": the owners' guide has an
    About Acorn section, so these questions find it instead of an off-topic line."""
    assistant.ensure_library(force=True)
    for question in (
        "Why does Acorn look like that?",
        "Why does Acorn have turkey feathers?",
        "Why does Acorn wear glasses?",
    ):
        found = assistant.find(assistant.scrub(question), scope=assistant.allowed(owner, None))
        assert any("About Acorn" in p.label or "turkey feathers" in p.text for p in found), question
