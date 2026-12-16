"""0.118.0, Aikido #12 (owner 2026-12-16): a board member whose own matter
an item is reads only its title in the live meeting and in the minutes
under review, as in their packet copy (D197); the chair runs it as before."""

from __future__ import annotations

import pytest
from django.urls import reverse

from governance import live_minutes
from governance.models import LiveMinutes
from governance.tests.test_live_meeting_090 import _item, _post, _running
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
