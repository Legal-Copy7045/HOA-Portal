"""The register import never makes two owners one person on an email alone
(review 2026-12-25, issue 705): a person already in the portal, or a new
person on another home in the file, is matched only when the name agrees
too. Otherwise the owner is recorded as their own person without the email
and the check page lists it. Fictional data."""

import pytest

from community import register_import as ri
from community.models import Ownership, Person
from community.tests.factories import make_member
from core import policy
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

HEADER = "lot,street_address,owner_name,owner_email,owner_since,ownership_type"


def _check(*rows):
    return ri.check(ri.read_csv((HEADER + "\n" + "\n".join(rows) + "\n").encode()))


def _owners(number):
    with system_access("test: owners on record"):
        return list(Ownership.objects.active().filter(lot__number=number).select_related("person"))


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("Mary Imaginary", "Mary J. Imaginary", True),
        ("Mary Imaginary", "MARY  imaginary", True),
        ("Mary Imaginary", "Mary Jane Imaginary (demo)", True),
        ("John Imaginary Jr.", "John Imaginary Sr.", False),
        ("John Imaginary", "John Imaginary Jr.", False),
        ("Mary Imaginary", "John Imaginary", False),
        ("Mary Imaginary", "Mary Otherperson", False),
        ("Imaginary Family Trust", "Imaginary Family Trust", True),
        ("The Hillcrest Family Trust", "The Lakeview Family Trust", False),
        ("Morgan Homes LLC", "Morgan Rentals LLC", False),
        ("Mary and John Imaginary", "Mary Imaginary", False),
        ("Mary & John Imaginary", "Mary Imaginary", False),
        ("Morgan Homes, L.L.C.", "Morgan Rentals, L.L.C.", False),
        ("Morgan Rentals, L.L.C.", "Morgan Rentals LLC", True),
        ("Mary J. Imaginary", "Mary K. J. Imaginary", True),
        ("Morgan Rentals L.L.C", "Morgan Design L L C", False),
        ("Mary Imaginary, John Imaginary", "Mary Imaginary", False),
        ("T. R. Imaginary", "T R Imaginary", True),
        ("", "", False),
        ("Morgan Rentals, L. L. C.", "Morgan Rentals LLC", True),
        ("李 小明", "李 小明", True),
        ("李 小明", "王 小明", False),
    ],
)
def test_a_name_is_the_same_person_only_with_first_last_and_suffix(a, b, same):
    assert ri.same_person_name(a, b) is same


def test_one_email_on_two_homes_keeps_both_owners_and_the_check_says_so():
    """A parent and their grown child own two homes and the list carries the
    parent's email on both rows: each home gets its own owner, the second
    without the email, and the check page names the home to look at."""
    result = _check(
        "1,100 Fictional Lane,Mary Imaginary,mary@example.com,2019-06-14,",
        "2,102 Fictional Lane,John Imaginary,mary@example.com,2021-03-02,",
    )
    assert not result.problems
    assert (result.people_new, result.people_matched) == (2, 0)
    notes = [str(n) for n in result.notes]
    assert any(
        "John Imaginary has the same email in the file as Mary Imaginary of lot 1" in n
        for n in notes
    ), notes
    counts = ri.write(result, actor=SYSTEM)
    assert counts["people_created"] == 2
    (first,), (second,) = _owners(1), _owners(2)
    assert first.person.display_name == "Mary Imaginary"
    assert first.person.email == "mary@example.com"
    assert second.person.display_name == "John Imaginary"
    assert not second.person.email
    assert first.person_id != second.person_id


def test_the_same_owner_of_two_homes_is_still_one_person():
    """An investor's two homes, one typed with a middle initial: one person,
    matched on the second home, and nothing to look at."""
    result = _check(
        "1,100 Fictional Lane,Mary Imaginary,mary@example.com,2019-06-14,",
        "2,102 Fictional Lane,Mary J. Imaginary,MARY@example.com,2021-03-02,",
    )
    assert (result.people_new, result.people_matched) == (1, 1)
    assert not [n for n in result.notes if "email" in str(n)]
    ri.write(result, actor=SYSTEM)
    assert _owners(1)[0].person_id == _owners(2)[0].person_id


def test_an_email_of_someone_with_another_name_never_makes_them_the_owner():
    """The email already belongs to a login with another name (a tenant, a
    board member): they do not become the home's owner or see its account.
    The owner in the file is added without the email, and the note names
    nobody in the portal."""
    user = make_member(email="shared@example.com")
    with system_access("test: the email on the person's record"):
        tenant = Person.objects.get(user=user)
        Person.objects.filter(pk=tenant.pk).update(email="shared@example.com")
    result = _check("7,114 Fictional Lane,Robin Otherperson,shared@example.com,2020-01-05,")
    assert not result.problems
    assert (result.people_new, result.people_matched) == (1, 0)
    notes = [str(n) for n in result.notes]
    assert any("already belongs to someone with another name" in n for n in notes), notes
    assert not any(tenant.display_name in n for n in notes)
    ri.write(result, actor=SYSTEM)
    (owner,) = _owners(7)
    policy.invalidate_roles()
    assert owner.person_id != tenant.pk
    assert owner.person.display_name == "Robin Otherperson"
    assert not owner.person.email
    assert not policy.roles_for(user).owned_lot_ids


def test_someone_in_the_portal_with_the_same_name_and_email_is_matched():
    user = make_member(email="robin@example.com")
    with system_access("test: the person on record"):
        person = Person.objects.get(user=user)
        Person.objects.filter(pk=person.pk).update(
            email="robin@example.com", display_name="Robin Otherperson"
        )
    result = _check("7,114 Fictional Lane,Robin Q. Otherperson,Robin@Example.com,2020-01-05,")
    assert (result.people_new, result.people_matched) == (0, 1)
    assert not [n for n in result.notes if "email" in str(n)]
    ri.write(result, actor=SYSTEM)
    assert _owners(7)[0].person_id == person.pk


def test_an_email_taken_by_someone_else_after_the_check_is_left_off_at_the_import():
    """Between the check and the import the address became another person's:
    the import still records the file's owner, without it."""
    result = _check("7,114 Fictional Lane,Robin Otherperson,late@example.com,2020-01-05,")
    assert result.people_new == 1
    user = make_member(email="late@example.com")
    with system_access("test: the email on the person's record"):
        other = Person.objects.get(user=user)
        Person.objects.filter(pk=other.pk).update(email="late@example.com")
    ri.write(result, actor=SYSTEM)
    (owner,) = _owners(7)
    assert owner.person_id != other.pk
    assert not owner.person.email


def test_the_sole_importers_email_under_a_second_name_is_not_them():
    """The sole board member's own row is theirs on the email alone (they are
    signed in with it, whatever short name their profile has); another name
    on another home with the same email is its own person, without it."""
    importer = make_member(board=True)
    with system_access("test: the importer"):
        mine = Person.objects.get(user=importer)
    text = (
        f"{HEADER}\n9,118 Fictional Lane,Me Myself,{mine.email},2018-01-05,\n"
        f"10,120 Fictional Lane,Robin Otherperson,{mine.email},2019-06-14,\n"
    )
    result = ri.check(ri.read_csv(text.encode()), actor=importer)
    assert sorted(result.fill) == [9, 10]
    assert (result.people_new, result.people_matched) == (1, 1)
    assert result.fill[9][0]["email"] == mine.email
    assert result.fill[10][0]["email"] == ""
    assert any("Robin Otherperson has the same email" in str(n) for n in result.notes)
