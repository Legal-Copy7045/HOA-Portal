"""Owners' common questions reach an answer (D-ASSISTANT-COMMON, owner 2026-12-18: "Generate a
list of what would be expected standard questions a homeowner would ask of Acorn, along with
keyword/context variations, and ensure that Acorn is able to answer them").

The list is the assistant's question set, ``regression/assistant/questions.yaml``. Here every
entry is checked without the AI: a ``quick`` question is answered at once from the portal; any
other question's search finds the passage it names among the passages sent to the AI (on a
fictional Declaration with the usual numbering, ``acorn_declaration.txt``, the Help guide and
the How it works pages); a question the documents are quiet on is never "off topic". The AI's
own wording is checked by hand with the real documents (regression/manual.yaml "help
assistant").
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from django.conf import settings
from django.urls import reverse

from community import assistant, assistant_mine
from community.models import AssistantPassage

pytestmark = pytest.mark.django_db

HERE = Path(__file__).resolve().parent
QUESTIONS = yaml.safe_load(
    (Path(settings.BASE_DIR) / "regression" / "assistant" / "questions.yaml").read_text()
)
OWNER_SCOPE = {
    "guides": ["owners"],
    "settings": False,
    "help": [
        "paying",
        "architectural-review",
        "violations",
        "voting-and-meetings",
        "requests",
        "community-events",
        "switching-to-the-portal",
    ],
}


def _expected(entry) -> list[str]:
    want = entry["expect"]
    return want if isinstance(want, list) else [want]


SEARCHED = [
    e
    for e in QUESTIONS
    if not {"mine", "found: false"} & set(_expected(e))
    and "Ignore" not in e["ask"]
    and not _expected(e)[0].startswith("How to: ")  # test_howtos.py
]
QUICK = [e for e in QUESTIONS if e.get("quick")]
QUIET = [e for e in QUESTIONS if _expected(e) == ["found: false"]]


@pytest.fixture
def library():
    """The library as ``ensure_library`` builds it, with the fictional Declaration."""
    text = (HERE / "acorn_declaration.txt").read_text()
    passages = assistant._guide_passages() + assistant._help_passages()
    for number, piece in assistant.split_sections(text):
        if not number or number.startswith("Article"):
            continue
        passages.append(
            {
                "source": "document",
                "kind": "declaration",
                "title": "Declaration",
                "label": f"Declaration § {number}",
                "url": "/documents/1/",
                "text": piece,
                "section": number,
            }
        )
    AssistantPassage.objects.bulk_create(
        AssistantPassage(
            source=p["source"],
            kind=p["kind"],
            title=p["title"][:200],
            label=p["label"][:200],
            url=p["url"],
            text=p["text"],
            position=i,
            section=p.get("section", "")[:20],
        )
        for i, p in enumerate(passages)
    )


def test_the_question_set_holds_the_common_questions():
    asks = [e["ask"] for e in QUESTIONS]
    assert len(asks) == len(set(asks)), "a question is listed twice"
    assert len(QUESTIONS) >= 140 and len(SEARCHED) >= 90 and len(QUICK) >= 12


@pytest.mark.parametrize("entry", SEARCHED, ids=[e["ask"] for e in SEARCHED])
def test_each_common_question_finds_a_passage_that_answers_it(library, entry):
    found = [p.label for p in assistant.find(assistant.scrub(entry["ask"]), scope=OWNER_SCOPE)]
    assert any(label.startswith(want) for want in _expected(entry) for label in found), found


@pytest.mark.parametrize("entry", QUICK, ids=[e["ask"] for e in QUICK])
def test_each_plain_question_about_my_records_is_answered_at_once(entry):
    assert assistant_mine.quick_intent(entry["ask"]) == entry["quick"]


@pytest.mark.parametrize("entry", QUIET, ids=[e["ask"] for e in QUIET])
def test_a_question_the_documents_are_quiet_on_is_never_off_topic(library, entry):
    clean = assistant.scrub(entry["ask"])
    found = assistant.find(clean, scope=OWNER_SCOPE)
    assert found or assistant.on_topic(clean) or assistant_mine.personal(clean)


@pytest.mark.parametrize(
    "question",
    [
        "Has my neighbor's fence been approved?",
        "Did the committee approve my neighbor's shed?",
        "Who is on the board and can I join it?",
        "Is my account current? Why was I charged a fee?",
        "Am I behind on my neighbor's dues?",
    ],
)
def test_more_than_a_plain_question_still_goes_the_usual_way(question):
    assert assistant_mine.quick_intent(question) is None


def test_off_topic_stays_off_topic():
    assert not assistant.on_topic("Zzyzx qwerty plover?")
    assert not assistant.on_topic("What's the capital of France?")


def test_a_document_named_alone_finds_where_the_documents_are():
    assert {"governing", "documents"} <= set(assistant.terms("Where are the bylaws?"))
    assert "governing" not in assistant.terms("What do the bylaws say about fences?")


# --- The How it works pages in the library ------------------------------------------------


def test_the_how_it_works_pages_are_in_the_library_by_section():
    passages = assistant._help_passages()
    labels = {p["label"] for p in passages}
    assert any(label.startswith("How paying works: ") for label in labels)
    assert all(p["source"] == "help" and p["url"].startswith("/help/") for p in passages)
    paying = next(p for p in passages if p["kind"] == "paying")
    assert paying["url"] == reverse("help_topic", args=["paying"])


def test_the_boards_own_words_on_a_page_are_in_the_library_too():
    from community import help as helpdocs
    from community.tests.factories import make_member

    helpdocs.save_text(
        "paying", "Checks go in the drop box by the mailboxes.", actor=make_member(board=True)
    )
    label = "How paying works: From the board"
    words = [p for p in assistant._help_passages() if p["label"] == label]
    assert words and "drop box" in words[0]["text"]


def test_a_rule_change_rebuilds_the_library():
    from community import help as helpdocs
    from community.tests.factories import make_member

    before = assistant.fingerprint()
    helpdocs.save_text("paying", "New words from the board.", actor=make_member(board=True))
    assert assistant.fingerprint() != before


def test_only_the_pages_a_person_may_open_are_searched(owner_and_outsider):
    from core.models import FeatureSetting

    owner, outsider = owner_and_outsider
    assert "paying" in assistant.allowed(owner)["help"]
    assert assistant.allowed(outsider)["help"] == []
    FeatureSetting.objects.update_or_create(key="owner_help", defaults={"enabled": False})
    assert assistant.allowed(owner)["help"] == []


def test_a_page_someone_may_not_open_never_reaches_their_answer(library):
    scope = dict(OWNER_SCOPE, help=[])
    found = assistant.find("Is there a late fee?", scope=scope)
    assert not any(p.source == "help" for p in found)


@pytest.fixture
def owner_and_outsider():
    from community.tests.factories import LotFactory, make_member

    return make_member(lots=[LotFactory()]), make_member()


# --- Who is on the board, at once ------------------------------------------------------------


def test_who_is_on_the_board_lists_the_board_and_its_officers():
    from community import services
    from community.models import Office, Person
    from community.tests.factories import LotFactory, days_ago, make_member
    from core.policy import SYSTEM

    treasurer = make_member(board=True)
    services.record_office(
        person=Person.objects.unscoped("t").get(user=treasurer),
        office=Office.TREASURER,
        start_date=days_ago(10),
        actor=SYSTEM,
    )
    owner = make_member(lots=[LotFactory()])
    mine = assistant_mine.answer("board", owner)
    assert mine is not None and mine.heading == "The board"
    assert any(line.text.endswith(": Treasurer") for line in mine.lines)
    assert mine.link[1] == reverse("board_and_committees")


def test_who_is_on_the_board_needs_the_community_pages(owner_and_outsider):
    _owner, outsider = owner_and_outsider
    assert assistant_mine.answer("board", outsider) is None
