"""Persona walks for the meeting and routine board automations (owner 2026-12-24).

The board sees each switch on Automations and what a meeting still lacks. An owner sees
the documents offered on their own records request, never another's. The manager and
owners are refused the switches, and a visitor is sent to sign in. All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

FUNCTION = "board.routine_work"


@pytest.fixture
def on(world):
    """Meetings and requests are on, as two board members approved them."""
    from community.tests.factories import make_member
    from governance import agenda, meeting_prep, services
    from operations.standing_specs import ANSWERS, MEETINGS
    from operations.tests.standing_helpers import turn_on

    by, second = make_member(board=True), make_member(board=True)
    turn_on(MEETINGS, by=by, second=second, limits={"days_ahead": 14})
    turn_on(ANSWERS, by=by, second=second)
    meeting = services.create_meeting(
        title="Board meeting (test)",
        kind="board",
        location="Community room",
        starts_at=timezone.now() + datetime.timedelta(days=7),
        actor=by,
    )
    agenda.add_item(
        title="Hire a plow", motion_text="Resolved: pay [fill in the amount].", actor=by
    )
    meeting_prep.run()
    return meeting


@pytest.mark.scenario(FUNCTION, persona="president")
def test_the_board_sees_the_switches_and_what_is_missing(on, as_, effects):
    from operations.standing_specs import ANSWERS, MEETINGS, ONE_LETTER

    client = as_("president")
    effects.mark()
    page = client.get(reverse("automations")).content.decode()
    for kind in (MEETINGS, ANSWERS, ONE_LETTER):
        assert f'data-testid="auto-{kind}"' in page
    packet = client.get(reverse("meeting_detail", args=[on.pk]) + "?step=packet")
    assert "Hire a plow" in packet.content.decode()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["manager", "sole_owner", "phone_only"])
def test_nobody_else_gets_the_switches(on, as_, effects, who):
    """Refused, with no switch shown; an owner's meeting page says nothing of what is missing."""
    client = as_(who)
    client.get(reverse("home"), follow=True)
    effects.mark()
    refused = client.get(reverse("automations"))
    assert refused.status_code == 403
    assert 'data-testid="auto-' not in refused.content.decode()
    if who != "manager":
        page = client.get(reverse("meeting_detail", args=[on.pk])).content.decode()
        assert "Community room" in page
        assert 'data-testid="meeting-prep"' not in page and "Hire a plow" not in page
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(on, as_, effects):
    """They get the sign-in page, which names none of the switches."""
    client = as_("anonymous")
    effects.mark()
    response = client.get(reverse("automations"), follow=True)
    page = response.content.decode()
    assert "login" in response.redirect_chain[0][0]
    assert "Sign in" in page and 'data-testid="auto-' not in page
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION, persona="sole_owner")
def test_an_owners_request_is_acknowledged_and_only_theirs(on, as_):
    from core.scoping import system_access
    from governance.models import RecordsRequest

    client = as_("sole_owner")
    client.post(reverse("records_requests"), {"description": "The insurance policy"})
    with system_access("t"):
        req = RecordsRequest.objects.latest("pk")
    assert req.state == "in_progress"
    url = reverse("records_request_detail", args=[req.pk])
    assert client.get(url).status_code == 200
    assert as_("phone_only").get(url).status_code == 404
