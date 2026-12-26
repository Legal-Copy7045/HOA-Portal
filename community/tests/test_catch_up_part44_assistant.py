"""Catch-up part 44 (#711): the helper's own sentence, scans, private numbers and failed tries."""

from types import SimpleNamespace
from unittest import mock

import pytest

from community import assistant, scantext
from community.models import AssistantQuestion, AssistantUse
from community.tests.test_assistant import (  # noqa: F401  (fixtures)
    _ask,
    ai_key,
    board,
    on,
    owner,
)
from core import ai

NOTHING = {"found": False, "summary": "", "passages": [], "next_step": "none", "intent": "none"}
RULE = [
    SimpleNamespace(
        text="A late fee of $1,200.00 is charged after 15 days. Fences shall not be taller than "
        "16 feet. No shed may be built without the approval of the board. Pets are welcome. "
        "Owners may keep a garden, but no garden may face the street."
    )
]


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        ("The late fee is $1,200 after 15 days.", True),
        ("The late fee is $1200 after 15 days.", True),
        ("The late fee is $200 after 15 days.", False),
        ("The late fee is $1,200 after 5 days.", False),
        ("Fences may be taller than 16 feet.", False),
        ("Fences can be up to 16 feet.", True),
        ("Fences may not be taller than 16 feet.", True),
        ("A shed may be built with the approval of the board.", True),
        ("A shed may be built.", False),
        ("Pets are allowed and welcome.", True),
        ("You may keep a garden.", True),
        ("A garden may face the street.", False),
        ("A garden with a fence may face the street.", False),
        ("A garden under a tree may face the street.", False),
    ],
)
def test_a_summary_never_says_more_than_the_rule(said, kept):
    assert assistant.supported(said, RULE) is kept


@pytest.mark.parametrize(
    ("rule", "said", "kept"),
    [
        (
            "No fence may be built without approval of the committee.",
            "You can build a fence without approval.",
            False,
        ),
        (
            "Rentals of less than 30 days are not allowed.",
            "Rentals of less than 30 days are allowed.",
            False,
        ),
        (
            "Signs are not allowed unless they are less than 2 feet wide.",
            "Signs less than 2 feet wide are allowed.",
            True,
        ),
        (
            "Approval is not required to plant a tree.",
            "You can plant a tree without approval.",
            True,
        ),
        (
            "No fence may be built without approval of the committee.",
            "You can build a fence only with approval of the committee.",
            True,
        ),
        (
            "Rentals of less than 30 days are not allowed unless the board approves.",
            "Rentals of less than 30 days are allowed.",
            False,
        ),
        (
            "Chickens may not be kept on any lot.",
            "Chickens may be kept on a lot if they stay on the lot.",
            False,
        ),
        (
            "No permission is needed to plant a tree.",
            "You can plant a tree without permission.",
            True,
        ),
        (
            "Planting a tree needs no approval.",
            "Planting a tree is allowed without approval.",
            True,
        ),
        (
            "Even with board approval, sheds may not exceed 1,000 square feet.",
            "Sheds may exceed 1000 square feet with board approval.",
            False,
        ),
        (
            "Chickens may not be kept on any lot.",
            "Chickens may be kept on a lot with board approval.",
            False,
        ),
        (
            "Chickens may not be kept on any lot. Fences require board approval.",
            "Chickens may be kept on a lot with board approval.",
            False,
        ),
        (
            "The board will not approve chickens on any lot.",
            "Chickens may be kept on a lot with board approval.",
            False,
        ),
        (
            "Regardless of size no shed may be built without board approval.",
            "A shed may be built with board approval.",
            True,
        ),
        (
            "Sheds are not allowed. The board may approve a shed for tools.",
            "A shed for tools is allowed if the board approves.",
            True,
        ),
        (
            "Dogs are not allowed unless on leashes.",
            "Dogs are allowed only on leashes.",
            True,
        ),
        ("Section 4.2.1 Fences must be wood.", "Section 4.2.1 says fences must be wood.", True),
        ("Section 4.2.1 Fences must be wood.", "Section 4.2.2 says fences must be wood.", False),
    ],
    ids=[
        "without",
        "less-than",
        "unless",
        "not-needed",
        "only-with",
        "exception-dropped",
        "if-against-a-ban",
        "no-permission-needed",
        "needs-no-approval",
        "even-with-approval",
        "approval-nobody-gives",
        "approval-of-something-else",
        "approval-refused",
        "regardless-of-size",
        "approval-in-the-next-sentence",
        "only-on-leashes",
        "section",
        "other-section",
    ],
)
def test_a_limit_or_a_section_number_is_compared_with_the_rule(rule, said, kept):
    passage = SimpleNamespace(text=rule)
    assert assistant.supported(said, [passage]) is kept


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("typed", "gone", "stays"),
    [
        ("My SSN is 123-45-6789, can I pay by card?", "123-45-6789", "pay by card"),
        ("My number is 123 45 6789, can I pay by card?", "6789", "pay by card"),
        ("The company is 12-3456789, can it own a home?", "3456789", "own a home"),
        ("Can the board fine Dr. Okafor for his fence?", "Okafor", "for his fence"),
        ("It is about the Dr. Can I build a fence?", "zzz", "Can I build a fence"),
    ],
)
def test_private_numbers_and_a_name_after_a_title_stay_out(on, owner, typed, gone, stays):  # noqa: F811
    _answer, sent = _ask(typed, owner, answer=dict(NOTHING))
    kept = AssistantQuestion.objects.get().text
    for text in (sent["question"], kept):
        assert gone not in text and stays in text


@pytest.mark.django_db
def test_the_quote_stands_alone_when_the_sentence_allows_what_it_forbids(on, owner):  # noqa: F811
    wrong = "A fence may be nearer the street than the front wall and taller than five feet."
    answer, _sent = _ask("How tall can my fence be?", owner, summary=wrong)
    assert answer.outcome == "answered" and answer.quotes
    assert answer.summary == assistant.DOCUMENT_SAYS


@pytest.mark.django_db
def test_only_the_first_failed_tries_of_a_day_are_free(on, owner):  # noqa: F811
    with (
        mock.patch.object(assistant, "FAILED_KEPT", 2),
        mock.patch("core.ai.answer_question", side_effect=ai.AIError("cut off")),
    ):
        for _ in range(2):
            assert assistant.ask("How tall can a fence be?", actor=owner).outcome == "failed"
        assert not AssistantUse.objects.filter(user=owner).exists()
        for _ in range(3):
            assistant.ask("How tall can a fence be?", actor=owner)
    assert AssistantUse.objects.get(user=owner).count == 3


@pytest.mark.django_db
@pytest.mark.parametrize("once", [False, True])
def test_a_quote_from_a_scan_nobody_compared_says_so(on, owner, once):  # noqa: F811
    from django.template.loader import render_to_string

    with mock.patch.object(assistant, "_read_once", return_value=once):
        answer, _sent = _ask("How tall can my fence be?", owner)
    assert answer.quotes and all(q.read_once is once for q in answer.quotes)
    html = render_to_string("community/assistant/documents.html", {"answer": answer})
    assert ("Read from a scan" in html) is once


@pytest.mark.parametrize(
    ("said", "marked"), [("Fences: five (5) feet.", True), ("Sheds need approval.", False)]
)
def test_only_a_page_read_once_marks_its_words(said, marked):
    pages = mock.Mock()
    pages.filter.return_value.exclude.return_value = [
        SimpleNamespace(tesseract="Page 4\nFences:  five (5)\nfeet. Pets are welcome.")
    ]
    reading = SimpleNamespace(readers="both", page_rows=pages)
    assert scantext.read_once(reading, said) is marked
