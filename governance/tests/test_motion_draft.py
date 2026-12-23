"""Draft a motion or a full resolution (D-MOTION-DRAFT, owner 2026-12-22): what is sent to the
AI, what the AI may not add, the blanks that stop a motion going out, and who may ask."""

from __future__ import annotations

import datetime
import subprocess  # nosec B404 - runs node on the repository's own test script
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from core import ai
from governance import agenda, live_meeting, motion_draft
from governance import services as governance
from governance.models import AgendaItem, BoardDecision, DecisionPath
from governance.tests.test_live_meeting_090 import _client, _item, _meeting, _post, _running
from governance.tests.test_live_meeting_090 import w as live_w  # noqa: F401 (fixture)
from governance.tests.test_live_poll_js import HERE, LIMIT, NODE, ROOT, _node_has_playwright

pytestmark = pytest.mark.django_db
URL = "agenda_draft_motion"


def _ai(background=(), decisions=("the Board of Directors approves the work",)):
    return mock.patch(
        "core.ai.draft_resolution",
        return_value={"background": list(background), "decisions": list(decisions)},
    )


@pytest.fixture
def usable():
    with mock.patch("core.ai_usage.usable", return_value=True):
        yield


def _draft(live_w, **kw):  # noqa: F811
    kw.setdefault("title", "Snow removal")
    return motion_draft.draft(kw.pop("style", "resolution"), actor=live_w["board"][0], **kw)


# --- What it writes ------------------------------------------------------------------------------


def test_a_motion_is_one_sentence_without_reasons(live_w, usable):  # noqa: F811
    with _ai(["the sign is broken"], ["the Board of Directors approves the repair"]) as sent:
        out = _draft(live_w, style="motion", title="Sign", description="By March 3, 2027")
    assert out["motion"] == "The Board of Directors approves the repair."
    assert out["left_out"] == ["March 3, 2027"]  # said, so a limit never goes missing quietly
    assert sent.call_args.kwargs == {"full": False}


def test_a_plain_resolution_is_background_and_numbered_actions(live_w, usable):  # noqa: F811
    with _ai(
        [
            "WHEREAS, the entrance sign was damaged in a storm;",
            "that sign is unsafe",
            "nine bids came in",
        ],
        [
            "Approve the repair for KEPT1.",
            "The Board of Directors authorizes the President to sign the contract",
            "Resolved, that the Board ratifies the emergency work",
        ],
    ) as sent:
        out = _draft(live_w, description="Storm. Up to $2,400.")
    assert out["motion"] == (
        "Background. The entrance sign was damaged in a storm. Sign is unsafe.\n\n"
        "The Board resolves to:\n"
        "1. Approve the repair for $2,400.\n"
        "2. Authorize the President to sign the contract.\n"
        "3. Ratify the emergency work."
    )
    assert sent.call_args.kwargs == {"full": True}


@pytest.mark.parametrize(
    ("decision", "text"),
    [
        ("Approve the work", "The Board resolves to approve the work."),
        ("The Board passes the policy", "The Board passes the policy."),
        ("The Board does not renew the contract", "The Board does not renew the contract."),
        ("The work is to start now", "The Board resolves: The work is to start now."),
        ("KEPT1 is approved for the sign", "The Board resolves: $900 is approved for the sign."),
        ("HOA dues stay the same", "The Board resolves: HOA dues stay the same."),
        ("Hire Plowco Inc.", "The Board resolves to hire Plowco Inc."),
    ],
)
def test_one_plain_decision_is_a_sentence_not_a_list(live_w, usable, decision, text):  # noqa: F811
    with _ai(decisions=[decision]):
        assert _draft(live_w, description="$900")["motion"] == text


def test_a_list_with_a_statement_in_it_is_not_worded_as_actions(live_w, usable):  # noqa: F811
    with _ai(decisions=["The Board approves the work", "The work is to start now"]):
        text = _draft(live_w)["motion"]
    assert text == (
        "The Board resolves:\n1. The Board approves the work.\n2. The work is to start now."
    )
    with _ai(decisions=["The Board approves the work and authorizes the President", "Pay for it"]):
        text = _draft(live_w)["motion"]
    assert "to:\n1. Approve the work and authorize the President.\n2. Pay for it." in text


def test_the_verb_before_a_name_is_not_part_of_it():
    given = "Parking Regulations"
    check = motion_draft._check
    assert check("Adopt Parking Regulations", given, {}) == ("Adopt Parking Regulations", False)
    assert check("Enforce the Vehicle Code", given, {})[0] == "Enforce the [fill in: authority]"
    assert check("Enforce Vehicle Code", given, {})[0] == "Enforce [fill in: authority]"


@pytest.mark.parametrize(
    ("clause", "checked"),
    [
        ("spend one hundred dollars", "spend [fill in: number] dollars"),
        ("spend two hundred dollars", None),
        ("two hundred and fifty chairs", None),
        ("finish by May", "finish by [fill in: date]"),
        ("due the first of each month", "due the [fill in: date] of each month"),
        ("pay half by year-end", "pay [fill in: number] by [fill in: date]"),
        ("follow Section B", "follow [fill in: authority]"),
        ("the third quarter report", None),
        ("double the late fee", "[fill in: number] the late fee"),
        ("twice the fee", "[fill in: number] the fee"),
        ("pay one dollar", "pay [fill in: number] dollar"),
        ("hire them for a year", "hire them for [fill in: date]"),
        ("give twenty-one days", None),
        ("a double-check for a day", "a double-check for [fill in: date]"),
        ("finish within a week", None),
    ],
    ids=[
        "one-hundred",
        "two-hundred",
        "250",
        "may",
        "first",
        "half",
        "section",
        "ordinal",
        "double",
        "twice",
        "dollar",
        "a-year",
        "twenty-one",
        "gate",
        "a-week",
    ],
)
def test_whole_amounts_months_and_loose_words_are_compared(clause, checked):
    given = (
        "Owners may park there. Spend two hundred dollars on 250 chairs and first aid, on behalf "
        "of the association, within 21 days. It is a one-week job."
    )
    out = motion_draft._check(clause, given, {})
    assert out == (checked or clause, checked is not None)


def test_a_number_inside_another_is_not_the_boards_word():
    """ "behalf" gives no half, and "twenty-one days" no one year (0.165 second review)."""
    check = motion_draft._check
    assert check("pay half", "on behalf of the owners", {}) == ("pay [fill in: number]", True)
    assert check("for one year", "for twenty-one days", {}) == ("for [fill in: number] year", True)
    for clause in ("Extend the warranty one year", "The fee is doubled", "Double late fees"):
        assert check(clause, "the late fee and the warranty", {})[1] is True
    for clause in ("Install double doors", "paint the double yellow line", "a week-long event"):
        assert check(clause, "doors, a line and an event", {}) == (clause, False)
    assert check("for a year-long deal", "a year-end party", {}) == (
        "for [fill in: date] deal",
        True,
    )
    assert check("for one month", "a month-to-month lease", {})[1] is True
    assert check("hire them for one year", "for a year", {})[1] is False
    assert check("for a month-to-month lease", "a lease", {})[1] is False
    assert check("the board doubles the fee", "Double the fee", {})[1] is False


def test_a_second_action_or_a_statement_is_left_as_written():
    action = motion_draft._action
    assert action("Repair costs are paid from reserves") == ""
    assert action("Use of the pool is limited to owners") == ""
    assert action("Repair the fence that is broken") == "Repair the fence that is broken"
    assert action("The Board approves it and also directs the manager to post it") == ""
    assert action("The Board adopts the rules, directs the manager to post them") == ""


def test_a_lead_is_taken_off_and_a_sentence_kept():
    assert motion_draft._clause("RESOLVED, That the Board pays.") == "the Board pays"
    assert motion_draft._clause("That contract ended.") == "That contract ended"
    assert motion_draft._clause("Therefore, the Board pays.") == "the Board pays"
    assert motion_draft._clause("The Board resolves to approve it.") == "approve it"
    assert motion_draft._action("The Board adopts the plan and pays $9") == ""


def test_the_plain_form_blanks_what_the_board_did_not_give(live_w, usable):  # noqa: F811
    with _ai(decisions=["Approve the work under the Bylaws", "Finish within 90 days"]):
        out = _draft(live_w)
    assert "1. Approve the work under the [fill in: authority]." in out["motion"]
    assert "2. Finish within [fill in: number] days." in out["motion"] and out["blanks"] == 2


def test_an_earlier_drafts_list_numbers_are_no_facts(live_w, usable):  # noqa: F811
    notes = "The Board resolves to:\n1. Approve the work.\n2. Pay for it."
    with _ai(decisions=["Approve the work for 2 years", "Pay"]) as sent:
        out = _draft(live_w, notes=notes)
    assert "1." not in sent.call_args.args[0] and "[fill in: number] years" in out["motion"]


def test_an_amount_given_twice_is_not_called_left_out(live_w, usable):  # noqa: F811
    with _ai(decisions=["Approve the work for KEPT1"]):
        out = _draft(live_w, description="Up to $900", notes="Pay $900, $9 or 5%")
    assert out["motion"].endswith("for $900.") and out["left_out"] == ["$9", "5%"]


def test_the_ai_is_told_to_write_plain_english():
    with mock.patch("core.ai._generate_json") as call:
        call.return_value = {"background": [], "decisions": ["x"]}
        said = []
        for full in (True, False):
            ai.draft_resolution("x", full=full)
            said.append(call.call_args.kwargs["system"])
    assert said[0] != said[1]
    assert all('Never use "whereas"' in system for system in said)


# --- What the AI may not add ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "invented",
    [
        "three bids were received",
        "the work must be finished within 90 days",
        "Section 5312 requires it",
        "the Pennsylvania Uniform Planned Community Act requires it",
        "the Bylaws require it",
        "state law requires it",
        "the last repair cost KEPT9",
        "the Act requires a contract",
        "Article IV requires it",
        "the governing documents require it",
        "the term is one year",
        "it is due on the fifth of each month",
        "the board meets on Friday",
    ],
)
def test_a_reason_with_an_invented_number_or_law_is_dropped(live_w, usable, invented):  # noqa: F811
    with _ai(["snow blocks the road", invented]):
        text = _draft(
            live_w, description="Snow blocks the road; the board should act on the contract."
        )["motion"]
    assert text.startswith("Background. Snow blocks the road.\n\nThe Board")


def test_an_invented_detail_in_the_decision_becomes_a_blank(live_w, usable):  # noqa: F811
    with _ai(
        decisions=[
            "the Board of Directors, under the Nonprofit Corporation Act and Section 4.2, hires "
            "[fill in: name of the contractor] for thirty-six months at KEPT4"
        ]
    ):
        out = _draft(live_w)
    assert out["motion"].endswith(
        "under the [fill in: authority] and Section [fill in: number], hires [fill in: name of "
        "the contractor] for [fill in: number] months at [fill in: amount or date]."
    )
    assert out["blanks"] == 5


def test_what_the_board_gave_is_kept(live_w, usable):  # noqa: F811
    clause = (
        "the Board of Directors, under Section 4.2 of the Bylaws and the Planned Community Act, "
        "approves a 36 month contract with twelve visits"
    )
    with _ai(decisions=[clause]):
        out = _draft(
            live_w,
            description="Bylaws Section 4.2, Planned Community Act. thirty-six months, 12 visits",
        )
    assert out["motion"] == f"T{clause[1:]}." and out["blanks"] == 0


@pytest.mark.parametrize(
    ("given", "clause"),
    [
        ("Under the By-laws, by March 2027", "the Bylaws ask for it by KEPT1"),
        ("PLANNED COMMUNITY ACT", "the Planned Community Act allows it"),
        ("a one-year term from the first of the month", "it runs for one year"),
        ("due March 15, 2027", "the work ends in March"),
        ("every Friday", "crews come on Fridays"),
    ],
)
def test_the_same_thing_in_other_words_is_kept(given, clause):
    protected, kept = motion_draft._protect(given)
    assert motion_draft._check(clause, protected, kept) == (clause, False)


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("by March 2027", ["March 2027"]),
        ("up to $2,400, from reserves", ["$2,400"]),
        ("about $5k or 250 dollars", ["$5k", "250 dollars"]),
        ("not over 1,250.00 in all", ["1,250.00"]),
        ("Section 8.10 and 36 months", []),
    ],
)
def test_amounts_and_dates_are_held_back_whole(given, kept):
    assert list(motion_draft._protect(given)[1].values()) == kept


def test_periods_and_brackets_come_out_right(live_w, usable):  # noqa: F811
    with _ai(decisions=["the Board of Directors hires Plowco Inc. for [KEPT1] and [KEPT8]"]):
        out = _draft(live_w, description="Plowco Inc., $900")
    assert out["motion"].endswith("[fill in: $900] and [fill in: amount or date].")
    assert out["left_out"] == []
    with _ai(decisions=["the Board of Directors hires Plowco Inc."]):
        assert _draft(live_w, style="motion")["motion"].endswith("hires Plowco Inc.")


# --- What is sent --------------------------------------------------------------------------------


def test_names_and_amounts_are_held_back(live_w, usable):  # noqa: F811
    from community.models import Person
    from core.scoping import system_access

    with system_access("test"):
        Person.objects.filter(user=live_w["board"][1]).update(display_name="Quill Bramblewood")
    with _ai(decisions=["the Board of Directors pays [removed] KEPT1"]) as sent:
        out = _draft(
            live_w, description="Pay Quill Bramblewood $310.55, quill@example.com, 555-123-4567"
        )
    given = sent.call_args.args[0]
    for private in ("Bramblewood", "310.55", "example.com", "4567"):
        assert private not in given
    assert "[fill in: name or detail left out] $310.55" in out["motion"] and out["blanks"] == 1


def test_a_private_item_sends_only_the_box(live_w, usable):  # noqa: F811
    b = live_w["board"][0]
    item = agenda.add_item(
        title="Suit over the culvert",
        description="Counsel says settle",
        private=True,
        private_topic="collections",
        needs_decision=True,
        actor=b,
    )
    c = _client(b)
    with _ai() as sent:
        # The box still holds the portal's own words, which carry the title: nothing typed yet.
        r = c.post(
            reverse(URL),
            {"style": "motion", "item": item.pk, "notes": agenda.draft_motion(item)},
        )
        assert r.status_code == 400 and "private" in r.json()["error"]
        sent.assert_not_called()
        # Unticking Private in the form does not lift it: the saved item is private.
        r = c.post(
            reverse(URL),
            {
                "style": "motion",
                "item": item.pk,
                "title": item.title,
                "description": item.description,
                "notes": "accept the offer",
            },
        )
        assert r.status_code == 200
        assert sent.call_args.args[0] == "NOTES: accept the offer"
        # A changed title, or words typed after the portal's own: the title still stays here.
        r = c.post(
            reverse(URL),
            {
                "style": "motion",
                "item": item.pk,
                "title": "Culvert claim",
                "notes": agenda.draft_motion(item) + " Accept it.",
            },
        )
        assert sent.call_args.args[0] == "NOTES: Accept it."
        # A new item ticked private, not saved yet.
        r = c.post(
            reverse(URL),
            {"style": "motion", "title": "Culvert", "notes": "accept it", "private": "on"},
        )
        assert "Culvert" not in sent.call_args.args[0]


def test_the_saved_item_is_used_when_the_form_has_no_title(live_w, usable):  # noqa: F811
    b = live_w["board"][0]
    item = agenda.add_item(title="Snow removal", description="Plow the loop", actor=b)
    with _ai() as sent:
        r = _client(b).post(
            reverse(URL),
            {"style": "resolution", "item": item.pk, "notes": agenda.draft_motion(item)},
        )
    assert r.status_code == 200
    assert sent.call_args.args[0] == "TITLE: Snow removal DESCRIPTION: Plow the loop"
    item.refresh_from_db()
    assert item.motion_text == ""  # nothing is saved
    event = AuditEvent.objects.get(action="agenda.motion_drafted")
    assert set(event.metadata) == {"style", "source_chars", "motion_chars"}


# --- Who, and when it can't ----------------------------------------------------------------------


def test_only_who_prepares_agenda_items_may_ask(live_w, usable):  # noqa: F811
    item = agenda.add_item(title="Snow removal", actor=live_w["board"][0])
    data = {"style": "motion", "title": "Snow removal"}
    with _ai() as sent:
        assert _client(live_w["owner"]).post(reverse(URL), data).status_code == 403
        assert (
            _client(live_w["owner"]).post(reverse(URL), {**data, "item": item.pk}).status_code
            == 403
        )
        sent.assert_not_called()
        assert _client(live_w["manager"]).post(reverse(URL), data).status_code == 200
        c = _client(live_w["board"][0])
        assert c.post(reverse(URL), {**data, "item": "999999"}).status_code == 404
        assert c.get(reverse(URL)).status_code == 405


def test_nobody_drafts_on_their_own_matter(live_w, usable):  # noqa: F811
    b = live_w["board"][0]
    item = agenda.add_item(title="Fence", actor=live_w["board"][1])
    with (
        _ai() as sent,
        mock.patch("governance.agenda._refuse_own", side_effect=agenda.AgendaError("Your own.")),
    ):
        r = _client(b).post(reverse(URL), {"style": "motion", "item": item.pk})
    assert r.status_code == 400 and r.json()["error"] == "Your own."
    sent.assert_not_called()


def test_refusals_say_why(live_w):  # noqa: F811
    c = _client(live_w["board"][0])

    def error(**data):
        r = c.post(reverse(URL), data)
        assert r.status_code == 400
        return r.json()["error"]

    with mock.patch("core.ai_usage.usable", return_value=False):
        assert "isn't available" in error(style="motion", title="x")
    with mock.patch("core.ai_usage.usable", return_value=True):
        assert "Give the item a title" in error(style="motion")
        assert "Choose a motion" in error(style="poem", title="x")
        assert "5000" in error(style="motion", title="x", description="y" * 5001)
        with mock.patch("core.ai.draft_resolution", side_effect=ai.AIError("Busy.")):
            assert error(style="motion", title="x") == "Busy."
    assert not AuditEvent.objects.filter(action="agenda.motion_drafted").exists()


def test_the_ai_reply_is_checked_for_its_shape():
    with mock.patch("core.ai._generate_json") as call:
        for bad in (None, [], {"decisions": ["x"]}, {"background": [], "decisions": [1]}):
            call.return_value = bad
            with pytest.raises(ai.AIError):
                ai.draft_resolution("x", full=True)
        call.return_value = {"background": [], "decisions": [" "]}
        with pytest.raises(ai.AIError):
            ai.draft_resolution("x", full=True)
        call.return_value = {"background": ["a"] * 9, "decisions": ["b"] * 9}
        full = ai.draft_resolution("x", full=True)
        assert len(full["background"]) == len(full["decisions"]) == ai.DRAFT_MAX_CLAUSES
        assert ai.draft_resolution("x", full=False) == {"background": [], "decisions": ["b"]}


# --- A blank never goes out ----------------------------------------------------------------------

BLANK = "Resolved, that the Board of Directors hires [fill in: name of the contractor]."


def test_a_motion_with_a_blank_is_not_sent(live_w):  # noqa: F811
    b = live_w["board"][0]
    m = _meeting(b, ago=-60 * 24)
    item = agenda.add_item(title="Plowing", needs_decision=True, motion_text=BLANK, actor=b)
    for path in (DecisionPath.CONSENT, DecisionPath.MEETING):
        with pytest.raises(agenda.AgendaError, match="name of the contractor"):
            agenda.send(item, path=path, motion_text=BLANK, meeting=m, actor=b)
    with pytest.raises(agenda.AgendaError, match=r"Plowing.*blanks"):
        agenda.send_many_to_meeting([item.pk], m, actor=b)
    with pytest.raises(agenda.AgendaError, match="blanks"):
        agenda.add_item(title="Salt", motion_text=BLANK, meeting=m, actor=b)
    item.refresh_from_db()
    assert item.state == "proposed" and not BoardDecision.objects.filter(item=item).exists()
    agenda.send(item, path=DecisionPath.CONSENT, motion_text="Resolved, that it is so.", actor=b)
    assert BoardDecision.objects.filter(item=item).exists()


def test_a_draft_may_keep_its_blanks_until_it_is_on_a_meeting(live_w):  # noqa: F811
    b = live_w["board"][0]
    data = {"title": "Plowing", "description": "", "needs_decision": True, "private": False}
    item = agenda.add_item(title="Plowing", needs_decision=True, actor=b)
    agenda.update_item(item, motion_text=BLANK, actor=b, **data)
    assert item.motion_text == BLANK
    onto = _item(_meeting(b, ago=-60 * 24), b)
    with pytest.raises(agenda.AgendaError, match="blanks"):
        agenda.update_item(onto, motion_text=BLANK, actor=b, **data)


def test_votes_are_not_opened_or_recorded_on_a_blank(live_w):  # noqa: F811
    m, clients = _running(live_w)
    b = live_w["board"][0]
    item = _item(m, b)
    AgendaItem.objects.unscoped("test").filter(pk=item.pk).update(motion_text=BLANK)
    item.refresh_from_db()
    with pytest.raises(agenda.AgendaError, match="blanks"):
        agenda.record_meeting_votes(item, votes={}, actor=b)
    _post(clients[0], m, "item", item=item.pk)
    with pytest.raises(live_meeting.LiveMeetingError, match="blanks"):
        live_meeting.open_vote(m, actor=b)
    assert not BoardDecision.objects.filter(item=item).exists()


def test_no_way_onto_a_meeting_takes_a_blank_along(live_w):  # noqa: F811
    """An owner's topic accepted, an item put on a meeting while its edit page was open, and an
    item tabled at the end of a meeting (release 0.165 review)."""
    m, clients = _running(live_w)
    b = live_w["board"][0]
    later = governance.create_meeting(
        title="Next meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=b,
    )
    rows = AgendaItem.objects.unscoped("test")
    owner = live_w["owner"]
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Speed bumps", actor=owner)
    rows.filter(pk=req.agenda_item_id).update(motion_text=BLANK)
    with pytest.raises(agenda.AgendaError, match="blanks"):
        agenda.accept_topic(req, meeting=later, actor=b)
    req.refresh_from_db()
    assert req.state != "accepted" and rows.get(pk=req.agenda_item_id).meeting_id is None

    stale = agenda.add_item(title="Plowing", needs_decision=True, actor=b)
    rows.filter(pk=stale.pk).update(meeting=later)
    with pytest.raises(agenda.AgendaError, match="blanks"):
        agenda.update_item(
            stale,
            title="Plowing",
            description="",
            motion_text=BLANK,
            needs_decision=True,
            private=False,
            actor=b,
        )

    tabled = _item(m, b)
    rows.filter(pk=tabled.pk).update(motion_text=BLANK)
    _post(clients[0], m, "item", item=tabled.pk)
    said = clients[0].post(reverse("meeting_live_action", args=[m.pk, "table"]), follow=True)
    assert b"goes back to the Board agenda" in said.content
    _post(clients[0], m, "end_review")
    tabled.refresh_from_db()
    assert tabled.meeting_id is None and "blank to fill in" in tabled.outcome_note


def test_a_topic_out_for_written_consent_goes_on_no_meeting(live_w):  # noqa: F811
    """Never on both paths, and never suggested for a meeting's agenda (0.165 second review)."""
    from governance import agenda_suggest

    m, _clients = _running(live_w)
    b, owner = live_w["board"][0], live_w["owner"]
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Speed bumps", actor=owner)
    key = f"topic:{req.pk}"
    assert key in [s.key for s in agenda_suggest._topics(m, b)]
    item = AgendaItem.objects.unscoped("test").get(pk=req.agenda_item_id)
    AgendaItem.objects.unscoped("test").filter(pk=item.pk).update(needs_decision=True)
    item.refresh_from_db()
    agenda.send(item, path=DecisionPath.CONSENT, motion_text="Resolved, that it is so.", actor=b)
    req.refresh_from_db()
    with pytest.raises(agenda.AgendaError, match="already been sent"):
        agenda.accept_topic(req, meeting=m, actor=b)
    item.refresh_from_db()
    assert item.meeting_id is None
    assert key not in [s.key for s in agenda_suggest._topics(m, b)]


@pytest.mark.parametrize("how", ["declined", "withdrawn"])
def test_a_topic_closed_while_out_for_consent_ends_the_consent(live_w, how):  # noqa: F811
    b, owner = live_w["board"][0], live_w["owner"]
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Speed bumps", actor=owner)
    item = AgendaItem.objects.unscoped("test").get(pk=req.agenda_item_id)
    agenda.send(item, path=DecisionPath.CONSENT, motion_text="Resolved, that it is so.", actor=b)
    req.refresh_from_db()
    if how == "declined":
        agenda.decline_topic(req, reason="No room", actor=b)
    else:
        agenda.withdraw_topic(req, actor=owner)
    assert agenda._open_consent(item) is None
    assert BoardDecision.objects.get(item=item).result.outcome == "withdrawn"
    item.refresh_from_db()
    assert item.state == "withdrawn"


@pytest.mark.parametrize("state", ["lapsed", "failed"])
def test_a_topic_whose_consent_ended_can_be_voted_on_at_the_meeting(live_w, state):  # noqa: F811
    m, _clients = _running(live_w)
    b, owner = live_w["board"][0], live_w["owner"]
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Speed bumps", actor=owner)
    rows = AgendaItem.objects.unscoped("test").filter(pk=req.agenda_item_id)
    rows.update(needs_decision=True, state=state, motion_text="Resolved, that it is so.")
    req = type(req).objects.unscoped("test").get(pk=req.pk)
    stale = type(req).objects.unscoped("test").get(pk=req.pk)
    agenda.accept_topic(req, meeting=m, actor=b)
    assert rows.get().state == "sent" and rows.get().meeting_id == m.pk
    # Another tab's answer, opened before this one, no longer counts.
    with pytest.raises(agenda.AgendaError, match="already been answered"):
        agenda.decline_topic(stale, reason="No room", actor=b)
    assert rows.get().state == "sent"


def test_a_blank_is_seen_without_its_closing_bracket():
    for text in ("Approve [fill in: name", "Hire [ fill in: x] now", "Pay [removed]"):
        with pytest.raises(agenda.AgendaError, match="blanks"):
            agenda.refuse_blanks(text)
    agenda.refuse_blanks("Approve the plan [see the packet].")


def test_the_portals_own_words_follow_a_new_title(live_w):  # noqa: F811
    """A private item's old title never stays behind in the box, where it would go to the AI."""
    b, topic = live_w["board"][0], agenda.allowed_topics()[0][0]
    item = agenda.add_item(title="Shed dispute", private=True, private_topic=topic, actor=b)
    agenda.update_item(
        item,
        title="Boundary matter",
        description="",
        motion_text=motion_draft.default_text("Shed dispute"),
        needs_decision=True,
        private=True,
        private_topic=topic,
        actor=b,
    )
    assert item.motion_text == motion_draft.default_text("Boundary matter")


# --- The buttons ---------------------------------------------------------------------------------


def test_the_buttons_are_beside_every_motion_box_while_the_ai_is_on(live_w):  # noqa: F811
    b = live_w["board"][0]
    m = _meeting(b, ago=-60 * 24)
    item = agenda.add_item(title="Snow removal", actor=b)
    pages = (
        (reverse("board_agenda"), ["id_motion_text"]),
        (reverse("agenda_item", args=[item.pk]), ["motion", "id_motion_text"]),
        (reverse("meeting_detail", args=[m.pk]) + "?step=agenda", ["id_motion_text"]),
    )
    for on in (True, False):
        with mock.patch("core.ai_usage.usable", return_value=on):
            for url, boxes in pages:
                html = _client(b).get(url).content.decode()
                for box in boxes:
                    assert f'id="{box}"' in html
                    assert (f'data-testid="draft-motion-{box}"' in html) is on, (url, box)
                assert "js/draft-motion" in html
    assert AgendaItem.objects.unscoped("test").filter(pk=item.pk).exists()


def test_every_field_of_the_item_form_is_on_the_page(live_w):  # noqa: F811
    # The fields are placed by hand (_item_fields.html), so a new one can't be left out unseen.
    from governance.agenda_views import ItemForm

    b = live_w["board"][0]
    m = _meeting(b, ago=-60 * 24)
    item = agenda.add_item(title="Snow removal", actor=b)
    for url in (
        reverse("board_agenda"),
        reverse("agenda_item", args=[item.pk]),
        reverse("meeting_detail", args=[m.pk]) + "?step=agenda",
    ):
        html = _client(b).get(url).content.decode()
        for name in ItemForm.base_fields:
            assert f'id="id_{name}"' in html, (url, name)


@pytest.mark.skipif(not _node_has_playwright(), reason="Playwright is not installed for node")
def test_the_draft_fills_the_box_and_undo_puts_it_back_in_a_real_browser():
    run = subprocess.run(  # noqa: S603  # nosec B603
        [NODE, str(HERE / "draft_motion.js")],
        capture_output=True,
        text=True,
        timeout=LIMIT,
        check=False,
        cwd=ROOT,
    )
    assert run.returncode == 0 and "OK" in run.stdout, run.stdout + run.stderr


@pytest.mark.parametrize(
    ("given", "clause", "same"),
    [
        ("a fee of 2.50 percent", "charge 2.5 percent", True),
        ("a fee of 2.5 percent", "charge 2.50 percent", True),
        ("a fee of 2.5 percent", "charge 25 percent", False),
        ("the third bid", "accept the 3rd bid", True),
        ("a third party", "extend it by 3 weeks", False),
        ("due on the 1st of the month", "bill on the first of each month", True),
        ("due on the 1st of each month", "bill on the first of each month", True),
        ("due on the first of each month", "bill on the 1st of each month", True),
        ("12 signs", "order a dozen signs", True),
        ("a dozen signs", "order 12 signs", True),
        ("12 signs", "order dozens of signs", False),
        ("10 signs", "order a dozen signs", False),
        ("half a dozen chairs", "order 6 chairs", True),
        ("half a dozen chairs", "order 12 chairs", False),
        ("see Section 5.1", "under Section 5.10", False),
        ("see Section 4.10", "under Section 4.1", False),
        ("see Section 4.10", "under Section 4.10", True),
        ("half a dozen chairs", "order a dozen chairs", False),
        ("a dozen chairs", "order half a dozen chairs", False),
        ("two percent", "charge 2.00 percent", True),
        ("a fee of 2.00%", "charge two percent", True),
        ("Section 5.1, 2.50 percent", "charge 2.5 percent", True),
        ("Bylaws 5.1", "under Sec. 5.10", False),
        ("a half-dozen chairs", "order half a dozen chairs", True),
        ("twenty first-class stamps", "buy 20 stamps", True),
        ("work by the 3rd party", "bill on the 3rd of each month", False),
        ("on the 3rd floor", "bill on the 3rd of each month", False),
        ("the fifth bid", "pay by the 5th.", False),
        ("the last bid", "bill on the last day of each month", False),
        ("the last day of the month", "bill on the last day of each month", True),
        ("a fee of 5.10 percent", "under Section 5.1", False),
        ("see Section 5.1", "charge 5.10 percent", False),
        ("due on the 15th DESCRIPTION: dues", "bill on the 15th of each month", True),
        ("due on the 15th", "pay by the 15th and post it", True),
        ("First, paint. Second, clean.", "finish by the 2nd.", False),
        ("the first of the two bids", "bill on the 1st of each month", False),
        ("the twenty-first bid", "order 20 signs", False),
        ("the 21st bid", "accept the twenty-first bid", True),
        ("the first aid kit", "bill on the 1st of each month", False),
        ("a third party", "accept the 3rd bid", False),
        ("the 3rd party", "extend it by 3 weeks", False),
        ("the twenty-first bid", "accept the 21st bid", True),
        ("the twenty-first bid", "accept the 1st bid", False),
        ("due on the twenty-first of each month", "bill on the first of each month", False),
        ("due on the twenty-first of each month", "bill on the 1st of each month", False),
        ("due on the twenty-first of each month", "bill on the twenty-first of each month", True),
    ],
)
def test_a_number_written_another_way_is_the_same_number(given, clause, same):
    """#495 SIR-525."""
    assert (
        motion_draft._check(clause, given, {}) == (clause, False)
        if same
        else (motion_draft._check(clause, given, {})[1] is True)
    )


def test_a_refused_form_keeps_what_was_typed(client, live_w):  # noqa: F811
    """#495 SIR-504: sent, edited or voted on with a blank, the page comes back with the words."""
    board = live_w["board"][0]
    item = agenda.add_item(title="Paint the fence", needs_decision=True, actor=board)
    client.force_login(board)
    url = reverse("agenda_item", args=[item.pk])
    text = "The Board approves painting by [fill in: name]."
    sent = client.post(url, {"action": "send", "path": "consent", "motion_text": text})
    page = sent.content.decode()
    assert sent.status_code == 400 and "Fill in the blanks" in page and text in page
    edited = {"action": "edit", "title": " ", "kind": "other", "description": "Two coats, white."}
    page = client.post(url, edited).content.decode()
    assert "Two coats, white." in page and 'id="edit" open' in page
    item.refresh_from_db()
    assert item.title == "Paint the fence" and item.state == "proposed"
    # An unsaved motion stays in the edit form, out of the box that is sent.
    edited["motion_text"] = "The Board approves purple paint."
    assert client.post(url, edited).content.decode().count("purple paint") == 1
    # The portal put new figures in the motion: the box has those, not the refused old words.
    agenda._note_replaced(item, "The Board approves $100.", "The Board approves $200.")
    item.motion_text = "The Board approves $200."
    item.save(update_fields=["motion_text"])
    old = {"motion_text": "The Board approves $100.", "title": item.title}
    page = client.post(url, edited | {"needs_decision": "on"} | old).content.decode()
    assert "The Board approves $200." in page and "The Board approves $100." not in page
    # The item was withdrawn meanwhile: the form is gone, the words are still there to copy.
    agenda.withdraw_item(item, actor=board)
    page = client.post(url, edited | {"title": "Paint"}).content.decode()
    assert 'data-testid="typed-words"' in page and "Two coats, white." in page


def test_a_new_title_with_a_blank_is_refused_on_a_meeting(live_w):  # noqa: F811
    """#507: the portal's own words carry the title into the motion."""
    board = live_w["board"][0]
    later = governance.create_meeting(
        title="Next meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=board,
    )
    item = agenda.add_item(
        title="Paint the fence",
        needs_decision=True,
        meeting=later,
        motion_text=motion_draft.default_text("Paint the fence"),
        actor=board,
    )
    with pytest.raises(agenda.AgendaError, match="Fill in the blanks"):
        agenda.update_item(
            item,
            title="Paint [fill in: what]",
            description="",
            motion_text=item.motion_text,
            needs_decision=True,
            private=False,
            actor=board,
        )
    item.refresh_from_db()
    assert item.title == "Paint the fence"
