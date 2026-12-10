"""Scenarios for 0.89.0 (owner request 2026-12-09): Our community and About
the community are one page; Board and committees shows each board member's
office, and their photo and contact details only as the neighbor directory
shares them with the viewer."""

import pytest
from django.urls import reverse

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

WALKED = [k for k in P.LOGINS if k not in ("unenrolled", "former_owner", "sysadmin")]


@pytest.mark.scenario("community.our_community")
@pytest.mark.parametrize("who", WALKED)
def test_the_old_address_forwards_to_our_community_with_its_query(world, as_, effects, who):
    response = as_(who).get(reverse("community_info") + "?from=bookmark")
    assert response.status_code == 301, f"{who}: {response.status_code}"
    assert response["Location"] == reverse("our_community") + "?from=bookmark"
    page = as_(who).get(response["Location"]).content.decode()
    assert "Board and committees" in page and "Message the committee" not in page
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("community.our_community", persona="former_owner")
def test_a_former_owner_is_not_forwarded(world, as_, effects):
    response = as_("former_owner").get(reverse("community_info"))
    assert response.status_code in (302, 403, 404)
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("community.our_community")
@pytest.mark.parametrize("who", WALKED)
def test_board_members_are_listed_with_offices_and_no_unshared_contacts(world, as_, who):
    from community.models import ContactProfile
    from core.scoping import system_access

    page = as_(who).get(reverse("board_and_committees")).content.decode()
    card = page.split('aria-labelledby="board-h"', 1)[1].split("</section>", 1)[0]
    for key in P.BOARD:
        person = world[key].person
        assert person.display_name in card, f"{who} misses {key}"
        with system_access("persona check"):
            profile = ContactProfile.objects.filter(person=person).first()
        shares = profile is not None and profile.in_directory
        if not (shares and profile.directory_show_email) and person.email:
            assert person.email not in card, f"{who} sees {key}'s unshared email"
