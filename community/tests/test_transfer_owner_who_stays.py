"""A transfer that keeps a present owner (adding a spouse or a trust with
Transfer to new owner) leaves that owner as they were (#706): their choice
of email is kept, and nobody recorded with them is welcomed as a buyer.
Fictional data."""

import pytest
from django.core import mail

from audit.models import AuditEvent
from community import services
from community.models import ContactProfile, GoverningRule, Person, today
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _person(user):
    with system_access("test"):
        return Person.objects.get(user=user)


def _choice(person):
    with system_access("test"):
        return services.delivery_choice(ContactProfile.objects.get(person=person))


def _resets():
    return AuditEvent.objects.filter(action="profile.delivery_reset")


@pytest.mark.parametrize("when", ["today", "backdated"])
def test_adding_a_spouse_by_transfer_keeps_the_owners_email_choice(when):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    services.record_notice_choice(user=owner, consent=True)
    person = _person(owner)
    assert _choice(person) == "email"
    spouse = PersonFactory()
    on = today() if when == "today" else days_ago(20)
    services.transfer_lot(lot=lot, new_owners=[person, spouse], transfer_date=on, actor=SYSTEM)
    assert _choice(person) == "email"
    assert not _resets().exists()


def test_a_buyer_who_chose_email_as_a_household_member_is_still_asked_again():
    """D183 stays for people who were not owners: the reset is only skipped
    for the owner who stays."""
    lot = LotFactory()
    make_member(lots=[lot])
    buyer = make_member()
    services.record_notice_choice(user=buyer, consent=True)
    person = _person(buyer)
    assert _choice(person) == "email"
    services.transfer_lot(lot=lot, new_owners=[person], actor=SYSTEM)
    assert _choice(person) != "email"
    assert _resets().count() == 1


def test_a_spouse_added_beside_the_owner_gets_no_welcome_after_sale_letter(
    django_capture_on_commit_callbacks,
):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key="welcome.after_sale",
            defaults={"value": "true", "citation": "Board resolution (test)"},
        )
    lot = LotFactory()
    owner = make_member(lots=[lot])
    spouse = make_member()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        services.transfer_lot(lot=lot, new_owners=[_person(spouse), _person(owner)], actor=SYSTEM)
    assert not AuditEvent.objects.filter(action="welcome.letter_sent").exists()
    assert not [m for m in mail.outbox if m.attachments]
