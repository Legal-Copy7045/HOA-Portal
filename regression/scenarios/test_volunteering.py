"""Persona walks for D-VOLUNTEER (owner 2026-12-18): volunteering.

The landscaping committee's chair sets up a lawn care activity and opens it.
Each persona then acts through the real pages: residents accept the volunteer
terms and take a turn; the manager, the auditor, the sysadmin, view-only
contacts and former owners are refused; a visitor is sent to sign in. On the
running side, the activity's committee and the board assign a turn to a
volunteer; another committee, owners, the manager and the auditor are refused.
All data is fictional."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

TAKERS = {
    "president",
    "treasurer",
    "secretary",
    "director",
    "committee_chair",
    "other_committee",
    "sole_owner",
    "tenant",
    "authorized",
}
NOT_TAKERS = {"manager", "auditor", "sysadmin", "view_only", "former_owner"}
RUNNERS = {"president", "treasurer", "secretary", "director", "committee_chair", "committee_member"}
NOT_RUNNERS = {"manager", "auditor", "other_committee", "sole_owner"}


def _sys():
    from core.scoping import system_access

    return system_access("persona volunteering")


@pytest.fixture
def activity(world):
    """Set-up (services, as the Volunteering pages would): the feature on, and the
    landscaping committee's chair opens a lawn care activity starting next week."""
    from core import features
    from core.policy import SYSTEM
    from operations import volunteering as vol

    features.set_feature("volunteering", True, actor=SYSTEM)
    start = timezone.localdate() + datetime.timedelta(days=7)
    a = vol.create_activity(
        values={
            "title": "Lawn care (persona)",
            "subtitle": "One week each",
            "job_text": "Mow the common lawn",
            "places": "Common lawn",
            "committee": world.committees["landscaping"],
            "season_start": start,
            "season_end": start + datetime.timedelta(days=27),
            "turn_days": 7,
            "back_out_hours": 48,
            "swap_hours": 24,
            "open_alert_days": 4,
            "late_days": 2,
            "photo_required": True,
        },
        actor=world.user("committee_chair"),
    )
    return vol.set_state(a, state="open", actor=world.user("committee_chair"))


def _turns(activity):
    from operations import volunteering as vol

    return vol.turns(activity)


@pytest.mark.scenario("volunteer.take_turn")
@pytest.mark.parametrize("who", sorted(TAKERS | NOT_TAKERS))
def test_each_persona_takes_a_turn_or_is_refused(world, as_, effects, activity, who):
    client = as_(who)
    turn = _turns(activity)[0]
    effects.mark()
    signed = client.post(
        reverse("volunteer_terms"),
        {"agree": "1", "adult": "1", "typed_name": "Persona Example"},
    )
    taken = client.post(reverse("volunteer_take", args=[turn.pk]))
    turn.refresh_from_db()
    if who in TAKERS:
        assert signed.status_code == 302 and taken.status_code == 302, who
        assert turn.holder_id == world[who].person.pk, who
        (event,) = effects.audit("volunteer.turn_taken")
        assert event.actor_id == world.user(who).pk
        assert set(event.metadata) == {"activity_id", "turn_id"}
        (accepted,) = effects.audit("volunteer.terms_accepted")
        assert "Persona" not in str(accepted.metadata)  # the typed name stays out of the log
    else:
        assert signed.status_code == 403 and taken.status_code in (403, 404), (who, taken)
        assert turn.holder_id is None
        assert not effects.audit("volunteer.turn_taken")


@pytest.mark.scenario("volunteer.take_turn", persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(world, as_, activity):
    client = as_("anonymous")
    turn = _turns(activity)[0]
    for response in (
        client.get(reverse("volunteer")),
        client.get(reverse("volunteer_activity", args=[activity.pk])),
        client.post(reverse("volunteer_take", args=[turn.pk])),
    ):
        assert response.status_code == 302 and "login" in response["Location"]
    turn.refresh_from_db()
    assert turn.holder_id is None


@pytest.mark.scenario("volunteer.run")
@pytest.mark.parametrize("who", sorted(RUNNERS | NOT_RUNNERS))
def test_the_committee_and_the_board_assign_a_turn(world, as_, effects, activity, who):
    from operations import volunteering as vol

    vol.accept_terms(
        typed_name="Persona Example", adult=True, agree=True, actor=world.user("sole_owner")
    )
    turn = _turns(activity)[1]
    effects.mark()
    client = as_(who)
    page = client.get(reverse("volunteer_manage", args=[activity.pk]))
    response = client.post(
        reverse("volunteer_assign", args=[turn.pk]),
        {"person": str(world["sole_owner"].person.pk)},
    )
    turn.refresh_from_db()
    if who in RUNNERS:
        assert page.status_code == 200 and response.status_code == 302, who
        assert turn.holder_id == world["sole_owner"].person.pk
        (event,) = effects.audit("volunteer.turn_assigned")
        assert event.actor_id == world.user(who).pk
        assert effects.emailed("sole_owner")
    else:
        assert response.status_code in (403, 404), (who, response.status_code)
        assert turn.holder_id is None and not effects.audit("volunteer.turn_assigned")
        if who in ("other_committee", "sole_owner"):
            assert page.status_code in (403, 404), who
            if who == "sole_owner":
                # An owner has no committee side at all: the volunteering board page is
                # refused too, not just empty (catch-up #309 mutation check).
                assert client.get(reverse("volunteer_board")).status_code == 403
        else:  # the manager and the auditor read the board side, change nothing
            assert page.status_code == 200, who


@pytest.mark.scenario("volunteer.run", persona="anonymous")
def test_a_visitor_cannot_reach_the_committee_side(world, as_, activity):
    client = as_("anonymous")
    for response in (
        client.get(reverse("volunteer_board")),
        client.get(reverse("volunteer_manage", args=[activity.pk])),
    ):
        assert response.status_code == 302
        # The visitor is sent to sign in and sees nothing of the committee side.
        assert "login" in response["Location"]
        assert activity.title not in response.content.decode()
