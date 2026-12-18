"""Answers that fit the question (D-ASSISTANT-CONTEXT, owner 2026-12-18).

"What is my balance" gets the portal's own figures first and the governing documents folded
behind "See more from the governing documents"; "tell me about assessments" leads with the
documents, then what the budget sets and a folded "See what you currently owe". The figures
come from the portal and never go to the AI; quotes show the documents word for word. The
line under the figures is Acorn's own ("I got this from your account records"), never "not
from the AI". All data is fictional."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.urls import reverse

from community import acorn_lines, assistant, docread
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant import _txt
from core import ai, features
from core.policy import SYSTEM
from ledger import services as ledger_services

pytestmark = pytest.mark.django_db

DECLARATION = """DECLARATION OF COVENANTS FOR LAKEVIEW MEADOWS (FICTIONAL TEST)

ARTICLE VIII
ASSESSMENTS

Section 8.1 Common Expense Assessments. Each Lot is assessed its share of the common expenses
as set in the annual budget. The assessment is due on the first day of each month and the
Owner's current account balance is shown in the owner portal.
"""
JS = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()
CSS = Path(settings.BASE_DIR, "static/css/site.css").read_text()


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
    board = make_member(board=True, lots=[LotFactory(street_address="5 Lakeview Court")])
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        docread.upload("declaration", _txt(DECLARATION, "d.txt"), actor=board)
        yield board


def _fake(intent="none", related="none"):
    sent = {}

    def fake(q, passages, pages):
        sent["question"], sent["passages"] = q, passages
        pid = next(p["id"] for p in passages if "8.1" in p["label"])
        return {
            "found": True,
            "summary": "Each Lot is assessed its share of the common expenses as set in the "
            "annual budget.",
            "passages": [pid],
            "next_step": "none",
            "intent": intent,
            "related": related,
        }

    return fake, sent


def _post(client, question, fake):
    with mock.patch("core.ai.answer_question", side_effect=fake):
        return client.post(reverse("assistant_ask"), {"question": question}).content.decode()


def test_the_ai_may_name_a_related_record_from_the_same_list():
    assert ai.ASSISTANT_SCHEMA["properties"]["related"]["enum"] == list(ai.ASSISTANT_INTENTS)
    assert "related" not in ai.ASSISTANT_SCHEMA["required"]
    assert "related to that one" in ai.ASSISTANT_SYSTEM


def test_my_balance_leads_and_the_documents_fold_away(client, on, owner, lot):
    ledger_services.post_charge(
        lot=lot, kind="other_charge", amount_cents=12345, description="Test charge", actor=SYSTEM
    )
    fake, sent = _fake(intent="balance")
    client.force_login(owner)
    html = _post(client, "What is my current balance?", fake)
    mine_at = html.index('data-testid="assistant-mine"')
    more_at = html.index('data-testid="assistant-more"')
    assert mine_at < more_at < html.index('data-testid="assistant-quote"')
    assert "$123.45" in html and "123" not in repr(sent)
    assert "<summary>See more from the governing documents</summary>" in html
    assert "<details" in html and "<details open" not in html  # folded by default
    assert "not from the AI" not in html
    said = html.split('data-testid="assistant-mine-source">', 1)[1].split("</p>", 1)[0]
    assert said.replace("&#x27;", "'") in acorn_lines.FROM_ACCOUNT
    assert 'data-testid="assistant-follow"' not in html  # the balance is already there


def test_a_general_question_leads_with_the_documents_then_offers_my_balance(
    client, on, owner, lot
):
    ledger_services.post_charge(
        lot=lot, kind="other_charge", amount_cents=4200, description="Test charge", actor=SYSTEM
    )
    fake, sent = _fake(related="balance")
    client.force_login(owner)
    with mock.patch("ledger.services.monthly_assessment_cents", return_value=800):
        html = _post(client, "Tell me about assessments", fake)
    quote_at = html.index('data-testid="assistant-quote"')
    budget_at = html.index('data-testid="assistant-mine-budget"')
    follow_at = html.index('data-testid="assistant-follow"')
    assert quote_at < budget_at < follow_at
    assert "This month&#x27;s assessment is $8.00 per home." in html
    assert "<summary>See what you currently owe</summary>" in html
    assert "$42.00" in html.split('data-testid="assistant-follow"', 1)[1]
    assert "42" not in repr(sent) and "8.00" not in repr(sent)
    assert 'data-testid="assistant-more"' not in html  # the documents lead, unfolded


def test_quotes_are_word_for_word(client, on, owner):
    """A capitalised word that is also a name on the register ("Owner") is never masked
    in a quote; it is still taken out of what goes to the AI."""
    from community.models import Person
    from core.scoping import system_access

    with system_access("test"):
        Person.objects.filter(pk=owner.person.pk).update(display_name="Morgan Owner")
    fake, sent = _fake(related="balance")
    client.force_login(owner)
    html = _post(client, "Tell me about assessments", fake)
    assert "Owner&#x27;s current account balance" in html
    assert assistant.REMOVED not in html
    assert "Owner's" not in repr(sent["passages"])


def test_no_follow_on_or_budget_the_person_may_not_see(client, on, owner):
    fake, _ = _fake(related="arc_queue")  # a board list, asked by a homeowner
    client.force_login(owner)
    with mock.patch("community.assistant_mine.policy.can", return_value=False):
        html = _post(client, "Tell me about assessments", fake)
    assert 'data-testid="assistant-follow"' not in html
    assert 'data-testid="assistant-mine-budget"' not in html


def test_the_phone_panel_follows_the_keyboard():
    # Owner 2026-12-18 (iPhone): the keyboard pushed the panel almost off the screen.
    for hook in ("vv.offsetTop", 'addEventListener("scroll", fit)', "assistant-open"):
        assert hook in JS, hook
    assert "html.assistant-open, html.assistant-open body { overflow: hidden; }" in CSS
