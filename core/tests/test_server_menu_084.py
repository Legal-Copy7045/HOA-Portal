"""0.84.0 (owner 2026-12-07, D100): a board member's Server comes after
Community. Every other role keeps its order."""

import pytest

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.tests.test_admin_menu_078 import _nav, _tree

pytestmark = pytest.mark.django_db


def test_community_then_settings_then_server_for_a_board_sysadmin(client):
    # No home of their own, so no Homeowner/Board switch: one menu with both.
    both = make_member(board=True, roles=[Role.SYSADMIN])
    nav = _nav(client, both)
    titles = list(_tree(nav))
    assert "Community" in titles and "Server" in titles
    assert titles.index("Community") < titles.index("Settings") < titles.index("Server")
    assert titles[-2:] == ["Settings", "Server"]
    assert [s["title"] for s in nav["tail_sections"]] == ["Settings", "Server"]
    assert not {"Settings", "Server"} & {s["title"] for s in nav["work_sections"]}
    html = client.get("/").content.decode()
    assert html.index('data-testid="nav-own"') < html.index('data-testid="nav-tail"')


def test_board_mode_and_homeowner_mode_keep_their_sections(client):
    both = make_member(board=True, roles=[Role.SYSADMIN], lots=[LotFactory()])
    board = list(_tree(_nav(client, both, "board")))
    assert board[-3:] == ["Finance", "Settings", "Server"]
    assert "Community" not in board
    home = list(_tree(_nav(client, both, "home")))
    assert "Server" not in home and "Association" not in home


def test_a_board_member_who_is_not_a_sysadmin_has_settings_last(client):
    board = make_member(board=True)
    titles = list(_tree(_nav(client, board)))
    assert titles.index("Community") < titles.index("Settings") == len(titles) - 1


def test_a_sysadmin_who_is_not_on_the_board_keeps_the_old_order(client):
    nav = _nav(client, make_member(roles=[Role.SYSADMIN]))
    assert nav["tail_sections"] == []
    assert [s["title"] for s in nav["work_sections"]] == ["Server"]


def test_manager_and_auditor_have_no_tail(client):
    for role in (Role.MANAGER, Role.AUDITOR):
        assert _nav(client, make_member(roles=[role]))["tail_sections"] == []


def test_no_two_sidebar_entries_share_a_label_in_any_role_or_mode(client):
    """0.84.0: with "Manage " dropped from Publish & decide, a menu that
    draws a work entry and its Community twin must still list each page once."""
    from collections import Counter

    people = {
        "board+sysadmin, no home": (make_member(board=True, roles=[Role.SYSADMIN]), [None]),
        "board, no home": (make_member(board=True), [None]),
        "board with a home": (make_member(board=True, lots=[LotFactory()]), ["board", "home"]),
        "manager": (make_member(roles=[Role.MANAGER]), [None]),
        "auditor": (make_member(roles=[Role.AUDITOR]), [None]),
        "sysadmin": (make_member(roles=[Role.SYSADMIN]), [None]),
        "arc": (make_member(roles=[Role.ARC_REVIEWER], lots=[LotFactory()]), ["board", "home"]),
        "owner": (make_member(lots=[LotFactory()]), [None]),
    }
    for who, (user, modes) in people.items():
        for mode in modes:
            nav = _nav(client, user, mode)
            labels = [i["label"] for s in nav["sections"] for i in s["items"]]
            labels += [s["hub"]["label"] for s in nav["sections"] if s.get("hub")]
            dupes = [k for k, n in Counter(labels).items() if n > 1]
            assert not dupes, (who, mode, dupes)


def test_publish_and_decide_has_no_manage_prefix(client):
    board = make_member(board=True)
    tree = _tree(_nav(client, board))
    assert not [x for x in tree["Publish & decide"] if x.startswith("Manage ")]
    assert tree["Publish & decide"][-7:] == [
        "Votes and surveys",
        "Announcements",
        "Board letters",
        "Signatures",
        "Calendar",
        "Documents",
        "Resolutions and policies",
    ]
