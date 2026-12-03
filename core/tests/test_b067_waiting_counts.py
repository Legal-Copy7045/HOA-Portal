"""One definition of "waiting for you" (release 0.67.0; walkthrough
WD-BOARD-001, WP-BOARD-005, WD-HOME-003, WD-HOME-017, WP-HOME-014).

For every role the menu's My items badge, the switch segment of the current
mode, the dashboard's count and its "See all N" link, and the list that link
opens are one number (core.my_items: items_for_request, on_side, side_stats).
In a mode each view counts only its own side; the switch says which side is
which in words. Presentation only: the mode grants nothing."""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import my_items, navigation
from core.my_items import Item

pytestmark = pytest.mark.django_db


def _fake(monkeypatch, board=0, home=0):
    items = [Item("Invoices", f"Board item {i}", "d", "/finance/") for i in range(board)]
    items += [
        Item("My account", f"Home item {i}", "d", "/my-account/", side="home") for i in range(home)
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: items)
    return items


def _switch(client, mode):
    return client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})


def _sidebar(html: str) -> str:
    return html.split('id="sidebar"', 1)[1].split("</aside>", 1)[0]


def _badge(html: str) -> int:
    """The menu's My items badge (0 when none is drawn)."""
    m = re.search(
        r'href="/my-items/"[^>]*>.*?<span>My items</span>(?:<span class="badge-count">(\d+))?',
        _sidebar(html),
        re.S,
    )
    assert m, "no My items entry in the menu"
    return int(m.group(1) or 0)


def _segments(html: str) -> dict[str, int]:
    return {k: int(v) for k, v in re.findall(r'data-testid="mode-count-(board|home)">(\d+)', html)}


def _listed(html: str) -> int:
    """Rows the My items page lists (folded rows included)."""
    main = html.split('id="sidebar"', 1)[0] + html.split("</aside>", 1)[-1]
    return main.count('<li class="todo">')


def _see_all(html: str, testid: str) -> tuple[str, int]:
    m = re.search(rf'href="([^"]+)" data-testid="{testid}">\D*(\d+)', html)
    assert m, f"no {testid} link"
    return m.group(1).replace("&amp;", "&"), int(m.group(2))


@pytest.mark.parametrize("mode,count", [("board", 7), ("home", 8)])
def test_board_member_every_count_of_the_mode_agrees(client, monkeypatch, mode, count):
    _fake(monkeypatch, board=7, home=8)
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    _switch(client, mode)
    home = client.get(reverse("home")).content.decode()
    assert _segments(home) == {"board": 7, "home": 8}
    assert _badge(home) == count  # was the sum of both sides (100 vs 90)
    testid = "next-steps-all" if mode == "board" else "home-steps-all"
    url, n = _see_all(home, testid)
    assert n == count and url == f"/my-items/?side={mode}"
    page = client.get(url).content.decode()
    assert _listed(page) == count and _badge(page) == count
    assert f"All ({count})" in page or 'data-testid="my-items-filter"' not in page
    # The menu's own link lands on the same list.
    assert _listed(client.get(reverse("my_items")).content.decode()) == count


def test_my_items_offers_the_other_side_and_both(client, monkeypatch):
    _fake(monkeypatch, board=2, home=3)
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    _switch(client, "board")
    html = client.get(reverse("my_items")).content.decode()
    assert "Board work (2)" in html and "Your home (3)" in html and "Both (5)" in html
    assert _listed(client.get(reverse("my_items") + "?side=all").content.decode()) == 5
    home_list = client.get(reverse("my_items") + "?side=home")
    # A list of one side is drawn in that side's mode: the badge follows it.
    assert _listed(home_list.content.decode()) == 3 and _badge(home_list.content.decode()) == 3
    assert 'data-ui-mode="home"' in home_list.content.decode()


def test_switching_on_a_one_sided_list_lands_on_the_other_sides_list(client, monkeypatch):
    _fake(monkeypatch, board=2, home=3)
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    response = client.post(
        reverse("ui_mode"),
        {"mode": "home", "next": reverse("my_items") + "?side=board", "page_side": "board"},
    )
    assert response["Location"] == reverse("my_items") + "?side=home"


def test_committee_member_switch_reads_in_words_and_each_view_counts_its_own(client, monkeypatch):
    """WD-HOME-017, WP-HOME-014: "Committee work 5 / My home 10", not
    "Staff 5 / Owner 10"; the badge and "See all N" follow the view."""
    _fake(monkeypatch, board=5, home=10)
    reviewer = make_member(lots=[LotFactory()], roles=[Role.ARC_REVIEWER])
    client.force_login(reviewer)
    _switch(client, "home")
    html = client.get(reverse("home")).content.decode()
    assert '<span class="mode-seg-label">Committee work</span>' in html
    assert '<span class="mode-seg-label">My home</span>' in html
    assert '<span class="mode-seg-label">Staff</span>' not in html
    assert _segments(html) == {"board": 5, "home": 10}
    assert _badge(html) == 10
    url, n = _see_all(html, "home-steps-all")
    assert n == 10 and url == "/my-items/?side=home"
    assert _listed(client.get(url).content.decode()) == 10
    _switch(client, "board")
    html = client.get(reverse("home")).content.decode()
    assert _badge(html) == 5
    url, n = _see_all(html, "next-steps-all")
    assert (url, n) == ("/my-items/?side=board", 5)
    page = client.get(url).content.decode()
    assert _listed(page) == 5 and "Committee work (5)" in page


def test_board_and_staff_labels_are_unchanged(client):
    client.force_login(make_member(board=True, lots=[LotFactory()]))
    html = client.get(reverse("home")).content.decode()
    assert '<span class="mode-seg-label">Board</span>' in html
    assert '<span class="mode-seg-label">Owner</span>' in html
    assert navigation.mode_name(frozenset({"manager", "owner"})) == "Staff"


def test_manager_with_no_home_has_one_list_and_one_number(client, monkeypatch):
    _fake(monkeypatch, board=4)
    client.force_login(make_member(roles=[Role.MANAGER]))
    html = client.get(reverse("home")).content.decode()
    assert not _segments(html)
    assert _badge(html) == 4
    url, n = _see_all(html, "next-steps-all")
    assert (url, n) == ("/my-items/", 4)
    page = client.get(url).content.decode()
    assert _listed(page) == 4 and 'data-testid="my-items-sides"' not in page


@pytest.mark.parametrize("who", ["owner", "authorized"])
def test_owner_and_contact_dashboard_count_is_the_list(client, monkeypatch, who):
    """People with no My items page: the For you to do count is every item
    waiting for them, and nothing is filtered by a side."""
    from community import services as community
    from community.models import Account, Person
    from community.tests.factories import UserFactory, enroll_totp
    from core.policy import SYSTEM
    from core.scoping import system_access

    lot = LotFactory()
    user = make_member(lots=[lot])
    if who == "authorized":
        with system_access("test"):
            account = Account.objects.get(lot=lot, closed_on__isnull=True)
        user = UserFactory()
        person = community.record_person(display_name="Al Authorized", actor=SYSTEM)
        with system_access("test"):
            Person.objects.filter(pk=person.pk).update(user=user)
        enroll_totp(user)
        community.add_account_contact(account, person=person, kind="authorized", actor=SYSTEM)
    _fake(monkeypatch, home=5)
    client.force_login(user)
    html = client.get(reverse("home")).content.decode()
    m = re.search(r'data-testid="what-you-need"[^>]*>.*?For you to do.*?(\d+)', html, re.S)
    assert m and int(m.group(1)) == 5
    assert not _segments(html)


def test_the_mode_never_changes_what_is_waiting(rf, monkeypatch):
    """Presentation only: the items (and so every permission check behind
    them) are the same whichever side is shown; only the count shown differs."""
    items = _fake(monkeypatch, board=2, home=3)
    assert my_items.on_side(items, "board") + my_items.on_side(items, "home") != []
    assert len(my_items.on_side(items, "")) == 5
    assert len(my_items.on_side(items, "board")) == 2
    assert len(my_items.on_side(items, "home")) == 3
