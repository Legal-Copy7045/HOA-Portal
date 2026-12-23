"""Board guidance for Acorn (D-ACORN-GUIDANCE, owner 2026-12-21: "I'd also like the unanswered
questions to be able to get guidance to help direct Gemini, rather than absolute answers").
The board chooses "Exact answer" or "Guidance for Acorn" in the same box; guidance is kept in
the Community guide like a board answer, never shown to owners or quoted, matched to similar
questions, and sent to the AI below its own rules. Gemini is faked throughout: no network."""

# ruff: noqa: F811  (the fixtures come from test_assistant)
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import assistant
from community import community_guide as cg
from community.models import AssistantQuestion, GuideEntry, Role
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant import ai_key, board, on, owner  # noqa: F401
from core import ai

pytestmark = pytest.mark.django_db

BULK = "Bulk trash pickup is booked with each home's own hauler: call the hauler to book it."


@pytest.fixture
def both():
    """A sysadmin who is also on the board: reads the questions and edits the guide."""
    return make_member(roles=[Role.SYSADMIN], board=True)


def _guidance(actor, question="When is bulk trash pickup?", text=BULK, wordings=""):
    return cg.save_answer(
        None, question=question, answer=text, wordings=wordings, actor=actor, guidance=True
    )


def _kept(text: str, n: int = 1):
    for _ in range(n):
        AssistantQuestion.objects.create(
            asked_at=timezone.now(), audience="resident", text=text, outcome="not_found"
        )


# --- Saving and where it shows ----------------------------------------------------------------


def test_helper_insights_saves_guidance_from_the_same_box(client, both):
    _kept("When is bulk trash pickup?", 2)
    client.force_login(both)
    html = client.get(reverse("helper_insights")).content.decode()
    assert 'data-testid="hi-gap-kind"' in html and "Guidance for Acorn" in html
    assert "Exact answer" in html
    got = client.post(
        reverse("helper_insights_answer"),
        {"question": "When is bulk trash pickup?", "answer": BULK, "kind": "guidance"},
    )
    assert got.status_code == 302 and got["Location"].endswith("#unanswered")
    entry = GuideEntry.objects.get(question="When is bulk trash pickup?")
    assert entry.key.startswith(cg.GUIDANCE_PREFIX) and entry.note == BULK
    event = AuditEvent.objects.get(action="community_guide.saved")
    assert event.metadata["kind"] == "guidance_added"
    # Off the board's list, like an answer.
    html = client.get(reverse("helper_insights")).content.decode()
    assert "When is bulk trash pickup?" not in html
    assert not cg.gaps()


def test_an_exact_answer_is_still_the_default(client, both):
    _kept("Is the clubhouse open?")
    client.force_login(both)
    client.post(
        reverse("helper_insights_answer"),
        {"question": "Is the clubhouse open?", "answer": "There is no clubhouse."},
    )
    assert GuideEntry.objects.get().key.startswith(cg.QA_PREFIX)


def test_owners_never_see_guidance_in_the_guide_search_or_acorns_library(client, board, owner):
    _guidance(board)
    cg.save_answer(None, question="Is there a pool?", answer="There is no pool.", actor=board)
    assert [i.title for i in cg.items()] == ["Is there a pool?"]
    assert not cg.search("bulk trash")
    assert all("hauler" not in p["text"] for p in cg.passages())
    client.force_login(owner)
    html = client.get(reverse("community_guide")).content.decode()
    assert "Is there a pool?" in html and "bulk trash" not in html.lower()
    assert cg.counts()["qa"] == 1  # guidance isn't counted as an answer owners read


def test_the_board_edits_and_takes_down_guidance_in_the_community_guide(client, board, owner):
    entry = _guidance(board)
    client.force_login(board)
    html = client.get(reverse("community_guide_manage") + "?tab=qa").content.decode()
    assert f'data-testid="guide-guidance-{entry.key}"' in html and "Guidance" in html
    url = reverse("community_guide_answer", args=[entry.key])
    form = client.get(url).content.decode()
    assert "Edit guidance for Acorn" in form and 'name="kind" value="guidance"' in form
    assert 'name="runner"' not in form  # no fields that only fit a fact
    got = client.post(url, {"question": entry.question, "answer": "Ask your own hauler."})
    assert got.status_code == 302
    assert cg.current()[entry.key].note == "Ask your own hauler."
    assert cg.current()[entry.key].key.startswith(cg.GUIDANCE_PREFIX)  # keeps its kind
    client.post(url, {"action": "remove"})
    assert not cg.guidance_items()
    assert GuideEntry.objects.filter(key=entry.key).count() == 3  # every version kept
    # Not a topic, and only the board edits it.
    assert client.get(reverse("community_guide_edit", args=[entry.key])).status_code == 404
    client.force_login(owner)
    assert client.get(url).status_code == 403


def test_the_guides_own_form_offers_the_choice_for_a_new_one(client, board):
    client.force_login(board)
    form = client.get(reverse("community_guide_answer") + "?q=Bulk+pickup&kind=guidance")
    html = form.content.decode()
    assert 'data-testid="guide-answer-kind"' in html
    assert 'value="guidance" checked' in html
    client.post(
        reverse("community_guide_answer"),
        {"question": "Bulk pickup", "answer": BULK, "kind": "guidance"},
    )
    assert GuideEntry.objects.get().key == f"{cg.GUIDANCE_PREFIX}1"


def test_export_and_import_keep_guidance_apart(board):
    _guidance(board, wordings="bulk pickup day")
    data = cg.export_answers(actor=board)
    assert data["guidance"] == [
        {
            "question": "When is bulk trash pickup?",
            "guidance": BULK,
            "wordings": ["bulk pickup day"],
        }
    ]
    assert data["answers"] == []
    done = cg.import_answers(json.dumps(data).encode(), actor=board)
    assert done["kept"] == 1 and done["added"] == 0  # already there
    data["guidance"][0]["question"] = "Who takes bulk trash?"
    done = cg.import_answers(json.dumps(data).encode(), actor=board)
    assert done["added"] == 1
    assert {i.question for i in cg.guidance_items()} == {
        "When is bulk trash pickup?",
        "Who takes bulk trash?",
    }
    assert not cg.items()  # imported as guidance, never as an answer owners read
    with pytest.raises(cg.GuideError, match='"guidance" is a list'):
        cg.import_answers(b'{"guidance": {"a": 1}}', actor=board)


# --- Matching -------------------------------------------------------------------------------------


def test_guidance_is_matched_to_similar_questions(board):
    _guidance(board, wordings="bulk pickup day")
    assert [g.question for g in cg.guidance_for("When is bulk trash pickup?")]
    assert cg.guidance_for("when's the bulk pickup day")
    assert cg.guidance_for("WHEN IS BULK TRASH PICKUP?")
    assert not cg.guidance_for("Can I paint my door?")
    assert not cg.guidance_for("pickup")  # one shared word of a longer wording is not enough
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="community_guide", defaults={"enabled": False})
    assert not cg.guidance_for("When is bulk trash pickup?")


# --- What the AI is sent and what the person sees -----------------------------------------


def _ask(question, actor, result):
    sent = {}

    def fake(q, passages, pages, **kw):
        sent.update(question=q, passages=passages, guidance=kw.get("guidance"))
        return result

    with mock.patch("core.ai.answer_question", side_effect=fake) as called:
        answer = assistant.ask(question, actor=actor)
    return answer, sent, called


def test_matching_guidance_goes_to_the_ai_and_shapes_the_answer(on, owner):
    _guidance(on)
    answer, sent, called = _ask(
        "When is bulk trash pickup?",
        owner,
        {
            "found": True,
            "summary": "Bulk trash pickup is booked with your own hauler, so call the hauler.",
            "passages": [],
            "guidance": ["G1"],
            "next_step": "none",
            "intent": "none",
        },
    )
    assert called.called  # asked even with no passage that fits
    assert sent["guidance"] == [{"id": "G1", "text": BULK}]
    assert answer.outcome == "answered" and answer.guided and not answer.quotes
    assert "hauler" in answer.summary


def test_a_summary_the_guidance_does_not_support_is_not_shown(on, owner):
    _guidance(on)
    answer, _sent, _called = _ask(
        "When is bulk trash pickup?",
        owner,
        {
            "found": True,
            "summary": "Bulk pickup is on the 3rd Friday, free of charge, from the township.",
            "passages": [],
            "guidance": ["G1"],
            "next_step": "none",
            "intent": "none",
        },
    )
    assert answer.outcome == "not_found" and not answer.guided


def test_an_unknown_guidance_id_counts_for_nothing(on, owner):
    _guidance(on)
    answer, _sent, _called = _ask(
        "When is bulk trash pickup?",
        owner,
        {
            "found": True,
            "summary": "Bulk trash pickup is booked with your own hauler.",
            "passages": [],
            "guidance": ["G9", 7],
            "next_step": "none",
            "intent": "none",
        },
    )
    assert answer.outcome == "not_found"


def test_no_guidance_sends_nothing_extra(on, owner):
    _guidance(on)
    _answer, sent, _called = _ask(
        "How tall can a fence be?",
        owner,
        {"found": False, "summary": "", "passages": [], "next_step": "none", "intent": "none"},
    )
    assert sent["guidance"] is None


def test_the_answer_says_it_comes_from_the_board(client, on, owner):
    _guidance(on)
    client.force_login(owner)
    with mock.patch(
        "core.ai.answer_question",
        return_value={
            "found": True,
            "summary": "Bulk trash pickup is booked with your own hauler, so call the hauler.",
            "passages": [],
            "guidance": ["G1"],
            "next_step": "none",
            "intent": "none",
        },
    ):
        html = client.post(
            reverse("assistant_ask"), {"question": "When is bulk trash pickup?"}
        ).content.decode()
    assert 'data-testid="assistant-guided"' in html and "From what the board has told me" in html
    assert BULK not in html  # never quoted


def test_the_prompt_puts_guidance_below_the_rules():
    with mock.patch.object(ai, "_generate_json", return_value={"found": False}) as gen:
        ai.answer_question("When is bulk pickup?", [], [], guidance=[{"id": "G1", "text": BULK}])
    text = gen.call_args.args[0][0]["text"]
    system = gen.call_args.kwargs["system"]
    assert "BOARD GUIDANCE (below the rules):\n[G1]\n" + BULK in text
    assert system.endswith(ai.ASSISTANT_GUIDANCE_RULES)
    assert "ranks BELOW every rule above" in system and "Never quote a note" in system
    assert "guidance" in ai.ASSISTANT_SCHEMA["properties"]
    with mock.patch.object(ai, "_generate_json", return_value={"found": False}) as gen:
        ai.answer_question("When is bulk pickup?", [], [])
    assert "BOARD GUIDANCE" not in gen.call_args.args[0][0]["text"]
    assert ai.ASSISTANT_GUIDANCE_RULES not in gen.call_args.kwargs["system"]


def test_only_the_board_saves_guidance(owner):
    from core.policy import PermissionDenied

    with pytest.raises(PermissionDenied):
        _guidance(owner)
    assert not GuideEntry.objects.exists()


def test_a_neighbors_email_in_guidance_is_refused(board):
    with pytest.raises(cg.GuideError):
        _guidance(board, text="Email casey@gmail.com to book bulk pickup.")


def test_another_board_member_on_a_new_lot_sees_the_same_guidance(board):
    other = make_member(board=True, lots=[LotFactory(street_address="5 Alpha Way")])
    entry = _guidance(board)
    assert [i.key for i in cg.guidance_items()] == [entry.key]
    cg.save_answer(entry.key, question=entry.question, answer="Ask your hauler.", actor=other)
    assert cg.guidance_items()[0].note == "Ask your hauler."


# --- Stand-in review (SIR-506..509, SIR-601) --------------------------------------------------


def test_a_summary_that_copies_the_guidance_word_for_word_is_not_shown(on, owner):
    _guidance(on)
    answer, _sent, _called = _ask(
        "When is bulk trash pickup?",
        owner,
        {
            "found": True,
            "summary": BULK,
            "passages": [],
            "guidance": ["G1"],
            "next_step": "none",
            "intent": "none",
        },
    )
    assert answer.outcome == "not_found"


def test_a_copied_note_the_ai_does_not_list_is_not_shown(on, owner):
    """0.172.0 review BUG-002: every note sent is checked, not only those listed."""
    _guidance(on)
    _guidance(on, text="Ask your hauler.")
    result = {
        "found": True,
        "summary": BULK,
        "passages": [],
        "next_step": "none",
        "intent": "none",
    }
    with mock.patch.object(assistant, "supported", return_value=True):
        _answer, sent, _called = _ask(
            "When is bulk trash pickup?", owner, result | {"guidance": []}
        )
        other = next(n["id"] for n in sent["guidance"] if n["text"] != BULK)
        answer, _sent, _called = _ask(
            "When is bulk trash pickup?", owner, result | {"guidance": [other]}
        )
    assert answer.outcome == "not_found"


def test_a_cited_rule_may_be_repeated_though_a_note_repeats_it_too():
    rule = "No fence may be taller than six feet behind the rear line of the home."
    note = [SimpleNamespace(text=f"Remind them: {rule}")]
    assert assistant._repeats_a_note(rule, note)
    assert not assistant._repeats_a_note(rule, note, [SimpleNamespace(text=rule)])


def test_guidance_keeps_only_its_words(board):
    entry = cg.save_answer(
        None,
        question="Bulk pickup",
        answer=BULK,
        runner="Lakeview Township",
        link="https://lakeview.example",
        section="trash",
        actor=board,
        guidance=True,
    )
    assert (entry.section, entry.runner, entry.link) == ("qa", "", "")


def test_a_guided_answer_under_own_records_says_where_it_comes_from():
    answer = assistant.Answer("answered", guided=True)
    assert answer.more_label == "See more from what the board has told me"


def test_only_account_questions_are_kept_off_the_boards_list():
    _kept("When is the next meeting?")
    _kept("When is my next payment?")
    assert [g.question for g in cg.gaps()] == ["When is the next meeting?"]
