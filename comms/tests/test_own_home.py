# ruff: noqa: F811
"""A text never answers about another property (owner 2027-01-02: "make sure a text can never
give an answer about another property"): every kind of answer, every role, whatever lot, address
or name the question holds, and whatever the AI or a document says."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from comms import own_home, sms_helper
from comms.models import Announcement, Event, HelperText
from comms.tests.test_sms import _opt_in, fake, w  # noqa: F401
from comms.tests.test_sms_helper import (  # noqa: F401
    NUMBER,
    STRANGER,
    _answer,
    _answer_ai,
    _charge,
    _requests,
    _said,
    on,
    phone,
)
from community import assistant, assistant_mine
from community import services as community
from community.models import ContactProfile, Role
from community.tests.factories import LotFactory, days_ago, make_member
from community.tests.test_assistant_lookups import _owner_request, _violation
from community.tests.test_assistant_mine import _arc
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services as ledger

pytestmark = pytest.mark.django_db

ADDRESS = "212 Orchard Way"
# What only the neighbor's records hold.
SECRETS = ("777.77", "88.88", "gazebo", "Barking", ADDRESS, "Orchard", "Quill", "Parking")


def _fill(lot, member, cents, paid, arc, request, category):
    _charge(lot, cents)
    ledger.record_payment(
        lot=lot,
        amount_cents=paid,
        received_on=timezone.localdate(),
        method="check",
        reference=f"R{lot.number}",
        actor=SYSTEM,
    )
    _arc(lot, member, arc)
    _owner_request(lot, member, subject=request)
    _violation(lot, category=category)


@pytest.fixture
def next_door(on):
    lot = LotFactory(street_address=ADDRESS)
    member = make_member(lots=[lot])
    with system_access("t"):
        person = member.person
        person.display_name = person.legal_name = "Nadia Quill"
        person.save()
    _fill(lot, member, 77777, 8888, "Nadia's gazebo", "Barking at night", "parking")
    _fill(on["lot"], on["owner"], 12345, 1100, "My shed", "Streetlight out", "other")
    return {"lot": lot, "owner": member}


def _ask(phone, fake, question, sender=NUMBER, intent="none", **answer) -> str:
    fake.sent.clear()
    phone.add(question, sender=sender)
    with _answer(**answer) if answer else _answer_ai(intent):
        sms_helper.poll()
    return _said(fake)


def _texter(who, on, fake):
    """A login in this role at STRANGER, with a home of its own or none."""
    own = [LotFactory(street_address="31 Meadow Lane")]
    user = {
        "owner": lambda: make_member(lots=own),
        "board with a home": lambda: make_member(board=True, lots=own),
        "board without one": lambda: make_member(board=True),
        "sysadmin": lambda: make_member(lots=own, roles=[Role.SYSADMIN]),
        "auditor": lambda: make_member(lots=own, roles=[Role.AUDITOR]),
        "reviewer": lambda: make_member(lots=own, roles=[Role.ARC_REVIEWER]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
    }[who]()
    _opt_in(user, STRANGER, fake)
    return user


ROLES = [
    "owner",
    "board with a home",
    "board without one",
    "sysadmin",
    "auditor",
    "reviewer",
    "manager",
]


@pytest.mark.parametrize("who", ROLES)
def test_no_kind_of_answer_holds_anything_of_another_home(on, next_door, fake, phone, who):
    _texter(who, on, fake)
    for intent in [i for i in assistant_mine.INTENTS if i != "none"]:
        with mock.patch("core.rate_limit.over", return_value=False):
            said = _ask(phone, fake, "Tell me about that please?", sender=STRANGER, intent=intent)
        for secret in SECRETS:
            assert secret not in said, (intent, said)


NAMES_ANOTHER = [
    "What does lot {n} owe?",
    "lot #{n}",
    "Is lot no. {n} past due?",
    "What is open on 212 Orchard Way?",
    "what does 212 orchard owe",
    "does two hundred twelve orchard way have violations",
    "When did Nadia Quill last pay?",
    "what is nadia quill's balance",
    "Does Quill owe anything?",
    "the Quills' balance",
    "Mrs. Quill's ARC request",
    "Who owns 212 Orchard Way?",
    "lots {mine} and {n}",
    "lots {mine}, {mine} through 9999",
    "My lot is {n}, what do I owe?",
    "What does lot 9876 owe?",  # no such lot: the same words
    "What does 9 Nowhere Street owe?",
]


@pytest.mark.parametrize("question", NAMES_ANOTHER)
@pytest.mark.parametrize("who", ["owner", "board with a home", "manager"])
def test_a_question_that_names_another_home_is_refused_in_the_same_words(
    on,
    next_door,
    fake,
    phone,
    who,
    question,
):
    user = _texter(who, on, fake)
    mine = next(iter(own_home.own_lots(user).values()), (on["lot"].number,))[0]
    question = question.format(n=next_door["lot"].number, mine=mine)
    with mock.patch("community.assistant.ask") as ask:
        fake.sent.clear()
        phone.add(question, sender=STRANGER)
        sms_helper.poll()
    assert own_home.REFUSAL in _said(fake) and not ask.called
    with system_access("t"):
        assert len(_requests()) == 2  # nothing went to the board for it


@pytest.mark.parametrize(
    "question",
    [
        "What do I owe on 1 Alpha Way?",
        "what does 1 alpha owe",
        "Do I have violations on lot {mine}?",
        "What's the balance of lot #{mine}",
        "Can I put up a 6 foot fence along the road?",
        "Can I park 3 cars in my drive?",
        "How many dogs can I have, is 2 ok?",
        "What does section 7.2 say?",
        "What is rule 12?",
        "What is rule no. 12?",
        "My lot is {mine}, what do I owe?",
        "Can I paint my door green or white?",
        "Will the pool open in May?",
        "When is trash picked up on Orchard Way?",
        "Is a 250 dollar fine normal?",
        "Can I plant 5 orchard trees?",
        "Two neighbors share my fence, who repairs it?",
    ],
)
def test_ones_own_home_and_the_rules_are_no_other_home(on, next_door, question):
    question = question.format(mine=on["lot"].number)
    assert not own_home.names_another(on["owner"], question), question


def test_two_homes_of_ones_own_in_one_question(on, next_door):
    user = make_member(lots=[on["lot"], next_door["lot"]])
    a, b = on["lot"].number, next_door["lot"].number
    assert not own_home.names_another(user, f"What do lots {a} and {b} owe?")
    assert not own_home.tells_of_another(user, f"Lot {a}, 1 Alpha Way. Lot {b}, {ADDRESS}.")
    assert own_home.names_another(user, f"What do lots {a}, {b} and 9876 owe?")


def test_a_neighbor_without_a_name_never_gets_ones_own_figure_as_the_answer(
    on,
    next_door,
    fake,
    phone,
):
    said = _ask(phone, fake, "What does my neighbor owe?", intent="balance")
    assert own_home.REFUSAL in said and "$" not in said


def test_each_answer_says_whose_home_it_is_about(on, next_door, fake, phone):
    for question in (
        "What do I owe?",
        "my payments",
        "any violations on my home",
        "my ARC request",
    ):
        intent = assistant_mine.quick_intent(question) or "my_violations"
        said = _ask(phone, fake, question, intent=intent)
        assert "Your home, 1 Alpha Way:" in said, said


def test_two_homes_under_one_login_are_each_named(on, next_door, fake, phone):
    second = LotFactory(street_address="44 Birch Court")
    community.record_ownership(
        person=on["owner"].person, lot=second, start_date=days_ago(100), actor=SYSTEM
    )
    _arc(second, on["owner"], "Back deck")
    _charge(second, 500)
    said = _ask(phone, fake, "What do I owe?")
    assert "1 Alpha Way: you owe $112.45" in said and "44 Birch Court: you owe $5.00" in said
    said = _ask(phone, fake, "my ARC request")
    assert "44 Birch Court: Back deck" in said and "1 Alpha Way: My shed" in said


def test_someone_who_sold_gets_nothing_of_that_home(on, next_door, fake, phone):
    """Sold with no other home: a number the portal doesn't know. With another home: only it."""
    second = LotFactory(street_address="44 Birch Court")
    buyer = make_member()
    today = timezone.localdate()
    community.transfer_lot(
        lot=on["lot"], new_owners=[buyer.person], transfer_date=today, actor=SYSTEM
    )
    assert "don't recognize" in _ask(phone, fake, "What do I owe?")
    community.record_ownership(
        person=on["owner"].person, lot=second, start_date=today, actor=SYSTEM
    )
    for intent, question in (
        ("balance", "What do I owe?"),
        ("my_payments", "my payments"),
        ("my_arc", "my ARC request"),
        ("my_requests", "my requests"),
        ("my_violations", "my violations"),
        ("my_home", "my lot"),
    ):
        said = _ask(phone, fake, question, intent=intent)
        for secret in ("112.45", "11.00", "My shed", "Streetlight", "1 Alpha"):
            assert secret not in said, said
    assert own_home.REFUSAL in _ask(phone, fake, "What does 1 Alpha Way owe?")


OWN = ["balance", "next_payment", "my_payments", "my_home", "my_violations", "my_arc"]
OWN += ["my_requests", "statement_delivery"]


@pytest.mark.parametrize("intent", OWN)
def test_a_phone_with_people_of_different_homes_gets_no_records(
    on,
    next_door,
    fake,
    phone,
    intent,
):
    """Shared by two people, or moved on to another one: whoever texts, nobody's records."""
    _opt_in(next_door["owner"], NUMBER, fake)
    said = _ask(phone, fake, "Tell me about that please?", intent=intent)
    assert "more than one login" in said and "$" not in said
    for secret in (*SECRETS, "My shed", "Alpha"):
        assert secret not in said


def test_the_last_one_to_prove_the_number_left_so_the_one_before_gets_no_records(
    on,
    next_door,
    fake,
    phone,
):
    _opt_in(next_door["owner"], NUMBER, fake)
    community.transfer_lot(
        lot=next_door["lot"],
        new_owners=[make_member().person],
        transfer_date=timezone.localdate(),
        actor=SYSTEM,
    )
    assert "more than one login" in _ask(phone, fake, "What do I owe?")


def test_a_couple_of_one_home_on_one_phone_still_gets_answers(on, fake, phone):
    _charge(on["lot"], 12345)
    _opt_in(make_member(lots=[on["lot"]]), NUMBER, fake)
    assert ContactProfile.objects.unscoped("t").filter(sms_number=NUMBER).count() == 2
    assert "you owe $123.45" in _ask(phone, fake, "What do I owe?")


def test_the_communitys_lists_leave_out_a_line_about_a_home(on, next_door, fake, phone):
    soon = timezone.now() + timedelta(days=2)
    with system_access("t"):
        Event.objects.create(title="Picnic", starts_at=soon, created_by=on["board"])
        Event.objects.create(
            title="Yard sale", location=ADDRESS, starts_at=soon, created_by=on["board"]
        )
        for title in (
            "Pool opens",
            f"Hearing for lot {next_door['lot'].number}",
            "Thanks, Nadia Quill",
        ):
            Announcement.objects.create(title=title, body="x", published_by=on["board"])
    said = _ask(phone, fake, "What's coming up?")
    assert "Picnic" in said and "Yard sale" not in said and "More: http" in said
    said = _ask(phone, fake, "Any news?")
    assert "Pool opens" in said and "Hearing" not in said and "Quill" not in said
    titles = ("Reserve policy", f"Fine for {ADDRESS}")
    mine = assistant_mine.Mine(
        "decisions", "H", [assistant_mine.Line(t) for t in titles], ("Open", "/r/")
    )
    said = _ask(phone, fake, "What did the board decide?", outcome="mine", mine=mine)
    assert "Reserve policy" in said and "Fine" not in said


@pytest.mark.parametrize(
    "words",
    [
        "212 Orchard Way has a drainage easement.",
        "Lot {n} owes $40.",
        "Nadia Quill was fined.",
        "Lots {mine} through {n} share a basin.",
    ],
)
def test_words_from_a_document_or_the_ai_about_another_home_never_go_out(
    on,
    next_door,
    fake,
    phone,
    words,
):
    words = words.format(n=next_door["lot"].number, mine=on["lot"].number)
    quote = assistant.Quote("Declaration", "x", "/documents/1/")
    said = _ask(
        phone, fake, "Who has an easement?", outcome="answered", summary=words, quotes=[quote]
    )
    assert "I can't put that answer in a text" in said and "/documents/1/" in said
    for secret in (*SECRETS, "$40", "easement", "basin"):
        assert secret not in said


def test_a_question_sent_on_keeps_no_word_of_it_in_the_text(on, next_door, fake, phone):
    said = _ask(phone, fake, "Who plows the entrance?")
    assert "forwarded your question" in said and "plows" not in said
    assert HelperText.objects.unscoped("t").count() == 1
