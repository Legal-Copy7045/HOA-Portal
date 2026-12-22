"""Acorn's conversation follows the person from page to page (D-ASSISTANT-CARRY, owner
2026-12-18: "Navigating to a new page, Acorn loses the conversation, is closed and starts a new
one - can his conversation remain current and open through the session?"). The exchanges the
portal drew are kept in the person's own session (never when the board keeps no questions);
the open/closed flag lives in the tab. Gemini is faked: no network. All data is fictional."""

# ruff: noqa: F811  (the fixtures come from test_assistant)
from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse

from community import assistant_views
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant import ai_key, board, fake_answer, on, owner  # noqa: F401

pytestmark = pytest.mark.django_db
JS = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()


def _ask(client, question="Can I put in a fence?"):
    with mock.patch(
        "core.ai.answer_question",
        side_effect=lambda q, ps, pages, **_k: fake_answer(
            passages=[next(p["id"] for p in ps if p["label"].endswith("5.1(c)"))]
        ),
    ):
        return client.post(reverse("assistant_ask"), {"question": question})


def _panel(client, name="help") -> str:
    page = client.get(reverse(name)).content.decode()
    start = page.index("data-assistant-inner>")
    return page[start : page.index("</aside>", start)]


def test_the_conversation_comes_with_the_next_page(client, on, owner):
    client.force_login(owner)
    assert "data-assistant-carried" not in _panel(client)
    _ask(client, "Can I put in a fence?")
    panel = _panel(client, "my_account")
    assert "data-assistant-carried" in panel and "is-started" in panel
    assert "Can I put in a fence?" in panel
    # His fresh welcome stays first; the conversation follows it.
    assert panel.index('data-testid="assistant-intro"') < panel.index("Can I put in a fence?")


def test_only_the_last_six_exchanges_and_a_size_cap(client, on, owner):
    client.force_login(owner)
    for i in range(8):
        _ask(client, f"Fence question number {i}?")
    kept = client.session[assistant_views.CARRY_KEY]
    assert len(kept) == assistant_views.CARRY_KEEP
    assert "Fence question number 7?" in kept[-1] and "number 1?" not in "".join(kept)
    assert sum(map(len, kept)) <= assistant_views.CARRY_MAX or len(kept) == 1


def test_nothing_is_carried_when_the_board_keeps_no_questions(client, on, owner):
    from community import rules

    real = rules.rule

    def no_keeping(key, *a, **kw):
        return "0" if key == "assistant.keep_days" else real(key, *a, **kw)

    client.force_login(owner)
    with mock.patch.object(rules, "rule", side_effect=no_keeping):
        _ask(client)
        assert assistant_views.CARRY_KEY not in client.session
        assert "data-assistant-carried" not in _panel(client, "my_account")


def test_someone_else_never_sees_my_conversation(client, on, owner):
    client.force_login(owner)
    _ask(client, "Can I put in a fence?")
    other = Client()
    other.force_login(make_member(lots=[LotFactory(street_address="21 Hillcrest Way")]))
    assert "Can I put in a fence?" not in _panel(other, "my_account")


def test_signing_out_ends_it(client, on, owner):
    client.force_login(owner)
    _ask(client, "Can I put in a fence?")
    client.logout()
    client.force_login(owner)
    assert "Can I put in a fence?" not in _panel(client, "my_account")


def test_he_stays_open_on_a_wide_screen_only():
    assert 'var OPEN_KEY = "acorn-open";' in JS
    assert "if (loaded && wasOpen() && wide()) open(true);" in JS
    assert 'window.matchMedia("(min-width: 761px)")' in JS
    assert "remember(false);" in JS and "remember(true);" in JS
    assert "toLatest(carriedLog)" in JS


def test_switching_keeping_off_drops_a_stored_conversation(client, on, owner):
    """Aikido (PR 263): when the board sets keep_days 0 mid-session, the next page drops what
    was carried, so raising it again later never brings the old exchanges back."""
    from community import rules

    real = rules.rule

    def no_keeping(key, *a, **kw):
        return "0" if key == "assistant.keep_days" else real(key, *a, **kw)

    client.force_login(owner)
    _ask(client, "Can I put in a fence?")
    assert assistant_views.CARRY_KEY in client.session
    with mock.patch.object(rules, "rule", side_effect=no_keeping):
        assert "Can I put in a fence?" not in _panel(client, "my_account")
    assert assistant_views.CARRY_KEY not in client.session
    assert "Can I put in a fence?" not in _panel(client, "my_account")


def test_a_sale_drops_what_was_carried(client, on):
    """Aikido (PR 263): a carried answer is replayed only while the person's access is what it
    was when the portal drew it. Once one of their homes is sold, the next page shows none of
    what was asked before (it could have been about that home)."""
    from community import services
    from community.tests.factories import PersonFactory, days_ago
    from core.policy import SYSTEM

    sold = LotFactory(street_address="4 Lakeview Court")
    owner = make_member(lots=[LotFactory(street_address="6 Lakeview Court"), sold])
    client.force_login(owner)
    _ask(client, "Can I put in a fence?")
    assert "Can I put in a fence?" in _panel(client, "my_account")
    services.transfer_lot(
        lot=sold, new_owners=[PersonFactory()], transfer_date=days_ago(1), actor=SYSTEM
    )
    assert "Can I put in a fence?" not in _panel(client, "help")
    assert assistant_views.CARRY_KEY not in client.session


def test_switching_a_carried_cards_feature_drops_the_conversation(client, on, owner):
    """Catch-up #268 (Aikido, PR 263): a carried card (vendor reviews, a budget figure) is not
    replayed after the board switches its feature, nor brought back when it is switched back."""
    from core import features
    from core.policy import SYSTEM

    for key in assistant_views.CARRY_FEATURES:
        client.force_login(owner)
        _ask(client, "Can I put in a fence?")
        assert "Can I put in a fence?" in _panel(client, "my_account")
        was = features.enabled(key)
        features.set_feature(key, not was, actor=SYSTEM)
        assert "Can I put in a fence?" not in _panel(client, "help")
        assert assistant_views.CARRY_KEY not in client.session
        features.set_feature(key, was, actor=SYSTEM)
        assert "Can I put in a fence?" not in _panel(client, "help")


def test_flipping_the_mode_switch_drops_the_conversation_but_page_moves_keep_it(client, on):
    """Catch-up #270 (Aikido, PR 243): answers asked in Board Mode are drawn in Board Mode, so
    the person's own flip of the switch drops them. Moving between board and home pages (the
    page's own side) keeps the conversation (D116: the mode is presentation only)."""
    from core import navigation

    member = make_member(board=True, lots=[LotFactory()])
    client.force_login(member)
    client.post(reverse("ui_mode"), {"mode": navigation.BOARD_MODE, "next": "/"})
    _ask(client, "Can I put in a fence?")
    assert "Can I put in a fence?" in _panel(client, "my_account")
    assert "Can I put in a fence?" in _panel(client, "help")
    # Choosing the mode already drawn is not a flip.
    current = client.session.get(navigation.MODE_SESSION_KEY)
    client.post(reverse("ui_mode"), {"mode": current, "next": "/"})
    assert "Can I put in a fence?" in _panel(client, "help")
    other = navigation.HOME_MODE if current == navigation.BOARD_MODE else navigation.BOARD_MODE
    client.post(reverse("ui_mode"), {"mode": other, "next": "/"})
    assert "Can I put in a fence?" not in _panel(client, "help")
    assert assistant_views.CARRY_KEY not in client.session


def test_choosing_the_unstored_default_side_keeps_the_conversation(client, on):
    """Catch-up #325 (CodeRabbit on 0.145): a board member with no stored mode sees Board
    Mode by default; tapping that same side, sent with the side drawn, is no flip."""
    from core import navigation

    member = make_member(board=True, lots=[LotFactory()])
    client.force_login(member)
    assert navigation.MODE_SESSION_KEY not in client.session
    _ask(client, "Can I put in a fence?")
    client.post(
        reverse("ui_mode"),
        {"mode": navigation.BOARD_MODE, "drawn": navigation.BOARD_MODE, "next": "/"},
    )
    assert "Can I put in a fence?" in _panel(client, "help")
    client.post(
        reverse("ui_mode"),
        {"mode": navigation.HOME_MODE, "drawn": navigation.BOARD_MODE, "next": "/"},
    )
    assert "Can I put in a fence?" not in _panel(client, "help")


def test_the_mode_switch_sends_the_side_it_was_drawn_in(client):
    from core import navigation

    member = make_member(board=True, lots=[LotFactory()])
    client.force_login(member)
    page = client.get("/").content.decode()
    assert f'name="drawn" value="{navigation.BOARD_MODE}"' in page


def test_a_carried_answer_drops_its_ai_only_follow_up_while_the_ai_is_down(client, on, owner):
    """Catch-up #325 (CodeRabbit on 0.145): "See more from the governing documents" in a
    conversation carried from when the AI was usable is not offered in portal-only mode;
    the conversation itself stays."""
    client.force_login(owner)
    _ask(client, "Can I put in a fence?")
    session = client.session
    more = (
        '<form method="post" action="/x" class="assistant-more-ask" data-assistant-more>'
        '<button data-testid="assistant-more-ask">See more</button></form>'
    )
    session[assistant_views.CARRY_KEY] = [f + more for f in session[assistant_views.CARRY_KEY]]
    session.save()
    assert 'data-testid="assistant-more-ask"' in _panel(client, "my_account")
    with mock.patch("community.assistant.state", return_value="portal_only"):
        panel = _panel(client, "my_account")
    assert "Can I put in a fence?" in panel
    assert 'data-testid="assistant-more-ask"' not in panel
