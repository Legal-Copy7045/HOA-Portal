"""A meeting marked held leaves Coming up and This week (owner, 0.89.0).

"Coming up shouldn't show meetings that are marked as held." The Calendar
still lists a held meeting, labeled Held; Coming up (Board Mode and Homeowner
Mode) and the board's This week skip it as they skip a canceled one."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import dashboard_zones as zones
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(fixed_day):
    from governance.models import Meeting

    board = make_member(board=True, lots=[LotFactory(street_address="1 Held Way")])
    owner = make_member(lots=[LotFactory(street_address="2 Held Way")])
    manager = make_member(roles=[Role.MANAGER])
    morning = timezone.make_aware(datetime.datetime.combine(fixed_day, datetime.time(9)))
    with system_access("test: meetings"):
        held = Meeting.objects.create(
            title="Annual meeting (held this morning)",
            kind="annual",
            starts_at=morning,
            location="Clubhouse",
            created_by=board,
            status="held",
        )
        later = Meeting.objects.create(
            title="Budget workshop (still to come)",
            kind="annual",
            starts_at=morning + datetime.timedelta(days=2),
            location="Clubhouse",
            created_by=board,
        )
    return {"board": board, "owner": owner, "manager": manager, "held": held, "later": later}


def _titles(rows):
    return [r["title"] for r in rows]


def test_coming_up_skips_a_held_meeting_and_keeps_the_next_one(w):
    for who in ("board", "manager"):
        titles = _titles(zones.coming_up(w[who], []))
        assert w["held"].title not in titles, who
        assert w["later"].title in titles, who


def test_this_week_skips_a_held_meeting(w):
    titles = _titles(zones.week_ahead(w["board"], [])["rows"])
    assert w["held"].title not in titles
    assert w["later"].title in titles


def test_homeowner_coming_up_skips_a_held_meeting(w):
    for who in ("owner", "board"):
        titles = _titles(zones.home_coming(w[who]))
        assert w["held"].title not in titles, who
        assert w["later"].title in titles, who


@pytest.mark.parametrize(("who", "mode"), [("board", "board"), ("board", "home"), ("owner", None)])
def test_no_home_page_lists_a_held_meeting(client, w, who, mode):
    client.force_login(w[who])
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    html = client.get(reverse("home")).content.decode()
    assert w["held"].title not in html
    assert w["later"].title in html


def test_the_calendar_still_lists_a_held_meeting_labeled_held(client, w):
    client.force_login(w["owner"])
    html = client.get(reverse("calendar")).content.decode()
    assert w["held"].title in html
    assert 'data-testid="meeting-held">Held<' in html
    assert w["later"].title in html


def test_a_canceled_meeting_still_stays_out_as_before(w):
    from governance.models import Meeting

    with system_access("test: cancel"):
        Meeting.objects.filter(pk=w["later"].pk).update(status="cancelled")
    assert w["later"].title not in _titles(zones.coming_up(w["board"], []))
