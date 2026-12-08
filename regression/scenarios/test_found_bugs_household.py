"""FOUND-BUG group (B083): household RSVP (0.77.0) for every household shape.

The owner found (2026-12-07) that a home whose co-owners are recorded one as
sole and one as joint left a co-owner out of the household's RSVP: on the
demo, a long-time owner recorded as sole (a demo person, no login) and a
board member added as joint owner the same day. A household is the owners on
the deed with the account's authorized contacts (owners' side), or the
home's tenants (tenants' side). The owner's rule of 2026-12-07: everyone in
the household is listed and may be answered for by the others, whatever
their ownership type and whether or not they have a login (on main, v0.80.0,
only people with a login can be answered for). The expected households below
come from the persona world, not from the code under test. These stay
failing until fixed (HANDBACK_persona_suite.md).
"""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = [pytest.mark.django_db, pytest.mark.found_bug("household rsvp")]

# Household (owners' side) per home, by persona, as the world records it.
HOUSEHOLDS = {
    "joint": {"joint_a", "joint_b", "authorized"},
    "mixed": {"mixed_sole", "mixed_joint"},
    "sole_owner": {"sole_owner"},
    "two_lots_1": {"two_lots", "household_no_login"},
    "two_lots_2": {"two_lots"},
    "demo_join": {"director", "sole_no_login"},
}
ANSWERING = [
    ("joint_a", "joint"),
    ("joint_b", "joint"),
    ("authorized", "joint"),
    ("mixed_sole", "mixed"),
    ("mixed_joint", "mixed"),
    ("sole_owner", "sole_owner"),
    ("two_lots", "two_lots_1"),
    ("two_lots", "two_lots_2"),
    ("director", "demo_join"),
]


@pytest.fixture
def event(world):
    from comms import rsvp
    from comms import services as comms

    president = world.user("president")
    ev = comms.create_event(
        title="Fall picnic (persona)",
        starts_at=timezone.now() + datetime.timedelta(days=10),
        audience="members",
        actor=president,
    )
    rsvp.save_settings(ev, enabled=True, actor=president)
    return ev


def _household(world, who, lot_name, event):
    from comms import rsvp

    lot = world.lots[lot_name]
    found = [h for h in rsvp.households_for(world.user(who), event) if h.lot_id == lot.pk]
    return found[0] if found else None


@pytest.mark.scenario("household.rsvp")
@pytest.mark.parametrize(("who", "lot_name"), ANSWERING, ids=[f"{w}-{h}" for w, h in ANSWERING])
def test_each_household_lists_everyone_on_its_deed_and_its_authorized_contacts(
    world, event, who, lot_name
):
    household = _household(world, who, lot_name, event)
    assert household is not None, f"{who} has no household for {lot_name}"
    want = {world[k].person.pk for k in HOUSEHOLDS[lot_name]}
    got = {m.person_id for m in household.members}
    missing = sorted(k for k in HOUSEHOLDS[lot_name] if world[k].person.pk not in got)
    assert got == want, f"{who} at {lot_name}: missing {missing}, extra {sorted(got - want)}"
    answerable = {m.person_id for m in household.answering}
    # Everyone in the household may be answered for, with or without a login
    # (owner 2026-12-07).
    cannot = sorted(k for k in HOUSEHOLDS[lot_name] if world[k].person.pk not in answerable)
    assert cannot == [], f"{who} at {lot_name} cannot answer for {cannot}"


@pytest.mark.scenario("household.rsvp")
@pytest.mark.parametrize("who", ["mixed_sole", "mixed_joint"])
def test_a_mixed_sole_and_joint_record_answers_for_both_co_owners_from_the_page(
    world, as_, effects, event, who
):
    """The owner's report, walked through the event page: one co-owner saves
    Going for both; both rows are saved and the other is emailed."""
    from comms.models import EventRsvp

    other = "mixed_joint" if who == "mixed_sole" else "mixed_sole"
    me, them = world[who].person.pk, world[other].person.pk
    client = as_(who)
    page = client.get(reverse("event_detail", args=[event.pk]))
    assert page.status_code == 200
    assert world[other].person.display_name in page.content.decode(), (
        f"{other} is not offered on {who}'s RSVP form"
    )
    effects.mark()
    response = client.post(
        reverse("event_rsvp", args=[event.pk]),
        {
            "household": f"{world.lots['mixed'].pk}-o",
            "answer": "going",
            f"answer_{them}": "going",
            "adults": "0",
            "kids": "0",
            "under5": "0",
        },
    )
    assert response.status_code == 302, response.status_code
    from core.scoping import system_access

    with system_access("persona rsvp rows"):
        rows = {
            r.person_id: r.answer
            for r in EventRsvp.objects.filter(event=event, person_id__in=[me, them])
        }
    assert rows == {me: "going", them: "going"}, rows
    assert effects.emailed(other), f"{other} was not told their answer was changed"


@pytest.mark.scenario("household.rsvp")
@pytest.mark.parametrize("who", ["director"])
def test_the_board_member_who_joined_answers_for_the_sole_owner_without_a_login(
    world, as_, event, who
):
    """The owner's exact case, through the event page."""
    from comms.models import EventRsvp
    from core.scoping import system_access

    them = world["sole_no_login"].person.pk
    client = as_(who)
    # The director has two homes: the page answers for one at a time (?household=).
    key = f"{world.lots['demo_join'].pk}-o"
    page = client.get(reverse("event_detail", args=[event.pk]), {"household": key})
    assert world["sole_no_login"].person.display_name in page.content.decode(), (
        "the co-owner is not listed"
    )
    response = client.post(
        reverse("event_rsvp", args=[event.pk]),
        {
            "household": f"{world.lots['demo_join'].pk}-o",
            "answer": "going",
            f"answer_{them}": "going",
            "adults": "0",
            "kids": "0",
            "under5": "0",
        },
    )
    assert response.status_code == 302, response.status_code
    with system_access("persona rsvp rows"):
        saved = EventRsvp.objects.filter(event=event, person_id=them).first()
    assert saved is not None and saved.answer == "going", "the co-owner's answer was not saved"


@pytest.mark.scenario("household.rsvp")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "authorized"])
def test_nobody_answers_for_another_household(world, as_, effects, event, who):
    """Cross-household: the mixed home's key is 404 for anyone outside it."""
    them = world["mixed_joint"].person.pk
    client = as_(who)
    effects.mark()
    response = client.post(
        reverse("event_rsvp", args=[event.pk]),
        {"household": f"{world.lots['mixed'].pk}-o", f"answer_{them}": "going"},
    )
    assert response.status_code == 404
    assert _rsvps(event) == 0, f"{who} answered for another household"
    assert effects.nothing_changed(), effects.changes()


def _rsvps(event, **filters) -> int:
    from comms.models import EventRsvp
    from core.scoping import system_access

    with system_access("persona rsvps"):
        return EventRsvp.objects.filter(event=event, **filters).count()


@pytest.mark.scenario("household.rsvp")
@pytest.mark.parametrize("who", ["tenant"])
def test_the_tenant_answers_on_the_tenants_side_only(world, event, who):
    from comms import rsvp

    homes = rsvp.households_for(world.user(who), event)
    assert [(h.lot_id, h.tenant) for h in homes] == [(world.lots["sole_owner"].pk, True)]
    assert {m.person_id for m in homes[0].members} == {world["tenant"].person.pk}


@pytest.mark.scenario("household.rsvp")
@pytest.mark.parametrize("who", ["view_only", "former_owner"])
def test_view_only_contacts_and_former_owners_do_not_answer(world, as_, effects, event, who):
    from comms import rsvp

    assert rsvp.households_for(world.user(who), event) == []
    client = as_(who)
    effects.mark()
    response = client.post(reverse("event_rsvp", args=[event.pk]), {"answer": "going"})
    assert response.status_code in (403, 404)
    assert _rsvps(event) == 0
    assert effects.nothing_changed(), effects.changes()
