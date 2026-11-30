"""Homes and owners shows roles against the current owners (owner 2026-11-30):
BM for a board member, ARC for an ARC reviewer; nothing for plain owners."""

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


def test_board_member_and_arc_reviewer_are_tagged_against_their_names(client):
    board = make_member(board=True, lots=[LotFactory()])
    make_member(roles=[Role.ARC_REVIEWER], lots=[LotFactory()])
    make_member(lots=[LotFactory()])
    client.force_login(board)
    page = client.get(reverse("lot_list")).content.decode()
    assert page.count('data-testid="role-tag"') == 2
    assert 'title="Board member" data-testid="role-tag">BM</abbr>' in page
    assert 'title="ARC reviewer" data-testid="role-tag">ARC</abbr>' in page


def test_a_former_board_member_carries_no_tag(client):
    from community import services
    from community.tests.factories import days_ago
    from core.policy import SYSTEM

    viewer = make_member(board=True)
    former = make_member(board=True, lots=[LotFactory()])
    from core.scoping import system_access

    with system_access("test"):
        seat = former.person.board_seats.get()
    services.end_board_seat(seat, reason="resigned", ended_on=days_ago(1), actor=SYSTEM)
    client.force_login(viewer)
    page = client.get(reverse("lot_list")).content.decode()
    assert 'data-testid="role-tag"' not in page


def test_owners_cannot_open_homes_and_owners(client):
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(reverse("lot_list")).status_code in (403, 404)
