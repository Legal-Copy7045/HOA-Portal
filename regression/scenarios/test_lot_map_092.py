"""Persona walks for 0.92.0: the lot map on the Neighbor directory.

An owner, a board member and the manager open the map: every current owner
is named on their lot (owner's decision 2026-12-10, "All owner names"), but
an owner's email shows only while that owner is listed in the directory with
email shared; the former owner is never named. A former owner, the system
administrator and a signed-out visitor are refused. Only a board member
names the streets; the manager, the system administrator and an owner are
refused and nothing changes. All data is fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


def _map_page(client):
    return client.get(reverse("directory") + "?map=1")


@pytest.mark.scenario("community.lot_map")
@pytest.mark.parametrize("who", ["sole_owner", "president", "manager"])
def test_every_current_owner_is_named_contacts_only_as_opted_in(world, as_, effects, who):
    from community.models import ContactProfile
    from core.scoping import system_access

    effects.mark()
    response = _map_page(as_(who))
    assert response.status_code == 200, who
    page = response.content.decode()
    section = page.split('data-testid="lot-map-page"', 1)[1]
    for key in ("sole_owner", "joint_a", "buyer"):
        person = world[key].person
        assert person.display_name in section, f"{who} misses {key}"
        with system_access("persona check"):
            profile = ContactProfile.objects.filter(person=person).first()
        shares = profile is not None and profile.in_directory and profile.directory_show_email
        if person.email and not shares:
            assert person.email not in section, f"{who} sees {key}'s unshared email"
    assert world["former_owner"].person.display_name not in section
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("community.lot_map", persona="former_owner")
def test_a_former_owner_never_sees_the_map(world, as_, effects):
    effects.mark()
    response = _map_page(as_("former_owner"))
    assert response.status_code in (302, 403, 404)
    assert world["sole_owner"].person.display_name not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("community.lot_map", persona="sysadmin")
def test_the_system_administrator_has_no_map(world, as_, effects):
    effects.mark()
    assert _map_page(as_("sysadmin")).status_code in (403, 404)
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("community.lot_map", persona="anonymous")
def test_a_signed_out_visitor_is_sent_to_sign_in(world, client, effects):
    effects.mark()
    response = _map_page(client)
    assert response.status_code == 302 and "login" in response["Location"]
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("community.lot_map_streets", persona="president")
def test_a_board_member_names_the_streets(world, as_, effects):
    from audit.models import AuditEvent

    effects.mark()
    response = as_("president").post(
        reverse("lot_map_settings"), {"street__loop": "Persona Loop Road"}
    )
    assert response.status_code == 302
    page = _map_page(as_("sole_owner")).content.decode()
    assert "Persona Loop Road" in page
    event = AuditEvent.objects.filter(action="lot_map.streets_named").latest("id")
    assert "Persona Loop Road" not in str(event.metadata)


@pytest.mark.scenario("community.lot_map_streets")
@pytest.mark.parametrize("who", ["manager", "sysadmin", "sole_owner"])
def test_nobody_else_names_the_streets(world, as_, effects, who):
    effects.mark()
    client = as_(who)
    assert client.get(reverse("lot_map_settings")).status_code == 403
    response = client.post(reverse("lot_map_settings"), {"street__loop": "Not Allowed Road"})
    assert response.status_code == 403
    assert effects.nothing_changed(), effects.changes()
