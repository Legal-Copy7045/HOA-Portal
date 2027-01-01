"""Owner pages the practice year found wrong (D-PRACTICE-YEAR, #654): a former owner who
still owes, and the go-live grace period on "How paying works". Fictional data only."""

from __future__ import annotations

import datetime
import html

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core.my_items import items_for
from core.policy import SYSTEM
from ledger import services as ledger
from ledger.tests.test_former_owners import w  # noqa: F401  (a seller who owes $200.00)

pytestmark = [pytest.mark.django_db]
TODAY = timezone.localdate
OWES = "You still owe $200.00"


def _history(client, user) -> str:
    client.force_login(user)
    response = client.get(reverse("my_history"))
    assert response.status_code == 200
    return html.unescape(response.content.decode())


def _checks(on: bool):
    community.set_rule(
        key="payments.accept_checks",
        value="yes" if on else "no",
        citation="Board (test)",
        actor=SYSTEM,
    )
    profile = CommunityProfile.get()
    profile.remit_to = "1 Lakeview Way\nHillcrest, PA 19000"
    profile.save()


@pytest.mark.parametrize("checks", [True, False])
def test_a_former_owner_who_owes_reads_how_to_pay(client, w, checks):  # noqa: F811
    _checks(checks)
    page = _history(client, w["seller"])
    assert "You still owe" in page and "$200.00" in page
    assert ("How to pay is below." in page) == checks
    assert ("mail it to:" in page) == checks
    # Their login can't ask the board: the address to write to is there (WD-007).
    assert "1 Lakeview Way" in page.split('data-testid="ask-about-past-account"', 1)[1]
    assert ("Write to the association to ask how to pay it" in page) == (not checks)


def test_their_home_page_says_so_too(client, w):  # noqa: F811
    (item,) = [i for i in items_for(w["seller"]) if i.title.startswith(OWES)]
    assert item.url == reverse("my_history") and item.side == "home"
    client.force_login(w["seller"])
    page = html.unescape(client.get(reverse("home")).content.decode())
    assert OWES in page and "You're all caught up" not in page


def test_nobody_else_and_nobody_who_paid_gets_the_item(client, w):  # noqa: F811
    for who in (w["buyer"], w["board"]):
        assert not [i for i in items_for(who) if i.title.startswith("You still owe")]
    from community.models import Role

    stranger = make_member(lots=[LotFactory()], roles=[Role.AUDITOR])
    assert not [i for i in items_for(stranger) if i.title.startswith("You still owe")]
    ledger.post_credit(
        lot=w["lot"],
        amount_cents=20000,
        description="Settled",
        actor=SYSTEM,
        account_id=w["closed"].pk,
    )
    assert not [i for i in items_for(w["seller"]) if i.title.startswith("You still owe")]


def test_a_former_owner_reaches_only_their_own_statement(client, w):  # noqa: F811
    client.force_login(w["seller"])
    assert client.get(reverse("my_history_statement_pdf", args=[0])).status_code == 200
    assert client.get(reverse("my_history_statement_pdf", args=[1])).status_code == 404


# --- How paying works ---------------------------------------------------------------------------


def _grace(start: int, end: int, *, everything: bool = True):
    day = TODAY()
    for key, value in (
        ("golive.grace_start", (day + datetime.timedelta(days=start)).isoformat()),
        ("golive.grace_end", (day + datetime.timedelta(days=end)).isoformat()),
        ("golive.grace_all_charges", str(everything).lower()),
    ):
        community.set_rule(key=key, value=value, citation="Resolution 2026-9", actor=SYSTEM)


def _late(client) -> str:
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("help_topic", args=["paying"])).content.decode()
    return html.unescape(page).split("If a payment is late", 1)[1].split("Ways to pay", 1)[0]


@pytest.mark.parametrize("start, end, shown", [(5, 65, True), (-5, 55, True), (-90, -1, False)])
def test_the_late_section_says_the_grace_period_until_it_ends(client, start, end, shown):
    _grace(start, end)
    text = _late(client)
    assert ("No late fees while you switch to the portal" in text) == shown
    assert ("The rules below apply after that." in text) == shown
    assert "Late fee" in text or "late fee" in text


def test_a_grace_period_for_old_balances_only_says_that(client):
    _grace(-5, 55, everything=False)
    text = _late(client)
    assert "The rules below apply to new charges." in text
    assert "No late fees while you switch" not in text


def test_no_grace_period_says_nothing(client):
    assert "apply after that" not in _late(client)
