"""Homeowner Mode and Board Mode after the 0.48.0 walkthrough (D116 review
fixes): board pages opened from the dashboard switch to Board Mode, one
definition of "waiting", a switch only for people with a homeowner side, a
phone chip that names where it goes, one banner on a board page."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.test import RequestFactory
from django.urls import resolve, reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import navigation
from core.tests.test_modes import _items, switch, zone

pytestmark = pytest.mark.django_db


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory()])
    client.force_login(user)
    return user


def _side(user, path: str, own=None):
    request = RequestFactory().get(path)
    request.resolver_match = resolve(path)
    request.user = user
    if own is not None:
        user._page_own_matter = own
    return navigation.page_side(request)


# --- WD-002: board pages opened from the dashboard are Board Mode's ---------------------------

BOARD_DETAIL_PAGES = [
    "/board/approvals/",
    "/board/decisions/",
    "/board/consents/1/",
    "/finance/invoices/6/",
    "/finance/disbursements/8/",
    "/board/people/1/",
    "/finance/vendors/5/",
]


@pytest.mark.parametrize("path", BOARD_DETAIL_PAGES)
def test_board_work_pages_belong_to_board_mode(board, path):
    assert _side(board, path) == navigation.BOARD_MODE


@pytest.mark.parametrize("path", ["/arc/18/", "/violations/4/", "/lots/1/"])
def test_a_shared_detail_page_follows_whose_matter_it_is(board, path):
    # Someone else's matter: acting for the association.
    assert _side(board, path, own=False) == navigation.BOARD_MODE
    # One's own matter: the homeowner's page.
    assert _side(board, path, own=True) == navigation.HOME_MODE


def test_votes_and_meetings_stay_neutral(board):
    for path in ("/votes/1/", "/elections/1/", "/surveys/1/"):
        try:
            assert _side(board, path) is None, path
        except Exception as exc:  # an address that does not exist here
            if "Resolver404" not in type(exc).__name__:
                raise


def test_opening_someone_elses_home_from_homeowner_mode_switches_to_board_mode(client):
    mine, other = LotFactory(), LotFactory()
    client.force_login(make_member(board=True, lots=[mine]))
    switch(client, "home")
    html = client.get(reverse("lot_detail", args=[other.pk])).content.decode()
    assert 'data-ui-mode="board"' in html and "data-board-badge" in html
    html = client.get(reverse("lot_detail", args=[mine.pk])).content.decode()
    assert 'data-ui-mode="home"' in html and "data-board-badge" not in html


# --- WD-003 / WP-001: one definition of "waiting" ---------------------------------------------


def _count(html: str, testid: str) -> int:
    m = re.search(rf'data-testid="{testid}">(\d+)', html)
    return int(m.group(1)) if m else 0


def test_every_count_comes_from_side_stats_and_they_agree(client, board, monkeypatch):
    _items(monkeypatch, board=4, overdue_board=1, home=2)
    board_n, home_n = 5, 2
    # One dashboard per mode (0.69.0): each mode's dashboard shows its own
    # count, the same as the switch segment and the menu badge.
    switch(client, "board")
    html = client.get(reverse("home")).content.decode()
    assert _count(html, "mode-count-board") == board_n
    assert _count(html, "mode-count-home") == home_n
    assert (
        f"{board_n} need you" in zone(html, "board")
        or _count(zone(html, "board"), "tile-needs-count") == board_n
    )
    assert f'>{board_n}<span class="sr-only"> waiting on you' in html
    switch(client, "home")
    html = client.get(reverse("home")).content.decode()
    assert _count(zone(html, "home"), "what-you-need-count") == home_n
    assert f'>{home_n}<span class="sr-only"> waiting on you' in html
    switch(client, "board")
    html = client.get(reverse("my_items")).content.decode()
    assert _count(html, "mode-dot") == home_n
    assert _count(html, "part-board-count") == board_n
    # My items lists the mode's side; both sides together, with the same counts.
    html = client.get(reverse("my_items") + "?side=all").content.decode()
    assert _count(html, "part-board-count") == board_n
    assert _count(html, "part-home-count") == home_n
    switch(client, "home")
    html = client.get(reverse("my_items")).content.decode()
    assert _count(html, "mode-dot") == board_n
    assert f"{board_n} board items need you" in html


# --- WD-007: board-only news is not homeowner news -------------------------------------------


def test_board_only_announcements_are_not_in_homeowner_news(client, board):
    from comms.models import Announcement, Audience

    Announcement.objects.create(
        title="Board only: quotes", body="x", audience=Audience.BOARD, published_by=board
    )
    Announcement.objects.create(title="Pond cleared", body="x", published_by=board)
    switch(client, "home")
    html = client.get(reverse("home")).content.decode()
    assert "Pond cleared" in html and "Board only: quotes" not in html
    # Still on Announcements for the board.
    assert "Board only: quotes" in client.get(reverse("announcements")).content.decode()


# --- WP-002: the phone chip names its destination --------------------------------------------


def test_the_phone_pill_is_the_same_board_owner_pill(client, board):
    # Owner 2026-11-30: the phone's top bar has the same slim pill as the sidebar,
    # Board first, then Owner; the side you are on is the checked radio.
    switch(client, "board")
    html = client.get(reverse("my_items")).content.decode()
    top = html.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
    pill = top.split('data-testid="mode-chip"', 1)[1].split("</form>", 1)[0]
    assert "mode-switch-compact" in top and 'role="radiogroup"' in top
    assert pill.index('value="board"') < pill.index('value="home"')
    assert '<span class="mode-seg-label">Board</span>' in pill
    assert '<span class="mode-seg-label">Owner</span>' in pill
    board_btn = pill.split('value="board"', 1)[1].split("</button>", 1)[0]
    assert 'aria-checked="true"' in board_btn
    assert 'title="Homeowner Mode' in pill  # the full name stays in the title
    switch(client, "home")
    html = client.get(reverse("my_items")).content.decode()
    pill = html.split('data-testid="mode-chip"', 1)[1].split("</form>", 1)[0]
    home_btn = pill.split('value="home"', 1)[1].split("</button>", 1)[0]
    assert 'aria-checked="true"' in home_btn


# --- WP-004: one banner above a board page's title ---------------------------------------------


def test_a_board_page_has_one_line_chip_with_the_switch(client, board, monkeypatch):
    # 0.69.0 (owner 2026-12-03): the banner is a one-line chip, the mode's name
    # and the switch; no notice and no Dismiss on a board page.
    _items(monkeypatch, home=1, soon_home=1)
    html = client.get(reverse("people")).content.decode()
    main = html.split('id="main"', 1)[1].split("<h1", 1)[0]
    assert 'data-testid="cross-notice"' not in main and "Dismiss" not in main
    strip = main.split('class="board-strip board-chip"', 1)[1].split("</div>", 1)[0]
    assert "Board Mode" in strip and 'data-testid="chip-switch"' in strip
    assert "Switch to Homeowner Mode (2 waiting)" in strip
    assert "items at home need you" not in strip


# --- WP-007: no "Go to" link to the mode one is in -------------------------------------------


def test_zone_links_only_lead_somewhere(client, board):
    switch(client, "board")
    html = client.get(reverse("home")).content.decode()
    assert "Go to Board Mode" not in html
    switch(client, "home")
    html = client.get(reverse("home")).content.decode()
    assert "Go to Homeowner Mode" not in html


# --- WP-008 / WD-010: no switch without a homeowner side --------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "label"),
    [
        ({"roles": [Role.MANAGER]}, "Staff"),
        ({"roles": [Role.AUDITOR]}, "Staff"),
        ({"roles": [Role.SYSADMIN]}, "Staff"),
        ({"board": True}, "Board"),
    ],
)
def test_staff_without_a_home_have_no_switch_and_stay_in_board_mode(client, kwargs, label):
    client.force_login(make_member(**kwargs))
    html = client.get(reverse("home")).content.decode()
    assert "data-mode-switch" not in html and 'data-testid="mode-chip"' not in html
    assert 'data-ui-mode="board"' in html and f"<title>{label} · " in html
    assert client.post(reverse("ui_mode"), {"mode": "home"}).status_code == 404
    session = client.session
    session[navigation.MODE_SESSION_KEY] = "home"
    session.save()
    assert 'data-ui-mode="board"' in client.get(reverse("home")).content.decode()


def test_a_manager_without_a_home_sees_each_page_once_in_the_menu(client):
    client.force_login(make_member(roles=[Role.MANAGER]))
    nav = client.get(reverse("home")).context["nav"]
    urls = [i["url"].partition("?")[0] for s in nav["sections"] for i in s["items"]]
    assert len(urls) == len(set(urls)), urls


# --- WD-001, WD-005, WP-005, WP-013, WP-014: layout --------------------------------------------


def test_the_switch_fits_the_sidebar():
    # Owner 2026-11-30: one line, segments as wide as their words, 40 px tall.
    css = Path("static/css/site.css").read_text()
    pill = css.split(".mode-switch {", 1)[1].split("}", 1)[0]
    assert "display: flex" in pill and "width: max-content" in pill and "max-width:" in pill
    # Owner 2026-12-01: centred in the sidebar.
    assert "margin: 0 auto .8rem" in pill
    assert "grid-template-columns: minmax(0, 1fr) minmax(0, 1fr)" not in css
    rule = css.split(".mode-seg {", 1)[1].split("}", 1)[0]
    assert "flex-direction: column" not in rule and "nowrap" in rule
    assert "min-height: 40px" in rule and "min-width: 40px" in rule
    # Owner 2026-12-01: the switch stays in the menu on a phone as well as in the top bar.
    assert ".sidebar .mode-switch { display: none; }" not in css


def test_agenda_tabs_are_separate_tabs_and_add_has_one_plus(client, board):
    html = client.get(reverse("board_agenda")).content.decode()
    tabs = html.split('data-testid="agenda-tabs"', 1)[1].split("</nav>", 1)[0]
    assert html.split('data-testid="agenda-tabs"', 1)[0].rstrip().endswith('aria-label="Show"')
    assert '<nav class="subnav"' in html and tabs.count("<a ") == 2
    summary = html.split('id="add"', 1)[1].split("</summary>", 1)[0]
    assert "<svg" not in summary  # the panel's own marker is the one plus


def test_role_map_has_one_role_control_per_screen():
    tpl = Path("templates/core/role_map.html").read_text()
    css = Path("static/css/site.css").read_text()
    assert 'class="field rm-role-field"' in tpl
    assert ".rm-filters .rm-role-field { display: none; }" in css


def test_disbursement_reason_belongs_to_decline():
    tpl = Path("templates/ledger/disbursement_detail.html").read_text()
    decline = tpl.split('<details class="decision-decline"', 1)[1].split("</details>", 1)[0]
    assert 'id="decline-note"' in decline and "required" in decline
    approve = tpl.split('class="decision-form"', 1)[1].split("</form>", 1)[0]
    assert "decline-note" not in approve
    assert (
        ".decision-form input:not([type=hidden]) { width: 100%; }"
        in Path("static/css/site.css").read_text()
    )


def test_switching_to_owner_from_a_board_detail_page_leaves_it(client, board):
    """Owner 2026-12-01: on /finance/collections/1/ the switch "won't toggle back":
    a detail page under a board-only entry is always drawn in Board Mode, so the
    switch to Homeowner Mode must not send the person back to it."""
    switch(client, "board")
    for path in ("/finance/collections/1/", "/finance/invoices/6/", "/board/approvals/"):
        response = client.post(reverse("ui_mode"), {"mode": "home", "next": path})
        assert response.status_code == 302
        assert response["Location"] != path, path
    # A page both sides share keeps its address.
    response = client.post(reverse("ui_mode"), {"mode": "home", "next": reverse("my_items")})
    assert response["Location"] == reverse("my_items")


def _luminance(hex_colour: str) -> float:
    rgb = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _ratio(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_board_strip_switch_link_is_readable_in_light_and_dark():
    """Owner 2026-12-04: "Switch to Homeowner Mode" was dark green on the
    dark purple strip in dark mode. It now uses the strip's ink, which meets
    WCAG AA (4.5:1) on the strip in both themes."""
    import re

    css = Path("static/css/site.css").read_text()
    assert ".board-strip > form button.link, .board-strip > a { color: var(--board-ink);" in css
    light = re.search(r":root \{ --board: #\w+; --board-ink: (#\w{6}); --board-bg: (#\w{6});", css)
    # D182: the dark values are palette data (core/palettes.py -> schemes.css).
    from core import palettes

    dark_tokens = palettes.STATUS["dark"]
    dark = re.match(
        r"(#\w{6}) (#\w{6})", f"{dark_tokens['--board-ink']} {dark_tokens['--board-bg']}"
    )
    assert light and dark
    for ink, bg in (light.groups(), dark.groups()):
        assert _ratio(ink, bg) >= 4.5, (ink, bg)
