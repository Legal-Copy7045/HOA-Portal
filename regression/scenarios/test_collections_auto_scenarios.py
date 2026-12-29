"""Persona walks for D-COLLECT-AUTO and D-NOTICE-AUTO (owner 2026-12-24): a home held
back from collection, and what the portal says it does by itself. All data is fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community import services as community
from core.policy import SYSTEM
from ledger import collection_holds

pytestmark = pytest.mark.django_db

FUNCTION = "board.collections_auto"


@pytest.fixture
def home(world):
    """The home of the owner the walks sign in as."""
    from community.models import Lot
    from core.scoping import system_access

    with system_access("test"):
        return Lot.objects.filter(
            ownerships__person__user=world.user("sole_owner"), ownerships__end_date__isnull=True
        ).first()


def _act(client, home, action, **data):
    return client.post(reverse("lot_ledger_action", args=[home.pk, action]), data)


@pytest.mark.scenario(FUNCTION)
def test_the_manager_holds_and_the_board_lifts(home, as_, effects):
    manager = as_("manager")
    assert _act(manager, home, "hold", reason="dispute").status_code == 302
    page = manager.get(reverse("lot_ledger", args=[home.pk])).content.decode()
    assert 'data-testid="collection-hold"' in page and "Lift the hold" not in page
    effects.mark()
    assert _act(manager, home, "lifthold").status_code == 403
    assert effects.nothing_changed(), effects.changes()
    assert collection_holds.in_force(home.pk) is not None
    assert _act(as_("president"), home, "lifthold").status_code == 302
    assert collection_holds.in_force(home.pk) is None


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["sole_owner", "phone_only"])
def test_owners_neither_hold_nor_see_it(world, home, as_, effects, who):
    collection_holds.place(
        home, reason="hardship", note="Private words", actor=world.user("president")
    )
    client = as_(who)
    effects.mark()
    assert _act(client, home, "lifthold").status_code in (403, 404)
    assert _act(client, home, "hold", reason="dispute").status_code in (403, 404)
    account = client.get(reverse("my_account")).content.decode()
    assert "Private words" not in account and "collection-hold" not in account
    assert effects.nothing_changed(), effects.changes()
    assert collection_holds.in_force(home.pk) is not None


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(home, as_, effects):
    client = as_("anonymous")
    effects.mark()
    response = _act(client, home, "hold", reason="dispute")
    assert response.status_code == 302 and "login" in response["Location"]
    assert "Sign in" in client.get(response["Location"]).content.decode()
    assert effects.nothing_changed(), effects.changes()
    assert collection_holds.in_force(home.pk) is None


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["president", "manager"])
def test_the_pages_say_what_the_portal_does(as_, who):
    from community.tests.factories import make_member
    from operations.models import ExpenseCategory
    from operations.standing_specs import COLLECTION, LATE_FEES, NOTICES
    from operations.tests.standing_helpers import turn_on

    by, second = make_member(board=True), make_member(board=True)
    line = ExpenseCategory.objects.create(code="6157", name="Notices (test)")
    turn_on(
        COLLECTION,
        by=by,
        second=second,
        category=line,
        limits={"day_notices": 5, "owed_cents": 100000, "batch_cents": 2000, "bank_days": 3},
    )
    turn_on(LATE_FEES, by=by, second=second, limits={"fee_cents": 2500, "homes": 5, "bank_days": 3})
    turn_on(
        NOTICES,
        by=by,
        second=second,
        category=line,
        limits={"batch_cents": 5000, "days_ahead": 14},
    )
    community.set_rule(
        key="collections.first_notice_days", value="30", citation="Test policy", actor=SYSTEM
    )
    client = as_(who)
    page = client.get(reverse("collections")).content.decode()
    assert "The portal sends the reminder and the first two notices" in page
    for name in ("ledger_home", "owner_communications", "budgets", "my_items"):
        assert client.get(reverse(name)).status_code == 200
