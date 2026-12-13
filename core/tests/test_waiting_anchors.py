"""A "Waiting for you" link that jumps to an anchor must land on the thing
waiting (owner 2026-12-13: asked to approve adding a person to a household, a
board member landed below the approval request and had to scroll up).

Two guards: the approval request itself carries the anchor the item links to,
and every ``#anchor`` the My items builders append to a page address names an
id that exists in some template, so a renamed section cannot leave a link
landing nowhere."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.urls import reverse

from community import services
from community.models import Account
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.scoping import system_access

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [
    ROOT / name
    for name in (
        "core/my_items.py",
        "core/dashboard_zones.py",
        "community/checklist.py",
        "ledger/finance_overview.py",
        "ledger/reserve_minimum.py",
        "ledger/legal.py",
        "operations/insurance_claims.py",
        "operations/vendor_onboarding.py",
        "comms/services.py",
    )
]

# Anchors that live in generated markup or on a hub page built in Python.
KNOWN = set()


def _template_ids() -> str:
    return "\n".join(p.read_text() for p in (ROOT / "templates").rglob("*.html"))


def _anchors(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return set(re.findall(r'\+\s*f?"#([a-z][a-z0-9_-]*)"', path.read_text()))


def test_every_anchor_a_waiting_link_uses_exists_on_a_page():
    ids = _template_ids()
    missing = []
    for source in SOURCES:
        for anchor in sorted(_anchors(source) - KNOWN):
            if not re.search(rf"""\bid=["']{re.escape(anchor)}["']""", ids):
                missing.append(f"{source.name}: #{anchor}")
    assert not missing, "Waiting links to anchors no template defines:\n  " + "\n  ".join(missing)


def test_the_css_lets_a_jumped_to_target_clear_the_sticky_bar():
    css = (ROOT / "static" / "css" / "site.css").read_text()
    assert re.search(r"\[id\]\s*\{\s*scroll-margin-top:", css)
    assert ":target" in css


@pytest.mark.django_db
def test_the_household_approval_link_lands_on_the_request_itself(client):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    board = make_member(board=True)
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    change = services.request_account_change(
        account,
        action="add",
        name="Sam Renter",
        kind="tenant",
        email="sam.renter@example.com",
        actor=owner,
    )
    item = next(
        i
        for i in my_items.items_for(board)
        if i.url.startswith(reverse("lot_detail", args=[lot.pk]))
    )
    assert item.url.endswith(f"#change-{change.pk}")
    client.force_login(board)
    page = client.get(item.url.split("#")[0]).content.decode()
    assert f'id="change-{change.pk}"' in page
    # The request is above the account list the old anchor pointed at.
    assert page.index(f'id="change-{change.pk}"') < page.index('id="accounts"')
