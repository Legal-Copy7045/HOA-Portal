"""The homes' town, state and ZIP line (0.64.1): a home's address is one
street line, so letters mailed to the home add the "Town, ST 12345" line
the board sets in Community settings or the setup wizard. Owners' own
addresses and the former-owner rule are unchanged; screens keep the street
alone. Fictional data only."""

from __future__ import annotations

import html

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community import services, setup
from community.forms import ProfileForm
from community.models import CommunityProfile, ContactProfile, Ownership, Role
from community.services import CommunityError
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db
STREET = "100 Makebelieve Creek Drive"
TOWN = "Exampletown, PA 00000"


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory(street_address="1 Board Way")])


def _set_town(value):
    CommunityProfile.get()
    CommunityProfile.objects.filter(pk=1).update(home_town_line=value)


def _save(actor, town, **kw):
    return services.update_profile(
        legal_name="Fictional Farms Homeowners Association",
        fiscal_year_start_month=1,
        home_town_line=town,
        actor=actor,
        **kw,
    )


def _person(user):
    return user.person


# --- The home's mailing address ------------------------------------------------------------


def test_a_street_only_home_gets_the_town_line_when_set():
    lot = LotFactory(street_address=STREET)
    owner = make_member(lots=[lot])
    assert services.home_mailing_address(lot) == STREET
    assert services.postal_address(_person(owner), lot) == (STREET, "home")
    _set_town(TOWN)
    assert services.home_mailing_address(lot) == f"{STREET}\n{TOWN}"
    assert services.postal_address(_person(owner), lot) == (f"{STREET}\n{TOWN}", "home")
    assert services.postal_address(_person(owner)) == (f"{STREET}\n{TOWN}", "home")
    # Screens and labels keep the street alone.
    assert lot.label == lot.label.splitlines()[0] and TOWN not in lot.label


def test_a_home_address_that_already_has_a_town_line_keeps_its_own_town():
    _set_town(TOWN)
    two = LotFactory(street_address="2 Beta Way\nAnytown, PA 19380")
    one = LotFactory(street_address="3 Gamma Way, Anytown, PA 19380")
    assert services.home_mailing_address(two) == "2 Beta Way\nAnytown, PA 19380"
    # Kept on one line by a register import: split into street and town (BUG-001).
    assert services.home_mailing_address(one) == "3 Gamma Way\nAnytown, PA 19380"
    _set_town("")
    assert services.home_mailing_address(one) == "3 Gamma Way\nAnytown, PA 19380"


def test_an_owners_own_address_is_unchanged():
    _set_town(TOWN)
    lot = LotFactory(street_address=STREET)
    owner = make_member(lots=[lot])
    with system_access("t"):
        ContactProfile.objects.create(
            person=_person(owner),
            mail_to_home=False,
            mail_street="9 Elm St",
            mail_city="Media",
            mail_state="PA",
            mail_zip="19063",
        )
    assert services.postal_address(_person(owner), lot) == (
        "9 Elm St\nMedia, PA 19063",
        "structured",
    )
    other = make_member(lots=[LotFactory(street_address="5 Old Way")])
    with system_access("t"):
        ContactProfile.objects.create(person=_person(other), mailing_address="PO Box 7\nMedia PA")
    assert services.postal_address(_person(other)) == ("PO Box 7\nMedia PA", "old")


def test_a_former_owner_still_gets_no_address_at_the_home_they_left():
    _set_town(TOWN)
    lot = LotFactory(street_address=STREET)
    seller = make_member(lots=[lot])
    with system_access("t"):
        own = Ownership.objects.get(person=_person(seller), lot=lot)
    services.end_ownership(own, actor=SYSTEM)
    assert services.postal_address(_person(seller), lot) == ("", "none")
    assert services.former_owner_address(_person(seller), lot) == ""


def test_letters_to_the_home_use_the_town_line():
    from ledger.letters import _recipients

    _set_town(TOWN)
    lot = LotFactory(street_address=STREET)
    make_member(lots=[lot])
    assert _recipients(lot)[2] == f"{STREET}\n{TOWN}"
    assert services.lot_letter_recipient(lot)[2] == [STREET, TOWN]


def test_the_imb_routing_reads_the_zip_from_the_town_line():
    from core import imb

    _set_town("Exampletown, PA 17000")
    lot = LotFactory(street_address=STREET)
    assert imb.routing_from_address(services.home_mailing_address(lot).splitlines()) == "17000"


# --- Validation ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "Exampletown, PA 00000",
        "Anytown PA 17000",
        "Anytown, PA 17000-1234",
        pytest.param("  Anytown,  PA 17000 ", id="extra spaces"),
    ],
)
def test_the_form_accepts_a_city_line(value):
    form = ProfileForm(
        {"legal_name": "Fictional HOA", "fiscal_year_start_month": 1, "home_town_line": value}
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["home_town_line"] == " ".join(value.split())


@pytest.mark.parametrize("value", ["Anytown", "Anytown, Pennsylvania 17000", "Anytown, pa 1700"])
def test_the_form_refuses_anything_else(value):
    form = ProfileForm(
        {"legal_name": "Fictional HOA", "fiscal_year_start_month": 1, "home_town_line": value}
    )
    assert not form.is_valid()
    assert "Anytown, PA 17000" in str(form.errors["home_town_line"])


def test_blank_is_allowed_and_clears_it(board):
    _save(board, TOWN)
    assert CommunityProfile.get().home_town_line == TOWN
    _save(board, "")
    assert CommunityProfile.get().home_town_line == ""


def test_the_service_refuses_a_bad_line(board):
    with pytest.raises(CommunityError):
        _save(board, "Somewhere")
    assert CommunityProfile.get().home_town_line == ""


# --- Who may change it, audit ---------------------------------------------------------------


def test_only_those_who_edit_community_settings_can_change_it(client, board):
    owner = make_member(lots=[LotFactory(street_address="2 Short Way")])
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    for actor in (owner, manager, auditor):
        with pytest.raises(PermissionDenied):
            _save(actor, TOWN)
        client.force_login(actor)
        r = client.post(
            reverse("community_profile_save"),
            {"legal_name": "X", "fiscal_year_start_month": 1, "home_town_line": TOWN},
        )
        assert r.status_code in (403, 404)
    assert CommunityProfile.get().home_town_line == ""


def test_community_settings_saves_it_and_audits_without_the_address(client, board):
    client.force_login(board)
    page = html.unescape(client.get(reverse("community_settings")).content.decode())
    assert 'name="home_town_line"' in page and "Town, state and ZIP for the homes" in page
    r = client.post(
        reverse("community_profile_save"),
        {
            "legal_name": "Fictional Farms Homeowners Association",
            "fiscal_year_start_month": 1,
            "home_town_line": TOWN,
        },
    )
    assert r.status_code in (200, 302)
    assert CommunityProfile.get().home_town_line == TOWN
    event = AuditEvent.objects.get(action="community.home_town_line_changed")
    assert event.metadata == {"set": True}
    assert "Exampletown" not in str(event.metadata)
    # Saving the same value again records no second change.
    client.post(
        reverse("community_profile_save"),
        {
            "legal_name": "Fictional Farms Homeowners Association",
            "fiscal_year_start_month": 1,
            "home_town_line": TOWN,
        },
    )
    assert AuditEvent.objects.filter(action="community.home_town_line_changed").count() == 1
    assert CommunityProfile.get().history.filter(home_town_line=TOWN).exists()


def test_community_settings_shows_the_error_and_keeps_the_old_value(client, board):
    _save(board, TOWN)
    client.force_login(board)
    r = client.post(
        reverse("community_profile_save"),
        {"legal_name": "Fictional HOA", "fiscal_year_start_month": 1, "home_town_line": "Nowhere"},
        follow=True,
    )
    assert "Anytown, PA 17000" in html.unescape(r.content.decode())
    assert CommunityProfile.get().home_town_line == TOWN


# --- The setup wizard ---------------------------------------------------------------------


def _profile_step():
    return next(s.key for s in setup.STEPS if s.kind == setup.PROFILE)


def test_the_wizard_community_step_shows_saves_and_reviews_it(client, board):
    client.force_login(board)
    key = _profile_step()
    page = html.unescape(client.get(reverse("setup_step", args=[key])).content.decode())
    assert 'name="home_town_line"' in page and "Town, state and ZIP for the homes" in page
    bad = client.post(
        reverse("setup_step", args=[key]),
        {"legal_name": "Fictional HOA", "fiscal_year_start_month": "1", "home_town_line": "Nope"},
    )
    assert bad.status_code == 200 and CommunityProfile.get().home_town_line == ""
    client.post(
        reverse("setup_step", args=[key]),
        {"legal_name": "Fictional HOA", "fiscal_year_start_month": "1", "home_town_line": TOWN},
    )
    assert CommunityProfile.get().home_town_line == TOWN
    assert AuditEvent.objects.filter(action="community.home_town_line_changed").exists()
    review = next(s.key for s in setup.STEPS if s.kind == setup.REVIEW)
    page = html.unescape(client.get(reverse("setup_step", args=[review])).content.decode())
    assert "Town, state and ZIP for the homes" in page and TOWN in page


def test_the_masked_test_copy_gives_a_fictional_town_line():
    """0.64.1 review EXP-001: the test box never keeps the real town and ZIP,
    and the fictional line still reads as one, so mail tests work there."""
    from comms.postgrid import is_city_line
    from core import maskcopy
    from core import maskcopy_fields as F

    assert F.FIELDS["community.CommunityProfile"]["home_town_line"] == F.TOWN_LINE
    assert F.TOWN_LINE in maskcopy.MAPPED
    for i in (0, 7, 500):
        assert is_city_line(maskcopy.fake_town_line(i))


# --- My profile: "Same as my home's address" (0.65.0) --------------------------------------


def _mailing_section(client) -> str:
    page = html.unescape(client.get(reverse("my_profile")).content.decode())
    section = page[page.index('id="mailing"') :]
    return section[: section.index('id="choices"')]


def test_my_profile_offers_the_full_home_address_when_the_town_line_is_set(client):
    owner = make_member(lots=[LotFactory(street_address=STREET)])
    client.force_login(owner)
    assert f"({STREET})" in _mailing_section(client)  # unchanged without the town line
    _set_town(TOWN)
    section = _mailing_section(client)
    assert f"({STREET}, {TOWN})" in section
    # Choosing it posts to the whole address.
    client.post(reverse("my_profile"), {"section": "mailing", "where": "home", "state": "PA"})
    assert services.postal_address(_person(owner)) == (f"{STREET}\n{TOWN}", "home")
    assert "Post goes to:" in _mailing_section(client)


def test_my_profile_offers_only_the_owners_own_home(client):
    _set_town(TOWN)
    mine = make_member(lots=[LotFactory(street_address="7 Own Home Road")])
    make_member(lots=[LotFactory(street_address="9 Neighbor Lane")])
    client.force_login(mine)
    section = _mailing_section(client)
    assert f"(7 Own Home Road, {TOWN})" in section
    assert "9 Neighbor Lane" not in section


def test_my_profile_offers_no_home_address_to_someone_without_a_home(client):
    _set_town(TOWN)
    LotFactory(street_address="9 Neighbor Lane")
    client.force_login(make_member(board=True))
    section = _mailing_section(client)
    assert "9 Neighbor Lane" not in section and TOWN not in section
