"""The help assistant's "my home" answers (stage 2, owner 2026-12-17): the AI
only names the kind of question; the portal fills the figures from the
person's own records and none of them go to the AI. Homeowner view: today's
account only, their own ARC requests from their own time (however old), never
an earlier owner's or anyone else's. Board view: what the member can open."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from arc import services as arc_services
from arc.models import ArcRequest, ArcState
from community import assistant, assistant_mine
from community.models import AssistantQuestion, AssistantUse
from community.tests.factories import LotFactory, make_member
from core import ai, features
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger_services

pytestmark = pytest.mark.django_db


@pytest.fixture
def on():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


@pytest.fixture
def lot():
    return LotFactory(street_address="7 Lakeview Court")


@pytest.fixture
def owner(lot):
    return make_member(lots=[lot])


def _classify(intent):
    """Gemini faked: no passages answer it, it is about the person's own records."""
    sent = {}

    def fake(q, passages, pages, **_kw):
        sent["question"], sent["passages"] = q, passages
        return {
            "found": False,
            "summary": "",
            "passages": [],
            "next_step": "none",
            "intent": intent,
        }

    return fake, sent


def _ask(question, actor, intent, request=None):
    fake, sent = _classify(intent)
    with mock.patch("core.ai.answer_question", side_effect=fake):
        return assistant.ask(question, actor=actor, request=request), sent


def _arc(lot, actor, title, state=ArcState.IN_REVIEW, created=None):
    req = arc_services.create_request(lot=lot, title=title, description="d", actor=actor)
    with system_access("test"):
        ArcRequest.objects.filter(pk=req.pk).update(
            state=state, created_at=created or timezone.now()
        )
    return req


def test_intents_match_the_ai_schema():
    assert tuple(ai.ASSISTANT_INTENTS) == assistant_mine.INTENTS
    assert set(ai.ASSISTANT_SCHEMA["properties"]["intent"]["enum"]) == set(assistant_mine.INTENTS)


def test_balance_is_filled_by_the_portal_and_never_sent_to_the_ai(on, owner, lot):
    ledger_services.post_charge(
        lot=lot, kind="other_charge", amount_cents=12345, description="Test charge", actor=SYSTEM
    )
    answer, sent = _ask("How does my account look this month?", owner, "balance")
    assert answer.outcome == "mine"
    text = " ".join(line.text for line in answer.mine.lines)
    assert "$123.45" in text and "you owe" in text
    assert "123" not in str(sent)  # the figure never went to the AI
    assert answer.mine.link[0] == "Open My account"
    assert AssistantQuestion.objects.get().outcome == "mine"
    assert AssistantUse.objects.filter(user=owner).count() == 1


def test_arc_status_lists_only_my_own_time_on_my_current_home(on, lot):
    seller = make_member(lots=[lot], since=timezone.localdate() - datetime.timedelta(days=900))
    _arc(lot, seller, "Seller's deck", created=timezone.now() - datetime.timedelta(days=400))
    buyer = make_member()
    import time_machine

    from community import services as community_services

    # Recorded on its day: a record belongs to the owner on record when it was
    # made (review 2026-12-28 D2), so the sale is not recorded 200 days late here.
    sold = timezone.now() - datetime.timedelta(days=200)
    with time_machine.travel(sold, tick=False):
        community_services.transfer_lot(
            lot, new_owners=[buyer.person], transfer_date=timezone.localdate(sold), actor=SYSTEM
        )
    _arc(lot, buyer, "Buyer's shed", created=timezone.now() - datetime.timedelta(days=150))
    stranger_lot = LotFactory()
    stranger = make_member(lots=[stranger_lot])
    _arc(stranger_lot, stranger, "Neighbor's pool")

    answer, sent = _ask("What's the status of my ARC request?", buyer, "my_arc")
    titles = " ".join(line.text for line in answer.mine.lines)
    assert "Buyer's shed" in titles and "In review" in titles
    assert "Seller's deck" not in titles and "Neighbor's pool" not in titles
    assert "Buyer's shed" not in str(sent)  # titles are never sent

    # The seller, gone from the home, can't ask about it at all.
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        _ask("What's the status of my ARC request?", seller, "my_arc")


def test_my_old_arc_request_from_my_own_time_is_included(on, lot):
    owner = make_member(lots=[lot], since=timezone.localdate() - datetime.timedelta(days=2000))
    _arc(lot, owner, "Old fence", ArcState.APPROVED, timezone.now() - datetime.timedelta(days=1500))
    answer, _ = _ask("Was my fence approved?", owner, "my_arc")
    assert "Old fence: Approved" in answer.mine.lines[0].text


def test_board_questions_need_the_board_view(on, owner, lot):
    board = make_member(board=True, lots=[LotFactory()])
    _arc(lot, owner, "Garden shed")
    answer, _ = _ask("Which ARC requests are waiting?", board, "arc_queue")
    assert answer.mine is None  # no request: never the board view
    request = RequestFactory().get("/")
    request.user = board
    request.session = {}
    with mock.patch("core.navigation.current_mode", return_value="board"):
        answer, _ = _ask("Which ARC requests are waiting?", board, "arc_queue", request)
    assert "Garden shed" in answer.mine.lines[0].text
    # An owner can never get the board's list, whatever the AI says.
    answer, _ = _ask("Which ARC requests are waiting?", owner, "arc_queue", request)
    assert answer.mine is None


def test_an_intent_outside_the_list_is_ignored(on, owner):
    answer, _ = _ask("How does my account look this month?", owner, "everyone's balances")
    assert answer.mine is None and answer.outcome == "not_found"


def test_a_question_about_nothing_personal_and_unmatched_never_calls_the_ai(on, owner):
    with mock.patch("core.ai.answer_question") as fake:
        assistant.ask("zzzz qqqq", actor=owner)
    assert not fake.called


def test_send_me_my_statement_offers_a_download_the_person_taps(on, owner, lot):
    answer, _ = _ask("Send me my latest statement", owner, "statement")
    line = answer.mine.lines[0]
    assert line.text == "Download your statement (PDF)"
    assert line.url == reverse("my_statement_pdf", args=[lot.pk])
    stranger = make_member(lots=[LotFactory()])
    other, _ = _ask("Send me my latest statement", stranger, "statement")
    assert all(str(lot.pk) + "/" not in (x.url or "") for x in other.mine.lines)


def test_my_address_says_where_letters_go_too(owner):
    """#386: the home's address was the answer to "what mailing address do you have"."""
    from community.models import ContactProfile

    intent = assistant_mine.quick_intent("What is my mailing address on file?")
    assert intent == "my_home"

    def words():
        return " ".join(line.text for line in assistant_mine.answer("my_home", owner).lines)

    assert "7 Lakeview Court" in words() and "go to your home's address" in words()
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=owner.person,
            defaults={
                "mail_to_home": False,
                "mail_street": "PO Box 9",
                "mail_city": "Hillcrest",
                "mail_state": "PA",
                "mail_zip": "19000",
            },
        )
    assert "7 Lakeview Court" in words() and "PO Box 9" in words()


def test_the_next_annual_meeting_is_an_annual_one(owner):
    from governance.models import Meeting

    question = "When is the next annual meeting?"
    assert assistant_mine.quick_intent(question) == "next_meeting"

    def words():
        found = assistant_mine.answer("next_meeting", owner, question=question)
        return " ".join(line.text for line in found.lines)

    soon = timezone.now() + datetime.timedelta(days=5)
    with system_access("test"):
        Meeting.objects.create(title="June board", kind="board", starts_at=soon, created_by=owner)
    assert words() == "No annual meeting is on the calendar yet."
    with system_access("test"):
        Meeting.objects.create(
            title="Yearly",
            kind="annual",
            starts_at=soon + datetime.timedelta(days=30),
            created_by=owner,
        )
    assert "Yearly" in words() and "June board" not in words()
    question = "Will the annual budget be discussed at the next meeting?"
    assert "June board" in words()


@pytest.mark.parametrize(
    "words, title",
    [
        ("the next annual owners' meeting", "Yearly"),
        ("the next annual home owners\u2019 meeting", "Yearly"),
        ("the next special meeting", "Extra"),
        ("the next committee meeting", "Garden"),
        ("the next board meeting", "June board"),
        ("the next executive session", "June board"),  # nobody tells an owner about those
        ("the special assessment next meeting", "June board"),
        ("the next meeting", "June board"),
    ],
    ids=[
        "annual_owners",
        "annual_home_owners",
        "special",
        "committee",
        "board",
        "executive",
        "assessment",
        "any",
    ],
)
def test_the_next_meeting_is_of_the_kind_asked_for(owner, words, title):
    from governance.models import Meeting

    with system_access("test"):
        for n, (kind, name) in enumerate(
            [
                ("executive", "Closed"),
                ("board", "June board"),
                ("committee", "Garden"),
                ("special", "Extra"),
                ("annual", "Yearly"),
            ]
        ):
            starts = timezone.now() + datetime.timedelta(days=5 + n)
            Meeting.objects.create(title=name, kind=kind, starts_at=starts, created_by=owner)
    found = assistant_mine.answer("next_meeting", owner, question=f"When is {words}?")
    assert found.lines[0].text.startswith(f"{title}: ")
