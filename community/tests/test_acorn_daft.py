"""Playful answers to daft questions and a wider mix of "can't answer" lines (D-ACORN-DAFT,
owner 2026-12-19: "can Acorn (or its personas) answer some daft questions? And when it can't
answer a question, mix up its responses?"; "For Duncan or Lilly, they should be able to give a
silly answer as to where the other one is"). All data is fictional."""

from __future__ import annotations

import itertools
import re
from unittest import mock

import pytest
from django.urls import reverse

from community import acorn_daft, acorn_lines, acorn_looks, assistant, helpers
from community.models import AssistantQuestion
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

MONEY_WORDS = r"\b(owe[sd]?|fines?|late fees?|liens?|lawyers?|legal|debts?|collections?|fees?)\b"
# Words that would read as a fact about the community: no daft line may say them.
FACT_WORDS = r"\b(must|allowed|permitted|approval|approved|assessments?|dues)\b|\$"


@pytest.fixture
def on():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


@pytest.fixture(autouse=True)
def everyday():
    with (
        mock.patch("community.acorn_looks._occasion_on", return_value=(acorn_looks.EVERYDAY, "")),
        mock.patch("community.acorn_looks.is_night", return_value=False),
    ):
        yield


class _Req:
    def __init__(self, user, session=None):
        self.user, self.session = user, session if session is not None else {}


def _owner(helper=""):
    me = make_member(lots=[LotFactory(street_address="9 Lakeview Court")])
    if helper:
        helpers.set_personal(me, helper)
    return me


def _dog_req(dog: str):
    """A request where ``dog`` ("duncan" or "lilly") turned up today."""
    for _ in range(40):
        me = _owner(helpers.PAIR)
        if helpers.visit(_Req(me, {})).art == dog:
            return _Req(me, {})
    raise AssertionError("no login got " + dog)


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("What time is it?", "time"),
        ("what's the time", "time"),
        ("Hey Acorn, what time is it?", "time"),
        ("What day is it today?", "date"),
        ("Where do you live?", "live"),
        ("where is Lilly?", "other"),
        ("Where's Duncan?", "other"),
        ("How old are you?", "age"),
        ("Are you a robot?", "real"),
        ("Tell me a joke", "joke"),
        ("What's your favorite food?", "favorite"),
        ("Is it going to rain tomorrow?", "weather"),
        ("Thank you!", "thanks"),
        ("hey there", "hello"),
        ("Who's a good boy?", "good_boy"),
        ("What's the meaning of life?", "meaning"),
        ("I'm bored", "bored"),
        ("What is today?", "date"),
        ("Where is Lily?", "other"),
        ("Where'd Duncan go?", "other"),
        ("Who's a good girl, Lilly?", "good_boy"),
        ("Thanks Lilly", "thanks"),
        ("Hi!", "hello"),
        ("bye", "bye"),
        ("lol", "laugh"),
        ("are you ai", "real"),
        ("Who made you?", "real"),
    ],
)
def test_daft_questions_are_recognized(question, kind):
    assert acorn_daft.kind_of(question) == kind


@pytest.mark.parametrize(
    "question",
    [
        "What time is the annual meeting?",
        "Where do I send my payment?",
        "Can I have chickens?",
        "How tall can a fence be?",
        "What day is trash pickup?",
        "Thanks. Can I paint my door red?",
        "Where is the stormwater basin?",
        "Tell me a joke about the board's budget and the reserve fund and the fences",
    ],
)
def test_real_questions_still_go_to_the_documents(question):
    assert acorn_daft.kind_of(question) is None


def test_what_time_is_it_answers_from_the_clock_without_the_ai(client, on):
    me = _owner()
    client.force_login(me)
    used = assistant.uses(me)
    with (
        mock.patch("core.ai.answer_question") as never,
        mock.patch("community.acorn_daft._clock", return_value=("3:07 PM", "Monday, May 4")),
    ):
        reply = client.post(reverse("assistant_ask"), {"question": "What time is it?"})
    never.assert_not_called()
    html = reply.content.decode()
    assert 'data-testid="assistant-playful"' in html and "3:07 PM" in html
    # Nothing used, nothing recorded, no board link under a joke.
    assert assistant.uses(me) == used
    assert not AssistantQuestion.objects.exists()
    assert 'data-testid="assistant-send"' not in html
    assert 'data-testid="assistant-ask-board"' not in html


def test_the_clock_reads_the_communitys_time():
    with mock.patch("django.utils.timezone.localtime") as local:
        import datetime

        local.return_value = datetime.datetime(2026, 12, 19, 0, 29)
        assert acorn_daft._clock(None) == ("12:29 AM", "Saturday, December 19")
        local.return_value = datetime.datetime(2026, 7, 4, 13, 5)
        assert acorn_daft._clock(None) == ("1:05 PM", "Saturday, July 4")


@pytest.mark.parametrize(("dog", "other"), [("duncan", "Lilly"), ("lilly", "Duncan")])
def test_duncan_and_lilly_say_something_silly_about_where_the_other_is(dog, other):
    request = _dog_req(dog)
    seen = {acorn_daft.answer(f"Where is {other}?", request) for _ in range(30)}
    assert seen <= set(acorn_daft.LINES["other"][dog])
    assert len(seen) > 1
    assert all(other in line for line in seen)
    # Asked about themself: right here.
    me = "Duncan" if dog == "duncan" else "Lilly"
    assert acorn_daft.answer(f"where's {me}?", request).startswith("Right here!")


def test_a_dog_greeted_by_name_still_answers_about_the_other():
    request = _dog_req("duncan")
    for question in (
        "Duncan, where's Lilly?",
        "duncan where is lily",
        "Hey Duncan, where is Lilly?",
    ):
        assert acorn_daft.answer(question, request) in acorn_daft.LINES["other"]["duncan"]


def test_where_is_the_other_dog_is_plain_on_a_day_of_remembrance():
    request = _dog_req("duncan")
    quiet = acorn_looks.OCCASIONS["memorial_day"]
    with mock.patch("community.acorn_looks._occasion_on", return_value=(quiet, "")):
        assert acorn_daft.answer("Where is Lilly?", request) == "Lilly says hello too."


def test_other_helpers_leave_where_is_lilly_to_the_usual_path():
    assert acorn_daft.answer("Where is Lilly?", _Req(_owner("benny"))) is None


def test_each_helper_answers_in_their_own_voice():
    oakley = _Req(_owner("oakley"))
    seen = {acorn_daft.answer("Where do you live?", oakley) for _ in range(40)}
    assert any("owl" in s or "oak" in s for s in seen) or any(
        s in acorn_daft.LINES["live"]["oakley"] for s in seen
    )
    assert seen <= set(acorn_daft.LINES["live"]["*"] + acorn_daft.LINES["live"]["oakley"])
    # Acorn's own lines never reach another helper.
    rusty = _Req(_owner("rusty"))
    for _ in range(40):
        assert (
            acorn_daft.answer("Where do you live?", rusty) not in acorn_daft.LINES["live"]["acorn"]
        )


def test_the_plain_helper_answers_plainly():
    plain = _Req(_owner("plain"))
    with mock.patch("community.acorn_daft._clock", return_value=("9:00 AM", "Friday, May 1")):
        assert acorn_daft.answer("What time is it?", plain) in (
            "It's 9:00 AM.",
            "The time is 9:00 AM.",
        )
    assert acorn_daft.answer("Tell me a joke", plain) in acorn_daft.PLAIN_OTHER


def test_a_day_of_remembrance_gets_plain_words_but_still_the_time():
    request = _Req(_owner())
    quiet = acorn_looks.OCCASIONS["veterans_day"]
    with (
        mock.patch("community.acorn_looks._occasion_on", return_value=(quiet, "")),
        mock.patch("community.acorn_daft._clock", return_value=("9:00 AM", "Wednesday, Nov 11")),
    ):
        assert acorn_daft.answer("What time is it?", request) in (
            "It's 9:00 AM.",
            "The time is 9:00 AM.",
        )
        assert acorn_daft.answer("Tell me a joke", request) in acorn_daft.PLAIN_OTHER


def test_never_for_money_fines_or_legal_matters():
    request = _Req(_owner())
    joke = re.match("tell me a joke", "tell me a joke")
    with mock.patch("community.acorn_daft._match", return_value=("joke", joke)):
        assert acorn_daft.answer("tell me a joke", request) is not None  # the guard is reached
        assert acorn_daft.answer("tell me a joke about my late fee", request) is None


def test_two_letter_hellos_get_an_answer_not_ask_me_something_first(client, on):
    client.force_login(_owner())
    with mock.patch("core.ai.answer_question") as never:
        for question in ("hi", "yo", "ty"):
            page = client.post(reverse("assistant_ask"), {"question": question})
            assert 'data-testid="assistant-playful"' in page.content.decode(), question
        empty = client.post(reverse("assistant_ask"), {"question": "zq"})
    never.assert_not_called()
    assert "Ask me something first!" in empty.content.decode()


def test_the_same_line_never_comes_twice_in_a_row():
    request = _Req(_owner())
    last = None
    for _ in range(40):
        now = acorn_daft.answer("Tell me a joke", request)
        assert now != last
        last = now


def test_every_daft_line_is_fun_and_never_a_community_fact():
    keys = set(helpers.HELPERS) | {"*", "duncan", "lilly"}
    for kind, table in acorn_daft.LINES.items():
        assert set(table) <= keys, kind
        for who, lines in table.items():
            assert len(set(lines)) == len(lines), (kind, who)
            for line in lines:
                low = line.lower()
                assert line.endswith((".", "?", "!", "*", '"')), line
                assert not re.search(MONEY_WORDS, low), (kind, who, line)
                assert not re.search(FACT_WORDS, low), (kind, who, line)
                if who not in ("acorn", "*"):
                    assert "acorn" not in low, line
                if who == "*":
                    assert "acorn" not in low and "{other}" not in line, line
    # Every kind has words for every helper with a character, and plain words too.
    for kind in acorn_daft.LINES:
        assert acorn_daft.LINES[kind].get("*") or kind in ("other", "good_other"), kind
    assert len(acorn_daft.PLAIN_OTHER) >= 2


def test_the_plain_words_never_come_twice_in_a_row():
    """Catch-up #309 (CodeRabbit, PR 306): every plain pool has two lines or more."""
    for kind, lines in acorn_daft.PLAIN.items():
        assert len(set(lines)) >= 2, kind
        for line in lines:
            assert not re.search(MONEY_WORDS, line.lower()), line
            assert not re.search(FACT_WORDS, line.lower()), line
    plain = _Req(_owner("plain"))
    last = None
    for _ in range(6):  # two different kinds sharing the plain pool (stand-in SIR-507)
        for question in ("Tell me a joke", "Sing me a song"):
            now = acorn_daft.answer(question, plain)
            assert now in acorn_daft.PLAIN_OTHER and now != last, question
            last = now
    for question in ("What time is it?", "Tell me a joke", "Thanks"):
        last = None
        for _ in range(12):
            now = acorn_daft.answer(question, plain)
            assert now != last, question
            last = now


def test_real_questions_are_answered_honestly():
    for line in acorn_daft.LINES["real"]["*"] + acorn_daft.PLAIN["real"]:
        assert "not a person" in line.lower() or "computer" in line.lower()


# --- A wider mix of "can't answer" lines --------------------------------------------------------


def test_every_helper_has_its_own_lines_when_it_cant_answer():
    for key, helper in helpers.HELPERS.items():
        if key == "plain":
            continue
        own = acorn_lines.OWN[key]
        assert own["not_found"] and own["off_topic"], key
        mine = {x.format(other="Lilly") for x in own["not_found"]}
        assert mine <= set(acorn_lines.options("not_found", helper, "Lilly"))
    assert "plain" not in acorn_lines.OWN  # plain help keeps the plain shared lines
    for kind in ("not_found", "off_topic"):
        assert len(acorn_lines.SETS[kind]) >= 8, kind


def test_cant_answer_lines_never_joke_about_money_and_point_somewhere():
    for own in acorn_lines.OWN.values():
        for kind, lines in own.items():
            for line in lines:
                assert not re.search(MONEY_WORDS, line.lower()), line
                if kind == "not_found":
                    assert "board" in line.lower(), line
    for line in acorn_lines.SERIOUS_NOT_FOUND:
        assert "board" in line.lower() and "!" not in line


def test_cant_answer_lines_never_repeat_back_to_back():
    request = _Req(_owner("hazel"))
    helper = helpers.HELPERS["hazel"]
    last = None
    for _ in range(40):
        now = acorn_lines.line("not_found", helper, request)
        assert now != last
        last = now


def test_the_dogs_name_each_other_in_their_lines_and_never_leave_a_blank():
    pair = helpers.HELPERS[helpers.PAIR]
    for _ in range(40):
        line = acorn_lines.line("not_found", pair, other="Lilly")
        assert "{other}" not in line
        assert acorn_lines.line("not_found", pair).count("{") == 0
    assert any("Lilly" in acorn_lines.line("not_found", pair, other="Lilly") for _ in range(200))


def test_the_panel_never_gives_the_same_line_twice_in_a_row(client, on):
    import html as html_lib

    client.force_login(_owner())
    shown = []
    with mock.patch("core.ai.answer_question") as never:
        for _ in range(6):
            page = client.post(reverse("assistant_ask"), {"question": "Zzyzx qwerty plover?"})
            text = html_lib.unescape(page.content.decode())
            shown.append(next(x for x in acorn_lines.options("off_topic") if x in text))
    never.assert_not_called()
    assert all(a != b for a, b in itertools.pairwise(shown))


def test_plain_help_and_days_of_remembrance_get_plain_cant_answer_lines():
    plain = helpers.HELPERS["plain"]
    for kind in ("not_found", "off_topic"):
        assert acorn_lines.options(kind, plain) == list(acorn_lines.PLAIN_CANT[kind])
        acorn = acorn_lines.options(kind, None, plain=True)
        assert acorn == list(acorn_lines.PLAIN_CANT[kind])
        for line in acorn:
            assert "!" not in line


def test_the_unseen_busy_line_never_writes_the_session():
    session = {}
    acorn_lines.line("busy", None, _Req(None, session))
    assert session == {}
    acorn_lines.line("not_found", None, _Req(None, session))
    assert acorn_lines.LAST_KEY in session


# --- Owner report 2026-12-19: Duncan on duty answered "Duncan is hunting for the tennis ball. It's
# under Duncan." (Lilly's line about Duncan).


@pytest.mark.parametrize(("dog", "away"), [("duncan", "Lilly"), ("lilly", "Duncan")])
def test_every_where_is_line_names_the_dog_who_is_away_never_the_one_answering(dog, away):
    speaker = "Duncan" if dog == "duncan" else "Lilly"
    for line in acorn_daft.LINES["other"][dog]:
        assert away in line and speaker not in line, line
    # Their other lines never call the away dog "me" or talk about the speaker as if away.
    for kind, table in acorn_daft.LINES.items():
        for line in table.get(dog, ()):
            assert f"{speaker} is out" not in line and f"{speaker}?" not in line, (kind, line)


def test_the_page_and_its_answers_always_get_the_same_dog():
    """Two requests that start the day's visit together (the page and a question) used to pick
    a dog each at random, and the last to save its session won."""
    me = _owner(helpers.PAIR)
    seen = set()
    for _ in range(20):
        page, question = _Req(me, {}), _Req(me, {})  # neither sees the other's session yet
        dog = helpers.visit(page).art
        assert helpers.visit(question).art == dog
        seen.add(dog)
    assert len(seen) == 1
    # Asked where the other dog is, the answer always names the one away from the page.
    other = helpers.visit(_Req(me, {})).other
    for _ in range(20):
        assert other in acorn_daft.answer(f"Where is {other}?", _Req(me, {}))


def test_the_dog_still_changes_from_day_to_day_and_login_to_login():
    first, second = _owner(helpers.PAIR), _owner(helpers.PAIR)
    days = [f"2027-01-{d:02d}" for d in range(1, 29)]
    dogs = ("duncan", "lilly")
    assert {helpers._dog_of_the_day(first, d, dogs) for d in days} == set(dogs)
    assert any(
        helpers._dog_of_the_day(first, d, dogs) != helpers._dog_of_the_day(second, d, dogs)
        for d in days
    )


def test_the_dog_answering_speaks_about_itself_in_the_first_person():
    """Owner 2026-12-19: "If I'm asking one of the dogs something, it shouldn't reply about itself
    in the 3rd person." The answering dog's own name appears only in "I'm <name>"."""
    for dog, name in (("duncan", "Duncan"), ("lilly", "Lilly")):
        for kind, table in acorn_daft.LINES.items():
            for line in table.get(dog, ()):
                assert name not in line.replace(f"I'm {name}", ""), (kind, line)
    # The pair's shared lines name only the other dog, through {other}.
    import json
    from pathlib import Path

    art = json.loads(Path(helpers.__file__).with_name("helper_art.json").read_text("utf-8"))
    pair_lines = [*art["away"], art["quiet"]]
    for own in acorn_lines.OWN[helpers.PAIR].values():
        pair_lines += list(own)
    for line in pair_lines:
        assert "Duncan" not in line and "Lilly" not in line, line


def test_a_stored_dog_from_before_never_overrides_the_dog_of_the_day():
    me = _owner(helpers.PAIR)
    today = helpers.visit(_Req(me, {})).art
    other = "lilly" if today == "duncan" else "duncan"
    from django.utils import timezone

    stale = {helpers.SESSION_KEY: {"day": timezone.localdate().isoformat(), "dog": other}}
    assert helpers.visit(_Req(me, stale)).art == today


def test_asking_one_dog_about_the_other_being_good_answers_about_the_other():
    me = _owner(helpers.PAIR)
    v = helpers.visit(_Req(me, {}))
    for _ in range(10):
        line = acorn_daft.answer(f"Is {v.other} a good dog?", _Req(me, {}))
        assert line in acorn_daft.LINES["good_other"][v.art] and v.other in line


def test_a_carried_conversation_is_dropped_when_the_dog_changes(client, on):
    from community import assistant_views

    me = _owner(helpers.PAIR)
    client.force_login(me)
    with mock.patch("core.ai.answer_question") as never:
        client.post(reverse("assistant_ask"), {"question": "Tell me a joke"})
    never.assert_not_called()
    session = client.session
    assert session.get(assistant_views.CARRY_KEY)
    today = helpers.visit(_Req(me, {})).art
    other = "lilly" if today == "duncan" else "duncan"
    with mock.patch("community.helpers._dog_of_the_day", return_value=other):
        page = client.get(reverse("home"))
    assert page.status_code == 200
    assert "unhinged" not in page.content.decode()
    assert not client.session.get(assistant_views.CARRY_KEY)
