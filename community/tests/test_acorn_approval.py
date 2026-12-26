"""Approval answers never say yes (D-ACORN-APPROVAL, owner 2026-12-19: "I asked can you paint
your shed purple and it said 'yes you can providing you get approval'... people see that and will
think it's permission"; "or even a funny answer like 'I love purple, but it's not for me to
decide'"; buttons "your open ARCs" and "start an ARC"), and a PART heading ends the passage
before it (a Rules quote carried a lighting clause and "PART 4 - ARCHITECTURAL REVIEW
PROCEDURE"). Gemini is faked throughout: no network."""

from __future__ import annotations

from unittest import mock

import pytest
from django.test import RequestFactory
from django.urls import reverse

from arc.models import ArcState
from community import acorn_lines, assistant, assistant_mine, docread
from community.tests.factories import LotFactory, make_member
from community.tests.test_assistant import DECLARATION, _txt
from community.tests.test_assistant_mine import _arc
from core import ai, features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

YES = (
    "Yes, you can, as long as you get approval from the Architectural Review Committee before "
    "you build or change any structure."
)


@pytest.fixture
def on():
    board = make_member(board=True, lots=[LotFactory(street_address="5 Lakeview Court")])
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        docread.upload("declaration", _txt(DECLARATION, "d.txt"), actor=board)
        yield board


@pytest.fixture
def lot():
    return LotFactory(street_address="9 Hillcrest Lane")


@pytest.fixture
def owner(lot):
    return make_member(lots=[lot])


def _ask(question, actor, summary=YES, related="none", next_step="arc"):
    def fake(q, passages, pages, **_kw):
        pid = next(p["id"] for p in passages if p["label"].endswith("6.1"))
        return {
            "found": True,
            "summary": summary,
            "passages": [pid],
            "next_step": next_step,
            "intent": "none",
            "related": related,
        }

    with mock.patch("core.ai.answer_question", side_effect=fake):
        return assistant.ask(question, actor=actor, request=_request(actor))


def _request(user):
    request = RequestFactory().get("/")
    request.user = user
    request.session = {}
    return request


# --- No yes or no over an approval -----------------------------------------------------------


@pytest.mark.parametrize(
    ("ai_wrote", "shown"),
    [
        (YES, "You need approval from the Architectural Review Committee before you build"),
        (
            "Yes, you may, provided you first obtain written approval from the Committee.",
            "You need written approval from the Committee.",
        ),
        ("Yes. Sheds need the Committee's approval first.", "Sheds need the Committee's approval"),
        (
            "No, you can't paint it without approval from the Committee.",
            "You need approval from the Committee.",
        ),
        ("No, not without the Committee's approval.", "You need the Committee's approval."),
    ],
)
def test_an_approval_answer_never_opens_with_yes_or_no(ai_wrote, shown):
    out = assistant.without_yes_or_no(ai_wrote)
    assert out.startswith(shown)
    assert not out.lower().startswith(("yes", "no"))


def test_other_answers_are_left_as_written():
    plain = "Yes, fences can be up to five feet tall."
    assert assistant.without_yes_or_no(plain) == plain  # no approval in it
    approval = "You need approval from the Committee first."
    assert assistant.without_yes_or_no(approval) == approval


@pytest.mark.parametrize(
    "ai_wrote",
    [
        "No approval is needed to plant flowers in your beds.",
        "No permission is required for a mailbox of the standard design.",
        "Yes, you can repaint in the same color without approval, but if you get a new color "
        "in mind you must apply.",
    ],
)
def test_a_no_that_belongs_to_the_sentence_stays(ai_wrote):
    # Stand-in SIR-001/002: "No approval is needed" never becomes "Approval is needed", and a
    # condition far from "you can" is never cut into.
    out = assistant.without_yes_or_no(ai_wrote)
    if ai_wrote.startswith("No "):
        assert out == ai_wrote
    else:
        assert out.startswith("You can repaint in the same color without approval, but if")


@pytest.mark.parametrize(
    ("summary", "lead"),
    [
        ("You don't need approval for annual plantings.", False),
        ("No approval is needed to plant flowers.", False),
        ("Approval is not required for a same-color repaint.", False),
        ("You can't build a shed without approval from the Committee.", True),
        ("You need approval from the Committee before you start.", True),
        # Stand-in logic pass SIR-507 and SIR-504.
        ("You do not need the Committee's approval for this.", False),
        ("You don't need to get approval for annual flowers.", False),
        ("You won't need approval for that.", False),
        ("Never start work without the Committee's approval.", True),
        ("You can't paint your shed purple; purple is not an approved color.", False),
    ],
)
def test_no_lead_over_an_answer_that_needs_no_approval(summary, lead):
    # Stand-in SIR-003.
    with mock.patch.object(acorn_lines, "not_my_call", return_value="LEAD"):
        got = assistant._not_my_call("Can I do this?", summary, _request(None))
    assert (got == "LEAD") is lead


def test_the_ai_is_told_not_to_lead_with_yes_over_an_approval():
    assert "Yes, you can, as long as" not in ai.ASSISTANT_SYSTEM
    assert "never open with yes or no" in ai.ASSISTANT_SYSTEM


def test_shed_question_says_approval_is_needed_with_a_playful_lead(client, on, owner):
    result = _ask("Can I paint my shed purple?", owner)
    assert result.outcome == "answered"
    assert result.summary.startswith("You need approval from the Architectural Review Committee")
    assert "purple" in result.lead.lower()
    colors = [x.format(color="purple", Color="Purple") for x in acorn_lines.NOT_MY_CALL_COLOR]
    assert result.lead in colors  # not the helper's call, never a yes
    assert "yes" not in result.summary.lower()

    client.force_login(owner)
    fake = {
        "found": True,
        "summary": YES,
        "passages": ["P1"],
        "next_step": "arc",
        "intent": "none",
        "related": "none",
    }
    with mock.patch("core.ai.answer_question", return_value=fake):
        html = client.post(
            reverse("assistant_ask"), {"question": "Can I build a shed?"}
        ).content.decode()
    assert 'data-testid="assistant-lead"' in html
    assert "Yes, you can" not in html
    assert html.index('data-testid="assistant-lead"') < html.index("You need approval")


def test_no_lead_when_nothing_needs_approval(on, owner):
    result = _ask(
        "How are plans approved for a structure?",
        owner,
        summary="No structure may be built until plans "
        "are approved in writing by the Architectural Review Committee.",
    )
    assert result.lead == ""  # not a "can I" question
    result = _ask("Can I build a shed?", owner, summary="Plans are needed for any structure.")
    assert result.lead == ""  # no approval in the answer


def test_lead_lines_name_the_color_and_stay_plain_on_quiet_days():
    assert "gray" in acorn_lines.not_my_call("Can I paint the door GREY?").lower()
    assert acorn_lines.not_my_call("Can I build a shed?") in acorn_lines.NOT_MY_CALL
    plain = acorn_lines.not_my_call("Can I paint it purple?", plain=True)
    assert plain == acorn_lines.PLAIN_NOT_MY_CALL[0]
    for line in acorn_lines.NOT_MY_CALL + acorn_lines.NOT_MY_CALL_COLOR:
        assert not line.lower().startswith(("yes", "no "))


# --- Buttons: "Start an ARC" and "Your open ARCs" --------------------------------------------


def test_next_step_starts_an_arc(on, owner):
    result = _ask("Can I build a shed?", owner)
    assert result.next_step == ("Start an ARC", reverse("arc_list") + "?mine=1&new=1#new-request")


def test_board_list_keeps_its_own_label():
    assert assistant.NEXT_STEPS["arc_queue"][0] == "Open Architectural requests"


def test_follow_on_lists_only_my_open_arcs(on, owner, lot):
    _arc(lot, owner, "Garden shed")  # in review: open
    _arc(lot, owner, "Old fence", ArcState.APPROVED)
    neighbor_lot = LotFactory()
    neighbor = make_member(lots=[neighbor_lot])
    _arc(neighbor_lot, neighbor, "Neighbor's pool")

    result = _ask("Can I build a shed?", owner, related="my_arc")
    assert result.follow_label == "Your open ARCs"
    titles = " ".join(line.text for line in result.follow.lines)
    assert "Garden shed" in titles
    assert "Old fence" not in titles and "Neighbor's pool" not in titles
    assert result.follow.link == ("See all your ARCs", reverse("arc_list") + "?mine=1")


def test_no_open_arcs_says_so(on, owner):
    mine = assistant_mine.answer("my_open_arc", owner, _request(owner))
    assert mine.lines[0].text == "You have no open ARCs just now."


def test_asking_about_my_arcs_directly_still_lists_them_all(on, owner, lot):
    _arc(lot, owner, "Old fence", ArcState.APPROVED)
    mine = assistant_mine.answer("my_arc", owner, _request(owner))
    assert "Old fence" in mine.lines[0].text


# --- A PART heading ends the passage before it -----------------------------------------------

RULES = """RULES AND REGULATIONS (FICTIONAL TEST)

PART 3 - LIGHTING

3.1 Lamps. Owner shall repair or replace a failed lamp or sensor within fourteen (14) days
after it fails or after notice from the Association.

PART 4 - ARCHITECTURAL REVIEW PROCEDURE

No exterior change to a home, including sheds and paint colors, may begin before the
Committee approves it.

4.1 Applications. Each application lists the plans, photos and colors.
"""


def test_a_part_heading_starts_its_own_passage():
    pieces = assistant.split_sections(RULES)
    by_section = dict(pieces)
    assert "PART 4" not in by_section["3.1"] and "ARCHITECTURAL" not in by_section["3.1"]
    assert "lamp" not in by_section["Part 4"]
    assert "sheds and paint colors" in by_section["Part 4"]
    assert "Each application" in by_section["4.1"]


def test_split_version_rebuilds_the_library():
    assert assistant.SPLIT_VERSION >= 5


# --- Stand-in logic pass (SIR-501..506) --------------------------------------------------------


@pytest.mark.parametrize(
    ("ai_wrote", "shown"),
    [
        ("Yes, you can. Paint colors need approval from the Committee.", "Paint colors need"),
        ("Yes, but you need approval from the Committee.", "You need approval from the"),
        (
            "Yes, you can paint your house and garage purple provided you get approval.",
            "You need approval first: you can paint",
        ),
        ("Yes, if the Committee approves it in writing.", "You need approval first: if the"),
        ("Sure, with the Board's written consent.", "You need approval first: with the"),
    ],
)
def test_what_is_left_never_reads_as_permission(ai_wrote, shown):
    assert assistant.without_yes_or_no(ai_wrote).startswith(shown)


def test_a_color_is_named_back_only_when_painting():
    for _ in range(10):
        assert "red" not in acorn_lines.not_my_call("Can I park my red truck overnight?")
        assert "lime" not in acorn_lines.not_my_call("Can I spread lime on the lawn?").lower()
    assert "purple" in acorn_lines.not_my_call("Can I paint my shed purple?").lower()


def test_part_in_running_text_is_no_heading():
    text = (
        "1.2 Act. This Declaration is subject to the Act, 68 Pa.C.S.\n"
        "CHAPTER 51, AND ALL AMENDMENTS TO IT.\n"
        "PART 3 of the plan shows the roads and the stormwater basin.\n\n"
        "1.3 Next. The next section of the fictional declaration.\n"
    )
    pieces = dict(assistant.split_sections(text))
    assert "CHAPTER 51, AND" in pieces["1.2"] and "PART 3 of the plan" in pieces["1.2"]
    assert not any(k.startswith(("Part", "Chapter")) for k in pieces)


def test_open_arcs_include_one_waiting_on_its_permit(on, owner, lot):
    _arc(lot, owner, "Garden shed", ArcState.APPROVED_PENDING_PERMIT)
    mine = assistant_mine.answer("my_open_arc", owner, _request(owner))
    assert "Garden shed" in mine.lines[0].text


def test_part_openings_are_no_amendable_section(on):
    from community.models import AssistantPassage
    from governance import amendments

    AssistantPassage.objects.all().delete()
    for i, (section, text) in enumerate(
        [("Part 1", "This Part sets out the general rules."), ("1.1", "Lots are homes.")]
    ):
        AssistantPassage.objects.create(
            source="document",
            kind="declaration",
            section=section,
            text=text,
            position=i,
            label=f"Declaration {section}",
            url="/documents/1/",
        )
    sections = [s["section"] for s in amendments.library_base("declaration")]
    assert sections == ["1.1"]


# --- Catch-up #329 BUG-002 / #331 (CodeRabbit on 0.146) ----------------------------------------


@pytest.mark.parametrize(
    ("ai_wrote", "shown"),
    [
        (
            "No, you may not build even if you get township approval.",
            "You may not build even if you get township approval.",
        ),
        (
            "No, you can't, even with the Committee's approval.",
            "You can't, even with the Committee's approval.",
        ),
        (
            "No. Nobody may build there, even with approval.",
            "Nobody may build there, even with approval.",
        ),
    ],
    ids=["may-not-even-if", "cant-even-with", "nobody-may"],
)
def test_an_outright_no_stays_a_no(ai_wrote, shown):
    out = assistant.without_yes_or_no(ai_wrote)
    assert out == shown
    assert not out.startswith("You need")
    assert assistant.refused(out)


def test_a_no_that_only_needs_approval_still_says_what_is_needed():
    out = assistant.without_yes_or_no(
        "No, you can't build a fence without approval from the Committee."
    )
    assert out.startswith("You need")


@pytest.mark.parametrize("verb", ["can never", "may never", "could never", "never"])
def test_a_never_stays_a_refusal(verb):
    """Stand-in SIR-956: "you can never" is an outright no, never "You need approval first"."""
    refusal = f"you {verb} burn trash outside, even with township approval."
    assert assistant.without_yes_or_no(f"No, {refusal}") == f"Y{refusal[1:]}"
