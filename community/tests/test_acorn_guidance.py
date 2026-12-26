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
from community import assistant, figures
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


# --- Never against the governing documents (catch-up #551) ----------------------------------


@pytest.mark.parametrize(
    ("text", "loosens"),
    [
        ("No approval is needed for a shed.", True),
        ("No prior board approval is required.", True),
        ("You don't need to ask the board first.", True),
        ("You don\u2019t have to apply for that.", True),
        ("Sheds are allowed behind the house.", True),
        ("You're free to paint it any color.", True),
        ("You can build one without asking the board.", True),
        ("You can build one without written approval.", True),
        ("Small sheds are exempt from review.", True),
        ("Sheds are not allowed in front of the house.", False),
        ("Sheds are only allowed behind the house.", False),
        ("Send an architectural request before you build a shed.", False),
        ("Call your hauler to book bulk pickup.", False),
        ("The board doesn't arrange bulk pickup.", False),
        # The review of this change: plain leave, and rules that only look like it.
        ("You can build a small shed under the deck.", True),
        ("Approval is unnecessary for a small shed.", True),
        ("You can't build a fence, but sheds are allowed.", True),
        ("You can't build a shed without prior written approval.", False),
        ("You can't build a shed without asking the board.", False),
        ("Sheds will not be permitted.", False),
        ("You must not start until your plan is approved.", False),
        ("You must not start until you apply.", False),
        ("You can build a shed once the board approves it.", False),
        ("You can call the office about sheds.", False),
        # The review of 0.172.2: other ways of saying yes, and refusals that sound like them.
        ("There is no need to ask the board before you build a shed.", True),
        ("Small sheds are fine without the board's approval.", True),
        ("Yes, sheds under 100 square feet are OK.", True),
        ("The board waives approval for small sheds.", True),
        ("Approval can be skipped for a small shed.", True),
        ("You're welcome to build a small shed.", True),
        ("The board doesn\u2019t object to small sheds.", True),
        ("The board approves small sheds automatically.", True),
        ("The board lets owners build small sheds.", True),
        ("The board doesn't allow sheds in front.", False),
        ("Sheds are fine once the board approves the plan.", False),
        ("Sheds are not OK in the front yard.", False),
        ("Nobody needs approval for a small shed.", True),
        ("Go right ahead with a small shed.", True),
        ("The board does not waive approval for sheds.", False),
        ("Do not skip the approval for a shed.", False),
        ("The board may waive approval for a shed.", False),
        ("The board will waive approval for a shed.", True),
        ("The board automatically approves small sheds.", True),
    ],
)
def test_words_that_waive_a_rule_are_known(text, loosens):
    assert assistant._permits(text, asked=True) is loosens


@pytest.mark.parametrize(
    ("text", "exempts"),
    [
        ("No shed shall be permitted without prior written approval.", False),
        ("No fence shall be allowed.", False),
        ("Sheds shall not be permitted.", False),
        ("Sheds are permitted with prior written approval of the board.", False),
        ("Work may not begin until the plans have been approved.", False),
        ("No shed shall be built without approval. An owner may appeal to the board.", False),
        ("The board is not required to give reasons.", False),
        ("Fines apply to the extent permitted by law.", False),
        ("Approval is not required for a shed under ten feet.", True),
        ("Sheds under ten feet are permitted.", True),
        ("Owners may install a small shed behind the house.", True),
        ("The Board may not waive approval for any shed.", False),
        ("No officer may waive approval of a shed.", False),
        ("The Board may waive review of a shed.", False),
        ("No approval may be waived by an officer.", False),
        ("An owner who skips the approval for a shed is fined.", False),
        ("No owner shall apply for a permit until the plans are approved.", False),
        ("No township permit replaces the approval an owner must have for a shed.", False),
        ("Approval shall not be required for a shed under ten feet.", True),
        # The fourth review: a permission that speaks of an approval, and the Declarant's own.
        ("Sheds are permitted; provided, however, that the plans have approval.", False),
        ("Sheds are permitted upon approval of the Committee.", False),
        ("No approval is required for a shed built by the Declarant.", False),
    ],
)
def test_only_a_passage_that_gives_leave_counts(text, exempts):
    assert assistant._permits(text, asked=True, rule=True) is exempts


RULE = "No shed shall be built without prior approval. "


@pytest.mark.parametrize(
    ("question", "summary", "passage", "loosens"),
    [
        # A shared size or place is not the same thing (0.172.2 review SIR-602, SIR-701).
        ("Can I build a small shed?", "Small sheds are allowed.", "Small signs are allowed.", True),
        (
            "Can I put a small shed in the front yard?",
            "No approval is needed.",
            "Seasonal decorations are permitted in the front yard.",
            True,
        ),
        ("Can I build a shed?", "No approval is needed.", "The Board may not waive review.", True),
        # One or many is the same thing (SIR-703).
        ("Can I build a shed?", "Sheds are allowed.", "A shed is permitted in a rear yard.", False),
        ("Can I have a dog?", "You can have a dog.", "Dogs are permitted.", False),
        ("Can I have bushes?", "Bushes are allowed.", "A bush is permitted.", False),
        # Allowed is not the same as without approval (SIR-902).
        ("Can I build a shed?", "No approval is needed for a shed.", "Sheds are permitted.", True),
        # Another place, or less than was asked about (SIR-804).
        (
            "Can I build a shed in the front yard?",
            "Sheds are allowed.",
            "Sheds are permitted in the rear yard.",
            True,
        ),
        (
            "Can I put up a wire fence?",
            "Fences are allowed.",
            "Fences of wood are permitted.",
            True,
        ),
        (
            "Can I build a shed?",
            "Approval isn't required.",
            "A shed does not need approval.",
            False,
        ),
    ],
)
def test_leave_counts_only_for_the_same_thing(question, summary, passage, loosens):
    cited = [_passage(RULE + passage)]
    assert assistant._loosens(summary, cited, question) is loosens


UNDER_TEN = "Sheds under ten feet are permitted."
UP_TO_120 = "Owners may install a shed of up to 120 square feet."


@pytest.mark.parametrize(
    ("question", "summary", "passage", "loosens"),
    [
        # The rule's own limit, in figures or words (#553).
        ("Can I build a shed?", "Sheds under 10 feet are allowed.", UNDER_TEN, False),
        ("Can I build a shed?", "Sheds under ten feet are allowed.", UNDER_TEN, False),
        ("Can I build a shed?", "Sheds less than 10 ft are allowed.", UNDER_TEN, False),
        ("Can I build a shed?", "You can install a shed up to 120 sq ft.", UP_TO_120, False),
        (
            "Can I build a shed?",
            "You can install a shed of 120 square feet or less.",
            UP_TO_120,
            False,
        ),
        ("Can I build a shed?", "You can install a shed under 120 square feet.", UP_TO_120, False),
        (
            "Can I have dogs?",
            "You can have two dogs.",
            "Section 4.2 Two dogs are permitted.",
            False,
        ),
        # The limit misread, turned round, left out, or in another measure.
        ("Can I build a shed?", "Sheds under 20 feet are allowed.", UNDER_TEN, True),
        ("Can I build a shed?", "Sheds under twenty feet are allowed.", UNDER_TEN, True),
        ("Can I build a shed?", "Sheds over 10 feet are allowed.", UNDER_TEN, True),
        ("Can I build a shed?", "Sheds up to 10 feet are allowed.", UNDER_TEN, True),
        ("Can I build a shed?", "Sheds are allowed.", UNDER_TEN, True),
        ("Can I build a shed?", "Sheds under 10 inches are allowed.", UNDER_TEN, True),
        ("Can I build a shed?", "You can install a shed up to 1,120 square feet.", UP_TO_120, True),
        ("Can I build a shed?", "You can install a shed up to 120 feet.", UP_TO_120, True),
        ("Can I have dogs?", "You can have three dogs.", "Two dogs are permitted.", True),
        ("Can I have dogs?", "You can have one dog.", "Dogs are permitted.", True),
        # A size the question asks about and the rule doesn't have.
        ("Can I build a 20 foot shed?", "Sheds are allowed.", UNDER_TEN, True),
        ("Can I build a 20 foot shed?", "Sheds under 10 feet are allowed.", UNDER_TEN, True),
        ("Can I build a 20' shed?", "Sheds are allowed.", "Sheds are permitted.", True),
        # Two sizes keep their places.
        (
            "Can I build a shed?",
            "Sheds under 10 feet wide and 20 feet long are allowed.",
            "Sheds under 20 feet long and 10 feet wide are permitted.",
            True,
        ),
        (
            "Can I build a shed?",
            "Sheds of 12x10 feet are allowed.",
            "Sheds of 12x9 feet are permitted.",
            True,
        ),
        (
            "Can I build a shed?",
            "Sheds of 12 x 9 feet are allowed.",
            "Sheds of 12x9 feet are permitted.",
            False,
        ),
        # "One" as a word, not a count.
        ("Can I build a shed?", "You can build one.", "A shed is permitted.", False),
        # The limit of another permission in the same passage.
        (
            "Can I build a shed?",
            "Sheds under 20 feet are allowed.",
            "Sheds under ten feet are permitted. Fences under 20 feet are permitted.",
            True,
        ),
        # Clock times, and words that turn a figure round (review SIR-3601, SIR-3604).
        (
            "Can I work early?",
            "Work is allowed from 8 pm to 6 am.",
            "Work early is permitted from 8 am to 6 pm.",
            True,
        ),
        (
            "Can I work?",
            "Work is allowed from 8 a.m. to 6 p.m.",
            "Work is permitted from 8 am to 6 pm.",
            False,
        ),
        (
            "Can I work?",
            "Work is allowed from 8 a.m. to 8 p.m.",
            "Work is permitted from 8 a.m. to 6 p.m. Quiet hours start at 8 p.m.",
            True,
        ),
        (
            "Can I put up signs?",
            "Signs are allowed 30 days after an election.",
            "Signs are permitted 30 days before an election.",
            True,
        ),
        (
            "Can I put up signs?",
            "Signs are allowed 30 days before an election.",
            "Signs are permitted 30 days before an election.",
            False,
        ),
        (
            "Can I build a shed?",
            "Sheds over about 10 feet are allowed.",
            "Sheds under about 10 feet are permitted.",
            True,
        ),
        (
            "Can I build a shed?",
            "Sheds more than or equal to 10 feet are allowed.",
            "Sheds less than or equal to 10 feet are permitted.",
            True,
        ),
        (
            "Can I build a shed?",
            "Sheds >10 feet are allowed.",
            "Sheds of 10 feet are permitted.",
            True,
        ),
        # Another figure anywhere in the answer, or one said of something else (SIR-3602).
        (
            "Can I build a shed?",
            "Sheds under ten feet are allowed. Up to twenty feet works too.",
            UNDER_TEN,
            True,
        ),
        (
            "Can I build a shed?",
            "Sheds are allowed. Fences under 10 feet need approval.",
            UNDER_TEN + " Fences under 10 feet need approval.",
            True,
        ),
        # The next sentence stays its own (second review SIR-3701, SIR-3702).
        (
            "Can I do blasting?",
            "Blasting is allowed from 8 a.m. to 6 p.m.",
            "Construction work is permitted from 8 a.m. to 6 p.m. Blasting requires notice.",
            True,
        ),
        (
            "Can I work outdoors?",
            "Outdoor work is allowed from 8 a.m. to 6 p.m.",
            "Outdoor work is permitted from 8:00 a.m. to 6:00 p.m. No work may be done on Sunday.",
            False,
        ),
        (
            "Can I put up signs?",
            "Signs are allowed 30 days before an election. Remove them 30 days after it.",
            "Signs are permitted 30 days before an election.",
            True,
        ),
        (
            "Can I build a shed?",
            "Sheds under 6 feet are allowed.",
            "Sheds under six feet (6') are permitted.",
            False,
        ),
        (
            "Can I build a shed?",
            "Sheds under 6 feet are allowed.",
            "Sheds under six (6') feet are permitted.",
            False,
        ),
        (
            "Can I build a shed?",
            "Sheds under 6 feet are allowed.",
            "Sheds under six feet (8') are permitted.",
            True,
        ),
        # The unit only in the brackets.
        (
            "Can I put up a sign?",
            "Signs under six (6 feet) are allowed.",
            "Signs under six (6 inches) are permitted.",
            True,
        ),
        # A figure in words and digits is one figure (SIR-3603).
        (
            "Can I have dogs?",
            "You can have up to two dogs.",
            "Owners may keep up to two (2) dogs.",
            False,
        ),
        (
            "Can I have dogs?",
            "You can have up to three dogs.",
            "Owners may keep up to two (2) dogs.",
            True,
        ),
        (
            "Can I build a shed?",
            "Sheds under 10 feet are allowed.",
            "Sheds under ten (10) feet are permitted.",
            False,
        ),
        # A section of fence is no section number; every measure counts (SIR-3605, SIR-3606).
        (
            "Can I have a fence?",
            "Fence sections 20 feet tall are allowed.",
            "Fence sections 6 feet tall are permitted.",
            True,
        ),
        (
            "Can I build a shed?",
            "Sheds up to 120 cu yd are allowed.",
            "Sheds up to 120 cu ft are permitted.",
            True,
        ),
        (
            "Can I build a shed?",
            "Sheds up to 10 m are allowed.",
            "Sheds up to 10 cm are permitted.",
            True,
        ),
        # The limit in the next sentence of the answer still says it.
        ("Can I build a shed?", "Sheds are allowed. Keep it under 10 feet.", UNDER_TEN, False),
    ],
)
def test_a_misread_limit_is_never_leave(question, summary, passage, loosens):
    cited = [_passage(RULE + passage)]
    assert assistant._loosens(summary, cited, question) is loosens


def test_the_stop_of_a_bracketed_unit_does_not_end_the_rule():
    """0.174 review: "six (6 ft.) if approved" lost its condition, "(6 ft.) or less" its limit."""
    asked = "Can I build a shed?"
    for unit in ("ft", "ft."):
        rule = f"Sheds up to six (6 {unit}) are permitted if the committee approves them."
        cited = [_passage(RULE + rule)]
        assert assistant._loosens("Sheds up to 6 feet are allowed.", cited, asked)
        rule = f"Sheds of six (6 {unit}) or less are permitted."
        cited = [_passage(RULE + rule)]
        assert assistant._loosens("Sheds of 6 feet or more are allowed.", cited, asked)


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("a hundred and twenty feet", [120]),
        ("one hundred twenty-five", [125]),
        ("3 1/2 feet or 2\u00bd feet", [3.5, 2.5]),
        ("1,200 square feet", [1200]),
        ("a dozen", [12]),
        ("2.5 percent", [2.5]),
        ("no one, one of them, the 3rd, the 12th", []),
        ("Section 7.2(a) and \u00a7 5219", []),
        ("7.2 Sheds are permitted", []),
        ("a .5 inch gap", None),
    ],
)
def test_figures_are_read(text, values):
    read = figures.limits(text)
    assert (read if read is None else [limit.value for limit in read]) == values


@pytest.mark.parametrize(
    ("text", "units"),
    [
        ("12x9 feet", ["ft", "ft"]),
        ("12 x 9 ft", ["ft", "ft"]),
        ("12x9'", ["ft", "ft"]),
        ("10 x 12 x 8 feet", ["ft", "ft", "ft"]),
        ("3 by 5 inches", ["in", "in"]),
        ("6 by 9 in the yard", ["", ""]),
        ("12 by 9 square feet", ["", "sqft"]),
    ],
)
def test_the_unit_after_the_last_measure_is_every_measures(text, units):
    assert [limit.unit for limit in figures.limits(figures.plain(text))] == units


def test_a_size_written_short_or_in_full_is_the_same_rule():
    rule = "Sheds up to 12 feet by 9 feet are permitted."
    for said, same in (("12x9 feet", True), ("12 x 9 feet", True), ("12x9 inches", False)):
        clause = f"Sheds up to {said} are allowed."
        assert figures.same(clause, clause, "Can I build a shed?", rule, clause) is same


SHED_NOTE = "Small sheds: tell people no approval is needed for a shed under the deck."
SHED_ANSWER = {
    "found": True,
    "summary": "No approval is needed for a small shed under the deck.",
    "next_step": "none",
    "intent": "none",
}


class _Passage(SimpleNamespace):
    __hash__ = object.__hash__


def _passage(text, source="document"):
    return _Passage(
        label="Declaration, Section 7.2",
        text=text,
        url="",
        source=source,
        kind="declaration",
        document=None,
        document_id=None,
    )


@pytest.mark.parametrize(
    ("passage", "cited", "outcome"),
    [
        # The note alone, with the rule sent beside it and not cited: no answer.
        ("No shed shall be built without prior written approval of the board.", [], "not_found"),
        # Citing the rule does not make the note's words the rule's.
        ("No shed shall be built without prior approval.", ["P1"], "not_found"),
        ("No shed shall be permitted without prior written approval.", ["P1"], "not_found"),
        # Nor does leave for something else in the same passage (0.172.2 review SIR-501).
        (
            "No shed shall be built without prior approval. Owners may have two household pets.",
            ["P1"],
            "not_found",
        ),
        # The documents say it themselves.
        ("No approval is needed for a small shed under a deck.", ["P1"], "answered"),
    ],
)
def test_guidance_never_sets_a_rule_aside(on, owner, monkeypatch, passage, cited, outcome):
    _guidance(on, question="Do I need approval for a small shed?", text=SHED_NOTE)
    monkeypatch.setattr(assistant, "find", lambda *a, **k: [_passage(passage)])
    monkeypatch.setattr(assistant, "with_amendments", lambda found: found)
    monkeypatch.setattr(assistant, "_amendments_of", lambda p, found: [])
    answer, sent, _called = _ask(
        "Do I need approval for a small shed?",
        owner,
        {**SHED_ANSWER, "passages": cited, "guidance": ["G1"]},
    )
    assert sent["guidance"] and sent["passages"]
    assert answer.outcome == outcome


def test_guidance_alone_never_gives_an_approval(on, owner):
    _guidance(on, question="Do I need approval for a small shed?", text=SHED_NOTE)
    answer, _sent, _called = _ask(
        "Do I need approval for a small shed?",
        owner,
        {**SHED_ANSWER, "passages": [], "guidance": ["G1"]},
    )
    assert answer.outcome == "not_found" and not answer.guided


def test_a_repeat_is_found_in_either_spelling():
    note = SimpleNamespace(
        text="Ask the neighbourhood office about the colour of the fence at the centre."
    )
    said = "Ask the neighborhood office about the color of the fence at the center."
    assert assistant._repeats_a_note(said, [note])
    assert assistant._repeats_a_note(note.text, [SimpleNamespace(text=said)])


# --- Guidance that led to no answer (catch-up #545) ------------------------------------------


def test_a_question_still_unanswered_after_guidance_comes_back(client, both, on, owner):
    _kept("When is bulk trash pickup?")
    entry = _guidance(both)
    assert cg.gaps() == []  # asked before the guidance was saved
    # Asked again the same day: a kept question has its day only, never the moment.
    _ask("When is bulk trash pickup?", owner, {"found": False, "summary": ""})
    row = AssistantQuestion.objects.latest("pk")
    assert row.outcome == "not_found" and row.sources == f"Guidance for Acorn ({entry.pk})"
    assert row.asked_at < entry.saved_at
    (gap,) = cg.gaps()
    assert gap.guided and gap.count == 1
    client.force_login(both)
    page = client.get(reverse("helper_insights")).content.decode()
    assert f"{reverse('community_guide_manage')}?tab=qa#guidance" in page
    assert 'data-testid="hi-gap-guided"' in page and 'data-testid="hi-gap-answer"' not in page
    assert 'data-testid="guide-gap-guided"' in (
        client.get(reverse("community_guide_manage")).content.decode()
    )
    # An exact answer waits until the guidance is taken down, and the refusal says so.
    with pytest.raises(cg.AlreadyAnswered, match="take it down there first"):
        cg.save_answer(
            None,
            question="When is bulk trash pickup?",
            answer="The first Friday.",
            actor=both,
            refuse_answered=True,
        )
    cg.remove_answer(entry.key, actor=both)
    cg.save_answer(
        None,
        question="When is bulk trash pickup?",
        answer="The first Friday.",
        actor=both,
        refuse_answered=True,
    )
    assert cg.gaps() == []
    assert "already has an answer" in cg.answered_words("When is bulk trash pickup?")


def test_the_two_kinds_never_share_a_wording(board):
    """#553: by a wording, an edit or an import, as by the question itself."""

    def exact(question, wordings="", key=None, **kw):
        return cg.save_answer(
            key, question=question, answer="Friday.", wordings=wordings, actor=board, **kw
        )

    _guidance(board, wordings="bulk pickup day")
    with pytest.raises(cg.WordingTaken, match='"Bulk pickup day"'):
        exact("Who takes big things?", "large items\nBulk pickup day")
    with pytest.raises(cg.AlreadyAnswered, match="guidance for Acorn on that question"):
        exact("bulk pickup day")
    entry = exact("Who takes big things?", "large items")
    with pytest.raises(cg.WordingTaken, match="take it down there first"):
        exact("Who takes big things?", "large items\nbulk pickup day", key=entry.key)
    with pytest.raises(cg.WordingTaken, match="exact answer to"):
        _guidance(board, question="How do I drop a sofa?", wordings="Large items")
    with pytest.raises(cg.AlreadyAnswered, match="exact answer to that question"):
        _guidance(board, question="Who takes big things?")
    with pytest.raises(cg.WordingTaken, match='"large items" already has an answer'):
        exact("Who takes a sofa?", "large items", refuse_answered=True)
    done = cg.import_answers(
        json.dumps(
            {
                "answers": [
                    {"question": "Sofas?", "answer": "Friday.", "wordings": ["bulk pickup day"]}
                ],
                "guidance": [{"question": "Large items", "guidance": "Ask the hauler."}],
            }
        ).encode(),
        actor=board,
    )
    assert done["added"] == 0 and done["kept"] == 2


def test_one_that_shares_a_wording_from_before_can_still_be_edited(board):
    entry = _guidance(board)
    GuideEntry.objects.create(
        key="qa-1", section="qa", question=entry.question, note="Friday.", saved_by=board
    )
    saved = cg.save_answer("qa-1", question=entry.question, answer="Monday.", actor=board)
    assert saved.note == "Monday."


def test_guidance_that_a_similar_wording_brought_in_shows_as_guided(on, owner):
    """#553: "when's the bulk pickup" kept the guidance's mark, but wasn't shown as guided."""
    entry = _guidance(on, wordings="bulk pickup")
    _ask("When's the next bulk pickup on our street?", owner, {"found": False, "summary": ""})
    (gap,) = cg.gaps()
    assert gap.guided
    cg.save_answer(entry.key, question=entry.question, answer="Ask your hauler.", actor=on)
    (gap,) = cg.gaps()
    assert not gap.guided  # led nowhere with the earlier words, not with these


def test_the_board_is_told_to_keep_guidance_free_of_secrets(client, both):
    _kept("When is bulk trash pickup?")
    client.force_login(both)
    for url in (reverse("helper_insights"), reverse("community_guide_answer")):
        assert "othing confidential" in client.get(url).content.decode()


def test_a_guide_file_from_a_newer_portal_is_refused(board):
    """Catch-up #551: it may hold parts this one would leave out without a word."""
    _guidance(board)
    data = cg.export_answers(actor=board)
    assert data["version"] == cg.FILE_VERSION
    data["version"] = cg.FILE_VERSION + 1
    with pytest.raises(cg.GuideError, match="newer version"):
        cg.import_answers(json.dumps(data).encode(), actor=board)
    del data["version"]  # made before files had one
    assert cg.import_answers(json.dumps(data).encode(), actor=board)["kept"] == 1
