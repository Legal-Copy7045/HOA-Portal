"""The lot map on the Neighbor directory (owner 2026-12-10).

Every current owner's name shows on their lot ("All owner names"); email and
phone only for owners listed in the directory, each as they chose; former
owners never. Street names are typed by a board member, audited by count."""

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community import lot_map, services
from community.models import LotMapSettings, Ownership, Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM, PermissionDenied
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def test_the_drawing_has_44_lots_and_named_street_keys():
    shape = lot_map.layout()
    assert [lot["position"] for lot in shape["lots"]] == list(range(1, 45))
    assert all(len(lot["points"]) >= 4 for lot in shape["lots"])
    # Neighbors share one boundary line (owner 2026-12-10): their corners are
    # the same points, so many corners belong to two or more lots.
    corners = {}
    for lot in shape["lots"]:
        for p in lot["points"]:
            corners.setdefault(p, set()).add(lot["position"])
    assert sum(1 for lots in corners.values() if len(lots) > 1) > 60
    # Each number sits inside its own lot.
    assert all(_inside(lot["label"], lot["points"]) for lot in shape["lots"])
    assert [s["key"] for s in shape["streets"]] == list(lot_map.STREET_KEYS)
    assert shape["roads"] and all(len(ring) >= 4 for ring in shape["roads"])
    # The drawing holds shapes only: no names, addresses or lot numbers.
    text = lot_map.LAYOUT_FILE.read_text()
    assert "Drive" not in text and "Lane" not in text and '"lot"' not in text


def _inside(point, polygon) -> bool:
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1], strict=True):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


@pytest.fixture
def homes():
    listed = make_member(lots=[LotFactory(number=1, street_address="2 Alpha Way")])
    unlisted = make_member(lots=[LotFactory(number=2, street_address="4 Alpha Way")])
    sold = make_member(lots=[LotFactory(number=3, street_address="6 Alpha Way")])
    services.update_my_profile(
        user=listed, phone="555-0101", in_directory=True, directory_show_email=True
    )
    services.update_my_profile(
        user=unlisted,
        phone="555-0102",
        in_directory=False,
        directory_show_email=True,
        directory_show_phone=True,
    )
    with system_access("t"):
        ownership = Ownership.objects.get(person__user=sold)
    services.end_ownership(ownership, actor=SYSTEM)
    return listed, unlisted, sold


def _lots(user):
    return {lot["number"]: lot for lot in lot_map.map_for(user)["lots"]}


def test_every_current_owner_is_named_but_contacts_only_when_listed(homes):
    listed, _unlisted, _sold = homes
    lots = _lots(listed)
    assert lots[1]["owners"] == [
        {
            "name": listed.person.display_name,
            "hidden": False,
            "email": listed.person.email,
            "phone": "",
        }
    ]
    # 0.108 (owner 2026-12-14): an owner who hid their details is left off
    # for neighbors, whatever was ticked; the lot says the owner chose so.
    assert lots[2]["owners"] == [] and lots[2]["hidden"] == 1
    # A former owner is never shown.
    assert lots[3]["owners"] == []
    assert lots[1]["mine"] and not lots[2]["mine"]
    assert lots[1]["address"] == "2 Alpha Way"


def test_the_board_still_sees_a_hidden_owner_marked_hidden(homes):
    _listed, unlisted, _sold = homes
    board = make_member(board=True)
    lots = _lots(board)
    assert lots[2]["owners"] == [
        {"name": unlisted.person.display_name, "hidden": True, "email": "", "phone": ""}
    ]


def test_a_new_owner_is_listed_by_name_only_and_a_household_member_never(homes):
    """Listed by default: only the public facts, the address and the owners
    on the deed (owner 2026-12-14); a household member, tenant or other
    account contact is never on the map or in the listing."""
    from core.tests.test_walkthrough_068_words import contact_of

    newcomer = make_member(lots=[LotFactory(street_address="9 Alpha Way")])
    found = [o for lot in _lots(newcomer).values() for o in lot["owners"]]
    mine = [o for o in found if o["name"] == newcomer.person.display_name]
    assert mine == [
        {"name": newcomer.person.display_name, "hidden": False, "email": "", "phone": ""}
    ]
    household = contact_of("tenant")
    names = {o["name"] for lot in _lots(newcomer).values() for o in lot["owners"]}
    assert household.person.display_name not in names
    entries = services.directory_entries(newcomer)
    assert household.person.display_name not in {e["name"] for e in entries}
    assert newcomer.person.display_name in {e["name"] for e in entries}


def test_the_directory_page_draws_the_map(client, homes):
    listed, unlisted, sold = homes
    client.force_login(make_member(lots=[LotFactory()]))
    page = client.get(reverse("directory")).content.decode()
    # The map is on the page itself, above the owners list (owner 2026-12-13): no lightbox.
    assert 'data-testid="lot-map-page"' in page and "lot-map-dialog" not in page
    assert 'data-testid="lot-map-open"' not in page
    # 0.108: the Homeowners, Board and Committees tabs come first, then the map.
    assert page.index('aria-label="Directory"') < page.index('data-testid="lot-map-page"')
    assert listed.person.display_name in page
    assert unlisted.person.display_name not in page  # hid their details
    assert listed.person.email in page
    assert unlisted.person.email not in page and "555-0102" not in page
    assert sold.person.display_name not in page
    assert "js/lot-map.js" in page
    # An old ?map=1 link still lands on the same page, map at the top.
    page = client.get(reverse("directory") + "?map=1").content.decode()
    assert 'data-testid="lot-map-page"' in page
    # Every tab keeps the map above it; a tap on a lot is still the script's job.
    for tab in ("board", "committees"):
        page = client.get(reverse("directory") + f"?tab={tab}").content.decode()
        assert 'data-testid="lot-map-page"' in page and "lot-map-dialog" not in page


def test_the_map_needs_the_directory_permission(homes):
    with pytest.raises(PermissionDenied):
        lot_map.map_for(make_member(roles=[Role.SYSADMIN]))


def test_switching_the_feature_off_hides_the_map(client, homes):
    listed, unlisted, _ = homes
    board = make_member(board=True, lots=[LotFactory(number=4)])
    features.set_feature("lot_map", False, actor=board)
    client.force_login(listed)
    page = client.get(reverse("directory")).content.decode()
    assert "lot-map" not in page and unlisted.person.display_name not in page
    client.force_login(board)
    assert client.get(reverse("lot_map_settings")).status_code == 404


def test_a_board_member_names_the_streets(client, homes):
    listed, _, _ = homes
    board = make_member(board=True, lots=[LotFactory(number=5)])
    client.force_login(board)
    assert client.get(reverse("lot_map_settings")).status_code == 200
    response = client.post(
        reverse("lot_map_settings"),
        {"street__loop": "  Pretend   Creek Road ", "street__main": "<b>Fake</b> Lane"},
    )
    assert response.status_code == 302
    assert lot_map.street_names()["loop"] == "Pretend Creek Road"
    event = AuditEvent.objects.get(action="lot_map.streets_named")
    assert event.metadata["named"] == 2 and "Pretend" not in str(event.metadata)
    client.force_login(listed)
    page = client.get(reverse("directory")).content.decode()
    assert "Pretend Creek Road" in page
    assert "<b>Fake</b>" not in page and "&lt;b&gt;Fake&lt;/b&gt; Lane" in page
    # Each save is a new row; the history stays.
    client.force_login(board)
    client.post(reverse("lot_map_settings"), {"street__loop": "Other Road"})
    assert LotMapSettings.objects.count() == 2
    assert lot_map.street_names()["loop"] == "Other Road"


def test_a_too_long_street_name_is_refused(client):
    board = make_member(board=True, lots=[LotFactory(number=5)])
    with pytest.raises(lot_map.LotMapError):
        lot_map.save_street_names({"loop": "x" * 61}, actor=board)
    assert not LotMapSettings.objects.exists()


@pytest.mark.parametrize("who", ["owner", "manager", "sysadmin"])
def test_only_the_board_names_the_streets(client, who):
    roles = {"owner": [], "manager": [Role.MANAGER], "sysadmin": [Role.SYSADMIN]}[who]
    user = make_member(roles=roles, lots=[LotFactory(number=6)] if who == "owner" else [])
    client.force_login(user)
    assert client.get(reverse("lot_map_settings")).status_code == 403
    assert client.post(reverse("lot_map_settings"), {"street__loop": "X"}).status_code == 403
    assert not LotMapSettings.objects.exists()
    with pytest.raises(PermissionDenied):
        lot_map.save_street_names({"loop": "X"}, actor=user)


def test_a_new_owner_appears_after_a_transfer(homes):
    listed, _, _ = homes
    with system_access("t"):
        lot = Ownership.objects.get(person__user=listed).lot
        ownership = Ownership.objects.get(person__user=listed)
    services.end_ownership(ownership, actor=SYSTEM)
    buyer = make_member(lots=[lot])
    lots = _lots(buyer)
    assert [o["name"] for o in lots[1]["owners"]] == [buyer.person.display_name]
    assert lots[1]["mine"]


def test_a_former_owner_never_sees_the_map(client, homes):
    # 0.92.0 review: a login whose only home was sold holds no directory.view.
    _listed, _unlisted, sold = homes
    with pytest.raises(PermissionDenied):
        lot_map.map_for(sold)
    client.force_login(sold)
    response = client.get(reverse("directory") + "?map=1")
    assert response.status_code in (403, 404)
    assert "4 Alpha Way" not in response.content.decode()


def test_the_settings_preview_follows_the_directory_switch(client, homes):
    board = make_member(board=True, lots=[LotFactory(number=4)])
    client.force_login(board)
    page = client.get(reverse("lot_map_settings")).content.decode()
    assert "4 Alpha Way" in page.split("Which home each lot shows")[0]
    features.set_feature("directory", False, actor=board)
    page = client.get(reverse("lot_map_settings")).content.decode()
    assert "4 Alpha Way" not in page.split("Which home each lot shows")[0]


def test_a_gap_in_lot_numbers_warns_the_board(client):
    board = make_member(board=True, lots=[LotFactory(number=1)])
    LotFactory(number=3)
    client.force_login(board)
    page = client.get(reverse("lot_map_settings")).content.decode()
    assert 'data-testid="lot-map-placement-problem"' in page
    assert "there are 2 homes" in page
    assert lot_map.placement_problem()


def test_ticking_hide_my_details_takes_the_owner_off_the_map_and_listing(client):
    """My profile's "Hide my details in the Directory" (0.108, owner
    2026-12-14): ticked, the owner is off the map and the listing for
    neighbors; unticked, back on. Fictional data only."""
    owner = make_member(lots=[LotFactory(street_address="4 Hide Way")])
    neighbor = make_member(lots=[LotFactory()])
    name = owner.person.display_name
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    assert "Hide my details in the Directory (I understand property ownership is public" in page
    assert 'name="hide_details"' in page and 'name="hide_details" checked' not in page
    client.post(reverse("my_profile"), {"section": "directory", "hide_details": "on"})
    assert name not in {e["name"] for e in services.directory_entries(neighbor)}
    assert name not in {o["name"] for lot in _lots(neighbor).values() for o in lot["owners"]}
    assert (
        "checked"
        in client.get(reverse("my_profile"))
        .content.decode()
        .split('name="hide_details"')[1]
        .split(">")[0]
    )
    client.post(reverse("my_profile"), {"section": "directory"})
    assert name in {e["name"] for e in services.directory_entries(neighbor)}


def test_email_updates_show_open_with_the_saved_choice_picked(client):
    """My profile's Email updates (0.108, owner 2026-12-14): the radio
    choices show without opening anything, the saved one picked, and the
    form saves as a choice is picked (data-autosubmit); the Save button
    stays for a browser without JavaScript."""
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    client.post(reverse("my_profile"), {"section": "updates", "weekly_digest": "weekly"})
    page = client.get(reverse("my_profile")).content.decode()
    card = page.split('data-testid="notifications-card"')[1].split("</section>")[0]
    assert "<details" not in card.split('data-testid="updates-form"')[0]
    form = card.split('data-testid="updates-form"')[0].rsplit("<form", 1)[1]
    assert "data-autosubmit" in form
    weekly = card.split('value="weekly"')[1].split(">")[0]
    assert "checked" in weekly
    assert "data-autosubmit-button" in card and "Save email updates" in card


def test_email_updates_show_the_choice_in_force_before_any_is_saved(client):
    """0.108 screenshots: with nothing saved yet, "One email per update" (the
    choice in force) shows picked, not two empty circles."""
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("my_profile")).content.decode()
    card = page.split('data-testid="notifications-card"')[1].split("</section>")[0]
    now = card.split('name="weekly_digest" value="now"')[1].split(">")[0]
    assert "checked" in now
