"""0.72.1 (owner report 2026-12-04): a committee's proposed sender name
shows in the board member's My items. The social committee chair proposed a
name and nothing waited for the board anywhere."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.tests.factories import LotFactory, make_member
from core import item_guide, my_items
from governance import committee_settings as cs
from governance import services as gov

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    board = make_member(board=True)
    other_board = make_member(board=True, lots=[LotFactory(street_address="11 Heron Lane")])
    chair = make_member(lots=[LotFactory(street_address="3 Heron Lane")])
    plain = make_member(lots=[LotFactory(street_address="7 Heron Lane")])
    social = gov.create_committee(name="Social", actor=board)
    gov.appoint_committee_member(social, person=chair.person, role="chair", actor=board)
    gov.appoint_committee_member(social, person=other_board.person, actor=board)
    return {"board": board, "other": other_board, "chair": chair, "plain": plain, "social": social}


def _items(user):
    return [i for i in my_items.items_for(user) if i.area == "Committees"]


def test_the_board_sees_the_waiting_proposal(w):
    cs.propose_sender_name(w["social"], name="Heron Socials", actor=w["chair"])
    for who in ("board", "other"):
        (item,) = _items(w[who])
        assert item.title == "Sender name proposed for Social: Heron Socials"
        assert item.detail == "Accept or decline" and item.tone == "warning"
        assert (
            item.url == reverse("committee_manage", args=[w["social"].pk]) + "#committee-settings"
        )
        # 0.78.0: the board's Committees entry (setup) counts it.
        assert item.nav == "committees_manage" and item.side == "board"
        assert item.icon


def test_the_proposer_never_sees_their_own_proposal(w):
    cs.propose_sender_name(w["social"], name="Heron Socials", actor=w["other"])
    assert _items(w["other"]) == []
    assert len(_items(w["board"])) == 1


def test_a_committee_member_without_committee_manage_sees_nothing(w):
    cs.propose_sender_name(w["social"], name="Heron Socials", actor=w["chair"])
    assert _items(w["chair"]) == [] and _items(w["plain"]) == []


def test_it_goes_once_decided(w):
    proposal = cs.propose_sender_name(w["social"], name="Heron Socials", actor=w["chair"])
    assert len(_items(w["board"])) == 1
    cs.decide_sender_proposal(proposal, accept=False, actor=w["board"])
    assert _items(w["board"]) == [] and _items(w["other"]) == []


def test_each_committees_waiting_proposal_is_listed(w):
    garden = gov.create_committee(name="Garden", actor=w["board"])
    gov.appoint_committee_member(garden, person=w["plain"].person, actor=w["board"])
    cs.propose_sender_name(w["social"], name="Heron Socials", actor=w["chair"])
    cs.propose_sender_name(garden, name="Heron Gardens", actor=w["plain"])
    assert {i.title for i in _items(w["board"])} == {
        "Sender name proposed for Social: Heron Socials",
        "Sender name proposed for Garden: Heron Gardens",
    }


def test_the_menu_count_includes_it(w):
    before = my_items.nav_counts(w["board"])
    cs.propose_sender_name(w["social"], name="Heron Socials", actor=w["chair"])
    after = my_items.nav_counts(w["board"])
    assert after["committees_manage"] == before.get("committees_manage", 0) + 1
    assert after["my_items"] == before["my_items"] + 1
    assert my_items.nav_counts(w["chair"]).get("committees_manage", 0) == 0


def test_the_area_has_its_guide_icon_and_group():
    assert "Committees" in my_items.AREAS and "Committees" in item_guide.AREAS
