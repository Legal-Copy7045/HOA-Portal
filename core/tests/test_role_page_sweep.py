"""Every restricted page, tried as the logins the page matrix doesn't use (access
review of 0.183.0, 2026-12-25).

``test_url_matrix`` opens each PROTECTED page as another home's owner and as a
visitor. This sweep opens the same list as a tenant, an authorized contact, a
former owner, a committee member and someone whose board seat and roles all ended
today. A new page joins by itself: when one of these logins is meant to open it,
add it to that login's list below, which is the decision the test asks for."""

import pytest
from django.db import transaction

from community import services
from community.models import BoardSeat, ContactKind, Ownership, Role, RoleAssignment
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_url_matrix import PROTECTED, _url, matrix_world, world  # noqa: F401
from governance.models import Committee, CommitteeMembership

pytestmark = pytest.mark.django_db

# Another home's records in the matrix's world: never in what these logins open.
OTHER_HOME = b"2 Bravo Way"


def _contact(kind):
    """A login with no home of its own, on one owner's account."""
    lot = LotFactory()
    make_member(lots=[lot])
    user = make_member()
    with system_access("role page sweep"):
        account = Ownership.objects.active().get(lot=lot).account
        services.add_account_contact(
            account, person=user.person, kind=kind, start_date=days_ago(100), actor=SYSTEM
        )
    return user


def _tenant():
    return _contact(ContactKind.TENANT)


def _authorized():
    return _contact(ContactKind.AUTHORIZED)


def _former_owner():
    lot = LotFactory()
    user = make_member(lots=[lot])
    services.transfer_lot(
        lot, new_owners=[PersonFactory()], transfer_date=days_ago(5), actor=SYSTEM
    )
    return user


def _committee_member():
    user = make_member(lots=[LotFactory()])
    committee = Committee.objects.create(
        name="Grounds committee", purpose="Upkeep", created_by=make_member(board=True)
    )
    with system_access("role page sweep"):
        CommitteeMembership.objects.create(
            committee=committee, person=user.person, role="member", start_date=days_ago(20)
        )
    return user


def _everything_ended_today():
    """Board seat and every role, all ended today: nothing is left of any of them."""
    user = make_member(
        board=True, roles=[Role.MANAGER, Role.ARC_REVIEWER, Role.AUDITOR, Role.SYSADMIN]
    )
    with system_access("role page sweep"):
        BoardSeat.objects.filter(person=user.person).update(
            ended_on=days_ago(0), end_reason="resigned"
        )
        RoleAssignment.objects.filter(person=user.person).update(end_date=days_ago(0))
    return user


# Login -> (who, the restricted pages that login opens: its own home's or its work's).
LOGINS = {
    "tenant": (_tenant, set()),
    "authorized_contact": (_authorized, {"my_lot"}),
    "former_owner": (_former_owner, {"my_history", "my_history_statement_pdf"}),
    "committee_member": (
        _committee_member,
        {
            "committees",
            "inspection_records",
            "inspections",
            "my_committees",
            "my_lot",
            "my_signature",
            "property_hub",
            "reimbursement_new",
            "reimbursements",
            "signature_style_preview",
            "volunteer_board",
            "volunteer_new",
        },
    ),
    "everything_ended_today": (_everything_ended_today, set()),
}


@pytest.mark.parametrize("who", sorted(LOGINS))
def test_each_login_opens_only_its_own_restricted_pages(client, world, who):  # noqa: F811
    make, expected = LOGINS[who]
    client.force_login(make())
    # An error page is a finding of its own, listed with the rest.
    client.raise_request_exception = False
    opened, shows_other_home = {}, []
    for name, (method, key) in sorted(PROTECTED.items()):
        url = _url(name, key, world["targets"])
        # Each page starts from the same rows, whatever the one before did.
        point = transaction.savepoint()
        response = client.get(url) if method == "GET" else client.post(url, {})
        if response.status_code not in (403, 404):
            opened[name] = response.status_code
            if not response.streaming and OTHER_HOME in response.content:
                shows_other_home.append(name)
        transaction.savepoint_rollback(point)
    extra = {name: status for name, status in opened.items() if name not in expected}
    assert not extra, f"{who} got past the check on {extra}"
    assert not shows_other_home, f"{who} was shown another home on {shows_other_home}"
    # The login really is what its name says, so the refusals mean something.
    assert set(opened) == expected
    assert all(status in (200, 302) for status in opened.values()), opened
