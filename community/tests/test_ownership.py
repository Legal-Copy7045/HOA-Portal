import datetime
import json

import pytest

from audit.models import AuditEvent
from community.models import Ownership, OwnershipType, today
from community.services import CommunityError, end_ownership, record_ownership, transfer_lot
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member

pytestmark = pytest.mark.django_db


@pytest.fixture
def board_user():
    return make_member(board=True)


def test_active_means_start_inclusive_end_exclusive():
    ownership = Ownership(start_date=days_ago(10), end_date=today())
    assert ownership.is_active(days_ago(10))
    assert ownership.is_active(days_ago(1))
    assert not ownership.is_active(today())


def test_ending_an_ownership_today_removes_access_immediately(board_user):
    owner, lot = PersonFactory(), LotFactory()
    ownership = record_ownership(person=owner, lot=lot, start_date=days_ago(30), actor=board_user)
    assert Ownership.objects.unscoped("test").filter(person=owner).active().exists()

    end_ownership(ownership, actor=board_user)

    assert not Ownership.objects.unscoped("test").filter(person=owner).active().exists()
    ownership.refresh_from_db()
    assert ownership.end_date == today()
    event = AuditEvent.objects.get(action="ownership.ended")
    assert event.actor == board_user
    assert event.target_id == str(ownership.pk)


def test_multiple_active_owners_per_lot_are_allowed(board_user):
    lot = LotFactory()
    for _ in range(2):
        record_ownership(
            person=PersonFactory(),
            lot=lot,
            start_date=days_ago(5),
            ownership_type=OwnershipType.JOINT,
            actor=board_user,
        )
    assert lot.ownerships.unscoped("test").active().count() == 2


def test_transfer_ends_all_current_owners_and_keeps_history(board_user):
    lot = LotFactory()
    sellers = [PersonFactory(), PersonFactory()]
    for seller in sellers:
        record_ownership(
            person=seller,
            lot=lot,
            start_date=days_ago(400),
            ownership_type=OwnershipType.JOINT,
            actor=board_user,
        )
    buyer = PersonFactory()

    created = transfer_lot(lot, new_owners=[buyer], actor=board_user)

    assert [o.person for o in created] == [buyer]
    assert created[0].ownership_type == OwnershipType.SOLE
    active = list(lot.ownerships.unscoped("test").active())
    assert [o.person for o in active] == [buyer]
    # History stays on the lot: the sellers' records still exist, ended today.
    ended = lot.ownerships.unscoped("test").filter(person__in=sellers)
    assert ended.count() == 2
    assert all(o.end_date == today() for o in ended)
    assert all(o.history.count() == 2 for o in ended)  # created, then ended
    actions = list(AuditEvent.objects.values_list("action", flat=True))
    assert actions.count("ownership.ended") == 2
    assert actions.count("ownership.transferred") == 1


def test_transfer_validates_new_owners(board_user):
    lot, buyer = LotFactory(), PersonFactory()
    with pytest.raises(CommunityError):
        transfer_lot(lot, new_owners=[], actor=board_user)
    with pytest.raises(CommunityError):
        transfer_lot(lot, new_owners=[buyer, buyer], actor=board_user)


def test_overlapping_ownership_for_same_person_and_lot_is_refused(board_user):
    owner, lot = PersonFactory(), LotFactory()
    record_ownership(person=owner, lot=lot, start_date=days_ago(30), actor=board_user)
    with pytest.raises(CommunityError):
        record_ownership(person=owner, lot=lot, start_date=days_ago(5), actor=board_user)


def test_ending_rules(board_user):
    ownership = record_ownership(
        person=PersonFactory(), lot=LotFactory(), start_date=days_ago(3), actor=board_user
    )
    with pytest.raises(CommunityError):
        end_ownership(ownership, end_date=days_ago(10), actor=board_user)
    end_ownership(ownership, actor=board_user)
    with pytest.raises(CommunityError):
        end_ownership(ownership, actor=board_user)


def test_nobody_records_an_ownership_for_themselves(board_user):
    with pytest.raises(CommunityError):
        record_ownership(
            person=board_user.person, lot=LotFactory(), start_date=days_ago(1), actor=board_user
        )
    assert not AuditEvent.objects.filter(action="ownership.recorded").exists()


def test_audit_metadata_contains_no_names_or_addresses(board_user):
    owner, lot = PersonFactory(), LotFactory()
    transfer_lot(lot, new_owners=[owner], actor=board_user)
    dumped = json.dumps(list(AuditEvent.objects.values("metadata")))
    assert owner.display_name not in dumped
    assert owner.email not in dumped
    assert lot.street_address not in dumped


@pytest.mark.parametrize("make", [LotFactory, PersonFactory])
def test_community_records_are_never_deleted(make):
    with pytest.raises(PermissionError):
        make().delete()


def test_homes_and_owners_has_a_people_tab_and_people_shows_the_tabs(client):
    """Owner 2026-12-02: Homes and owners needs a People tab."""
    from django.urls import reverse

    from community.tests.factories import make_member

    board = make_member(board=True)
    client.force_login(board)
    homes = client.get(reverse("lot_list")).content.decode()
    assert 'data-testid="tab-people"' in homes and f'href="{reverse("people")}"' in homes
    people = client.get(reverse("people")).content.decode()
    assert 'data-testid="people-tabs"' in people and "Accounts, contacts and balances" in people


def test_on_a_phone_people_shares_the_row_with_the_other_tabs():
    """Owner 2026-12-03: on a phone People fell onto a line of its own. The two
    tab groups dissolve into one wrapping row there, so People follows Sign-ups."""
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "static/css/site.css").read_text()
    phone = [
        line
        for line in css.splitlines()
        if line.startswith("@media (max-width: 640px)") and ".subnav-row" in line
    ]
    assert phone and ".subnav-row > .subnav { display: contents; }" in phone[0]


def test_a_sale_recorded_ahead_keeps_the_homes_contacts_until_its_date(board_user):
    """CodeRabbit sweep (signin-security): ending the last ownership on a
    future date closes the account on that date; an authorized contact
    keeps their role until then."""
    import datetime

    from community.services import add_account_contact
    from core import policy

    owner, lot = PersonFactory(), LotFactory()
    ownership = record_ownership(person=owner, lot=lot, start_date=days_ago(30), actor=board_user)
    contact = make_member()
    person = contact.person
    add_account_contact(
        ownership.account,
        person=person,
        kind="authorized",
        start_date=days_ago(20),
        actor=board_user,
    )
    later = today() + datetime.timedelta(days=10)
    end_ownership(ownership, end_date=later, actor=board_user)
    policy.invalidate_roles(contact)
    assert lot.pk in policy.roles_for(contact).account_lot_ids
    assert lot.pk not in policy.roles_for(contact, later).account_lot_ids


def test_a_continuing_household_keeps_its_contacts_and_tenants(board_user):
    """CodeRabbit sweep (community-ai-2): re-recording the same household
    (adding a spouse) keeps the account and its authorized contacts."""
    from unittest import mock

    from community.services import add_account_contact
    from core import policy

    owner, spouse, lot = PersonFactory(), PersonFactory(), LotFactory()
    ownership = record_ownership(person=owner, lot=lot, start_date=days_ago(30), actor=board_user)
    contact = make_member()
    add_account_contact(
        ownership.account,
        person=contact.person,
        kind="authorized",
        start_date=days_ago(20),
        actor=board_user,
    )
    with mock.patch("community.tasks.notify_board.defer"):
        transfer_lot(lot, new_owners=[owner, spouse], transfer_date=today(), actor=board_user)
    policy.invalidate_roles(contact)
    assert lot.pk in policy.roles_for(contact).account_lot_ids
    # A contact who joins the deed is an owner from then on, no longer also a
    # contact: leaving the deed later ends their access (stand-in SIR-507).
    from community.models import AccountContact

    with mock.patch("community.tasks.notify_board.defer"):
        transfer_lot(
            lot,
            new_owners=[owner, spouse, contact.person],
            transfer_date=today(),
            actor=board_user,
        )
    rows = AccountContact.objects.unscoped("t").filter(person=contact.person)
    assert not rows.filter(end_date__isnull=True).exists()


def test_bringing_forward_the_last_ownerships_end_closes_the_account_then(board_user):
    """Stand-in round 4: the account and its contacts follow the new date."""
    from community.services import add_account_contact
    from core import policy

    lot = LotFactory()
    deed = record_ownership(
        person=PersonFactory(), lot=lot, start_date=days_ago(30), actor=board_user
    )
    contact = make_member()
    add_account_contact(
        deed.account,
        person=contact.person,
        kind="authorized",
        start_date=days_ago(20),
        actor=board_user,
    )
    end_ownership(deed, end_date=today() + datetime.timedelta(days=30), actor=board_user)
    policy.invalidate_roles(contact)
    assert lot.pk in policy.roles_for(contact).account_lot_ids
    deed.refresh_from_db()
    end_ownership(deed, end_date=today(), actor=board_user)
    deed.account.refresh_from_db()
    assert deed.account.closed_on == today()
    policy.invalidate_roles(contact)
    assert lot.pk not in policy.roles_for(contact).account_lot_ids


@pytest.mark.parametrize("how", ["transfer", "end_ownership", "brought forward"])
def test_a_co_owner_who_was_a_contact_keeps_no_access_after_leaving_the_deed(board_user, how):
    """Release 0.158 review BUG-001: put on the deed while their contact row
    was open, then left out of a continuing transfer: no access is left."""
    from unittest import mock

    from community.models import AccountContact
    from community.services import add_account_contact
    from core import policy

    owner, lot = PersonFactory(), LotFactory()
    ownership = record_ownership(person=owner, lot=lot, start_date=days_ago(30), actor=board_user)
    leaver = make_member()
    add_account_contact(
        ownership.account,
        person=leaver.person,
        kind="authorized",
        start_date=days_ago(20),
        actor=board_user,
    )
    deed = record_ownership(
        person=leaver.person, lot=lot, start_date=days_ago(10), actor=board_user
    )
    with mock.patch("community.tasks.notify_board.defer"):
        if how == "transfer":
            transfer_lot(lot, new_owners=[owner], transfer_date=today(), actor=board_user)
        else:
            if how == "brought forward":
                later = today() + datetime.timedelta(days=30)
                end_ownership(deed, end_date=later, actor=board_user)
                deed.refresh_from_db()
            end_ownership(deed, end_date=today(), actor=board_user)
    policy.invalidate_roles(leaver)
    assert lot.pk not in policy.roles_for(leaver).account_lot_ids
    rows = AccountContact.objects.unscoped("t").filter(person=leaver.person)
    assert rows.exists() and not rows.filter(end_date__isnull=True).exists()
