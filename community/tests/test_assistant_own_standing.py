"""The helper never says as a fact that the asker's own request was approved or turned down
(D-ACORN-OWN-STANDING). The AI service is faked: no network. Fictional data only."""

from unittest import mock

import pytest

from community import assistant
from community.tests.test_assistant import ai_key, board, on, owner  # noqa: F401


@pytest.mark.django_db
@pytest.mark.parametrize(
    "summary",
    [
        "Your plans are approved in writing by the Architectural Review Committee.",
        "Your structure is approved by the Architectural Review Committee.",
        "The Architectural Review Committee approved your plans in writing.",
        "Yes, your plans are approved in writing by the Architectural Review Committee.",
    ],
)
def test_a_summary_saying_the_askers_plans_are_approved_is_not_shown(on, owner, summary):  # noqa: F811
    def fake(q, passages, pages, **_kw):
        plans = next(p["id"] for p in passages if p["label"].endswith("6.1"))
        return {
            "found": True,
            "summary": summary,
            "passages": [plans],
            "next_step": "arc",
            "intent": "none",
            "related": "none",
        }

    with mock.patch("core.ai.answer_question", side_effect=fake):
        answer = assistant.ask("Did the committee approve the plans for my shed?", actor=owner)
    assert "approved" not in f"{answer.lead} {answer.summary}".lower()
    assert answer.quotes  # the document's own words still stand


@pytest.mark.parametrize(
    ("text", "states"),
    [
        ("Your request has already been approved.", True),
        ("The board denied your appeal. You can send it again.", True),
        ("Your plans are approved and you must start within six months.", True),
        ("You\u2019ve been approved.", True),
        ("Your request was not approved.", True),
        ("After review, your plans are approved.", True),
        ("Once reviewed, the committee approved your plans.", True),
        ("The committee has approved the plans you sent.", True),
        ("The committee approved the plans for your shed.", True),
        ("After your plans are approved, you have six months to start.", False),
        ("The committee must have approved the plans you sent before work starts.", False),
        ("You may not start until your plans are approved in writing.", False),
        ("Your plans must be approved in writing.", False),
        ("Your plans have to be approved in writing.", False),
        ("Your plans have been approved in writing.", True),
        ("You can build once your plans are approved.", False),
        ("Your plans are approved only if two reviewers agree.", False),
        ("If your request is denied, you can appeal.", False),
        ("You must use a color that is approved by the board.", False),
        ("Colors are approved by the committee.", False),
    ],
)
def test_only_a_statement_about_the_askers_own_matter_counts(text, states):
    assert assistant._states_own_standing(text) is states
