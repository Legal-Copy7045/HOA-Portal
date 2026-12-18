"""Navigation fixes from the 0.52.0 walkthrough: the board dashboard's
visible Decisions link (WP-013, WD-001), staff sections with counts open on
desktop (WD-006), Settings with tiles first and the steps folded (WD-019),
Finance overview without the repeated tab strip (WD-002), the home and
account pages told apart and linked (WD-008), Incidents reachable both ways
and Help for the sysadmin (WD-010), the tenant's flat menu (WD-011) and the
Board tools' "Manage ..." names (WD-003)."""

from pathlib import Path

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import navigation

pytestmark = pytest.mark.django_db


def _page(client, user, name, *args, query=""):
    client.force_login(user)
    response = client.get(reverse(name, args=args) + query)
    assert response.status_code == 200, (name, response.status_code)
    return response.content.decode()


def test_board_dashboard_shows_decisions_waiting_in_sight(client):
    board = make_member(board=True, lots=[LotFactory()])
    page = _page(client, board, "home")
    top = page.split('data-testid="dash-decisions-top"', 1)
    assert len(top) == 2, "the board's Decisions waiting link is missing"
    link = top[1].split("</p>", 1)[0]
    assert f'href="{reverse("decisions")}"' in link and "Decisions waiting for you (" in link
    # Not folded under More (a closed <details>).
    before = top[0]
    assert before.count("<details") == before.count("</details>")
    owner = make_member(lots=[LotFactory()])
    assert 'data-testid="dash-decisions-top"' not in _page(client, owner, "home")


def test_the_effort_task_clicks_the_current_decisions_link():
    effort = Path("regression/effort.js").read_text()
    task = effort.split("async batch_decisions(", 1)[1].split("async ", 1)[0]
    assert 'a[href="/board/decisions/"]' in task
    assert 'a[href="/board/agenda/decisions/"]' not in effort


def test_staff_sections_with_own_counts_start_open_on_desktop_only():
    js = Path("static/js/app.js").read_text()
    assert 'window.matchMedia("(min-width: 821px)").matches' in js
    assert 'saved === null && wideMenu && group.hasAttribute("data-open-wide")' in js
    section = Path("templates/partials/nav_section.html").read_text()
    assert "{% if section.open_wide %} data-open-wide{% endif %}" in section


def test_open_wide_is_set_for_staff_sections_with_counts(rf):
    from unittest import mock

    board = make_member(board=True)
    request = rf.get("/")
    request.user = board
    request.session = {}
    with mock.patch("core.my_items.nav_counts", return_value={"requests": 2}):
        sections = navigation.build(request)["sections"]
    wide = {s["title"]: s["open_wide"] for s in sections if s["title"]}
    assert wide.get("Association") is True
    assert not any(v for t, v in wide.items() if t != "Association")
    assert next(s for s in sections if s["title"] == "Association")[
        "open"
    ]  # 0.88.0: starts expanded


def test_settings_puts_the_tiles_first_and_folds_the_steps(client):
    board = make_member(board=True)
    page = _page(client, board, "settings_hub")
    # 0.78.0: grouped under headings; the Setup guide's card leads the Setup group.
    assert page.index('id="sg-setup"') < page.index('id="setup"') < page.index('id="sg-home"')
    assert 'data-testid="setup-next-step"' in page
    folded = page.split('data-testid="setup-all-steps"', 1)[1].split("</details>", 1)[0]
    # B5 (0.104.0): the required path stands open; the rest fold under "Review when ready".
    assert "Review when ready" in folded and 'class="list setup-steps"' in folded
    required = page.index('data-testid="setup-required-path"')
    assert required < page.index('data-testid="setup-all-steps"')


def test_finance_overview_has_no_tab_strip_and_its_cards_cover_the_tabs(client):
    from ledger.templatetags.finance_tags import TABS

    board = make_member(board=True)
    page = _page(client, board, "finance_overview")
    assert '<nav class="subnav" aria-label="Finance">' not in page
    cards = page.split('data-testid="finance-card"')
    hrefs = {c.rsplit('href="', 1)[-1].split('"', 1)[0] for c in cards[:-1]}
    for _label, name, _prefix, _perm in TABS:
        if name != "finance_overview":
            assert reverse(name) in hrefs, name
    # The tab strip stays on the pages it belongs to.
    assert '<nav class="subnav" aria-label="Finance">' in _page(client, board, "ledger_home")


def test_home_and_account_pages_have_distinct_headings_and_link_each_other(client):
    lot = LotFactory()
    make_member(lots=[lot])
    board = make_member(board=True)
    home = _page(client, board, "lot_detail", lot.pk)
    account = _page(client, board, "lot_ledger", lot.pk)
    assert f"<h1>Account: {lot.label}</h1>" in account and f"<h1>{lot.label}</h1>" in home
    assert f'href="{reverse("lot_ledger", args=[lot.pk])}" data-testid="to-account-page"' in home
    assert f'href="{reverse("lot_detail", args=[lot.pk])}" data-testid="to-home-page"' in account


def test_incidents_link_back_to_system_status_and_have_a_tile_there(client):
    sysadmin = make_member(roles=[Role.SYSADMIN])
    incidents = _page(client, sysadmin, "incidents")
    # D-SYSADMIN: back to System administration, whose Incidents area card opens it.
    assert f'href="{reverse("sysadmin_home")}" data-testid="back-to-status"' in incidents
    status = _page(client, sysadmin, "sysadmin_home")
    assert f'href="{reverse("incidents")}" data-testid="area-incidents"' in status
    board = make_member(board=True)  # the board reads incidents, not System status
    assert 'data-testid="back-to-status"' not in _page(client, board, "incidents")


def test_the_sysadmin_has_help(client):
    from core import policy

    sysadmin = make_member(roles=[Role.SYSADMIN])
    assert policy.can(sysadmin, "help.view")
    assert _page(client, sysadmin, "help")


def test_the_walkthrough_expects_reauthentication_on_sensitive_server_pages():
    """The sensitive server pages must ask for a fresh check (D136, WD-010): the
    walk lists them, fails one that opens without asking, and only warns when
    another page lands on the prompt (0.89.0, coordinator: keep the guard)."""
    walk = Path("regression/walkthrough.js").read_text()
    assert "const REAUTH_EXPECTED = [" in walk
    expected = walk.split("const REAUTH_EXPECTED = [", 1)[1].split("];", 1)[0]
    # D168 (0.96.0): only the pages that ask on opening; repair and the other routine
    # server tasks open without a check (core/tests/test_walk_fresh_pages.py, both ways).
    for page in ("ops\\/tasks\\/secret", "ops\\/tasks\\/recovery-kit", "ops\\/status\\/keys"):
        assert page in expected, page
    assert "ops\\/status\\/repair" not in expected
    assert "/accounts\\/2fa\\/reauthenticate" in walk
    # A listed page that opens with no prompt is a failure, not a pass.
    assert "} else if (expected && !landed && d.status === 200) {" in walk
    assert "add(opens, false, 'should ask for a fresh check but opened without one'" in walk
    # A landing off the list is a warning, and only an expected landing passes.
    assert "status: 'warn', detail: 'asked for a fresh check unexpectedly'" in walk
    assert "const reauth = expected && landed;" in walk and "&& !reauth;" in walk


def test_board_tools_say_manage_and_the_headings_match(client):
    """0.78.0 (owner-approved admin menu proposal): the board's side of a
    page owners also read says "Manage …" again, in the menu and the
    heading; the owners' page keeps its own name."""
    labels = {name: label for _t, items in navigation.SECTIONS for label, name, _i, _p in items}
    assert labels["announcements?manage=1"] == "Announcements"
    assert labels["calendar?manage=1"] == "Calendar"
    assert labels["documents?manage=1"] == "Documents"
    assert labels["resolutions?manage=1"] == "Resolutions and policies"
    assert labels["voting_manage"] == "Votes and surveys"  # D-MENUS
    board = make_member(board=True)
    for name, heading in (
        ("announcements", "Announcements"),
        ("calendar", "Calendar"),
        ("documents", "Documents"),
        ("resolutions", "Resolutions and policies"),
    ):
        manage = labels[f"{name}?manage=1"]
        assert f"<h1>{manage}</h1>" in _page(client, board, name, query="?manage=1"), name
        assert f"<h1>{heading}</h1>" in _page(client, board, name), name
    owner = make_member(lots=[LotFactory()])
    assert "<h1>Announcements</h1>" in _page(client, owner, "announcements", query="?manage=1")
