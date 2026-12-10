"""D144 (the owner's decision of 2026-11-30): one Requests entry with two
tabs for the board and the manager (WD-007), and the owner's menu by task
(WP-010)."""

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import navigation
from core.tests.test_nav_streamline import _contact, menu, role_users

pytestmark = pytest.mark.django_db


# --- WD-007: Requests ------------------------------------------------------------------


def _entry(client, user, label):
    client.force_login(user)
    response = client.get(reverse("home"))
    for s in response.context["nav"]["sections"]:
        for i in s["items"]:
            if i["label"] == label:
                return i
    return None


@pytest.mark.parametrize("role", ["board", "manager"])
def test_one_requests_entry_with_one_combined_count(client, role, monkeypatch):
    user = make_member(board=True) if role == "board" else make_member(roles=[Role.MANAGER])
    from core import my_items

    real = my_items.nav_counts

    def counts(u, request=None):
        out = dict(real(u, request))
        out.update({"inbox": 2, "records_requests": 3})
        return out

    monkeypatch.setattr(my_items, "nav_counts", counts)
    if role == "board":
        client.force_login(user)
        client.post(reverse("ui_mode"), {"mode": "board", "next": "/"})
    # D179 (owner 2026-12-08): owner questions are part of the one Inbox.
    item = _entry(client, user, "Inbox")
    assert item is not None and item["url"] == reverse("inbox")
    assert item["count"] == 2  # 0.69.0: Records requests has its own entry (and count)
    assert _entry(client, user, "Owner questions and problems") is None
    records = _entry(client, user, "Records requests")
    assert records is None or records["count"] == 3
    assert _entry(client, user, "Owner requests") is None


def test_the_two_tabs_and_each_list_keeps_its_page(client):
    board = make_member(board=True)
    client.force_login(board)
    # D179: the board's list of owner questions is the one Inbox; Records
    # requests keeps its own page, linked to the Inbox.
    page = client.get(reverse("records_requests")).content.decode()
    tabs = page.split('data-testid="requests-tabs"', 1)[1].split("</nav>", 1)[0]
    assert f'href="{reverse("inbox")}"' in tabs
    assert 'aria-current="page">Records requests</a>' in tabs
    assert client.get(reverse("requests"))["Location"] == reverse("inbox") + "?view=owners"
    assert "<h1>Records requests</h1>" in client.get(reverse("records_requests")).content.decode()
    # The Records requests page marks the Requests entry current.
    response = client.get(reverse("records_requests"))
    current = [
        i["label"] for s in response.context["nav"]["sections"] for i in s["items"] if i["current"]
    ]
    assert current == ["Records requests"]  # 0.69.0: its own menu entry


def test_owners_see_no_tabs_and_keep_their_own_requests(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("requests") + "?mine=1").content.decode()
    assert 'data-testid="requests-tabs"' not in page and "<h1>My requests</h1>" in page
    assert client.get(reverse("records_requests")).status_code in (200, 302, 403, 404)
    page = client.get(reverse("records_requests") + "?mine=1").content.decode()
    assert 'data-testid="requests-tabs"' not in page


# --- WP-010: the owner's menu ----------------------------------------------------------

OWNER = {
    "": ["Dashboard", "Help"],
    # D-MENUS: one My requests (ARC requests and violations inside it);
    # the catch-all group "More" is named "Community".
    "My home": [
        "My home",
        "My account",
        "My requests",
        "Home change requests (ARC)",
        "Violation notices",
    ],
    "Votes and meetings": ["Votes and surveys", "Calendar", "Announcements"],
    "Documents": ["Documents", "Resolutions and policies", "Budget and money"],
    # 0.81.0 (owner 2026-12-06): Our community leads the group; 0.89.0 it is
    # also About the community (one page, one entry).
    "Community": ["Our community"],
}


def test_the_owner_menu_is_grouped_by_task(client):
    owner = make_member(lots=[LotFactory()])
    got = menu(client, owner)
    assert got == OWNER


def test_every_group_starts_open(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    sections = client.get(reverse("home")).context["nav"]["sections"]
    opened = {s["title"]: s["open"] for s in sections if s["title"]}
    assert opened == {
        "My home": True,
        "Votes and meetings": True,
        "Documents": True,
        "Community": True,  # 0.88.0 (owner 2026-12-08): every group starts expanded
    }


def test_optional_pages_go_under_more(client):
    from core import features

    board = make_member(board=True)
    for key in ("vendor_reviews", "reservations"):
        features.set_feature(key, True, actor=board)
    owner = make_member(lots=[LotFactory()])
    more = menu(client, owner)["Community"]
    assert more[0] == "Our community"
    assert "About the community" not in more  # part of Our community (0.89.0)
    for label in ("Common area bookings", "Vendor reviews"):
        assert label in more, more


def test_contacts_see_only_what_they_saw_and_tenants_keep_the_flat_menu(client):
    board = make_member(board=True, lots=[LotFactory()])
    users = role_users(board)
    view_only = menu(client, users["view_only"])
    assert "Pay and account" not in view_only
    assert view_only["My home"] == ["My home", "My account", "My requests", "Violation notices"]
    tenant = menu(client, users["tenant"])
    assert list(tenant) == ["", "Community"]
    assert tenant[""] == ["Dashboard", "My requests", "Help"]
    assert menu(client, users["former_owner"]) == {"": ["Dashboard", "My history"]}


def test_every_owner_page_stays_reachable(client):
    """The regroup moves entries; it never drops one."""
    owner = make_member(lots=[LotFactory()])
    lot = LotFactory()
    make_member(lots=[lot])  # the account the contact is on
    contact = _contact(lot, "authorized")
    for user in (owner, contact):
        client.force_login(user)
        request = client.get(reverse("home")).wsgi_request
        groups = navigation.policy.roles_for(user).groups
        before, _best = navigation._build_side(request, groups, {}, "", False)
        names_before = {i["name"] for s in before for i in s["items"]}
        after = client.get(reverse("home")).context["nav"]["sections"]
        names_after = {i["name"] for s in after for i in s["items"]}
        assert names_before == names_after


def test_the_old_hub_address_opens_our_community(client):
    """0.89.0 (owner 2026-12-09): About the community is part of Our community."""
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    response = client.get(reverse("community_info"), follow=True)
    assert response.status_code == 200
    assert response.redirect_chain == [(reverse("our_community"), 301)]
