"""Page-aware Acorn (D-ACORN-PAGE-TIPS, owner 2026-12-18).

"Can Acorn be context aware, so that if a person is on an ARC form page ... Acorn knows this and
can offer guidance" then "Build it, but if there's going to be short-cut questions, they need to
be visible on the screen, so the box should be big enough to show them": on the home change
request, fees and fines, and votes pages the panel shows a short line and questions to tap,
pinned above the question box (outside the scrolling conversation). Only the page's address
name is used. All data is fictional."""

from __future__ import annotations

import html
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.urls import reverse

from community import acorn_lines, acorn_looks, assistant, assistant_mine
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db
JS = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()
CSS = Path(settings.BASE_DIR, "static/css/site.css").read_text()
EVERYDAY = acorn_looks.Today(acorn_looks.EVERYDAY, "everyday")


@pytest.fixture(autouse=True)
def everyday():
    with mock.patch("community.acorn_looks.today", return_value=EVERYDAY):
        yield


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="7 Lakeview Court")])


@pytest.fixture
def on():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


def _panel(page: str) -> str:
    start = page.index("data-assistant-inner>")
    return page[start : page.index("</aside>", start)]


@pytest.mark.parametrize(
    ("name", "topic"), [("arc_list", "arc"), ("fees_and_fines", "fees"), ("voting", "voting")]
)
def test_his_welcome_speaks_to_the_page_with_questions_to_tap(client, on, owner, name, topic):
    client.force_login(owner)
    response = client.get(reverse(name))
    assert response.status_code == 200
    panel = html.unescape(_panel(response.content.decode()))
    assert f'data-topic="{topic}"' in panel
    leads, questions = acorn_lines.PAGE_TIPS[topic]
    assert any(lead in panel for lead in leads)
    for q in questions:
        assert q in panel
    assert any(other in panel for other in acorn_lines.ELSE)
    # In his welcome, and the panel is the taller kind.
    intro = panel[panel.index('data-testid="assistant-intro"') :]
    assert intro.index('data-testid="acorn-tips"') < intro.index('data-testid="acorn-tips-else"')
    assert intro.index('data-testid="acorn-tips-else"') < intro.index("assistant-note")
    assert 'class="assistant-panel has-tips"' in response.content.decode()


def test_other_pages_get_no_questions(client, on, owner):
    client.force_login(owner)
    for name in ("home", "my_account", "help"):
        page = client.get(reverse(name)).content.decode()
        assert "data-acorn-tips" not in _panel(page)
        assert 'class="assistant-panel"' in page


def test_no_questions_when_he_cannot_answer(client, owner):
    client.force_login(owner)
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
    words = "That's all for today."
    with (
        mock.patch("community.assistant.state", return_value="used_up"),
        mock.patch("community.assistant.used_up_words", return_value=words),
    ):
        page = client.get(reverse("fees_and_fines")).content.decode()
    assert "data-acorn-tips" not in page


def test_only_the_address_name_picks_them():
    assert acorn_lines.page_tips("arc_detail")["topic"] == "arc"
    assert acorn_lines.page_tips("vote_detail")["topic"] == "voting"
    assert acorn_lines.page_tips("voting")["topic"] == "voting"
    assert acorn_lines.page_tips("home") is None
    assert acorn_lines.page_tips(None) is None


def test_a_quiet_day_uses_the_plain_line():
    leads, _ = acorn_lines.PAGE_TIPS["fees"]
    tips = acorn_lines.page_tips("fees_and_fines", quiet=True)
    assert tips["lead"] == leads[0] and tips["other"] == acorn_lines.ELSE[0]


def test_every_question_goes_to_the_documents_not_an_account_shortcut():
    for _leads, questions in acorn_lines.PAGE_TIPS.values():
        assert 2 <= len(questions) <= 3
        for q in questions:
            assert assistant_mine.quick_intent(q) is None, q
            assert len(q) <= 40


def test_a_tap_asks_it_like_typing_and_the_panel_fits_the_welcome():
    assert "box.value = tip.textContent.trim();" in JS
    assert "form.requestSubmit()" in JS
    assert ".assistant-panel.has-tips { height: min(calc(100vh - 48px), 780px); }" in CSS
    assert ".acorn-tips { display: flex; flex-wrap: wrap;" in CSS


def test_about_acorn_explains_the_questions(client, on, owner):
    client.force_login(owner)
    page = client.get(reverse("about_acorn")).content.decode()
    assert 'data-testid="about-acorn-tips"' in page
    assert "never what" in page


def test_his_subtitle_rotates_and_does_not_lean_on_ai(client, on, owner):
    """Owner 2026-12-18: rotating subtitles "that don't lean on it being AI", each on one line;
    About Acorn keeps saying he's an AI helper and that no personal details are sent."""
    assert len(acorn_lines.SUBTITLES) >= 5
    for line in acorn_lines.SUBTITLES:
        assert "AI" not in line.split()
    days = [words[1] for words in acorn_lines.DAYS.values() if words[1]]
    for line in (*acorn_lines.SUBTITLES, *days):
        assert len(line) <= 25, line  # one line at 320 px (checked in a browser)
    assert acorn_looks.Today(acorn_looks.EVERYDAY, "everyday").subtitle in acorn_lines.SUBTITLES
    client.force_login(owner)
    page = html.unescape(client.get(reverse("help")).content.decode())
    assert "Your AI helper" not in page
    assert any(f'data-testid="acorn-subtitle">{line}<' in page for line in acorn_lines.SUBTITLES)
    assert (
        ".assistant-subtitle { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }"
        in CSS
    )
    about = html.unescape(client.get(reverse("about_acorn")).content.decode())
    assert "I'm an AI helper" in about and "No personal details are sent" in about
