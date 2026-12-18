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

    def fake(q, passages, pages, **_kw):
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
    html = _post(client, "How does my account look this month?", fake)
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


def test_a_general_question_leads_with_the_documents_then_offers_my_balance(client, on, owner, lot):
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


def _personal(intent):
    def fake(q, passages, pages, **_kw):
        return {
            "found": False,
            "summary": "",
            "passages": [],
            "next_step": "none",
            "intent": intent,
        }

    return fake


def test_my_balance_starts_with_acorns_own_line(client, on, owner):
    client.force_login(owner)
    html = _post(client, "What is my balance?", _personal("balance"))
    found = html.split('data-testid="assistant-found">', 1)[1].split("</p>", 1)[0]
    assert found.replace("&#x27;", "'") in acorn_lines.FOUND_ACCOUNT
    assert html.index('data-testid="assistant-found"') < html.index('data-testid="assistant-mine"')


@pytest.mark.parametrize(
    ("info", "expected", "absent"),
    [
        (
            {
                "autopay": "on",
                "autopay_method": "Visa card ending 4242",
                "schedule": "monthly",
                "saved": "",
            },
            ["Autopay is on, paying monthly from the Visa card ending 4242 on file."],
            ["No payment method is saved"],
        ),
        (
            {
                "autopay": "off",
                "autopay_method": "",
                "schedule": "",
                "saved": "bank account ending 6789",
                "saved_whose": "mine",
            },
            ["Autopay is off.", "Saved for one-time payments: your bank account ending 6789."],
            [],
        ),
        (
            {
                "autopay": "off",
                "autopay_method": "",
                "schedule": "",
                "saved": "bank account ending 6789",
                "saved_whose": "other",
            },
            [
                "A bank account ending 6789 is saved by another payer of this home; "
                "only they can pay from it."
            ],
            ["your bank account"],
        ),
        (
            {
                "autopay": "off",
                "autopay_method": "",
                "schedule": "",
                "saved": "bank account ending 6789",
                "saved_whose": "mine_unusable",
            },
            ["Your saved bank account ending 6789 can't be used for this home just now."],
            ["Saved for one-time payments"],
        ),
        (
            {"autopay": "off", "autopay_method": "", "schedule": "", "saved": ""},
            ["Autopay is off.", "No payment method is saved."],
            [],
        ),
    ],
)
def test_my_payment_method_answers_the_question_not_the_balance(
    client, on, owner, info, expected, absent
):
    client.force_login(owner)
    with mock.patch("payments.services.payment_method_summary", return_value=info):
        html = _post(client, "What's my current payment method?", _personal("payment_method"))
    text = html.replace("&#x27;", "'")
    assert "How you pay" in text and "Your account" not in text
    for words in expected:
        assert words in text
    for words in absent:
        assert words not in text
    assert "Change how you pay" in text


@pytest.mark.parametrize(
    ("mine", "usable", "whose"),
    [(True, True, "mine"), (True, False, "mine_unusable"), (False, False, "other")],
    ids=["mine", "mine-unusable", "another-payer"],
)
def test_the_saved_bank_says_whose_it_is(lot, owner, mine, usable, whose):
    """A co-payer's saved bank is never called "your" (release 0.136 review BUG-001)."""
    from payments import services as payments

    event = mock.Mock(last4="6789")
    saved = {"saved": event, "mine": mine, "usable": usable}
    with (
        mock.patch.object(payments, "online_payments_enabled", return_value=True),
        mock.patch("payments.autopay.autopay_enabled", return_value=False),
        mock.patch("payments.saved_bank.for_payer", return_value=saved),
    ):
        info = payments.payment_method_summary(owner, lot)
    assert info["saved"] == "bank account ending 6789"
    assert info["saved_whose"] == whose


def test_the_budget_card_shows_the_next_change_whatever_month(client, on, owner):
    """A change scheduled for a month other than January is shown (release review BUG-002)."""
    import datetime

    from community import assistant_mine

    month = datetime.date(2027, 3, 1)
    amounts = {month: 950}
    with (
        mock.patch(
            "ledger.services.monthly_assessment_cents",
            side_effect=lambda d: amounts.get(d.replace(day=1), 800),
        ),
        mock.patch("ledger.dues.next_change", return_value={"month": month, "amount_cents": 950}),
        mock.patch.object(features, "enabled", return_value=True),
    ):
        card = assistant_mine.budget_sets(owner)
    words = [line.text for line in card.lines]
    assert words[0] == "This month's assessment is $8.00 per home."
    assert words[1].endswith(": $9.50 per home.") and "March" in words[1]


def test_the_payment_method_names_only_the_kind_and_last_four():
    from payments.services import _kind_and_last4

    assert _kind_and_last4("card", "visa", "credit", "4242") == "Visa card ending 4242"
    assert _kind_and_last4("card", "amex", "", "1005") == "American Express card ending 1005"
    assert _kind_and_last4("card", "mastercard", "debit", "") == "Mastercard debit card"
    assert _kind_and_last4("bank", "", "", "6789") == "bank account ending 6789"


def test_statement_delivery_follows_the_one_delivery_choice(client, on, owner):
    client.force_login(owner)
    with mock.patch("community.services.statement_by_email", return_value=True):
        html = _post(client, "Do I get statements by email?", _personal("statement_delivery"))
    assert "By email" in html and "Change it on My profile" in html
    with mock.patch("community.services.statement_by_email", return_value=False):
        html = _post(client, "Do I get statements by email?", _personal("statement_delivery"))
    assert "By mail" in html


def test_my_home_shows_my_lot_and_address_only(client, on, owner, lot):
    client.force_login(owner)
    html = _post(client, "What's my lot number?", _personal("my_home"))
    assert f"Lot {lot.number}, 7 Lakeview Court." in html
    assert "5 Lakeview Court" not in html  # the board member's home, not mine


def test_a_personal_question_the_portal_cant_answer_is_said_plainly(client, on, owner):
    client.force_login(owner)
    html = _post(client, "When was my house built?", _personal("other_mine"))
    assert 'data-testid="assistant-cant-see"' in html
    assert 'data-testid="assistant-mine"' not in html
    assert 'data-testid="assistant-off-topic"' not in html


def test_acorn_never_says_ai_bot_things():
    """Owner 2026-12-18: "make sure he doesn't sound too much like an ai bot / computer"."""
    every = [
        *acorn_lines.THINKING,
        *acorn_lines.FOUND_ACCOUNT,
        *acorn_lines.FOUND_RECORDS,
        *acorn_lines.FROM_ACCOUNT,
        *acorn_lines.FROM_RECORDS,
        *acorn_lines.FROM_BUDGET,
        *acorn_lines.CAREFUL,
        *acorn_lines.ASK,
        *acorn_lines.CANT_SEE,
        *[line for kind in acorn_lines.SETS.values() for line in kind],
    ]
    for line in every:
        low = line.lower()
        for robot in (
            "as an ai",
            "language model",
            "not from the ai",
            "processing",
            "query",
            "acorn is ",
        ):
            assert robot not in low, (line, robot)
    assert "never mention being an AI" in ai.ASSISTANT_SYSTEM
    assert "never open with 'The association'" in ai.ASSISTANT_SYSTEM


def test_no_budget_figure_while_owners_are_not_shown_the_budget(client, on, owner):
    """Aikido PR 226: Budget and money may stay on for reserves with the budget part off."""
    features.set_feature("owner_budget", False, actor=SYSTEM)
    fake, _ = _fake(related="balance")
    client.force_login(owner)
    with mock.patch("ledger.services.monthly_assessment_cents", return_value=800):
        html = _post(client, "Tell me about assessments", fake)
    assert 'data-testid="assistant-mine-budget"' not in html
    assert 'data-testid="assistant-follow"' in html  # their own balance is still offered


def test_statement_delivery_reads_the_owners_own_email_choice(client, on, owner):
    """Aikido PR 226 asked whether an owner's own ContactProfile is in scope: it is
    (ContactProfile.scope_person_path = "person"), so an owner who chose email hears so."""
    from django.utils import timezone

    from community.models import ContactProfile
    from core.scoping import system_access

    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=owner.person,
            defaults={"electronic_notice_consent": True, "consent_changed_at": timezone.now()},
        )
    client.force_login(owner)
    html = _post(client, "Do I get statements by email?", _personal("statement_delivery"))
    assert "By email" in html and "By mail" not in html
