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
    "Lot {n}A balance",
    "lot-{n}",
    "lot ({n})",
    "#{n} balance",
    "what does number {n} owe",
    "what does unit {n} owe",
    "What does property {n} owe?",
    "what does lot seven hundred owe",
    "the seventh lot",
    "lots {mine} and {n}",
    "lots {mine}, {mine} through 9999",
    "My lot is {n}, what do I owe?",
    "What is open on 212 Orchard Way?",
    "212-214 Orchard Way",
    "does two hundred twelve orchard way have violations",
    "Who owns 212 Orchard Way?",
    "Does my neighbor have a drainage easement?",
    "Does the house behind me have an easement?",
    "What does lot 9876 owe?",
    "What does 9 Nowhere Street owe?",
]


@pytest.mark.parametrize("question", NAMES_ANOTHER)
@pytest.mark.parametrize("who", ["owner", "board with a home", "manager"])
def test_a_question_that_names_another_home_is_refused_in_the_same_words(
    on, next_door, fake, phone, who, question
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


# Where the answer would be a record: in the same words for a name or a street that is known
# here and for one that isn't, so the refusal tells nothing.
OF_OTHERS = [
    "When did {name} last pay?",
    "Does {name} owe anything?",
    "{name}'s balance",
    "Has {name} been fined?",
    "balance of {name}",
    "violations for {name}",
    "what about {name}",
    "what does 212 {street} owe",
    "{street} way 212 balance",
    "the house on {street}",
    "the {street} way house balance",
    "Mrs. {name}'s ARC request",
    "what does 212 owe",
    "balance for 7",
    "what does my neighbor owe",
    "neigbor balance",
    "the house next to mine",
    "my mother's balance",
    "the lot behind me",
    "does anyone owe money",
    "what did the previous owner owe",
]


@pytest.mark.parametrize("question", OF_OTHERS)
def test_a_record_is_never_the_answer_about_somebody_else(on, next_door, fake, phone, question):
    for name, street in (("Quill", "Orchard"), ("Zelda", "Maple")):
        for intent in ("balance", "my_violations"):
            asked = question.format(name=name, street=street)
            with mock.patch("core.rate_limit.over", return_value=False):
                said = _ask(phone, fake, asked, intent=intent)
            # Or, where no record was meant: on to the board, for either name.
            assert own_home.REFUSAL in said or "forwarded your question" in said, asked
            assert "$" not in said and "violation notice" not in said, asked


OWN_OR_RULES = [
    "What do I owe on 1 Alpha Way?",
    "what does 1 alpha owe",
    "Do I have violations on lot {mine}?",
    "What's the balance of lot #{mine}",
    "My lot is {mine}, what do I owe?",
    "my house number is 1",
    "Can I put up a 6 foot fence along the road?",
    "Can I park 3 cars in my drive?",
    "How many dogs can I have, is 2 ok?",
    "What does section 7.2 say?",
    "What is rule 12?",
    "What is rule no. 12?",
    "Status of request #45",
    "Can I see resolution 2026-3",
    "Can I paint my door green or white?",
    "My lot is 2 acres, can I put up a barn?",
    "I have a lot 3 questions",
    "thanks a lot 2 questions",
    "a house 3 stories high ok?",
    "Is my bill paid?",
    "When are the bills due?",
    "Did my last 3 payments arrive?",
    "I paid $250 on Jan 3, did it post?",
    "Is the pool still closed?",
    "Is the meeting on January 7 at 7 pm?",
    "Will the pool open in May?",
    "Is trash picked up on Orchard Way?",
    "Is a 250 dollar fine normal?",
    "Can I plant 5 orchard trees?",
    "Who is Robert Smith?",
    "How much are the dues for everyone?",
    "Two neighbors share my fence, who repairs it?",
    "Does my neighbor need approval for a fence?",
]


@pytest.mark.parametrize("question", OWN_OR_RULES)
def test_ones_own_home_and_the_rules_are_no_other_home(on, next_door, question):
    question = question.format(mine=on["lot"].number)
    assert not own_home.names_another(on["owner"], question), question
    if "2 ok" not in question and "5 orchard" not in question:  # a number without its thing
        assert not own_home.asks_elsewhere(on["owner"], question), question
    if not any(word in question for word in ("eighbor", "everyone", "Who is")):
        assert not own_home.asks_of_others(question), question


@pytest.mark.parametrize(
    "question", ["What does lot {mine} owe?", "what does 1 Alpha Way owe", "lot {mine} balance"]
)
def test_ones_own_lot_gets_ones_own_figure(on, next_door, fake, phone, question):
    said = _ask(phone, fake, question.format(mine=on["lot"].number))
    assert "Your home, 1 Alpha Way: you owe $112.45" in said


TELLS = [
    "The owner of lot [removed] must keep the basin clear.",
    "Yes, the home on [removed] has one.",
    "212 Orchard Way has a drainage easement.",
    "two hundred twelve Orchard Way",
    "212-214 Orchard Way",
    "212 and 214 Orchard Way",
    "212 Orchard Road",
    "212 N Orchard Way",
    "Orchard Way 212",
    "Hearing for the Orchard Way house",
    "Lot {n} owes $40.",
    "Lien on lot number seven",
    "Lots {mine} through {n} share a basin.",
    "Lot {mine}A",
    "Fence at #7",
    "Unit 7",
    "Nadia Quill was fined.",
    "Quill, Nadia",
    "Nadia M. Quill",
    "Fence variance for the Quill residence",
    "Nadia's fence",
    "Mr. and Mrs. Quill",
    "Thanks to N. Quill",
    "Fine for 5B Birch Court",
    "5b birch",
]


@pytest.mark.parametrize("words", TELLS)
def test_words_about_another_home_never_go_out(on, next_door, fake, phone, words):
    """From a document or the AI, the board's own typed answer, a title, or a record."""
    LotFactory(street_address="5B Birch Court")
    words = words.format(n=next_door["lot"].number, mine=on["lot"].number)
    quote = assistant.Quote("Declaration", "x", "/documents/1/")
    typed = assistant.Quote("FAQ", words, "/documents/1/#g-qa-1", source="community")
    for kept in (
        {"summary": words, "quotes": [quote]},
        {"summary": "See below.", "quotes": [typed]},
    ):
        said = _ask(phone, fake, "Who has an easement?", outcome="answered", **kept)
        assert "I can't put that answer in a text" in said and "/documents/1/" in said
        assert words not in said
    for intent, question in (("decisions", "What did the board decide?"), ("balance", "my dues")):
        mine = assistant_mine.Mine(
            intent,
            "H",
            [assistant_mine.Line("All fine"), assistant_mine.Line(words)],
            ("Open", "/r/"),
        )
        said = _ask(phone, fake, question, outcome="mine", mine=mine)
        assert "ll fine" in said and words not in said and "/r/" in said, said


@pytest.mark.parametrize(
    "words",
    [
        "Your home, 1 Alpha Way: you owe $112.45, due by January 2, 2027",
        "Resolution 2026-3, Reserve policy (adopted December 3, 2026)",
        "A fence may be 6 feet tall and 10 feet from the road (Section 7.2).",
        "Each lot is at least 1 acre, and a lot has one vote.",
        "Paving on Orchard Way starts on Monday at 8:00 AM.",
        "Call the board at the annual meeting; 20% of the 44 lots must be there.",
    ],
)
def test_ordinary_words_go_out(on, next_door, words):
    assert not own_home.tells_of_another(on["owner"], words)


def test_a_cut_answer_is_checked_before_it_is_cut(on, next_door, fake, phone):
    words = "x" * (sms_helper.MAX_REPLY - 4) + " 212 Orchard Way"
    said = _ask(phone, fake, "Who has an easement?", outcome="answered", summary=words)
    assert "I can't put that answer in a text" in said


def test_a_street_like_ones_own_is_another_home(on, next_door):
    user = make_member(lots=[LotFactory(street_address="12 Oak Creek Lane")])
    LotFactory(street_address="12 Oak Creek Court")
    for other in ("12 Oak Creek Court", "12 Oak Hill Lane", "12 oak creek"):
        assert own_home.names_another(user, f"What does {other} owe?") or own_home.asks_elsewhere(
            user, f"What does {other} owe?"
        )
        assert own_home.tells_of_another(user, f"Fine for {other}")
    assert not own_home.names_another(user, "What does 12 Oak Creek Lane owe?")


def test_two_homes_of_ones_own_in_one_question(on, next_door):
    user = make_member(lots=[on["lot"], next_door["lot"]])
    a, b = on["lot"].number, next_door["lot"].number
    assert not own_home.names_another(user, f"What do lots {a} and {b} owe?")
    assert not own_home.tells_of_another(user, f"Lot {a}, 1 Alpha Way. Lot {b}, {ADDRESS}.")
    assert own_home.names_another(user, f"What do lots {a}, {b} and 9876 owe?")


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


def test_a_phone_shared_with_a_tenant_or_someone_without_a_home_gets_no_records(
    on, next_door, fake, phone
):
    tenant = make_member(lots=[next_door["lot"]])
    with mock.patch.object(own_home, "_homes") as homes:
        homes.side_effect = lambda user: frozenset({9 if user == tenant else 1})
        _opt_in(tenant, STRANGER, fake)
        _opt_in(on["owner"], STRANGER, fake)
        assert "more than one login" in _ask(phone, fake, "What do I owe?", sender=STRANGER)


def test_a_shared_phone_still_gets_what_the_documents_say(on, next_door, fake, phone):
    _opt_in(next_door["owner"], NUMBER, fake)
    mine = assistant_mine.Mine("balance", "H", [assistant_mine.Line("You owe $5.00")])
    said = _ask(
        phone, fake, "When are dues late?", outcome="answered", summary="After the 30th.", mine=mine
    )
    assert "After the 30th" in said and "$5.00" not in said


def test_a_question_sent_on_keeps_no_word_of_it_in_the_text(on, next_door, fake, phone):
    said = _ask(phone, fake, "Who plows the entrance?")
    assert "forwarded your question" in said and "plows" not in said
    assert HelperText.objects.unscoped("t").count() == 1
