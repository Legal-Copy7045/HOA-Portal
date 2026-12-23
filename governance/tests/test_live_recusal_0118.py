"""0.118.0, Aikido #12 (owner 2026-12-16): a board member whose own matter
an item is reads only its title in the live meeting and in the minutes
under review, as in their packet copy (D197); the chair runs it as before."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from governance import agenda, live_minutes
from governance.models import LiveMinutes, MeetingMinutesNotes
from governance.tests.test_live_meeting_090 import _item, _post, _running, _vote_through
from governance.tests.test_live_meeting_090 import w as w

pytestmark = pytest.mark.django_db

TITLE = "Fictional fence question"
NOTE = "Fictional neighbor complaint details."


def _own_item_meeting(w):
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title=TITLE, lot=w["lots"][1])  # b[1]'s own home
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "save_item", xhr=True, item=item.pk, notes=NOTE)
    return m, c, item


def test_the_live_page_shows_a_recused_member_the_title_only(w):
    m, c, _item_row = _own_item_meeting(w)
    url = reverse("meeting_live", args=[m.pk]) + "?part=1"
    mine = c[1].get(url).content.decode()
    assert TITLE in mine and "You're recused" in mine
    assert f"Moved: {TITLE}." not in mine
    other = c[2].get(url).content.decode()
    assert f"Moved: {TITLE}." in other and "You're recused" not in other
    # The open vote: the recused member sees no motion text either.
    _post(c[0], m, "open_vote")
    mine = c[1].get(url).content.decode()
    assert f"Moved: {TITLE}." not in mine and "You don't vote on it" in mine


def test_the_minutes_under_review_withhold_the_item_from_a_recused_member(w):
    m, c, _item_row = _own_item_meeting(w)
    _post(c[0], m, "end_review")
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "now"})
    assert NOTE in LiveMinutes.objects.get(meeting=m).text
    mine = c[1].get(review).content.decode()
    assert TITLE in mine and NOTE not in mine
    assert "You&#x27;re recused" in mine or "You're recused" in mine
    other = c[2].get(review).content.decode()
    assert NOTE in other
    # A heading the chair rewrote can't be matched: nothing is shown.
    minutes = LiveMinutes.objects.get(meeting=m)
    text = minutes.text.replace(TITLE, "Renamed item")
    assert live_minutes.text_for(m, w["board"][1], text) == live_minutes.WITHHELD_ALL


def test_the_draft_minutes_filed_in_the_library_are_withheld_from_a_recused_member(w):
    """0.118 review BUG-003: the filed draft (next-meeting approval) carries
    the whole text, so a member recused from an item never reads it in the
    library; the other members do."""
    from documents.models import Document

    m, c, _item_row = _own_item_meeting(w)
    _post(c[0], m, "end_review")
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "next"})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert minutes.document_id
    recused, other = w["board"][1], w["board"][2]
    assert not Document.objects.for_user(recused).filter(pk=minutes.document_id).exists()
    assert Document.objects.for_user(other).filter(pk=minutes.document_id).exists()
    assert c[1].get(reverse("document_detail", args=[minutes.document_id])).status_code == 404
    assert c[2].get(reverse("document_detail", args=[minutes.document_id])).status_code == 200


def test_a_general_paragraph_after_a_withheld_item_stays_hidden(w):
    """0.118 review BUG-004: only a real section heading ends the hiding, so
    a paragraph of the item's notes that begins "General" stays withheld."""
    m, c, _item_row = _own_item_meeting(w)
    _post(c[0], m, "end_review")
    text = LiveMinutes.objects.get(meeting=m).text.replace(
        NOTE, NOTE + "\n\nGeneral discussion of the fictional fence."
    )
    assert "General discussion" in text
    shown = live_minutes.text_for(m, w["board"][1], text)
    assert TITLE in shown and "General discussion" not in shown
    assert "General discussion" in live_minutes.text_for(m, w["board"][2], text)


def test_a_closed_private_vote_shows_a_recused_member_the_title_only(w):
    """0.118 Aikido PR comment: the Results list withholds a private item's
    count and named votes from the member whose own matter it is."""
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title="Fence at 2 Alpha Way", private=True, lot=w["lots"][1])
    _post(c[0], m, "phase", executive="1")
    _vote_through(m, c, item, choices=("approve", None, "approve"))
    url = reverse("meeting_live", args=[m.pk]) + "?part=1"
    mine = c[1].get(url).content.decode()
    assert 'data-testid="live-result-recused"' in mine and "For 2" not in mine
    other = c[2].get(url).content.decode()
    assert "For 2" in other and 'data-testid="live-result-recused"' not in other
    assert "For 2" in c[0].get(url).content.decode()  # the chair


def test_a_member_recused_after_the_draft_was_filed_is_withheld_when_it_is_edited(w):
    """0.118 Aikido PR comment: an edit refiles the draft and withholds it
    from members recused since it was first filed."""
    from documents.models import Document
    from governance.models import AgendaItem

    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title=TITLE)
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "end_review")
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "next"})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert Document.objects.for_user(b[1]).filter(pk=minutes.document_id).exists()
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(subject_lot=w["lots"][1])
    c[0].post(review, {"action": "edit", "text": minutes.text + "\nA correction."})
    assert not Document.objects.for_user(b[1]).filter(pk=minutes.document_id).exists()


def test_an_executive_action_on_a_public_item_is_withheld_from_its_recused_member(w):
    """#456: it stood in the board-only part without its item, so nothing
    kept it from the member the item is about."""
    from governance.models_live import ActionItem

    m, c, item = _own_item_meeting(w)
    other_item = _item(m, w["board"][0], title="Fictional mowing")
    due = m.starts_at.date()
    for text, about in (("Write to the fence owner", item), ("Call the mower", other_item)):
        ActionItem.objects.create(
            meeting=m, item=about, text=text, assignee=w["board"][0], due_on=due, private=True,
            created_by=w["board"][0],
        )  # fmt: skip
    _post(c[0], m, "end_review")
    minutes = LiveMinutes.objects.get(meeting=m)
    assert "Write to the fence owner" not in minutes.text
    assert TITLE in minutes.private and "Write to the fence owner" in minutes.private
    mine = live_minutes.text_for(m, w["board"][1], minutes.private, private=True)
    assert "Write to the fence owner" not in mine and live_minutes.RECUSED_LINE in mine
    assert "Call the mower" in mine
    theirs = live_minutes.text_for(m, w["board"][2], minutes.private, private=True)
    assert "Write to the fence owner" in theirs


def test_the_meeting_pages_draft_minutes_show_a_recused_member_the_title_only(w):
    """CodeRabbit templates-5 F001 and F003: the workspace's draft minutes gave a recused
    member the private item's outcome and votes, and the executive session notes."""
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title=TITLE, private=True, lot=w["lots"][1])  # b[1]'s own home
    _post(c[0], m, "phase", executive="1")
    _vote_through(m, c, item, choices=("approve", None, "approve"))
    agenda.save_minutes_notes(m, public_notes="Public.", private_notes=NOTE, actor=b[0])
    url = reverse("meeting_detail", args=[m.pk]) + "?step=minutes"

    def draft(client):
        return client.get(url).content.decode().split('id="minutes-draft"', 1)[1]

    mine, other = draft(c[1]), draft(c[2])
    assert TITLE in mine and "your own matter" in mine
    assert " for, " not in mine and NOTE not in mine
    assert " for, " in other and NOTE in other
    # Saving the public notes leaves the notes they can't read as they were.
    agenda.save_minutes_notes(m, public_notes="Corrected.", private_notes="", actor=b[1])
    notes = MeetingMinutesNotes.objects.get(meeting=m)
    assert notes.public_notes == "Corrected." and notes.private_notes == NOTE
    # Nor does a page that didn't show the box, for a member who may read them now.
    agenda.save_minutes_notes(m, public_notes="Again.", private_notes=None, actor=b[0])
    notes.refresh_from_db()
    assert notes.public_notes == "Again." and notes.private_notes == NOTE
    # The chair, and the record filed at publication, have it all.
    assert NOTE in draft(c[0])
    assert agenda.minutes_draft(m)["private"][0]["decision"] is not None


def test_an_action_item_of_a_members_own_matter_is_another_members(w):
    """CodeRabbit governance F021: a member could read and finish an action item about
    their own matter, also one assigned to them; the packet already left it out."""
    from governance import live_chair
    from governance.models import ActionItem

    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title=TITLE, lot=w["lots"][1])  # b[1]'s own home
    action = ActionItem.objects.create(
        meeting=m,
        item=item,
        text="Write to the home about the fence",
        assignee=b[1],
        due_on=m.starts_at.date(),
        created_by=b[0],
    )
    url = reverse("action_item", args=[action.pk])
    assert c[1].get(url).status_code == 404 and c[1].post(url).status_code == 404
    assert live_chair.my_actions(b[1]) == []
    with pytest.raises(agenda.AgendaError, match="another board member"):
        live_chair.finish_action(action.pk, actor=b[1])
    assert c[2].get(url).status_code == 200
    c[2].post(url)
    action.refresh_from_db()
    assert action.done_by_id == b[2].pk
    # Nor is one given to them: they could neither read nor finish it.
    with pytest.raises(live_chair.LiveMeetingError, match="own matter"):
        live_chair.add_action(
            m,
            text="Call the owner",
            assignee_id=b[1].pk,
            due_on=timezone.localdate(),
            item_id=item.pk,
            actor=b[0],
        )


def test_the_sole_board_members_own_action_item_stays_listed_and_is_recorded():
    """D177: without a fresh check it is still listed; finishing it makes the
    "approved alone" record."""
    from community.tests.factories import LotFactory, make_member
    from core.models import SoloApproval
    from core.tests.test_sole_board import fresh, stale
    from governance import live_chair
    from governance.models import ActionItem, Meeting, MeetingKind

    lot = LotFactory()
    sole = make_member(board=True, lots=[lot])
    meeting = Meeting.objects.create(
        title="Board meeting", kind=MeetingKind.BOARD, starts_at=timezone.now(), created_by=sole
    )
    item = _item(meeting, sole, title=TITLE, lot=lot)
    action = ActionItem.objects.create(
        meeting=meeting,
        item=item,
        text="Write to the home about the fence",
        assignee=sole,
        due_on=timezone.localdate(),
        created_by=sole,
    )
    assert live_chair.my_actions(sole) == [action]
    with pytest.raises(agenda.AgendaError):
        live_chair.finish_action(action.pk, actor=sole, request=stale(sole))
    before = SoloApproval.objects.count()
    live_chair.finish_action(action.pk, actor=sole, request=fresh(sole))
    assert SoloApproval.objects.count() == before + 1
    # Nor are the executive session notes kept from them (SIR-6102).
    _item(meeting, sole, title=TITLE, private=True, lot=lot)
    assert not agenda.private_notes_withheld(meeting, sole)


def test_the_live_minutes_keep_the_shared_executive_notes_from_a_recused_member(w):
    """0.168.0 EXP-001: with another private item after their own, a recused member read the
    chair's executive session notes, which are about every private item."""
    from governance.models_live import ActionItem, LiveMeeting

    b = w["board"]
    m, c = _running(w)
    _item(m, b[0], title=TITLE, private=True, lot=w["lots"][1])  # b[1]'s own home
    _item(m, b[0], title="Fictional contract talks", private=True)
    LiveMeeting.objects.filter(meeting=m).update(private_notes=f"{NOTE}\n\nSecond part.")
    ActionItem.objects.create(
        meeting=m, text="Call the attorney", assignee=b[0], due_on=m.starts_at.date(),
        private=True, created_by=b[0],
    )  # fmt: skip
    _post(c[0], m, "end_review")
    text = LiveMinutes.objects.get(meeting=m).private
    mine = live_minutes.text_for(m, b[1], text, private=True)
    assert "Fictional contract talks" in mine and "General (executive session)" in mine
    for secret in (NOTE, "Second part.", "Call the attorney"):
        assert secret in text and secret not in mine
    assert live_minutes.text_for(m, b[2], text, private=True) == text
    # A paragraph that reads like another item's heading, or a heading the chair rewrote.
    again = text.replace("Second part.", "2. Fictional contract talks\n\nSecond part.")
    assert "Second part." not in live_minutes.text_for(m, b[1], again, private=True)
    gone = text.replace("General (executive session)", "Notes")
    assert live_minutes.text_for(m, b[1], gone, private=True) == live_minutes.WITHHELD_ALL


def test_a_whole_executive_sessions_action_items_are_kept_from_a_recused_member(w):
    """0.168.0 SIR-513: there they stand under the plain "Action items:"."""
    from governance.models import MeetingKind

    b = w["board"]
    m, _c = _running(w)
    _item(m, b[0], title=TITLE, private=True, lot=w["lots"][1])  # b[1]'s own home
    _item(m, b[0], title="Fictional contract talks", private=True)
    type(m).objects.filter(pk=m.pk).update(kind=MeetingKind.EXECUTIVE)
    m.refresh_from_db()
    text = (
        f"1. {TITLE}\n{NOTE}\n\n2. Fictional contract talks\nAgreed.\n\n"
        "Action items:\n- Call the attorney\n\nAdjourned 8:00 PM."
    )
    mine = live_minutes.text_for(m, b[1], text)
    assert "Agreed." in mine and mine.endswith("Adjourned 8:00 PM.")
    assert NOTE not in mine and "Call the attorney" not in mine
    assert live_minutes.text_for(m, b[2], text) == text
