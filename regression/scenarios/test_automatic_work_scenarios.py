"""Persona walks for D-STATEMENT-AUTO and D-VENDOR-CHASE (owner 2026-12-24): the
paper statements mail themselves and the portal asks vendors for their documents.

The board and the manager see on Paper mail and Vendors that the portal does it;
only the board gets the link to change it. Owners are refused and a visitor is sent
to sign in. All data is fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

FUNCTION = "board.automatic_work"
PAGES = (("paper_mail", "auto-statements-on"), ("vendors", "vendor-chase"))


@pytest.fixture
def on(world, settings):
    """Both are on, as two board members approved them."""
    from community.tests.factories import make_member
    from operations.models import ExpenseCategory
    from operations.standing_specs import REMINDERS, STATEMENTS
    from operations.tests.standing_helpers import turn_on
    from operations.tests.vendor_helpers import enable

    enable(settings)
    by, second = make_member(board=True), make_member(board=True)
    line = ExpenseCategory.objects.create(code="6156", name="Postage (test)")
    limits = {"batch_cents": 50000, "rise_cents": 10000}
    turn_on(STATEMENTS, by=by, second=second, limits=limits, category=line)
    turn_on(REMINDERS, by=by, second=second, limits={"every_days": 7})


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["president", "manager"])
def test_staff_see_what_the_portal_does_by_itself(on, as_, effects, who):
    client = as_(who)
    effects.mark()
    for name, shown in PAGES:
        page = client.get(reverse(name)).content.decode()
        assert f'data-testid="{shown}"' in page
        assert ("Change or turn off" in page) is (who == "president")
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["sole_owner", "phone_only"])
def test_owners_see_none_of_it(on, as_, who):
    for name, _shown in PAGES:
        assert as_(who).get(reverse(name)).status_code == 403


@pytest.mark.scenario(FUNCTION, persona="anonymous")
def test_a_visitor_is_sent_to_sign_in(on, as_):
    for name, _shown in PAGES:
        response = as_("anonymous").get(reverse(name))
        assert response.status_code == 302 and "login" in response["Location"]
