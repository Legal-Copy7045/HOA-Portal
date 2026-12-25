"""0.118.0, Aikido #12 (owner 2026-12-16): a board member whose own matter
an item is reads only its title in the live meeting and in the minutes
under review, as in their packet copy (D197); the chair runs it as before."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from core.scoping import system_access
from governance import agenda, live_chair, live_minutes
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


def _whole_executive(w):
    from governance.models import MeetingKind

    b = w["board"]
    m, c = _running(w)
    _item(m, b[0], title=TITLE, private=True, lot=w["lots"][1])  # b[1]'s own home
    _item(m, b[0], title="Fictional contract talks", private=True)
    type(m).objects.filter(pk=m.pk).update(kind=MeetingKind.EXECUTIVE)
    m.refresh_from_db()
    return m, c, b


def test_a_whole_executive_sessions_minutes_have_the_chairs_notes(w):
    """#512: they are saved as the private notes, which its minutes left out."""
    from governance.models_live import LiveMeeting

    m, _c, b = _whole_executive(w)
    LiveMeeting.objects.filter(meeting=m).update(private_notes=NOTE)
    text, private = live_minutes.assemble_texts(m)
    assert f"General: {NOTE}" in text and private == ""
    assert NOTE not in live_minutes.text_for(m, b[1], text)
    assert live_minutes.text_for(m, b[2], text) == text


def test_shared_items_stay_hidden_however_the_chair_edits_their_heading(w):
    """0.168.0 SIR-001/SIR-521: a reworded heading, or a blank line more, showed them."""
    from governance.models_live import ActionItem

    m, _c, b = _whole_executive(w)
    ActionItem.objects.create(
        meeting=m, text="Call the attorney", assignee=b[0], due_on=m.starts_at.date(),
        private=True, created_by=b[0],
    )  # fmt: skip
    text = live_minutes.assemble_texts(m)[0]
    assert "Action items:\n- Call the attorney" in text
    spaced = text.replace("\n\nAction items:", "\n\n \n\nAction items:")
    mine = live_minutes.text_for(m, b[1], spaced)
    assert "Fictional contract talks" in mine and "Call the attorney" not in mine
    renamed = text.replace("Action items:", "To do:")
    assert live_minutes.text_for(m, b[1], renamed) == live_minutes.WITHHELD_ALL


def test_an_items_own_paragraph_never_hides_the_items_after_it(w):
    """0.168.0 SIR-522: one that began "General:" was taken for the shared notes."""
    m, _c, b = _whole_executive(w)
    text = (
        f"1. {TITLE}\n{NOTE}\n\nGeneral: about the fence\n\n"
        "2. Fictional contract talks\nAgreed.\n\nAdjourned 8:00 PM."
    )
    mine = live_minutes.text_for(m, b[1], text)
    assert "Agreed." in mine and "about the fence" not in mine and NOTE not in mine
    # The last item's heading reworded: nobody can tell which the paragraph is.
    lost = text.replace("2. Fictional contract talks", "2. Talks")
    assert live_minutes.text_for(m, b[1], lost) == live_minutes.WITHHELD_ALL


def test_a_recused_member_who_takes_the_chair_reads_nothing_private_about_their_matter(w):
    """#512 EXP-002 (owner 2026-12-23: never their own matter): Take the chair showed the
    notes, the count and the shared executive notes to the member they were about."""
    from governance import live_chair
    from governance.models_live import LiveMeeting

    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title=TITLE, private=True, lot=w["lots"][1])  # b[1]'s own home
    other = _item(m, b[0], title="Fictional contract talks", private=True)
    _post(c[0], m, "phase", executive="1")
    _vote_through(m, c, item, choices=("approve", None, "approve"))
    _post(c[0], m, "save_item", xhr=True, item=item.pk, notes=NOTE)
    _post(c[0], m, "save_general", xhr=True, general="Shared notes.")
    LiveMeeting.objects.filter(meeting=m).update(chair=b[1])
    url = reverse("meeting_live", args=[m.pk]) + "?part=1"
    page = c[1].get(url).content.decode()
    assert "You're recused" in page and "live-general-withheld" in page
    for secret in (NOTE, "Shared notes.", "For 2"):
        assert secret not in page
    with pytest.raises(live_chair.LiveMeetingError, match="your own matter"):
        live_chair.save_general(m, "Mine now", actor=b[1])
    assert LiveMeeting.objects.get(meeting=m).private_notes == "Shared notes."
    # The rest of the chair's job goes on: the next item, with its notes.
    _post(c[1], m, "item", item=other.pk)
    page = c[1].get(url).content.decode()
    assert "Discussion notes" in page and "live-general-withheld" in page
    # Another member in the chair has it all.
    LiveMeeting.objects.filter(meeting=m).update(chair=b[2])
    assert "Shared notes." in c[2].get(url).content.decode()


def test_a_recused_chair_never_edits_or_reads_the_whole_minutes(w):
    """Stand-in SIR-001: ending the meeting gave the chair the private minutes about
    their own matter, to read and to change. Another board member finishes them."""
    from governance.models_live import LiveMeeting

    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title=TITLE, private=True, lot=w["lots"][1])  # b[1]'s own home
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "save_item", xhr=True, item=item.pk, notes=NOTE)
    LiveMeeting.objects.filter(meeting=m).update(chair=b[1])
    _post(c[1], m, "end_review")
    minutes = LiveMinutes.objects.get(meeting=m)
    assert NOTE in minutes.private
    url = reverse("live_minutes", args=[m.pk])
    mine = c[1].get(url).content.decode()
    assert NOTE not in mine and "minutes-save" not in mine
    assert "minutes-chair-recused" in mine
    for step in (
        lambda who: live_minutes.edit(m, text="Mine", private="", actor=who),
        lambda who: live_minutes.send_for_approval(m, mode="now", actor=who),
    ):
        with pytest.raises(live_minutes.MinutesError, match="Only the chair"):
            step(b[1])
    theirs = c[2].get(url).content.decode()
    assert NOTE in theirs and "minutes-save" in theirs
    live_minutes.send_for_approval(m, mode="now", actor=b[2])


def test_the_shared_screen_of_an_executive_session_withholds_the_viewers_own_item(w):
    """Stand-in SIR-002."""
    m, c, _b = _whole_executive(w)
    item = next(r["item"] for r in agenda.numbered(m, board=True) if r["title"] == TITLE)
    item.motion_text = "Resolved: the fictional fence goes."
    item.save()
    _post(c[0], m, "item", item=item.pk)
    url = reverse("meeting_present", args=[m.pk])
    mine = c[1].get(url).content.decode()
    assert "present-own" in mine and "fictional fence goes" not in mine
    from governance.models import AgendaState

    item.state = AgendaState.FAILED
    item.save()
    mine = c[1].get(url).content.decode()
    assert "Not approved" not in mine and "Your own matter" in mine
    assert "Not approved" in c[2].get(url).content.decode()
    assert "fictional fence goes" in c[2].get(url).content.decode()


def test_words_typed_in_the_executive_box_never_reach_the_open_minutes(w):
    """Stand-in SIR-502: an autosave that arrived after the session had ended did."""
    from governance.models_live import LiveMeeting

    m, c = _running(w)
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "save_general", xhr=True, general="Secret talk.", private="1")
    _post(c[0], m, "phase", executive="0")
    _post(c[0], m, "save_general", xhr=True, general="Secret talk, more.", private="1")
    row = LiveMeeting.objects.get(meeting=m)
    assert (row.general_notes, row.private_notes) == ("", "Secret talk.")
    _post(c[0], m, "save_general", xhr=True, general="Open words.", private="0")
    row.refresh_from_db()
    assert row.general_notes == "Open words."


def _ended_with_own(w, outcome=None):
    """A board meeting ended by b[1], with a private item about b[1]'s own home."""
    from governance.models_live import LiveMeeting

    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title=TITLE, private=True, lot=w["lots"][1])
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "save_item", xhr=True, item=item.pk, notes=NOTE)
    if outcome:
        _post(c[0], m, outcome, item=item.pk)
    LiveMeeting.objects.filter(meeting=m).update(chair=b[1])
    _post(c[1], m, "end_review")
    return m, c, item


@pytest.mark.parametrize("withdrawn", [False, True])
def test_a_tabled_private_item_stays_kept_from_a_recused_chair(w, withdrawn):
    """Stand-in SIR-601, SIR-651: a tabled item leaves the meeting, its notes don't."""
    from governance.models import AgendaState

    m, c, item = _ended_with_own(w, "table")
    item.refresh_from_db()
    assert item.meeting_id != m.pk
    if withdrawn:
        with system_access("test"):
            type(item).objects.filter(pk=item.pk).update(state=AgendaState.WITHDRAWN)
    minutes = LiveMinutes.objects.get(meeting=m)
    assert NOTE in minutes.private and live_minutes.kept_from(m, w["board"][1])
    page = c[1].get(reverse("live_minutes", args=[m.pk])).content.decode()
    assert NOTE not in page and "minutes-save" not in page
    with pytest.raises(live_minutes.MinutesError, match="Only the chair"):
        live_minutes.edit(m, text="Mine", private="", actor=w["board"][1])


def test_another_member_finds_the_minutes_the_chair_cannot_finish(w):
    """Stand-in SIR-606, SIR-653."""
    from core import my_items

    m, _c, _i = _ended_with_own(w)

    def told(user):
        return [i for i in my_items.items_for(user) if i.title.startswith("Check and send the min")]

    assert told(w["board"][2]) and not told(w["board"][1])
    live_minutes.send_for_approval(m, mode="now", actor=w["board"][2])
    assert not told(w["board"][2])


def test_minutes_everyone_is_recused_from_can_still_be_finished(w, monkeypatch):
    """Stand-in SIR-652: with a private item about each member, nobody could send them."""
    m, c, _i = _ended_with_own(w)
    b = w["board"]
    monkeypatch.setattr(live_minutes, "_nobody_free", lambda meeting: True)
    url = reverse("live_minutes", args=[m.pk])
    page = c[1].get(url).content.decode()
    assert "minutes-save" in page and "minutes-send" in page and NOTE not in page
    before = LiveMinutes.objects.get(meeting=m)
    live_minutes.edit(m, text="Corrected.", private="Mine", actor=b[1])
    after = LiveMinutes.objects.get(meeting=m)
    assert after.text == "Corrected." and after.private == before.private
    live_minutes.send_for_approval(m, mode="now", actor=b[1])


def test_minutes_changed_by_another_member_are_never_overwritten(w):
    """Stand-in SIR-654."""
    m, c, _i = _ended_with_own(w)
    url = reverse("live_minutes", args=[m.pk])
    seen = c[2].get(url).context["version"]
    live_minutes.edit(m, text="First.", private="", seen=seen, actor=w["board"][2])
    page = c[2].post(url, {"action": "edit", "text": "Second.", "seen": seen}, follow=True)
    shown = page.content.decode()
    assert "changed since you opened this page" in shown and "minutes-typed" in shown
    assert "Second." in shown  # to copy (SIR-705)
    page = c[2].post(url, {"action": "send", "mode": "now", "seen": seen}, follow=True)
    minutes = LiveMinutes.objects.get(meeting=m)
    assert minutes.text == "First." and minutes.sent_at is None


def test_an_item_withdrawn_during_the_meeting_still_keeps_its_subject_out(w):
    """Stand-in SIR-702: the shared executive notes may already speak of it."""
    from governance.models_live import LiveMeeting

    m, c = _running(w)
    b = w["board"]
    item = _item(m, b[0], title=TITLE, private=True, lot=w["lots"][1])
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "save_general", xhr=True, general=NOTE, private="1")
    agenda.withdraw_item(item, actor=b[0])
    assert agenda.private_notes_withheld(m, b[1]) and not agenda.private_notes_withheld(m, b[2])
    LiveMeeting.objects.filter(meeting=m).update(chair=b[1])
    with pytest.raises(live_chair.LiveMeetingError):
        live_chair.save_general(m, "Mine", private=True, actor=b[1])
    _post(c[1], m, "end_review")
    assert NOTE in LiveMinutes.objects.get(meeting=m).private
    assert NOTE not in c[1].get(reverse("live_minutes", args=[m.pk])).content.decode()


def test_the_filed_private_minutes_are_withheld_as_the_page_is(w):
    """Stand-in SIR-701: a tabled item withdrawn since left the PDF open to its subject."""
    from documents.models import Document
    from governance.models import AgendaState
    from governance.models_live import MinutesWithheld

    m, _c, item = _ended_with_own(w, "table")
    with system_access("test"):
        type(item).objects.filter(pk=item.pk).update(state=AgendaState.WITHDRAWN)
    b = w["board"]
    live_minutes.send_for_approval(m, mode="next", actor=b[2])
    held = MinutesWithheld.objects.filter(meeting=m)
    assert {x.member_id for x in held} == {b[1].pk}
    doc = held.first().document_id
    assert not Document.objects.for_user(b[1]).filter(pk=doc).exists()
    assert Document.objects.for_user(b[2]).filter(pk=doc).exists()


@pytest.mark.parametrize("own", [False, True])
def test_minutes_of_a_chair_who_cannot_sign_in_are_finished_by_another(w, own):
    """Stand-in SIR-703."""
    from core import my_items

    b = w["board"]
    m, _c, item = _ended_with_own(w)
    if not own:
        with system_access("test"):
            type(item).objects.filter(pk=item.pk).update(subject_lot=w["lots"][0])
    type(b[1]).objects.filter(pk=b[1].pk).update(is_active=False)
    assert live_minutes.to_finish(b[2]) and my_items.items_for(b[2])
    live_minutes.edit(m, text="Checked.", actor=b[2])
    live_minutes.send_for_approval(m, mode="now", actor=b[2])


def test_a_page_without_the_private_box_never_empties_it(w):
    """Stand-in SIR-706."""
    m, c, _i = _ended_with_own(w)
    url = reverse("live_minutes", args=[m.pk])
    c[2].post(url, {"action": "edit", "text": "Open part."})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert minutes.text == "Open part." and NOTE in minutes.private


def test_an_executive_sessions_minutes_take_a_correction_from_a_recused_member(w, monkeypatch):
    """Stand-in SIR-704: with everyone recused, a disputed vote held them for good."""
    from governance.models_live import LiveMeeting

    m, c, b = _whole_executive(w)
    LiveMeeting.objects.filter(meeting=m).update(chair=b[1])
    _post(c[1], m, "end_review")
    monkeypatch.setattr(live_minutes, "_nobody_free", lambda meeting: True)
    url = reverse("live_minutes", args=[m.pk])
    page = c[1].get(url).content.decode()
    assert "minutes-correction" in page and "minutes-save" not in page
    before = LiveMinutes.objects.get(meeting=m).text
    c[1].post(url, {"action": "edit", "text": "The vote was\n\nAdjourned 9:15 PM.\n\ntwo to one."})
    after = LiveMinutes.objects.get(meeting=m).text
    assert after == before + "\n\nCorrection: The vote was\nAdjourned 9:15 PM.\ntwo to one."
    # 0.177.1 SIR-501: whoever added it reads it back, after the adjournment; to another
    # member kept from a part, only that there is one.
    page = c[1].get(url).content.decode()
    assert "two to one" in page and "Adjourned " in page and NOTE not in page
    agenda.AgendaItem.objects.unscoped("t").filter(meeting=m).update(subject_lot=w["lots"][2])
    other = live_minutes.text_for(m, b[2], after)
    assert "two to one" not in other and "Correction:" in other and "Adjourned " in other
    # The next to correct them reads their own, not the one before (SIR-554).
    LiveMinutes.objects.filter(meeting=m).update(edited_by=b[2])
    other = live_minutes.text_for(m, b[2], after + "\n\nCorrection: Three to none.")
    assert "Three to none." in other and "two to one" not in other


def _shared_note(w, **item):
    """A running board meeting whose shared executive notes speak of b[1]'s own home."""
    m, c = _running(w)
    row = _item(m, w["board"][0], title=TITLE, lot=w["lots"][1], **item)
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "save_general", xhr=True, general=NOTE, private="1")
    return m, c, row


@pytest.mark.parametrize("how", ["taken off", "sent again", "by consent"])
def test_an_item_that_leaves_a_running_meeting_still_keeps_its_subject_out(w, how):
    """0.177.1 EXP-001: only a withdrawn item did."""
    from governance.models import AgendaState, DecisionPath, LiveMeeting
    from governance.tests.test_meetings_0131 import _meeting

    m, c, item = _shared_note(w, private=True)
    b = w["board"]
    if how == "taken off":
        agenda.remove_from_meeting(item, actor=b[0])
    else:
        with system_access("test"):
            type(item).objects.filter(pk=item.pk).update(state=AgendaState.FAILED)
        item.refresh_from_db()
        if how == "sent again":
            agenda.send(
                item,
                path=DecisionPath.MEETING,
                motion_text="Moved: decide it.",
                meeting=_meeting(b[0], ago=-5),
                actor=b[0],
            )
        else:
            agenda.send(
                item, path=DecisionPath.CONSENT, motion_text="Moved: decide it.", actor=b[0]
            )
    item.refresh_from_db()
    assert item.meeting_id != m.pk
    assert agenda.private_notes_withheld(m, b[1]) and not agenda.private_notes_withheld(m, b[2])
    LiveMeeting.objects.filter(meeting=m).update(chair=b[1])
    assert NOTE not in c[1].get(reverse("meeting_live", args=[m.pk])).content.decode()
    _post(c[1], m, "end_review")
    assert NOTE in LiveMinutes.objects.get(meeting=m).private
    assert NOTE not in c[1].get(reverse("live_minutes", args=[m.pk])).content.decode()


@pytest.mark.parametrize("how", ["withdrawn", "tabled"])
def test_the_meeting_pages_minutes_step_keeps_the_same_notes_back(w, how):
    """0.177.1 BUG-001, BUG-002: it asked only about the items still on the agenda."""
    m, c, item = _shared_note(w, private=True)
    b = w["board"]
    if how == "withdrawn":
        agenda.withdraw_item(item, actor=b[0])
    else:
        _post(c[0], m, "item", item=item.pk)
        _post(c[0], m, "table", item=item.pk)
    _post(c[0], m, "end_review")
    MeetingMinutesNotes.objects.update_or_create(
        meeting=m, defaults={"private_notes": NOTE, "updated_by": b[0]}
    )
    assert agenda.minutes_draft(m, viewer=b[1])["private_notes_withheld"]
    assert not agenda.minutes_draft(m, viewer=b[2])["private_notes_withheld"]
    assert not agenda.minutes_draft(m)["private_notes_withheld"]
    url = reverse("meeting_detail", args=[m.pk])
    assert NOTE not in c[1].get(url).content.decode()


def test_a_private_action_on_a_public_item_keeps_the_shared_notes_back(w):
    """0.177.1 EXP-003: the minutes had it so, the notes did not."""
    m, _c, item = _shared_note(w)
    b = w["board"]
    assert not agenda.private_notes_withheld(m, b[1])
    live_chair.add_action(
        m,
        item_id=item.pk,
        text="Ask the lawyer.",
        assignee_id=b[0].pk,
        due_on=timezone.localdate(),
        actor=b[0],
    )
    assert agenda.private_notes_withheld(m, b[1]) and not agenda.private_notes_withheld(m, b[2])


def test_a_private_consent_never_locks_minutes_that_say_nothing_of_it(w, monkeypatch):
    """0.177.1 SIR-502: an owners' meeting's minutes have no board-only part."""
    m, c, _item_row = _shared_note(w)
    b = w["board"]
    _post(c[0], m, "save_general", xhr=True, general="", private="1")
    _post(c[0], m, "end_review")
    about_me = _item(m, b[0], title="Consent about a home", private=True, lot=w["lots"][1])
    with system_access("test"):
        type(about_me).objects.filter(pk=about_me.pk).update(meeting=None, subject_lot=w["lots"][1])
    about_me.refresh_from_db()
    monkeypatch.setattr(agenda, "actions_without_meeting", lambda meeting: [about_me])
    assert agenda.private_notes_withheld(m, b[1])
    LiveMinutes.objects.filter(meeting=m).update(private="")
    with system_access("test"):
        type(about_me).objects.filter(meeting=m).update(subject_lot=None)
    assert not live_minutes.kept_from(m, b[1])
    LiveMinutes.objects.filter(meeting=m).update(private="Something")
    assert live_minutes.kept_from(m, b[1])


def test_minutes_of_a_chair_no_longer_on_the_board_are_another_members_task(w):
    """0.177.1 SIR-503: with a login that still works nobody was told, and the reason given
    was always the chair's own matter."""
    from community.models import BoardSeat
    from core import my_items

    _m, _c, item = _ended_with_own(w)
    b = w["board"]
    detail = "A private item is the chair's own matter, so another board member does it"

    def told():
        rows = my_items.items_for(b[2])
        return [i.detail for i in rows if i.title.startswith("Check and send the min")]

    assert told() == [detail]
    with system_access("test"):
        type(item).objects.filter(pk=item.pk).update(subject_lot=w["lots"][0])
    assert told() == []
    with system_access("test"):
        BoardSeat.objects.filter(person__user=b[1]).update(
            ended_on=timezone.localdate(), end_reason="resigned"
        )
    assert told() == ["The chair can't finish them any more, so another board member does it"]


def test_only_members_who_may_adopt_count_as_free_to_finish_the_minutes(w, monkeypatch):
    """0.177.1 SIR-507: one who can't finish them held them for good."""
    m, _c, _i = _ended_with_own(w)
    b = w["board"]
    monkeypatch.setattr(live_minutes, "kept_from", lambda meeting, u: u.pk != b[2].pk)
    assert not live_minutes._nobody_free(m)
    real = live_minutes.can
    monkeypatch.setattr(
        live_minutes,
        "can",
        lambda u, a: not (u.pk == b[2].pk and a == "minutes.adopt") and real(u, a),
    )
    assert live_minutes._nobody_free(m)
    # A chair who may not adopt them never holds them for the others (SIR-551).
    monkeypatch.setattr(live_minutes, "kept_from", lambda meeting, u: False)
    monkeypatch.setattr(live_minutes, "can", lambda u, a: u.pk != b[1].pk and real(u, a))
    assert live_minutes.to_finish(b[2])


def test_the_count_of_approved_items_leaves_out_ones_own_matter(w):
    """0.177.1 SIR-509: it told the outcome the row withheld."""
    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title="Fence at 2 Alpha Way", private=True, lot=w["lots"][1])
    _post(c[0], m, "phase", executive="1")
    _vote_through(m, c, item, choices=("approve", None, "approve"))
    url = reverse("meeting_live", args=[m.pk])
    assert c[1].get(url).context["progress"]["approved"] == 0
    assert c[2].get(url).context["progress"]["approved"] == 1


def test_an_executive_sessions_item_made_public_later_still_keeps_its_subject_out(w):
    """0.177.1 SIR-555."""
    m, c, b = _whole_executive(w)
    _post(c[0], m, "end_review")
    agenda.AgendaItem.objects.unscoped("t").filter(title=TITLE).update(private=False)
    assert agenda.private_notes_withheld(m, b[1]) and not agenda.private_notes_withheld(m, b[2])


def test_the_approved_text_on_minutes_attached_earlier_is_withheld_too(w):
    """#597: filed as a new version of what was attached before the member stepped aside."""
    from documents.models import Document
    from governance.models_live import MinutesWithheld

    m, c, b = _whole_executive(w)
    earlier = agenda._file_pdf(
        live_minutes._pdf("Earlier minutes", "Typed earlier."),
        title="Earlier minutes",
        filename="earlier.pdf",
        folder=agenda._folder(agenda.BOARD_FOLDER, "board"),
        earlier=None,
        actor=b[0],
        request=None,
    )
    type(m).objects.filter(pk=m.pk).update(minutes_document=earlier)
    _post(c[0], m, "end_review")
    live_minutes.send_for_approval(m, mode="now", actor=b[0])
    assert not MinutesWithheld.objects.filter(document=earlier).exists()  # only once published
    for member in (b[0], b[2]):
        minutes = LiveMinutes.objects.get(meeting=m)
        live_minutes.approve(m, sha=minutes.sha256, actor=member)
    m.refresh_from_db()
    earlier.refresh_from_db()
    assert m.minutes_document_id == earlier.pk and earlier.versions.count() == 2
    assert not Document.objects.for_user(b[1]).filter(pk=earlier.pk).exists()
    assert Document.objects.for_user(b[2]).filter(pk=earlier.pk).exists()
