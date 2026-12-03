"""Merge own matters cover every household tie (review SEC-001, 0.64.0).

A board member may not propose, approve or undo a merge of a record that
shares their home in any way: an owner on the deed, an authorized or
view-only contact, a tenant, or someone on a deed account with them (the
household, D104), for the duplicate and for the keeper. Fictional data only."""

from __future__ import annotations

import time

import pytest

from audit.models import AuditEvent
from community import merges, services
from community.models import Account, AccountContact, Ownership, Person
from community.tests.factories import LotFactory, days_ago, make_member
from core import conflicts
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

FRESH = {"method": "mfa", "type": "totp"}


def _req(rf, user):
    request = rf.post("/")
    request.user = user
    request.session = {"account_authentication_methods": [{**FRESH, "at": time.time()}]}
    return request


def _twin(name="Robin Twin"):
    return services.record_person(display_name=name, email="", actor=SYSTEM)


def _get(pk):
    with system_access("t"):
        return Person.objects.get(pk=pk)


def _account(lot) -> Account:
    with system_access("t"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def _contact(person, lot, kind):
    services.add_account_contact(
        _account(lot), person=person, kind=kind, start_date=days_ago(20), actor=SYSTEM
    )


def _former_co_owner(person, lot):
    """On the board member's deed account once, not today (the household)."""
    with system_access("t"):
        own = Ownership.objects.filter(lot=lot).first()
        Ownership.objects.create(
            person=person,
            lot=lot,
            account_id=own.account_id,
            ownership_type=own.ownership_type,
            start_date=days_ago(250),
            end_date=days_ago(100),
        )


@pytest.fixture
def h():
    lot = LotFactory()
    return {
        "lot": lot,
        "mine": make_member(board=True, lots=[lot]),
        "board": make_member(board=True),
        "board2": make_member(board=True),
    }


TIES = ["owner", "authorized", "view_only", "tenant", "household"]


def _tie(person, lot, how):
    if how == "owner":
        services.record_ownership(person=person, lot=lot, start_date=days_ago(10), actor=SYSTEM)
    elif how == "household":
        _former_co_owner(person, lot)
    else:
        _contact(person, lot, how)
    return _get(person.pk)


@pytest.mark.parametrize("how", TIES)
@pytest.mark.parametrize("side", ["duplicate", "keeper"])
def test_every_tie_to_the_board_members_home_is_refused(rf, h, how, side):
    tied = _tie(_twin(), h["lot"], how)
    other = _twin(name="Robin Other")
    # A history so the merge goes to a second board member.
    services.record_ownership(person=other, lot=LotFactory(), start_date=days_ago(5), actor=SYSTEM)
    dup, keeper = (tied, _get(other.pk)) if side == "duplicate" else (_get(other.pk), tied)
    mine = h["mine"]
    assert conflicts.shares_a_home(mine, tied)
    assert "share a home" in merges.party_refusal(mine, dup, keeper)
    with pytest.raises(merges.MergeError, match="share a home"):
        merges.propose("merge", dup, keeper, actor=mine, request=_req(rf, mine))
    with pytest.raises(merges.MergeError, match="share a home"):
        merges.merge_now(dup, keeper, actor=mine, request=_req(rf, mine))
    proposal = merges.propose("merge", dup, keeper, actor=h["board"], request=_req(rf, h["board"]))
    assert proposal not in merges.waiting_for(mine)
    with pytest.raises(merges.MergeError, match="share a home"):
        merges.decide(proposal, decision="approve", actor=mine, request=_req(rf, mine))
    assert AuditEvent.objects.filter(
        action="policy.own_matter_refused", metadata__area="person_merge"
    ).exists()


def test_a_contact_on_an_unrelated_home_is_not_a_tie(h):
    lot = LotFactory()
    make_member(lots=[lot])  # the account the contact is on
    stranger = _tie(_twin(), lot, "authorized")
    assert not conflicts.shares_a_home(h["mine"], stranger)
    assert merges.party_refusal(h["mine"], stranger, _twin(name="Robin Other")) == ""


def test_the_board_member_as_a_contact_of_the_persons_home_is_a_tie(h):
    lot = LotFactory()
    owner = _twin()
    services.record_ownership(person=owner, lot=lot, start_date=days_ago(30), actor=SYSTEM)
    with system_access("t"):
        me = Person.objects.get(user=h["board"])
    _contact(me, lot, "view_only")
    assert conflicts.shares_a_home(h["board"], _get(owner.pk))


def test_undo_of_a_merge_that_moved_the_board_members_home_is_refused(rf, h):
    dup = _tie(_twin(), h["lot"], "authorized")
    keeper = _twin(name="Robin Keeper")
    proposal = merges.propose("merge", dup, keeper, actor=h["board"], request=_req(rf, h["board"]))
    merge = merges.decide(
        proposal, decision="approve", actor=h["board2"], request=_req(rf, h["board2"])
    )
    # The keeper's moved membership has ended since: neither record is on
    # the home today, but the merge itself moved that home's account. A
    # board member who is a contact there (not on the deed) is refused.
    with system_access("t"):
        AccountContact.objects.filter(person=keeper).update(end_date=days_ago(0))
    mine = make_member(board=True)
    with system_access("t"):
        _contact(Person.objects.get(user=mine), h["lot"], "authorized")
    assert not conflicts.shares_a_home(mine, _get(keeper.pk))
    assert "moved your own home" in merges.party_refusal(
        mine, _get(dup.pk), _get(keeper.pk), merge=merge
    )
    # The owner on the deed is refused as well (the account was theirs).
    assert merges.party_refusal(h["mine"], _get(dup.pk), _get(keeper.pk), merge=merge)
    with pytest.raises(merges.MergeError):
        merges.start_undo(merge, actor=mine, request=_req(rf, mine))
    undo = merges.propose(
        "unmerge",
        _get(dup.pk),
        _get(keeper.pk),
        actor=h["board"],
        request=_req(rf, h["board"]),
        merge=merge,
    )
    assert undo not in merges.waiting_for(mine)
    with pytest.raises(merges.MergeError):
        merges.decide(undo, decision="approve", actor=mine, request=_req(rf, mine))
