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
    return [s["reason"] for s in plan.skipped if lot.label in s["reason"]]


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


def test_an_owner_address_that_is_the_homes_street_uses_the_town_line(w):  # noqa: F811
    # Owner 2026-12-03: an older address typed as the home's street alone.
    lot, owner, mailing = _street_only_mailing(w)
    CommunityProfile.objects.filter(pk=1).update(home_town_line="Exampletown, PA 00000")
    with system_access("t"):
        ContactProfile.objects.create(person=owner.person, mailing_address=STREET)
    plan = print_mail.plan(mailing)
    assert _home_problems(plan, lot) == []
    assert [p.lot for p in plan.pieces] and all(p.lot == lot for p in plan.pieces)


def test_an_owner_address_on_one_line_is_read(w):  # noqa: F811
    lot, owner, mailing = _street_only_mailing(w)
    with system_access("t"):
        ContactProfile.objects.create(
            person=owner.person, mailing_address="9 Faraway Lane, Othertown, pa 00001"
        )
    assert _home_problems(print_mail.plan(mailing), lot) == []


def test_the_return_address_falls_back_to_the_remit_to_address(w):  # noqa: F811
    CommunityProfile.objects.filter(pk=1).update(
        letterhead="Example Creek HOA\nA community of 44 homes\n(000) 555-0100",
        remit_to="PO Box 12\nExampletown, PA 00000",
    )
    found = print_mail.sender_address()
    assert found is not None and (found.line1, found.city, found.state) == (
        "PO Box 12",
        "Exampletown",
        "PA",
    )


def test_town_and_state_zip_on_separate_lines_are_read(w):  # noqa: F811
    # Owner 2026-12-04: "c/o 136 ... / Sarver / PA 16055" in Letters and certificates.
    CommunityProfile.objects.filter(pk=1).update(
        letterhead=(
            "Example Creek Homeowners Association\nc/o 1 Example Drive\nExampletown\nPA 00000"
        ),
        remit_to="",
    )
    found = print_mail.sender_address()
    assert found is not None
    assert (found.line1, found.city, found.state, found.zip) == (
        "c/o 1 Example Drive",
        "Exampletown",
        "PA",
        "00000",
    )


def test_a_letter_that_keeps_its_address_says_so_and_names_it(w):  # noqa: F811
    from comms import papermail

    lot = LotFactory(street_address=STREET)
    owner = make_member(lots=[lot], email="owner-k@example.test")
    CommunityProfile.objects.filter(pk=1).update(home_town_line="Exampletown, PA 00000")
    # Kept when the letter was made, before the town line (e.g. an address-change letter).
    mailing = papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Your mailing address was changed",
        body="Test letter.",
        lot_id=lot.pk,
        groups=[
            {
                "lot": lot,
                "people": [owner.person.pk],
                "names": [owner.person.display_name],
                "owner_names": owner.person.display_name,
                "address": STREET,
                "fixed": True,
            }
        ],
    )
    assert papermail.letters(mailing)[0]["kept"] is True
    problems = _home_problems(print_mail.plan(mailing), lot)
    assert len(problems) == 1
    assert f"\u201c{STREET}\u201d" in problems[0]
    assert "keeps the address it was made with" in problems[0]
