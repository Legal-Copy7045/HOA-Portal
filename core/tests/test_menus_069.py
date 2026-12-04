"""0.69.0 (owner's decisions of 2026-12-03, parts 4 to 6): the menu per role.

Owners get Home change requests and Violation notices in My home; the board
gets Invitations, People and Records requests; the sysadmin's empty
Invitations entry is gone (it opens from System status); the manager's and
auditor's Community group starts folded; the badge counts still agree with My
items. Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.tests.factories import LotFactory, make_member
from core import navigation
from core.tests.test_nav_streamline import role_users

pytestmark = pytest.mark.django_db


@pytest.fixture
def users():
    return role_users(make_member(board=True, lots=[LotFactory()]))


def _nav(client, user, mode=None, url="/"):
    client.force_login(user)
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    response = client.get(url)
    assert response.status_code == 200
    return response.context["nav"]


def nav_of(client, user):
    return _nav(client, user, mode="board")


def _names(nav) -> dict[str, str]:
    return {i["name"]: i["label"] for s in nav["sections"] for i in navigation.entries(s)}


def test_owner_menu_has_home_change_requests_and_violation_notices(client, users):
    nav = _nav(client, users["owner"])
    names = _names(nav)
    assert names["arc_list?mine=1"] == "Home change requests"
    assert names["violations?mine=1"] == "Violation notices"
    group = next(s for s in nav["sections"] if s["title"] == "My home")
    # (My history is only for people with past ownerships.)
    assert [i["name"] for i in group["items"]] == [
        "my_lot",
        "my_account",
        "requests?mine=1",
        "arc_list?mine=1",
        "violations?mine=1",
    ]


def test_tenant_and_view_only_menus_only_have_what_they_may_open(client, users):
    assert "arc_list?mine=1" not in _names(_nav(client, users["tenant"]))
    assert "violations?mine=1" not in _names(_nav(client, users["tenant"]))


def test_violation_notice_count_is_on_its_own_entry_and_agrees_with_my_items(client, users):
    from core.my_items import Item

    owner = users["owner"]
    client.force_login(owner)
    from core import my_items

    real = my_items.items_for_request
    item = Item("Violations", "Notice", "", "/x/", nav="violations?mine=1", side="home")
    my_items.items_for_request = lambda request: [*real(request), item]
    try:
        nav = client.get("/").context["nav"]
    finally:
        my_items.items_for_request = real
    by_name = {i["name"]: i for s in nav["sections"] for i in navigation.entries(s)}
    assert by_name["violations?mine=1"]["count"] == 1
    assert by_name["requests?mine=1"]["count"] == 0
    assert sum(s["count"] for s in nav["sections"] if s["title"] == "My home") == 1


def test_board_menu_has_invitations_people_and_records_requests(client, users):
    names = _names(_nav(client, users["board"], mode="board"))
    assert names["rollout"] == "Invitations"
    assert names["people"] == "People"
    assert names["records_requests"] == "Records requests"
    # The old names are not in the menu any more.
    assert "invitations" not in names
    rows = [i["label"] for s in nav_of(client, users["board"])["sections"] for i in s["items"]]
    assert not any("overview" in label.lower() for label in rows)


def test_the_sysadmin_has_no_invitations_entry_but_a_link_on_system_status(client, users):
    nav = _nav(client, users["sysadmin"])
    assert "invitations" not in _names(nav) and "rollout" not in _names(nav)
    page = client.get(reverse("system_status")).content.decode()
    assert reverse("invitations") in page


@pytest.mark.parametrize("role", ["manager", "auditor"])
def test_manager_and_auditor_community_group_is_folded(client, users, role):
    nav = _nav(client, users[role])
    community = next(s for s in nav["sections"] if s["title"] == "Community")
    assert not community["open"] and not community["open_wide"]
    # On one of its pages the group opens.
    nav = _nav(client, users[role], url=reverse("community_info"))
    community = next(s for s in nav["sections"] if s["title"] == "Community")
    assert community["open"]


def test_only_roles_that_may_invite_see_the_entry(client, users):
    for role in ("owner", "manager", "auditor", "arc_reviewer", "sysadmin"):
        assert "rollout" not in _names(_nav(client, users[role])), role
