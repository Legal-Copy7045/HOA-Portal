"""Neighbor directory, one card per home (owner 2026-12-14): every owner of
the home, then the residents not on the deed (household members, tenants)
who chose to show on their home's card. Residents are never listed by
default; a view-only contact never."""

import pytest
from django.urls import reverse

from community import services
from community.models import Account, Person
from community.tests.factories import LotFactory, UserFactory, enroll_totp, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _contact(lot, kind, name):
    user = UserFactory()
    email = name.lower().replace(" ", ".") + "@example.com"
    person = services.record_person(display_name=name, email=email, actor=SYSTEM)
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(user=user)
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    enroll_totp(user)
    services.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    return user


@pytest.fixture
def home():
    lot = LotFactory(street_address="7 Cedar Way")
    first = make_member(lots=[lot])
    second = make_member(lots=[lot])
    partner = _contact(lot, "authorized", "Robin Partner")
    tenant = _contact(lot, "tenant", "Terry Tenant")
    viewer = _contact(lot, "view_only", "Vic Viewonly")
    neighbor = make_member(lots=[LotFactory(street_address="9 Cedar Way")])
    return {
        "lot": lot,
        "owners": (first, second),
        "partner": partner,
        "tenant": tenant,
        "viewer": viewer,
        "neighbor": neighbor,
    }


def _card(client, user, address):
    client.force_login(user)
    page = client.get(reverse("directory")).content.decode()
    cards = [c for c in page.split('data-testid="house-card"')[1:] if address in c]
    assert len(cards) == 1, "one card per home"
    return cards[0].split("</section>")[0]


def _name(user):
    with system_access("t"):
        return Person.objects.get(user=user).display_name


def test_one_card_per_home_lists_every_owner_and_no_resident_by_default(client, home):
    card = _card(client, home["neighbor"], "7 Cedar Way")
    for owner in home["owners"]:
        assert _name(owner) in card
    assert card.count('data-testid="directory-owner"') == 2
    for name in ("Robin Partner", "Terry Tenant", "Vic Viewonly"):
        assert name not in card
    assert 'data-testid="house-residents"' not in card


def test_a_resident_who_chooses_shows_under_the_owners(client, home):
    client.force_login(home["partner"])
    page = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="resident-directory-card"' in page
    assert 'name="resident_in_directory"' in page
    client.post(
        reverse("my_profile"),
        {"section": "resident_directory", "resident_in_directory": "on"},
    )
    card = _card(client, home["neighbor"], "7 Cedar Way")
    assert "Robin Partner" in card
    owners_part, residents_part = card.split('data-testid="house-residents"')
    assert "Robin Partner" in residents_part and "Robin Partner" not in owners_part
    for owner in home["owners"]:
        assert _name(owner) in owners_part
    assert "Terry Tenant" not in card  # the tenant did not choose


def test_a_resident_shows_only_the_fields_they_chose(client, home):
    client.force_login(home["tenant"])
    client.post(
        reverse("my_profile"),
        {
            "section": "resident_directory",
            "resident_in_directory": "on",
            "directory_show_email": "on",
        },
    )
    entries = [e for e in services.directory_entries() if e["name"] == "Terry Tenant"]
    assert len(entries) == 1 and entries[0]["resident"]
    assert entries[0]["email"] and not entries[0]["phone"]


def test_a_view_only_contact_and_an_owner_get_no_resident_choice(client, home):
    for user in (home["viewer"], home["owners"][0]):
        client.force_login(user)
        page = client.get(reverse("my_profile")).content.decode()
        assert 'data-testid="resident-directory-card"' not in page
        response = client.post(
            reverse("my_profile"),
            {"section": "resident_directory", "resident_in_directory": "on"},
        )
        assert response.status_code == 403
    assert "Vic Viewonly" not in [e["name"] for e in services.directory_entries()]


def test_a_resident_off_again_leaves_the_card(client, home):
    client.force_login(home["partner"])
    client.post(
        reverse("my_profile"), {"section": "resident_directory", "resident_in_directory": "on"}
    )
    client.post(reverse("my_profile"), {"section": "resident_directory"})
    assert "Robin Partner" not in [e["name"] for e in services.directory_entries()]
