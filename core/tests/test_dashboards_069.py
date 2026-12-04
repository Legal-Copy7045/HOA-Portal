"""One dashboard per mode (0.69.0, owner's answers 2026-12-03, walkthrough
WD-BOARD-002/011/015, WP-BOARD-005/006/024): only the current mode's block, a
one-line mode chip instead of the banner, a committee member's balance first
and then their reviews, and the auditor's read-only start. Presentation only:
no permission changes."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.my_items import Item

pytestmark = pytest.mark.django_db

CSS = Path("static/css/site.css").read_text()


def _items(monkeypatch, items):
    monkeypatch.setattr(my_items, "items_for", lambda user: list(items))


def _page(client, user, mode=None, url=None) -> str:
    client.force_login(user)
    if mode:
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
    response = client.get(url or reverse("home"))
    assert response.status_code == 200
    return response.content.decode()


def _review(n=1):
    return [
        Item("ARC reviews", f"Review {i} at 12 Pretend Lane", "d", f"/arc/{i}/") for i in range(n)
    ]


def _home_item(title="Your ARC request needs changes"):
    return Item("My home", title, "d", "/arc/9/", side="home")


def _owe():
    return Item(
        "My home",
        "$158.38 due",
        "See your account and how to pay",
        "/finance/my-account/",
        "warning",
        timezone.localdate() - datetime.timedelta(days=5),
        kind="owe",
        pay_url="/finance/my-account/?pay=1",
        side="home",
    )


# --- Decision 1: one mode's block, a one-line chip ----------------------------------------------


def test_a_board_member_sees_only_the_mode_they_are_in(client):
    board = make_member(board=True, lots=[LotFactory()])
    html = _page(client, board, mode="board")
    assert 'id="zone-board"' in html and 'id="zone-home"' not in html
    assert 'data-testid="owner-balance"' not in html and 'id="part-home"' not in html
    html = _page(client, board, mode="home")
    assert 'id="zone-home"' in html and 'id="zone-board"' not in html
    assert 'data-testid="plain-tiles"' not in html and 'id="part-board"' not in html


def test_the_count_is_labelled_with_its_mode(client, monkeypatch):
    board = make_member(board=True, lots=[LotFactory()])
    _items(monkeypatch, [*_review(2), _home_item()])
    html = _page(client, board, mode="board")
    assert "Need you in Board Mode" in html
    assert 'data-testid="part-board-total"' not in html  # no second copy of the number


def test_own_home_items_show_only_in_homeowner_mode(client, monkeypatch):
    board = make_member(board=True, lots=[LotFactory()])
    _items(monkeypatch, [*_review(1), _home_item("Own home thing")])
    assert "Own home thing" not in _page(client, board, mode="board")
    assert "Own home thing" in _page(client, board, mode="home")


def test_board_pages_have_a_one_line_chip_not_the_banner(client, monkeypatch):
    board = make_member(board=True, lots=[LotFactory()])
    _items(monkeypatch, [_home_item(), _home_item("Another")])
    html = _page(client, board, mode="board", url=reverse("people"))
    main = html.split('id="main"', 1)[1].split("<h1", 1)[0]
    strip = main.split('class="board-strip board-chip"', 1)[1].split("</div>", 1)[0]
    assert "Board Mode" in strip and "Switch to Homeowner Mode (2 waiting)" in strip
    assert "Dismiss" not in main and "items at home need you" not in main
    # A line, not a block: no wrapping, a 44 px switch on a phone.
    assert ".board-chip { flex-wrap: nowrap;" in CSS and ".board-chip button.link" in CSS


def test_the_chip_switch_changes_the_mode_and_grants_nothing(client):
    board = make_member(board=True, lots=[LotFactory()])
    _page(client, board, mode="board", url=reverse("people"))
    assert client.get(reverse("people")).status_code == 200
    client.post(reverse("ui_mode"), {"mode": "home", "next": reverse("people")})
    # The mode never removes a permission: the board page still opens.
    assert client.get(reverse("people")).status_code == 200


def test_a_staff_page_without_a_home_has_a_chip_without_a_switch(client):
    manager = make_member(roles=[Role.MANAGER])
    html = _page(client, manager, url=reverse("invoices"))
    main = html.split('id="main"', 1)[1].split("<h1", 1)[0]
    assert 'data-testid="mode-chip-strip"' in main and 'data-testid="chip-switch"' not in main


# --- Decision 2: a committee member's balance, then their reviews --------------------------------


def test_an_owed_balance_is_one_line_first_on_the_reviews(client, monkeypatch):
    from core import dashboard_zones as zones

    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[LotFactory()])
    _items(monkeypatch, _review(2))
    monkeypatch.setattr(
        zones,
        "owner_balances",
        lambda user, homes, items: [
            {
                "lot": homes[0]["lot"],
                "headline": "You owe $158.38.",
                "tone": "warning",
                "pay_url": "",
            }
        ],
    )
    html = _page(client, reviewer)
    assert html.index('data-testid="owed-line"') < html.index("Requests to review")
    assert "You owe $158.38." in html and "How to pay" in html
    assert html.count("You owe $158.38.") == 1


def test_a_committee_member_who_owes_nothing_gets_no_balance_line(client, monkeypatch):
    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[LotFactory()])
    _items(monkeypatch, _review(2))
    html = _page(client, reviewer)
    assert 'data-testid="owed-line"' not in html and "Requests to review" in html


def test_a_committee_member_with_no_reviews_opens_on_their_home(client, monkeypatch):
    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[LotFactory()])
    _items(monkeypatch, [_home_item()])
    html = _page(client, reviewer)
    assert 'id="zone-home"' in html and 'id="zone-board"' not in html
    # A choice already made is never overridden.
    html = _page(client, reviewer, mode="board")
    assert 'id="zone-board"' in html and 'id="zone-home"' not in html


def test_the_first_dashboard_of_a_board_member_stays_on_board_mode(client, monkeypatch):
    board = make_member(board=True, lots=[LotFactory()])
    _items(monkeypatch, [_home_item()])
    html = _page(client, board)  # nothing waits at the board; the default is kept
    assert 'id="zone-board"' in html and 'id="zone-home"' not in html


# --- The auditor's read-only start ---------------------------------------------------------------


def test_the_auditor_starts_on_a_read_only_page_with_their_pages(client, monkeypatch):
    auditor = make_member(roles=[Role.AUDITOR])
    _items(
        monkeypatch,
        [
            Item("Finance overview", "Cash-flow forecast: low in March", "d", "/finance/cashflow/"),
            Item("Sign-in and security", "Add a backup sign-in method", "d", "/account/security/"),
        ],
    )
    html = _page(client, auditor)
    card = html.split('data-testid="auditor-start"', 1)[1].split("</section>", 1)[0]
    assert 'data-testid="auditor-readonly"' in card and "Read-only" in card
    for key, name in (
        ("audit_exports", "audit_exports"),
        ("reports", "reports"),
        ("general_ledger", "general_ledger"),
    ):
        assert f'data-testid="auditor-{key}"' in card
        assert f'href="{reverse(name)}"' in card
    # Nothing to act on: no board to-dos, no tiles, no Waiting on someone else.
    for gone in ("Cash-flow forecast", "next-steps", "waiting-on-others", "plain-tiles"):
        assert gone not in html
    assert "Add a backup sign-in method" in card  # their own sign-in is still theirs


def test_the_auditor_start_links_only_to_pages_their_role_may_open(client, monkeypatch):
    from core import policy

    auditor = make_member(roles=[Role.AUDITOR])
    _items(monkeypatch, [])
    for url in (reverse("audit_exports"), reverse("reports"), reverse("general_ledger")):
        client.force_login(auditor)
        assert client.get(url).status_code == 200
    manager = make_member(roles=[Role.MANAGER])
    html = _page(client, manager)
    assert 'data-testid="auditor-start"' not in html
    assert not policy.can(manager, "books.audit_export")  # a manager has no export, so no link


def test_a_resident_auditors_homeowner_mode_is_their_home(client, monkeypatch):
    auditor = make_member(roles=[Role.AUDITOR], lots=[LotFactory()])
    _items(monkeypatch, [_home_item()])
    assert 'data-testid="auditor-start"' in _page(client, auditor, mode="board")
    html = _page(client, auditor, mode="home")
    assert 'data-testid="auditor-start"' not in html and 'id="zone-home"' in html
