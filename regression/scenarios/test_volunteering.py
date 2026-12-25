"""Persona walks for D-VOLUNTEER (owner 2026-12-18): volunteering.

The landscaping committee's chair sets up a lawn care activity and opens it.
Each persona then acts through the real pages: residents accept the volunteer
terms and take a turn; the manager, the auditor, the sysadmin, view-only
contacts and former owners are refused; a visitor is sent to sign in. On the
running side, the activity's committee and the board assign a turn to a
volunteer; another committee, owners, the manager and the auditor are refused.
The same people sign up for a shift and answer a request for help, and run both
(D-VOLUNTEER-KINDS). All data is fictional."""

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


def _terms() -> dict:
    """What the page holds: which version of the terms was read."""
    from operations import volunteering as vol

    return {"version": vol.current_terms().version}


@pytest.mark.scenario("volunteer.take_turn")
@pytest.mark.parametrize("who", sorted(TAKERS | NOT_TAKERS))
def test_each_persona_takes_a_turn_or_is_refused(world, as_, effects, activity, who):
    client = as_(who)
    turn = _turns(activity)[0]
    effects.mark()
    signed = client.post(
        reverse("volunteer_terms"),
        {**_terms(), "agree": "1", "adult": "1", "typed_name": "Persona Example"},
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


# --- Shifts on a set date and help when needed (D-VOLUNTEER-KINDS) -----------------------------


def _shift_values(days=10):
    return {
        "day": (timezone.localdate() + datetime.timedelta(days=days)).isoformat(),
        "start_time": "09:00",
        "end_time": "11:00",
        "people_needed": "3",
    }


@pytest.fixture
def kinds(world, activity):
    """The committee's chair opens a clean-up day with one shift, and a helpers' list."""
    from operations import volunteer_shifts
    from operations import volunteering as vol

    chair = world.user("committee_chair")
    base = {"committee": world.committees["landscaping"], "back_out_hours": 48}
    clean_up = vol.create_activity(
        values={**base, "kind": "shifts", "title": "Clean-up day (persona)"}, actor=chair
    )
    shift = volunteer_shifts.add_shift(
        clean_up,
        values={
            "day": timezone.localdate() + datetime.timedelta(days=10),
            "start_time": datetime.time(9),
            "end_time": datetime.time(11),
            "people_needed": 3,
        },
        actor=chair,
    )
    vol.set_state(clean_up, state="open", actor=chair)
    helpers = vol.create_activity(
        values={**base, "kind": "on_call", "title": "Storm drain helpers (persona)"}, actor=chair
    )
    vol.set_state(helpers, state="open", actor=chair)
    return clean_up, shift, helpers


@pytest.mark.scenario("volunteer.shift_and_call")
@pytest.mark.parametrize("who", sorted(TAKERS | NOT_TAKERS))
def test_each_persona_signs_up_and_answers_or_is_refused(world, as_, effects, kinds, who):
    from operations import volunteer_calls, volunteer_shifts
    from operations import volunteering as vol

    _clean_up, shift, helpers = kinds
    client = as_(who)
    effects.mark()
    client.post(
        reverse("volunteer_terms"),
        {**_terms(), "agree": "1", "adult": "1", "typed_name": "Persona Example"},
    )
    joined = client.post(reverse("volunteer_shift_join", args=[shift.pk]))
    listed = client.post(reverse("volunteer_backup", args=[helpers.pk]))
    call = volunteer_calls.ask(
        helpers,
        what="Clear the drain (persona)",
        needed_on=timezone.localdate(),
        actor=world.user("committee_chair"),
    )
    answered = client.post(reverse("volunteer_call_answer", args=[call.pk]), {"answer": "yes"})
    on_shift = [p.person_id for p in volunteer_shifts.people_on(shift)]
    coming = [a.person_id for a in volunteer_calls.coming(call)]
    if who in TAKERS:
        assert (joined.status_code, listed.status_code, answered.status_code) == (302,) * 3, who
        assert on_shift == coming == [world[who].person.pk], who
        assert vol.on_backup_list(world.user(who), helpers)
        (event,) = effects.audit("volunteer.shift_joined")
        assert event.actor_id == world.user(who).pk
        assert set(event.metadata) == {"activity_id", "shift_id"}
    else:
        for response in (joined, listed, answered):
            assert response.status_code in (403, 404), (who, response)
        assert on_shift == coming == [], who
        assert not effects.audit("volunteer.shift_joined")
        assert not effects.audit("volunteer.call_answered")


@pytest.mark.scenario("volunteer.run_kinds")
@pytest.mark.parametrize("who", sorted(RUNNERS | NOT_RUNNERS))
def test_the_committee_and_the_board_add_a_shift_and_ask(world, as_, effects, kinds, who):
    clean_up, _shift, helpers = kinds
    client = as_(who)
    effects.mark()
    added = client.post(reverse("volunteer_shift_new", args=[clean_up.pk]), _shift_values(12))
    asked = client.post(
        reverse("volunteer_ask", args=[helpers.pk]),
        {
            "what": "Clear the drain (persona)",
            "needed_on": timezone.localdate().isoformat(),
            "helpers_needed": "2",
        },
    )
    events = [*effects.audit("volunteer.shift_added"), *effects.audit("volunteer.call_opened")]
    if who in RUNNERS:
        assert (added.status_code, asked.status_code) == (302, 302), who
        assert [e.actor_id for e in events] == [world.user(who).pk] * 2
    else:
        assert added.status_code in (403, 404) and asked.status_code in (403, 404), who
        assert events == []
        assert effects.nothing_changed()


@pytest.mark.scenario("volunteer.shift_and_call", persona="anonymous")
@pytest.mark.scenario("volunteer.run_kinds", persona="anonymous")
def test_a_visitor_reaches_no_shift_or_request(as_, effects, kinds):
    clean_up, shift, helpers = kinds
    client = as_("anonymous")
    effects.mark()
    for response in (
        client.post(reverse("volunteer_shift_join", args=[shift.pk])),
        client.post(reverse("volunteer_shift_new", args=[clean_up.pk]), _shift_values()),
        client.post(reverse("volunteer_ask", args=[helpers.pk]), {"what": "x"}),
        client.get(reverse("volunteer_activity", args=[helpers.pk])),
    ):
        assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed()
