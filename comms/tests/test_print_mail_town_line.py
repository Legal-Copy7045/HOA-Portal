"""The print-and-mail plan reads a street-only home's address once the
homes' town line is set (0.64.1), and otherwise says where to add it. A fake
PostGrid replaces the transport. Fictional data only."""

from __future__ import annotations

import pytest

from comms import print_mail
from comms.tests.test_print_mail import _case_copy, w  # noqa: F401  (fixture)
from community.models import CommunityProfile, ContactProfile
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db
STREET = "100 Makebelieve Creek Drive"


def _street_only_mailing(w):  # noqa: F811
    lot = LotFactory(street_address=STREET)
    owner = make_member(lots=[lot], email="owner-c@example.test")
    _case, _letter, mailing = _case_copy(w, lot)
    return lot, owner, mailing


def _home_problems(plan, lot):
    return [p for p in plan.problems if lot.label in p]


def test_a_street_only_home_fails_and_says_where_to_add_the_town(w):  # noqa: F811
    lot, _owner, mailing = _street_only_mailing(w)
    problems = _home_problems(print_mail.plan(mailing), lot)
    assert len(problems) == 1
    assert "add the town, state and ZIP for the homes in Community settings" in problems[0]
    assert "home's page" not in problems[0]


def test_a_street_only_home_is_planned_once_the_town_line_is_set(w):  # noqa: F811
    lot, _owner, mailing = _street_only_mailing(w)
    CommunityProfile.objects.filter(pk=1).update(home_town_line="Exampletown, PA 00000")
    plan = print_mail.plan(mailing)
    assert plan.problems == []
    assert [p.lot for p in plan.pieces] and all(p.lot == lot for p in plan.pieces)


def test_an_owners_unreadable_address_points_to_the_owner(w):  # noqa: F811
    lot, owner, mailing = _street_only_mailing(w)
    CommunityProfile.objects.filter(pk=1).update(home_town_line="Exampletown, PA 00000")
    with system_access("t"):
        ContactProfile.objects.create(person=owner.person, mailing_address="Somewhere far")
    problems = _home_problems(print_mail.plan(mailing), lot)
    assert len(problems) == 1
    assert "change the owner's mailing address on their page" in problems[0]
