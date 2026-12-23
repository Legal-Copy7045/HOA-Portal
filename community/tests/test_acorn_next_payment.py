"""When is my next payment? (owner 2026-12-18: "I just asked 'when is my next payment' and it
couldn't answer.") The portal answers from the person's own account: what is owed now and by
when, the next charge, and when autopay takes the next payment. Figures never go to the AI. The
question box's hint is short enough to fit ("Ask a question…", owner: "just make sure it
fits"). All data is fictional."""

from __future__ import annotations

import datetime
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.urls import reverse

from community import acorn_lines, acorn_looks, assistant, assistant_mine
from community.tests.factories import LotFactory, make_member
from core import ai, features
from core.policy import SYSTEM
from ledger import services as ledger_services

pytestmark = pytest.mark.django_db
EVERYDAY = acorn_looks.Today(acorn_looks.EVERYDAY, "everyday")


@pytest.fixture(autouse=True)
def everyday():
    with mock.patch("community.acorn_looks.today", return_value=EVERYDAY):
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


@pytest.mark.parametrize(
    "question",
    [
        "When is my next payment?",
        "when is my next payment due",
        "When's my bill due?",
        "When are my dues due?",
        "What's my next payment?",
        "When do I have to pay?",
        "When does autopay take the money?",
        "Hi, when is the next payment due?",
    ],
)
def test_next_payment_questions_are_recognised(question):
    assert assistant_mine.quick_intent(question) == "next_payment"


def test_next_payment_is_one_of_the_ais_kinds_too():
    assert "next_payment" in ai.ASSISTANT_INTENTS and "next_payment" in assistant_mine.INTENTS
    assert "next_payment (when their next payment is due" in ai.ASSISTANT_SYSTEM
    assert "next_payment" in assistant_mine.FOLLOW_LABELS


AUTOPAY_ON = {
    "autopay": "on",
    "autopay_method": "bank account ending 6789",
    "schedule": "monthly",
    "saved": "",
    "saved_whose": "",
    "next_on": datetime.date(2027, 1, 1),
    "next_cents": 8000,
}


def _ask(client, question="When is my next payment?"):
    with mock.patch("core.ai.answer_question") as never:
        html = client.post(reverse("assistant_ask"), {"question": question}).content.decode()
    assert not never.called
    return html.replace("&#x27;", "'")


def test_what_is_owed_and_when_autopay_takes_it(client, on, owner, lot):
    ledger_services.post_charge(
        lot=lot, kind="other_charge", amount_cents=12345, description="Test charge", actor=SYSTEM
    )
    client.force_login(owner)
    with mock.patch("payments.services.payment_method_summary", return_value=AUTOPAY_ON):
        text = _ask(client)
    assert "Your next payment" in text
    assert "You owe $123.45 now" in text
    assert "Autopay takes $80.00 on January 1, 2027, from the bank account ending 6789." in text
    said = text.split('data-testid="assistant-mine-source">', 1)[1].split("</p>", 1)[0]
    assert said in acorn_lines.FROM_ACCOUNT


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        ({**AUTOPAY_ON, "next_cents": 0}, "your credit covers it"),
        ({**AUTOPAY_ON, "autopay": "paused", "next_on": None}, "Autopay is paused"),
        ({**AUTOPAY_ON, "autopay": "off", "next_on": None}, "Autopay is off"),
    ],
)
def test_autopay_credit_paused_or_off_is_said_plainly(client, on, owner, info, expected):
    client.force_login(owner)
    with mock.patch("payments.services.payment_method_summary", return_value=info):
        assert expected in _ask(client)


def test_without_online_payments_it_still_says_what_is_owed(client, on, owner, lot):
    ledger_services.post_charge(
        lot=lot, kind="other_charge", amount_cents=4200, description="Test charge", actor=SYSTEM
    )
    client.force_login(owner)
    with mock.patch("payments.services.payment_method_summary", return_value=None):
        text = _ask(client)
    assert "You owe $42.00 now" in text and "Autopay" not in text


def test_only_my_own_account(client, on, owner):
    other = LotFactory(street_address="9 Lakeview Court")
    make_member(lots=[other])
    ledger_services.post_charge(
        lot=other, kind="other_charge", amount_cents=98765, description="Test", actor=SYSTEM
    )
    client.force_login(owner)
    assert "987.65" not in _ask(client)


def test_the_summary_carries_the_next_autopay_charge(owner, lot):
    from payments import autopay
    from payments import services as payments

    auto = {
        "status": "on",
        "schedule_text": "monthly",
        "next": (datetime.date(2027, 1, 1), 8000, 0),
    }
    with (
        mock.patch.object(payments, "online_payments_enabled", return_value=True),
        mock.patch.object(autopay, "autopay_enabled", return_value=True),
        mock.patch.object(autopay, "for_payer", return_value=auto),
        mock.patch.object(autopay, "_current_account", return_value=None),
        mock.patch("payments.saved_bank.for_payer", return_value=None),
    ):
        info = payments.payment_method_summary(owner, lot)
    assert (info["next_on"], info["next_cents"]) == (datetime.date(2027, 1, 1), 8000)


def test_the_question_box_hint_is_short_enough_to_fit():
    form = Path(settings.BASE_DIR, "templates/community/assistant/ask_form.html").read_text()
    assert 'placeholder="Ask a question…"' in form
    assert "the rules or the portal" not in form


def _charge(days, cents, covered):
    from ledger.services import UpcomingCharge

    return UpcomingCharge(
        datetime.date(2026, 12, 18) + datetime.timedelta(days=days), "Monthly dues", cents, covered
    )


def test_the_next_charge_is_found_however_far_ahead_and_credit_is_honoured(client, on, owner):
    # Aikido PR 238: a charge more than 60 days away still shows; a charge credit covers is
    # never told as one to pay.
    client.force_login(owner)
    coming = [_charge(30, 8000, True), _charge(120, 8000, False)]
    with (
        mock.patch("ledger.services.upcoming_within", return_value=coming) as asked,
        mock.patch("ledger.accounts.household_since", return_value=datetime.date(2026, 1, 1)),
        mock.patch(
            "payments.services.payment_method_summary",
            return_value={**AUTOPAY_ON, "autopay": "off", "next_on": None},
        ),
    ):
        text = _ask(client)
    assert asked.call_args.kwargs["days"] >= 365
    assert "Next charge: Monthly dues, $80.00 due April 17, 2027." in text
    assert "January 17, 2027" not in text  # the covered one isn't a payment
    assert "Autopay is off, so you pay it yourself." in text


def test_all_covered_by_credit_says_so_and_asks_nothing(client, on, owner):
    client.force_login(owner)
    coming = [_charge(14, 8000, True), _charge(45, 8000, True)]
    with (
        mock.patch("ledger.services.upcoming_within", return_value=coming),
        mock.patch("ledger.accounts.household_since", return_value=datetime.date(2026, 1, 1)),
        mock.patch(
            "payments.services.payment_method_summary",
            return_value={**AUTOPAY_ON, "autopay": "off", "next_on": None},
        ),
    ):
        text = _ask(client)
    assert "Your credit covers the charges due through February 1, 2027." in text
    assert "Autopay is off." in text and "pay it yourself" not in text


# --- Owner 2026-12-21: "I don't understand why this question wasn't answered" ("When is my next
# payment" from a login with no home was listed on Helper insights as one the guide couldn't
# answer). -----------------------------------------------------------------------------------


def test_a_login_with_no_home_is_told_plainly_without_the_ai(on):
    from community.models import AssistantQuestion, Role

    admin = make_member(roles=[Role.SYSADMIN], board=True)
    with mock.patch("core.ai.answer_question") as called:
        got = assistant.ask("When is my next payment", actor=admin)
    assert not called.called
    assert got.outcome == "mine" and got.mine.lines[0].text == assistant_mine.NO_HOME
    assert AssistantQuestion.objects.get().outcome == "mine"


def test_the_ais_account_kind_from_a_login_with_no_home_is_never_a_gap(on):
    """Worded so the quick path misses it: the AI names the kind, and the plain answer follows."""
    from community.models import AssistantQuestion, Role

    admin = make_member(roles=[Role.SYSADMIN], board=True)
    reply = {"found": False, "summary": "", "passages": [], "intent": "next_payment"}
    with mock.patch("core.ai.answer_question", return_value=reply):
        got = assistant.ask("Remind me which day my dues come out each month", actor=admin)
    assert got.outcome == "mine" and got.mine.lines[0].text == assistant_mine.NO_HOME
    assert not got.cant_see
    assert AssistantQuestion.objects.get().outcome == "mine"


def test_an_owner_still_gets_their_own_figures(on, owner):
    assert assistant_mine.no_home(owner, "next_payment") is None
    got = assistant.ask("When is my next payment", actor=owner)
    assert got.outcome == "mine" and assistant_mine.NO_HOME not in str(got.mine.lines)


def test_own_account_questions_never_reach_the_guides_list(on):
    """Rows already kept as not found (before this fix) leave Needs the board and Helper
    insights too: the portal answers them, not the guide."""
    from django.utils import timezone

    from community import community_guide as cg
    from community.models import AssistantQuestion

    for text in ("When is my next payment", "Is the clubhouse open on Sundays?"):
        AssistantQuestion.objects.create(
            asked_at=timezone.now(), audience="board", text=text, outcome="not_found"
        )
    asked = [g.question for g in cg.gaps()]
    assert "When is my next payment" not in asked
    assert "Is the clubhouse open on Sundays?" in asked


def test_answer_it_reads_close_once_open():
    page = Path(settings.BASE_DIR, "templates/community/assistant/insights.html").read_text()
    assert '<span class="hi-closed">Answer it</span><span class="hi-opened">Close</span>' in page
    css = Path(settings.BASE_DIR, "static/css/site.css").read_text()
    assert ".hi-answer .hi-opened, .hi-answer[open] .hi-closed { display: none; }" in css


def test_see_more_from_the_documents_never_turns_it_into_a_gap(on, owner):
    """Under a quick answer, "See more from the governing documents" asks the AI; when the
    documents say nothing, the portal's own answer stands and it is recorded as answered from
    their records, not as a question the guide couldn't answer."""
    from community.models import AssistantQuestion

    reply = {"found": False, "summary": "", "passages": [], "intent": "none"}
    with mock.patch("core.ai.answer_question", return_value=reply):
        got = assistant.ask("When is my next payment", actor=owner, documents=True)
    assert got.outcome == "mine" and got.mine is not None
    assert not AssistantQuestion.objects.filter(outcome="not_found").exists()
