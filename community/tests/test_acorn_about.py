"""About Acorn and an instant panel (owner 2026-12-18).

"Ask Acorn take a second to load on cell, which makes you think it's not working - can we fix
that, or pre-load something?": the panel's inside now comes with the page, so opening him needs
no trip to the server. "drop the 'Questions are deleted after 30 days' not important" and
"Create an About Acorn page in the help with that kind of information": the small print lives
on About Acorn, linked from his welcome and from Help. All data is fictional."""

from __future__ import annotations

import html
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.urls import reverse

from community import acorn_looks, assistant
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db
JS = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()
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


def test_the_panel_comes_with_the_page_so_it_opens_at_once(client, on, owner):
    client.force_login(owner)
    page = client.get(reverse("help")).content.decode()
    panel = _panel(page)
    assert 'data-testid="assistant-intro"' in panel
    assert "data-assistant-form" in panel and 'name="csrfmiddlewaretoken"' in panel
    assert 'id="acorn-thinking-lines"' in panel
    assert page.count('id="acorn-thinking-lines"') == 1


def test_the_panel_says_when_the_days_questions_are_used_up(client, on, owner):
    client.force_login(owner)
    with mock.patch.object(assistant, "state", return_value="used_up"):
        panel = _panel(client.get(reverse("help")).content.decode())
    assert 'data-testid="assistant-used-up"' in panel and "data-assistant-form" not in panel


def test_no_panel_while_acorn_is_off(client, owner):
    client.force_login(owner)
    page = client.get(reverse("help")).content.decode()
    assert "data-assistant-inner" not in page and "assistant-intro" not in page


def test_the_script_uses_the_panel_that_came_with_the_page():
    assert "var loaded = !!(inner && inner.children.length);" in JS
    assert "if (loaded) wire();" in JS


def test_about_acorn_has_the_small_print(client, on, owner):
    client.force_login(owner)
    page = html.unescape(client.get(reverse("about_acorn")).content.decode())
    assert "<h1>About Acorn</h1>" in page
    for words in (
        "never the internet",
        "word for word",
        "No personal details are sent to it",
        "Your name is never sent",
        "filled in by the portal itself",
        "a board decision or legal advice",
        "I never do it myself",
        "kept for 30 days without your name",
        "Up to 10 questions a day and 60 a month",
        "Questions the portal answers by itself don't count",
    ):
        assert words in page, words
    assert acorn_looks.about_me(None) in page or 'data-testid="about-acorn-look"' in page
    assert "Gemini" not in page and "Google" not in page  # never names the AI supplier


def test_about_acorn_is_linked_from_his_welcome_and_from_help(client, on, owner):
    client.force_login(owner)
    about = reverse("about_acorn")
    assert f'href="{about}"' in client.get(reverse("assistant")).content.decode()
    assert 'data-testid="help-tile-about-acorn"' in client.get(reverse("help")).content.decode()


def test_about_acorn_is_not_there_while_acorn_is_off(client, owner):
    client.force_login(owner)
    assert client.get(reverse("about_acorn")).status_code == 404
    page = client.get(reverse("help")).content.decode()
    assert 'data-testid="help-tile-about-acorn"' not in page


def test_about_acorn_needs_a_sign_in(client, on):
    response = client.get(reverse("about_acorn"))
    assert response.status_code == 302 and "next=" in response["Location"]
