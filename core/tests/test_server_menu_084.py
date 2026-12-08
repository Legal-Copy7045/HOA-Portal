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
