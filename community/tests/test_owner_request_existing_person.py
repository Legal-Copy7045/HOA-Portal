"""An approved owner request for someone already on record uses their record
(review 2026-12-25, issue 705): a spouse who signs in as a household member
and is added to the deed becomes an owner with the same login, not a second
record. Fictional data."""

import pytest
from django.utils import timezone

from community import services
from community.models import Account, AccountContact, Person
from community.tests.factories import LotFactory, days_ago, make_member
from core import policy
from core.policy import SYSTEM
from core.scoping import system_access
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db

EMAIL = "pat.spouse@example.com"


def _home():
    lot = LotFactory()
    owner = make_member(lots=[lot])
    with system_access("test: the home's account"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    return lot, owner, account


def _spouse(name="Pat Imaginary"):
    user = make_member(email=EMAIL)
    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])
    with system_access("test: the spouse on record"):
        person = Person.objects.get(user=user)
        Person.objects.filter(pk=person.pk).update(email=EMAIL, display_name=name)
        person.refresh_from_db()
    return user, person


def _ask(account, owner, name):
    return services.request_account_change(
        account,
        action="add_owner",
        name=name,
        email=EMAIL,
        ownership_type="joint",
        deed_date=days_ago(5),
        deed=pdf(),
        actor=owner,
    )


def test_a_household_member_added_to_the_deed_becomes_an_owner_with_their_login():
    lot, owner, account = _home()
    spouse, person = _spouse()
    services.add_account_contact(account, person=person, kind="authorized", actor=SYSTEM)
    change = _ask(account, owner, "Pat J. Imaginary")
    services.decide_account_change(change, approve=True, actor=make_member(board=True))
    policy.invalidate_roles()
    change.refresh_from_db()
    assert change.invitation_sent is None  # they sign in already: nothing to send
    with system_access("test: what is on record"):
        assert Person.objects.filter(email__iexact=EMAIL).count() == 1
        assert change.person_id == person.pk
        # No longer a contact of the home: the ownership gives the access.
        assert not AccountContact.objects.filter(
            account=account, person=person, end_date__isnull=True
        ).exists()
    assert lot.pk in policy.roles_for(spouse).owned_lot_ids


def test_another_name_with_that_email_still_gets_a_record_of_their_own():
    """The email alone never joins two people: the board's approval of
    "Robin Otherperson" does not make Pat an owner."""
    lot, owner, account = _home()
    spouse, person = _spouse()
    change = _ask(account, owner, "Robin Otherperson")
    services.decide_account_change(change, approve=True, actor=make_member(board=True))
    policy.invalidate_roles()
    change.refresh_from_db()
    assert change.person_id != person.pk
    assert lot.pk not in policy.roles_for(spouse).owned_lot_ids
