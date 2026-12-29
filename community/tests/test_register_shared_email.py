"""The register import never makes two owners one person on an email alone
(review 2026-12-25, issue 705): a person already in the portal, or a new
person on another home in the file, is matched only when the name agrees
too. Otherwise the owner is recorded as their own person without the email
and the check page lists it. Fictional data."""

import pytest

from community import register_import as ri
from community.models import Ownership, Person
from community.tests.factories import make_member
from community.tests.test_register_emails import _fresh_request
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
        ("Mary Jane Imaginary", "Mary J. Imaginary", True),
        ("John A. Imaginary", "John B. Imaginary", False),
        ("Mary Ann Imaginary", "Mary Beth Imaginary", False),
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


def _importer(name="Morgan Imaginary"):
    """The sole board member, on record with their login's email."""
    user = make_member(board=True, email="home@example.com")
    with system_access("test: the importer"):
        Person.objects.filter(user=user).update(display_name=name, email="home@example.com")
        return user, Person.objects.get(user=user)


def _check_as(actor, *rows):
    return ri.check(ri.read_csv((HEADER + "\n" + "\n".join(rows) + "\n").encode()), actor=actor)


CASEY_5 = "5,110 Fictional Lane,Casey Imaginary,home@example.com,2018-01-05,"
MORGAN_9 = "9,118 Fictional Lane,Morgan Imaginary,home@example.com,2019-06-14,"


@pytest.mark.parametrize("rows", [(CASEY_5, MORGAN_9), (MORGAN_9, CASEY_5)], ids=["other", "own"])
def test_the_importer_is_only_the_row_with_their_name(rows, rf):
    """The same email on another home, whichever comes first: never theirs."""
    user, me = _importer()
    result = _check_as(user, *rows)
    assert not result.problems and (result.people_new, result.people_matched) == (1, 1)
    ri.write(result, actor=user, request=_fresh_request(rf, user))
    assert _owners(9)[0].person_id == me.pk
    casey = _owners(5)[0].person
    assert casey.display_name == "Casey Imaginary" and casey.pk != me.pk and not casey.email


@pytest.mark.parametrize("first", ["Casey", "Morgan"])
def test_a_couple_with_the_importers_email_keeps_each_their_own_record(first, rf):
    user, me = _importer()
    names = [first, "Morgan" if first == "Casey" else "Casey"]
    result = _check_as(
        user, *(f"5,110 Fictional Lane,{n} Imaginary,home@example.com,2018-01-05," for n in names)
    )
    assert "it was given to Morgan Imaginary" in " ".join(str(n) for n in result.notes)
    ri.write(result, actor=user, request=_fresh_request(rf, user))
    owners = {o.person.display_name: o.person_id for o in _owners(5)}
    assert set(owners) == {"Casey Imaginary", "Morgan Imaginary"}
    assert owners["Morgan Imaginary"] == me.pk


def test_nobody_is_guessed_when_the_importers_name_is_on_no_row():
    user, _me = _importer("Someone Else")
    result = _check_as(user, CASEY_5, MORGAN_9)
    (problem,) = result.problems
    assert "none has your name" in str(problem) and "Someone Else" in str(problem)


def test_one_name_with_the_importers_email_is_them_and_the_check_says_so(rf):
    """A short name on their profile, the full one in the file."""
    user, me = _importer("Mo Imaginary")
    result = _check_as(user, MORGAN_9)
    assert ["is taken to be you" in str(n) for n in result.notes] == [True]
    ri.write(result, actor=user, request=_fresh_request(rf, user))
    assert _owners(9)[0].person_id == me.pk


def test_a_shared_email_stays_with_the_co_owner_who_has_it_in_the_portal():
    """The other co-owner is listed first: no second record for the one who signs in."""
    member = make_member(email="home@example.com")
    with system_access("test: the member"):
        Person.objects.filter(user=member).update(
            display_name="Morgan Imaginary", email="home@example.com"
        )
        morgan = Person.objects.get(user=member)
    result = _check(CASEY_5, CASEY_5.replace("Casey", "Morgan"))
    assert (result.people_new, result.people_matched) == (1, 1)
    (note,) = [str(n) for n in result.notes]
    assert "it was given to Morgan Imaginary" in note
    ri.write(result, actor=SYSTEM)
    owners = {o.person.display_name: o.person for o in _owners(5)}
    assert owners["Morgan Imaginary"].pk == morgan.pk and not owners["Casey Imaginary"].email


def test_an_email_of_neither_co_owner_is_given_to_neither():
    with system_access("test: somebody else"):
        Person.objects.create(display_name="Robin Otherperson", email="home@example.com")
    result = _check(CASEY_5, CASEY_5.replace("Casey", "Morgan"))
    assert not any("it was given to" in str(n) for n in result.notes)
    ri.write(result, actor=SYSTEM)
    assert [o.person.email for o in _owners(5)] == ["", ""]


def test_a_record_merged_into_another_is_never_the_owner():
    with system_access("test: a merged record, the older one"):
        old = Person.objects.create(display_name="Casey Imaginary", email="home@example.com")
        kept = Person.objects.create(display_name="Casey Imaginary", email="home@example.com")
        Person.objects.filter(pk=old.pk).update(merged_into=kept)
    result = _check(CASEY_5)
    ri.write(result, actor=SYSTEM)
    assert _owners(5)[0].person_id == kept.pk


def test_an_owner_of_two_homes_without_an_email_is_said():
    result = _check(
        "1,100 Fictional Lane,Casey Imaginary,,2019-06-14,",
        "2,102 Fictional Lane,Casey Imaginary,,2021-03-02,",
        "3,104 Fictional Lane,Robin Otherperson,,2021-03-02,",
    )
    notes = {n.lot: str(n) for n in result.notes}
    assert set(notes) == {1, 2} and "an owner of lot 2 in the file" in notes[1]
    assert "merge the two records" in notes[2]


def test_the_same_name_as_someone_in_the_portal_is_said():
    with system_access("test: on record"):
        Person.objects.create(display_name="Casey Imaginary", email="casey@example.com")
    result = _check("1,100 Fictional Lane,Casey Imaginary,,2019-06-14,")
    assert ["someone already in the portal" in str(n) for n in result.notes] == [True]
