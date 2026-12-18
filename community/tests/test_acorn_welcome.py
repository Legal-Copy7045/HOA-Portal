"""Acorn's personal welcome (D-ACORN-WELCOME, owner 2026-12-18: "move the disclaimer type
text into the first message - and personalise it", "then nothing under the ask box", "make
each one slightly randomly different ... or a lot of personality").

His first message greets the person by first name (none for a login with no name), with a
hello, an invitation and a careful line each picked at random; days of remembrance stay plain.
How long questions are kept (assistant.keep_days) is on About Acorn. The name is only built into
the page and never reaches the AI. Nothing is left under the question box. Fictional data."""

from __future__ import annotations

import html
import re
from unittest import mock

import pytest
from django.urls import reverse

from community import acorn_lines, acorn_looks, assistant, docread
from community.models import Person
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant import DECLARATION, _txt, fake_answer
from core import features
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

EVERYDAY = acorn_looks.Today(acorn_looks.EVERYDAY, "everyday")


@pytest.fixture(autouse=True)
def everyday():
    with mock.patch("community.acorn_looks.today", return_value=EVERYDAY):
        yield


def _named(name, street):
    user = make_member(lots=[LotFactory(street_address=street)])
    with system_access("test"):
        Person.objects.filter(user=user).update(display_name=name)
    return user


@pytest.fixture
def owner():
    return _named("Morgan Lakeview", "7 Hillcrest Way")


@pytest.fixture
def on():
    board = make_member(board=True, lots=[LotFactory(street_address="5 Hillcrest Way")])
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        docread.upload("declaration", _txt(DECLARATION, "d.txt"), actor=board)
        yield board


def _intro(page: str) -> str:
    start = page.index('data-testid="assistant-intro"')
    return html.unescape(page[start : page.index("</div>", start)])


def _hello(page: str) -> str:
    return html.unescape(re.search(r'data-testid="assistant-hello">(.*?)</strong>', page).group(1))


def test_the_welcome_greets_by_first_name_and_carries_the_careful_words(client, on, owner):
    client.force_login(owner)
    for url in (reverse("assistant") + "?panel=1", reverse("assistant")):
        intro = _intro(client.get(url).content.decode())
        assert "Morgan" in intro and "Lakeview" not in intro
        assert any(ask in intro for ask in acorn_lines.ASK)
        assert any(careful in intro for careful in acorn_lines.CAREFUL)
        # The small print moved to About Acorn (owner 2026-12-18: "not important").
        assert "Questions are" not in intro and "More about me" in intro


def test_every_careful_line_says_the_same_thing():
    for careful in acorn_lines.CAREFUL:
        low = careful.lower()
        assert "wrong" in low or "slip" in low or "muddle" in low or "not always right" in low
        for words in ("facts", "board decisions", "legal advice", "linked source", "ask the board"):
            assert words in low, (careful, words)
    for with_name, without in acorn_lines.HELLO:
        assert "{name}" in with_name and "{name}" not in without


def test_the_welcome_varies(client, on, owner):
    client.force_login(owner)
    seen = {
        _intro(client.get(reverse("assistant") + "?panel=1").content.decode()) for _ in range(25)
    }
    assert len(seen) > 5


def test_nothing_is_left_under_the_question_box(client, on, owner):
    client.force_login(owner)
    panel = client.get(reverse("assistant") + "?panel=1").content.decode()
    form = panel[panel.index("data-assistant-form") : panel.index("</form>")]
    assert "<p" not in form and "assistant-fine" not in panel


def test_keep_days_follows_the_rule(client, on, owner):
    # On About Acorn now, not in his welcome (owner 2026-12-18).
    client.force_login(owner)
    from community.rules import rule

    def about(days):
        with mock.patch(
            "community.rules.rule",
            side_effect=lambda key, *a, **k: (
                days if key == "assistant.keep_days" else rule(key, *a, **k)
            ),
        ):
            page = client.get(reverse("about_acorn")).content.decode()
        start = page.index('data-testid="about-acorn-kept"')
        return html.unescape(page[start : page.index("</p>", start)])

    assert "kept for 1 day without your name" in about(1)
    assert "kept for 30 days without your name" in about(30)
    assert "Your questions and our conversation aren't kept." in about(0)
    panel = client.get(reverse("assistant") + "?panel=1").content.decode()
    assert "Questions are deleted" not in panel and reverse("about_acorn") in panel


def test_a_login_with_no_name_gets_a_greeting_without_one(client, on):
    nameless = make_member(lots=[LotFactory(street_address="9 Hillcrest Way")])
    with system_access("test"):
        Person.objects.filter(user=nameless).update(display_name="")
    client.force_login(nameless)
    hello = _hello(client.get(reverse("assistant") + "?panel=1").content.decode())
    assert hello in {without for _, without in acorn_lines.HELLO}


def test_the_name_is_escaped(client, on):
    odd = _named("<b>Casey</b> Hillcrest", "11 Hillcrest Way")
    client.force_login(odd)
    page = client.get(reverse("assistant") + "?panel=1").content.decode()
    assert "<b>Casey" not in page and "&lt;b&gt;Casey" in page


def test_days_of_remembrance_stay_plain(client, on, owner):
    quiet = next(o for o in acorn_looks.OCCASIONS.values() if o.quiet)
    client.force_login(owner)
    with mock.patch("community.acorn_looks.today", return_value=acorn_looks.Today(quiet, "poppy")):
        page = client.get(reverse("assistant") + "?panel=1").content.decode()
    assert _hello(page) == "Hello, Morgan."
    intro = _intro(page)
    assert acorn_lines.QUIET_ASK in intro and acorn_lines.QUIET_CAREFUL in intro


def test_the_name_never_reaches_the_ai(client, on, owner):
    client.force_login(owner)
    client.get(reverse("assistant") + "?panel=1")
    with mock.patch("core.ai.answer_question", return_value=fake_answer()) as ai:
        client.post(reverse("assistant_ask"), {"question": "Can I put in a fence?"})
        client.post(reverse("assistant"), {"question": "How tall can a fence be?"})
    assert ai.call_count == 2
    assert "Morgan" not in repr(ai.call_args_list)
