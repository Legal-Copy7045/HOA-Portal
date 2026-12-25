"""Who can do what: board offices (owner 2026-12-01, D158). Each office
is shown with everything a board member can do plus the duties the board
recorded from the Bylaws (rule group "Board offices", no defaults, each with
a citation) and the portal jobs routed to it. Owners read it; powers stay
equal (no policy change)."""

import pytest
from django.urls import reverse

from community.models import GoverningRule, Office
from community.rules import OFFICE_DUTIES_GROUP, OFFICE_DUTY_RULES, REGISTRY
from community.tests.factories import LotFactory, days_ago, make_member
from core import policy, role_map
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _set_duties(key, text, citation="Bylaws Art. V, Sec. 3"):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=f"office.{key}_duties", defaults={"value": text, "citation": citation}
        )


def test_one_rule_per_office_in_its_own_group_with_no_default():
    keys = {f"office.{k}_duties" for k in Office.values}
    assert keys == {key for key, _label in OFFICE_DUTY_RULES}
    for key in keys:
        spec = REGISTRY[key]
        assert spec.group == OFFICE_DUTIES_GROUP == "Board offices"
        assert spec.default is None


def test_the_setup_wizard_asks_for_them():
    from community import setup

    groups = {g for step in setup.STEPS for g in step.groups}
    assert OFFICE_DUTIES_GROUP in groups


def test_unrecorded_duties_say_so():
    rows = {r["key"]: r for r in role_map.office_duties()}
    assert set(rows) == set(Office.values)
    assert all(r["duties"] == "" for r in rows.values())
    assert rows["president"]["jobs"]


def test_recorded_duties_show_with_their_citation(client):
    _set_duties("treasurer", "Keeps the association's books and reports to the board.")
    board = make_member(board=True)
    client.force_login(board)
    page = client.get(reverse("who_can_do_what")).content.decode()
    assert 'data-testid="board-offices"' in page
    assert "Keeps the association&#x27;s books" in page or "Keeps the association's books" in page
    assert "Bylaws Art. V, Sec. 3" in page
    assert "hasn&#x27;t recorded this office" in page or "hasn't recorded this office" in page
    # The duties are on the Board offices step (B4, 0.104.0, split from
    # Records, resale and board offices; B084 found the link left behind).
    assert reverse("setup_step", args=["offices"]) in page
    from community import setup

    assert OFFICE_DUTIES_GROUP in setup.BY_KEY["offices"].groups


def test_owners_read_the_duties_without_the_edit_link(client):
    _set_duties("secretary", "Keeps the minutes.")
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("who_can_do_what"))
    assert page.status_code == 200
    text = page.content.decode()
    assert 'data-testid="office-secretary"' in text and "Keeps the minutes." in text
    assert reverse("setup_step", args=["offices"]) not in text


def test_offices_grant_no_extra_power():
    """Recording duties changes no permission: a treasurer and a plain board
    member can do the same, but for the one row the board's table starts narrowed."""
    from community import services as community
    from core.policy import SYSTEM

    _set_duties("treasurer", "Keeps the books.")
    plain = make_member(board=True)
    treasurer = make_member(board=True)
    from community.models import Person

    with system_access("test"):
        person = Person.objects.get(user=treasurer)
    community.record_office(person=person, office="treasurer", start_date=days_ago(1), actor=SYSTEM)
    policy.invalidate_roles()
    differ = [a for a in policy.PERMISSIONS if policy.can(plain, a) != policy.can(treasurer, a)]
    # Not from the duties: the board's own table starts it with the President and the
    # Treasurer (owner 2026-12-24).
    assert differ == ["automation.set_tolerances"]
