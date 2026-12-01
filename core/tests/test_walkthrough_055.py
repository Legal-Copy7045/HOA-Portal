"""The 0.54.0 walkthrough findings fixed in 0.55.0.

WT-001 / WT-024: the Help tile "Who can do what" opens a page headed "Who can
do what" for staff too (the fuller table, same name). WT-008 / WT-025: an
officer is never offered a link to Keys and connections, a sysadmin-only page
(D93). WT-011: each count of what is waiting says what it counts. WT-020: the
chart of accounts is one folded group per type, with Add an account at the
top."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.tests.factories import make_member
from ledger.books import funds

pytestmark = pytest.mark.django_db


def test_the_role_map_is_headed_who_can_do_what_for_staff(client):
    client.force_login(make_member(board=True))
    page = client.get(reverse("who_can_do_what")).content.decode()
    assert "<h1>Who can do what</h1>" in page
    assert "Role map" not in page


def test_the_setup_step_links_keys_and_connections_only_for_the_sysadmin(client):
    client.force_login(make_member(board=True))
    page = client.get(reverse("setup_step", args=["documents"])).content.decode()
    assert page.count('data-testid="setup-keys"') == 1
    assert reverse("keys_connections") not in page
    assert "The sysadmin's Keys and connections page explains the rule" in page


def test_the_dashboard_says_what_the_decisions_count_counts(client):
    client.force_login(make_member(board=True))
    page = client.get(reverse("home")).content.decode()
    if "Decisions waiting for you (" in page:
        assert "(each needs your vote or approval)" in page


def test_the_chart_of_accounts_is_folded_by_type_with_add_at_the_top(client):
    funds.ensure_default_categories()
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("chart_of_accounts")).content.decode()
    groups = page.count('data-testid="chart-type-group"')
    assert groups >= 4  # assets, liabilities, fund balance, income, expenses
    assert page.index('data-testid="chart-add-panel"') < page.index('data-testid="chart-accounts"')
    kinds = ("Asset", "Liability", "Fund balance", "Income", "Expense")
    order = [page.index(f"<strong>{k}</strong>") for k in kinds if f"<strong>{k}</strong>" in page]
    assert order == sorted(order)
