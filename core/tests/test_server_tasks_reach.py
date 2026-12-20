"""Server tasks is easy to reach for a sysadmin (owner's report, 0.48.0:
"server tasks page is really hard to find").

Cause: for a sysadmin who also sits on the board (the usual first officer),
Server tasks was folded under Sysadmin activity (a SUBPAGE, WT-007), so it
had no menu entry of its own; System status linked it only in small print,
and search knew no page names. Now: its own entry right under System status
for whoever runs server tasks, a button on System status, and a "Pages"
search area. A board member who is not a sysadmin keeps the history under
Sysadmin activity and gets no menu entry or button to run anything."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.tests.ops_pages import ops_page
from core.tests.test_nav_streamline import entry, menu

pytestmark = pytest.mark.django_db


def test_a_sysadmin_on_the_board_has_server_tasks_under_system_status(client):
    both = make_member(board=True, roles=[Role.SYSADMIN], lots=[LotFactory()])
    # D-SYSADMIN (owner 2026-12-18): Server tasks became the System
    # administration areas; its address opens the dashboard.
    admin = menu(client, both)["Server"]  # 0.78.0: was "Admin"
    assert admin[0] == "System administration"
    backups = reverse("sysadmin_area", args=["backups"])
    item = entry(client, both, "System administration", backups)
    assert item["current"] and item["url"] == reverse("sysadmin_home")
    # The Association overview (which holds the Sysadmin activity log since
    # 0.78.0) does not also claim the page.
    assert not entry(client, both, "Association overview", backups)["current"]


def test_a_sysadmin_alone_keeps_the_short_admin_menu(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    assert menu(client, sysadmin)["Server"] == [
        # D-SYSADMIN (owner 2026-12-18): System status, Server tasks,
        # Incidents and Error reports in one entry.
        "System administration",
        # 0.55.0 walkthrough WT-012: a sysadmin's daily jobs in the menu.
        "Keys and connections",
        # D181: Approval rules (owner 2026-12-08).
        "Approval rules",
        # 0.77.0: Branding and Microsoft Clarity, so the hub's own name.
        "Site settings",
    ]


def test_a_board_member_who_is_not_a_sysadmin_has_no_entry(client):
    board = make_member(board=True, lots=[LotFactory()])
    sections = menu(client, board)
    assert "Server" not in sections
    assert not any("Server tasks" in labels for labels in sections.values())
    # The history still opens from the Sysadmin activity log (WT-007), an
    # Association overview page since 0.78.0; the old address leads there.
    history = reverse("sysadmin_area", args=["history"])
    client.force_login(board)
    assert client.get(reverse("server_tasks"))["Location"] == history
    assert entry(client, board, "Association overview", history)["current"]


@pytest.mark.parametrize(
    "make",
    [
        lambda: make_member(lots=[LotFactory()]),
        lambda: make_member(roles=[Role.MANAGER]),
        lambda: make_member(roles=[Role.AUDITOR]),
    ],
)
def test_others_never_see_it(client, make):
    user = make()
    sections = menu(client, user)
    assert not any("Server tasks" in items for items in sections.values())
    assert ops_page(client, "server_tasks").status_code == 403
    page = client.get(reverse("search"), {"q": "server tasks"}).content.decode()
    assert reverse("server_tasks") not in page


def test_system_status_has_a_prominent_button(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    # D-SYSADMIN: the tasks live on the dashboard's area pages.
    page = client.get(reverse("sysadmin_home")).content.decode()
    assert 'data-testid="ops-areas"' in page
    assert f'href="{reverse("sysadmin_area", args=["backups"])}"' in page


@pytest.mark.parametrize("q", ["server tasks", "backup", "restore drill", "Server"])
def test_search_finds_server_tasks_for_a_sysadmin(client, q):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    page = client.get(reverse("search"), {"q": q}).content.decode()
    assert f'href="{reverse("server_tasks")}"' in page


def test_search_finds_keys_and_connections_for_a_sysadmin_only(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    assert (
        reverse("keys_connections") in client.get(reverse("search"), {"q": "smtp"}).content.decode()
    )
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    assert (
        reverse("keys_connections")
        not in client.get(reverse("search"), {"q": "smtp"}).content.decode()
    )


def test_page_search_follows_the_menu_permissions():
    from core import page_search

    owner = make_member(lots=[LotFactory()])
    names = {name for _label, name in page_search._pages(owner)}
    assert "server_tasks" not in names and "system_status" not in names
    sysadmin = make_member(roles=[Role.SYSADMIN])
    names = {name for _label, name in page_search._pages(sysadmin)}
    assert {"server_tasks", "sysadmin_home", "keys_connections"} <= names
