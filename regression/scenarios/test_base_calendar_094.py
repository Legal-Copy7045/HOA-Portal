"""Persona walks for 0.94.0: the base operational calendar.

A board member reviews next fiscal year's proposed meetings and publications
on the real page and confirms the annual owners' meeting and its notice
deadline: the meeting goes on the calendar, the deadline on Tasks and
deadlines, nothing is sent to owners. The manager reads the plan and is
refused confirming it; the auditor, an owner and a visitor reach nothing.
Every scenario runs in the shared persona world's savepoint and asserts
what changed, and that a refusal changed nothing. All data is fictional."""

from __future__ import annotations

import html

import pytest
from django.urls import reverse

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

FUNCTION = "board.base_calendar"
PLACE = "Persona Creek clubhouse (persona)"


def _year() -> int:
    from governance import opcal

    return opcal.choosable_years()[1]  # next fiscal year: every line is ahead


@pytest.fixture
def timing(world):
    """Scene: the board recorded the annual meeting's month from the Bylaws."""
    from community import services as community

    community.set_rule(
        key="opcal.annual_meeting_month",
        value="4",
        citation="Bylaws §2.2 (persona)",
        actor=world.user("president"),
    )


def _annual_meetings():
    from governance.models import Meeting

    return list(Meeting.objects.filter(location=PLACE))


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_confirms_the_annual_meeting_and_its_notice(
    world, as_, effects, timing, who
):
    from django.core import mail

    from governance.models import BaseCalendarEntry
    from operations.models import ComplianceItem

    year = _year()
    client = as_(who)
    page = html.unescape(client.get(f"{reverse('base_calendar')}?year={year}").content.decode())
    assert "Annual owners' meeting" in page and "68 Pa.C.S. § 5308" in page
    assert 'data-testid="confirm-plan"' in page
    effects.mark()
    mail.outbox.clear()
    response = client.post(
        reverse("base_calendar"),
        {"year": year, "line": ["annual", "annual-notice"], "location": PLACE},
    )
    assert response.status_code == 302
    (meeting,) = _annual_meetings()
    assert meeting.kind == "annual" and meeting.calendar_event_id is not None
    assert meeting.notice_sent_at is None
    assert (
        ComplianceItem.objects.unscoped("test")
        .filter(title__startswith="Send every owner the notice of the annual meeting", active=True)
        .exists()
    )
    assert set(
        BaseCalendarEntry.objects.filter(fiscal_year=year).values_list("key", flat=True)
    ) == {"annual", "annual-notice"}
    assert {e.action for e in effects.audit()} >= {
        "base_calendar.confirmed",
        "meeting.created",
        "compliance.saved",
    }
    assert mail.outbox == []  # no notice to owners


@pytest.mark.scenario(FUNCTION, persona="manager")
def test_the_manager_reads_the_plan_and_is_refused_confirming(world, as_, effects, timing):
    year = _year()
    client = as_("manager")
    page = client.get(f"{reverse('base_calendar')}?year={year}").content.decode()
    assert "A board member reviews and confirms the plan." in page
    assert 'data-testid="confirm-plan"' not in page
    effects.mark()
    response = client.post(
        reverse("base_calendar"), {"year": year, "line": ["annual"], "location": PLACE}
    )
    assert response.status_code == 403
    assert _annual_meetings() == [] and effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["auditor", "sole_owner", "anonymous"])
def test_others_reach_no_plan(world, as_, effects, timing, who):
    year = _year()
    client = as_(who)
    effects.mark()
    response = client.get(f"{reverse('base_calendar')}?year={year}")
    if who == "anonymous":
        assert response.status_code == 302 and "login" in response["Location"]
    else:
        assert response.status_code == 404
    response = client.post(
        reverse("base_calendar"), {"year": year, "line": ["annual"], "location": PLACE}
    )
    assert response.status_code in (302, 404)
    assert _annual_meetings() == [] and effects.nothing_changed(), effects.changes()
