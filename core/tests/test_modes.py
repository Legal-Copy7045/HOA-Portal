"""Homeowner Mode and Board Mode (D116): a switch for people with a board or
staff role, remembered per login, deep links that switch it, a dashboard and
menu that follow it, and never any change to what anyone may do."""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import navigation

pytestmark = pytest.mark.django_db

SWITCH = "data-mode-switch"


def nav_labels(response) -> list[str]:
    """Menu entries (links in the sidebar) as drawn."""
    html = response.content.decode()
    sidebar = html.split('id="sidebar"', 1)[1].split("</aside>", 1)[0]
    return re.findall(r"<span>([^<]+)</span>", sidebar)


def sidebar(response) -> str:
    return response.content.decode().split('id="sidebar"', 1)[1].split("</aside>", 1)[0]


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory()])
    client.force_login(user)
    return user


def switch(client, mode, next_url="/"):
    return client.post(reverse("ui_mode"), {"mode": mode, "next": next_url})


# --- Who gets the switch ------------------------------------------------------------------


def test_owners_and_committee_members_never_see_the_switch(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("home"))
    assert SWITCH not in page.content.decode()
    assert "data-ui-mode" not in page.content.decode()
    assert client.post(reverse("ui_mode"), {"mode": "board"}).status_code == 404


def test_committee_members_without_a_staff_role_have_no_switch_and_keep_survey_tools(client):
    member = make_member(lots=[LotFactory()])
    client.force_login(member)
    assert SWITCH not in client.get(reverse("voting")).content.decode()


@pytest.mark.parametrize(
    ("kwargs", "label"),
    [
        ({"board": True}, "Board"),
        ({"roles": [Role.MANAGER]}, "Staff"),
        ({"roles": [Role.AUDITOR]}, "Staff"),
        ({"roles": [Role.SYSADMIN]}, "Staff"),
        ({"roles": [Role.ARC_REVIEWER]}, "Staff"),
    ],
)
def test_every_board_or_staff_role_gets_the_switch_with_its_label(client, kwargs, label):
    client.force_login(make_member(lots=[LotFactory()], **kwargs))
    html = client.get(reverse("home")).content.decode()
    assert SWITCH in html and 'role="radiogroup"' in html
    # Owner 2026-11-30: the slim pill reads "Board" (or "Staff") / "Owner".
    assert f'<span class="mode-seg-label">{label}</span>' in html
    assert '<span class="mode-seg-label">Owner</span>' in html
    assert 'role="status" aria-live="polite"' in html


# --- The modes ------------------------------------------------------------------------------


def test_staff_start_in_board_mode_with_the_work_sections_only(client, board):
    page = client.get(reverse("home"))
    html = page.content.decode()
    assert 'data-ui-mode="board"' in html and 'data-testid="mode-bar"' in html
    labels = nav_labels(page)
    for entry in ("Association", "Publish and decide", "Finance", "Manage votes and surveys"):
        assert entry in labels
    assert "My home" not in labels and "Community" not in labels
    assert "<title>Board · Dashboard" in html


def test_homeowner_mode_is_what_an_owner_sees(client, board):
    switch(client, "home")
    page = client.get(reverse("home"))
    labels = nav_labels(page)
    # The owner's groups (D144).
    for entry in ("My home", "Votes and meetings", "Votes and surveys"):
        assert entry in labels
    for entry in (
        "Association",
        "Publish and decide",
        "Finance",
        "Manage votes and surveys",
        "Server tasks",
    ):
        assert entry not in labels
    html = page.content.decode()
    assert 'data-ui-mode="home"' in html and 'data-testid="mode-bar"' not in html
    assert "Board · " not in html.split("</title>")[0]


def test_the_mode_is_remembered_across_pages(client, board):
    switch(client, "home")
    for _ in range(2):
        assert 'data-ui-mode="home"' in client.get(reverse("my_items")).content.decode()
    switch(client, "board")
    assert 'data-ui-mode="board"' in client.get(reverse("my_items")).content.decode()


def test_deep_links_switch_the_mode_to_the_pages_side(client, board):
    assert 'data-ui-mode="board"' in client.get(reverse("home")).content.decode()
    mine = client.get(reverse("my_account"))
    assert 'data-ui-mode="home"' in mine.content.decode()
    assert 'data-ui-mode="board"' in client.get(reverse("people")).content.decode()
    assert 'data-ui-mode="board"' in client.get(reverse("voting_manage")).content.decode()
    assert 'data-ui-mode="home"' in client.get(reverse("voting")).content.decode()
    # A shared page keeps whichever mode is remembered.
    assert 'data-ui-mode="home"' in client.get(reverse("my_items")).content.decode()
    # ...and a page with the manage marker is Board Mode's.
    page = client.get(reverse("announcements") + "?manage=1")
    assert 'data-ui-mode="board"' in page.content.decode()


def test_switching_lands_on_the_equivalent_page_or_the_dashboard(client, board):
    to_board = switch(client, "board", reverse("voting"))
    assert to_board["Location"] == reverse("voting_manage")
    to_home = switch(client, "home", reverse("voting_manage"))
    assert to_home["Location"] == reverse("voting")
    assert switch(client, "home", reverse("people"))["Location"] == reverse("home")
    # A page both modes share stays where it is.
    assert switch(client, "board", reverse("my_items"))["Location"] == reverse("my_items")
    for bad in ("https://evil.example/x", "//evil.example", "javascript:alert(1)", ""):
        assert switch(client, "board", bad)["Location"] == reverse("home")


def test_the_switch_needs_a_post_and_a_real_mode(client, board):
    assert client.get(reverse("ui_mode")).status_code == 405
    assert client.post(reverse("ui_mode"), {"mode": "admin"}).status_code == 404


def test_the_first_dashboard_of_a_session_shows_both_sides(client, board):
    html = client.get(reverse("home")).content.decode()
    assert 'id="part-board"' in html and 'id="part-home"' in html
    # The menu is Board Mode's default meanwhile, and nothing is stored yet.
    assert client.session.get(navigation.MODE_SESSION_KEY) is None
    assert "cross-notice" not in html  # never on the combined dashboard


def test_the_dashboard_follows_the_mode_once_one_is_chosen(client, board):
    switch(client, "board")
    html = client.get(reverse("home")).content.decode()
    assert 'id="part-board"' in html and 'id="part-home"' not in html
    switch(client, "home")
    html = client.get(reverse("home")).content.decode()
    assert 'id="part-home"' in html and 'id="part-board"' not in html


def test_going_to_a_page_of_one_side_sets_the_mode_for_the_next_dashboard(client, board):
    client.get(reverse("people"))
    html = client.get(reverse("home")).content.decode()
    assert 'id="part-board"' in html and 'id="part-home"' not in html


def test_the_phone_tab_bar_shows_that_modes_tabs(client, board):
    html = client.get(reverse("home")).content.decode()
    bar = html.split('class="tabbar"', 1)[1].split("</nav>", 1)[0]
    assert "My items" in bar and "Votes" not in bar
    assert 'data-testid="mode-chip"' in html  # the top bar's chip, tap to switch
    switch(client, "home")
    html = client.get(reverse("home")).content.decode()
    bar = html.split('class="tabbar"', 1)[1].split("</nav>", 1)[0]
    assert "Votes" in bar  # D-MENUS: the short tab of Votes and surveys
    assert 'data-testid="mode-chip"' in html  # the chip is there in both modes


def test_each_segment_counts_its_own_waiting_items(client, board):
    html = client.get(reverse("home")).content.decode()
    info = client.get(reverse("home")).context["nav"]["mode_info"]
    assert info["current"] == "board" and "board_count" in info and "home_count" in info
    assert 'aria-checked="true"' in html


def test_server_tasks_is_reachable_in_board_modes_admin(client):
    client.force_login(make_member(roles=[Role.SYSADMIN], lots=[LotFactory()]))
    page = client.get(reverse("home"))
    assert reverse("server_tasks") in sidebar(page) or reverse("sysadmin_activity") in sidebar(page)
    assert "Admin" in nav_labels(page)


# --- The mode changes no permission ---------------------------------------------------------

BOARD_URLS = ["people", "lot_list", "voting_manage", "server_tasks", "backup_schedule", "reports"]


def test_every_board_page_answers_the_same_in_either_mode(client):
    user = make_member(board=True, roles=[], lots=[LotFactory()])
    client.force_login(user)
    results = {}
    for mode in ("board", "home"):
        # The request's own side wins for a page that has one, so the mode is
        # set and the status compared: a board member reaches every page.
        switch(client, mode)
        results[mode] = {name: client.get(reverse(name)).status_code for name in BOARD_URLS}
    assert results["board"] == results["home"]
    assert all(code in (200, 302) for code in results["board"].values()), results


def test_a_board_action_works_by_url_in_homeowner_mode(client, board):
    switch(client, "home")
    response = client.post(
        reverse("votes"),
        {
            "title": "Paint the gate",
            "options": "Yes\nNo",
            "opens_at": "2027-07-01T09:00",
            "closes_at": "2027-07-20T09:00",
        },
    )
    assert response.status_code in (200, 302)  # not refused for the mode


def test_owners_still_get_403_on_board_pages_in_every_way(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    for name in ("voting_manage", "people", "server_tasks", "backup_schedule"):
        assert client.get(reverse(name)).status_code in (403, 404), name
    # A forged mode in the session changes nothing.
    session = client.session
    session[navigation.MODE_SESSION_KEY] = "board"
    session.save()
    for name in ("voting_manage", "people", "server_tasks"):
        assert client.get(reverse(name)).status_code in (403, 404), name
    assert "Manage votes and surveys" not in nav_labels(client.get(reverse("home")))


def test_the_manager_still_cannot_decide_in_board_mode(client):
    manager = make_member(roles=[Role.MANAGER])
    client.force_login(manager)
    switch(client, "board")
    assert client.post(reverse("votes"), {"title": "x", "options": "a\nb"}).status_code in (
        403,
        404,
    )


# --- Voting: see and cast vs create and review -----------------------------------------------


def test_voting_in_homeowner_mode_has_no_create_or_drafts(client, board):
    html = client.get(reverse("voting")).content.decode()
    assert "New vote" not in html and "New election" not in html and "New survey" not in html
    assert "?status=drafts" not in html
    assert 'data-testid="manage-hint"' in html


def test_manage_voting_has_the_create_buttons_and_drafts(client, board):
    html = client.get(reverse("voting_manage")).content.decode()
    assert "<h1>Manage votes and surveys</h1>" in html
    assert "New vote" in html and "New election" in html and "New survey" in html
    assert "status=drafts" in html


def test_a_refused_create_comes_back_on_manage_voting(client, board):
    response = client.post(reverse("votes"), {"title": "", "options": ""})
    assert response.status_code == 200
    assert "<h1>Manage votes and surveys</h1>" in response.content.decode()


def test_the_view_only_owner_page_still_works_for_a_plain_owner(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    html = client.get(reverse("voting")).content.decode()
    assert "<h1>Votes and surveys</h1>" in html and "New vote" not in html


# --- Layout ---------------------------------------------------------------------------------


def test_each_modes_menu_fits_one_screen(client, board):
    for mode in ("board", "home"):
        switch(client, mode)
        page = client.get(reverse("home"))
        links = re.findall(r"<a href=", sidebar(page))
        # Closed groups hide their entries (D100); the open ones plus headings stay short.
        details_open = sidebar(page).count("<details")
        assert details_open <= 8 and len(links) < 40, (mode, len(links))


# --- Items waiting on the other side ---------------------------------------------------------


def _items(monkeypatch, board=0, home=0, overdue_board=0, soon_home=0):
    import datetime

    from django.utils import timezone

    from core import my_items
    from core.my_items import Item

    today = timezone.localdate()
    items = [Item("Invoices", f"Board item {i}", "d", "/finance/") for i in range(board)]
    items += [
        Item("Work orders", f"O{i}", "d", "/finance/", due=today - datetime.timedelta(days=3))
        for i in range(overdue_board)
    ]
    items += [
        Item("My account", f"Home item {i}", "d", "/my-account/", side="home") for i in range(home)
    ]
    items += [
        Item(
            "My account",
            f"S{i}",
            "d",
            "/my-account/",
            due=today + datetime.timedelta(days=1),
            side="home",
        )
        for i in range(soon_home)
    ]
    monkeypatch.setattr(my_items, "items_for", lambda user: items)


def test_urgent_items_on_the_other_side_show_a_notice_and_an_urgent_badge(
    client, board, monkeypatch
):
    _items(monkeypatch, board=2, overdue_board=1)
    switch(client, "home")
    html = client.get(reverse("my_items")).content.decode()
    assert 'data-testid="cross-notice"' in html
    assert "3 board items need you (1 overdue)" in html
    assert "Switch to Board Mode" in html
    assert 'class="badge-count urgent"' in html
    assert 'data-testid="mode-dot"' in html  # the phone chip's dot


def test_the_notice_names_home_items_and_due_soon(client, board, monkeypatch):
    _items(monkeypatch, home=1, soon_home=2)
    switch(client, "board")
    html = client.get(reverse("my_items")).content.decode()
    assert "3 items at home need you (2 due soon)" in html
    assert "Switch to Homeowner Mode" in html


def test_items_that_are_not_urgent_show_the_count_but_no_notice(client, board, monkeypatch):
    _items(monkeypatch, board=3)
    switch(client, "home")
    html = client.get(reverse("my_items")).content.decode()
    assert 'data-testid="cross-notice"' not in html
    assert 'class="badge-count urgent"' not in html
    assert 'data-testid="mode-dot"' in html  # the dot still tells there is work


def test_nothing_waiting_on_the_other_side_shows_nothing(client, board, monkeypatch):
    _items(monkeypatch, home=2)
    switch(client, "home")
    html = client.get(reverse("my_items")).content.decode()
    assert 'data-testid="cross-notice"' not in html and 'data-testid="mode-dot"' not in html


def test_the_notice_is_never_on_the_combined_dashboard(client, board, monkeypatch):
    _items(monkeypatch, board=1, overdue_board=2, home=1)
    html = client.get(reverse("home")).content.decode()
    assert 'data-testid="cross-notice"' not in html
    assert 'id="part-board"' in html and 'id="part-home"' in html


def test_the_switch_in_the_notice_changes_the_mode(client, board, monkeypatch):
    _items(monkeypatch, overdue_board=1)
    switch(client, "home")
    response = client.post(reverse("ui_mode"), {"mode": "board", "next": reverse("my_items")})
    assert response["Location"] == reverse("my_items")
    assert 'data-ui-mode="board"' in client.get(reverse("my_items")).content.decode()


def test_the_notice_can_be_dismissed_for_the_session(client, board, monkeypatch):
    _items(monkeypatch, overdue_board=1)
    switch(client, "home")
    assert "cross-notice" in client.get(reverse("my_items")).content.decode()
    response = client.post(
        reverse("ui_mode_dismiss"), {"side": "board", "next": reverse("my_items")}
    )
    assert response["Location"] == reverse("my_items")
    html = client.get(reverse("my_items")).content.decode()
    assert 'data-testid="cross-notice"' not in html
    assert 'class="badge-count urgent"' in html  # the badge keeps telling
    # A new session (signing in again) brings it back.
    client.logout()
    client.force_login(board)
    switch(client, "home")
    assert "cross-notice" in client.get(reverse("my_items")).content.decode()


@pytest.mark.parametrize(
    "target", ["/\\evil.example/", "//evil.example/", "https://evil.example/", "/\\/evil", ""]
)
def test_dismissing_never_redirects_off_the_site(client, board, target):
    # EXP-006: browsers read "/\\host" as "//host".
    switch(client, "home")
    response = client.post(reverse("ui_mode_dismiss"), {"side": "board", "next": target})
    assert response.status_code == 302 and response["Location"] == "/"


def test_the_dismiss_and_notice_do_nothing_for_owner_only_users(client, monkeypatch):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    _items(monkeypatch, overdue_board=2, home=1)
    html = client.get(reverse("home")).content.decode()
    assert "cross-notice" not in html and "mode-dot" not in html and SWITCH not in html
    assert client.post(reverse("ui_mode_dismiss"), {"side": "board"}).status_code == 404


# --- The dashboard's two zones ----------------------------------------------------------------


def zone(html: str, key: str) -> str:
    """The HTML of one zone (zones are siblings, never nested)."""
    start = html.index(f'" id="zone-{key}"')
    ends = [i for i in (html.find('" id="zone-', start + 10),) if i != -1]
    return html[start : ends[0] if ends else len(html)]


def test_the_combined_dashboard_has_a_board_zone_and_a_home_zone(client, board, monkeypatch):
    _items(monkeypatch, board=2, home=1)
    html = client.get(reverse("home")).content.decode()
    assert html.index('id="zone-board"') < html.index('id="zone-home"')  # Board first for staff
    board_zone, home_zone = zone(html, "board"), zone(html, "home")
    assert "Go to Board Mode" in board_zone and "Go to Homeowner Mode" in home_zone
    assert 'id="part-board"' in board_zone and 'id="part-home"' in home_zone
    # Nothing of one side inside the other.
    assert 'id="finance-glance"' not in home_zone and 'data-testid="home-balance"' not in board_zone
    for card in ("Latest news", "Coming up"):
        assert card not in board_zone
    # Latest news shows when there is news (owner, 2026-12-02: a card with
    # nothing to show is not drawn); Coming up always.
    assert "Coming up" in home_zone
    # Distinct titles: a short one like "B0" can occur inside a CSRF token.
    assert "Board item 0" in board_zone and "Home item 0" in home_zone
    assert "Board item 0" not in home_zone


def test_the_zone_with_urgent_items_comes_first(client, board, monkeypatch):
    _items(monkeypatch, board=2, soon_home=1)
    html = client.get(reverse("home")).content.decode()
    assert html.index('id="zone-home"') < html.index('id="zone-board"')
    _items(monkeypatch, overdue_board=1, soon_home=1)  # both urgent: Board first again
    html = client.get(reverse("home")).content.decode()
    assert html.index('id="zone-board"') < html.index('id="zone-home"')


def test_each_mode_shows_only_its_zone(client, board):
    switch(client, "board")
    html = client.get(reverse("home")).content.decode()
    assert 'id="zone-board"' in html and 'id="zone-home"' not in html
    # Latest news is on both hubs (owner, 2026-12-02), never the home zone's cards.
    assert 'data-testid="home-balances"' not in html
    switch(client, "home")
    html = client.get(reverse("home")).content.decode()
    assert 'id="zone-home"' in html and 'id="zone-board"' not in html
    assert 'data-testid="home-balances"' in html and 'id="finance-glance"' not in html


def test_the_balance_shows_an_amount_never_paid_up(client, board):
    switch(client, "home")
    html = client.get(reverse("home")).content.decode()
    assert 'data-testid="home-balances"' in html
    # Your home's balance row is an amount; the plain-language balance card
    # (D-PLAIN, owner 2026-12-02, mockup approved) says "You are all paid up"
    # and still states the amount owed, $0.00.
    assert "<span>Balance</span>" in html and "$0.00" in html
    card = html.split('data-testid="owner-balance"', 1)[1].split("</section>", 1)[0]
    assert "You are all paid up" in card and "You owe $0.00." in card


def test_the_zone_bands_use_the_modes_colours():
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    assert ".dash-zone-board .zone-band { background: var(--board); }" in css
    assert ".dash-zone-home .zone-band { background: var(--green-600); }" in css


def test_the_board_agenda_is_a_board_tool(client, board):
    """D124 in the D116 menu: Board agenda (with Decisions waiting for you as
    its subpage) sits in Board tools, not Association, and not in Homeowner
    Mode."""
    nav = client.get(reverse("home")).context["nav"]
    by_title = {s["title"]: [i["label"] for i in s["items"]] for s in nav["sections"]}
    assert "Board agenda" in by_title["Publish and decide"]
    assert "Board agenda" not in by_title.get("Association", [])
    assert "decisions" in navigation.SUBPAGES["my_items"]  # D134
    switch(client, "home")
    assert "Board agenda" not in nav_labels(client.get(reverse("home")))


def test_account_block_follows_the_last_menu_group_and_sign_out_posts(client, board):
    """The name, roles and the four account buttons close the menu (owner, 2026-11-29)."""
    html = sidebar(client.get(reverse("home")))
    last_group = html.rindex("data-nav-group")
    nav_end = html.index("</nav>")
    foot = html.index('class="sidebar-foot"')
    assert last_group < nav_end < foot
    top = [html.index(m) for m in ('class="brand"', "data-mode-switch", 'role="search"')]
    assert top == sorted(top) and top[-1] < foot
    block = html[foot:]
    assert block.index('class="who"') < block.index('data-testid="account-links"')
    # Owner, 0.52.0: just My profile and Sign out; Sign-in and security is on My
    # profile, Ask the board under Help.
    links = block[block.index('data-testid="account-links"') :].split("</div>")[0]
    for label in ("My profile", "Sign out"):
        assert label in links
    for label in ("Sign-in and security", "Ask the board"):
        assert label not in links
    form = re.search(r"<form[^>]*>(?:(?!</form>).)*Sign out", block, re.S).group(0)
    assert 'method="post"' in form and reverse("account_logout") in form
    assert "csrfmiddlewaretoken" in form


def test_phone_top_bar_is_menu_icon_logo_name_and_chip_only(client, board):
    """Owner, 2026-11-29: no search or Help up there; the drawer has them.
    Owner, 2026-11-30: the community's short name beside the logo."""
    html = client.get(reverse("home")).content.decode()
    bar = html.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
    btn = re.search(r"<button[^>]*data-nav-toggle[^>]*>(.*?)</button>", bar, re.S)
    assert 'aria-label="Menu"' in btn.group(0) and 'aria-controls="sidebar"' in btn.group(0)
    assert "aria-expanded" in btn.group(0)
    assert "Menu" not in re.sub(r"<[^>]+>", "", btn.group(1))  # icon only, no visible word
    brand = re.search(r'<a class="brand"[^>]*>(.*?)</a>', bar, re.S)
    assert "aria-label=" in brand.group(0)
    from core.site_name import short_name

    name = re.search(r'<span class="topbar-name"[^>]*>(.*?)</span>', brand.group(1), re.S)
    assert name and name.group(1).strip() == short_name()
    assert "topbar-search" not in bar and "topbar-help" not in bar and 'href="/search/' not in bar
    assert 'data-testid="mode-chip"' in bar and "Switch to</span>" not in bar
    # the bottom bar's Menu, and Help and search in the drawer
    assert re.search(r'class="tabbar".*data-nav-toggle[^>]*aria-controls="sidebar"', html, re.S)
    drawer = html.split('id="sidebar"', 1)[1].split("</aside>", 1)[0]
    assert f'href="{reverse("help")}"' in drawer and 'role="search"' in drawer


def test_board_mode_draws_one_purple_line_not_two():
    # Owner, 0.52.0: the mode bar and the board page's top border made a double line.
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "static" / "css" / "site.css").read_text()
    assert '[data-ui-mode="board"] .board-page { border-top: 0; }' in css
