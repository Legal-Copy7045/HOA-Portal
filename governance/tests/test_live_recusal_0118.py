"""0.118.0, Aikido #12 (owner 2026-12-16): a board member whose own matter
an item is reads only its title in the live meeting and in the minutes
under review, as in their packet copy (D197); the chair runs it as before."""

from __future__ import annotations

import pytest
from django.urls import reverse

from governance import live_minutes
from governance.models import LiveMinutes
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
