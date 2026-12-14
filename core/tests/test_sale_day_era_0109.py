"""EXP-002 (0.107 review, built in 0.109): owner eras used to split a sale day
at midnight, so a record made for the seller earlier on the closing day fell
into the buyer's era. The day now splits at the moment the transfer was
recorded: before it the seller's, from it the buyer's. A transfer recorded on
another day leaves the whole sale day to both sides, as before for the buyer."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine

from community import services as community
from community.tests.factories import LotFactory, make_member
from core import policy
from core.policy import SYSTEM
from core.scoping import owner_era_q
from documents import services
from documents.models import Document
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db
DAY = datetime.date(2026, 11, 18)


def _at(day, hour):
    return datetime.datetime.combine(day, datetime.time(hour), tzinfo=datetime.UTC)


def _added(lot, board, title, when):
    with time_machine.travel(when, tick=False):
        return services.create_document(
            title=title, category="other", visibility="lot", lot=lot, file=pdf(), actor=board
        )


def _sale(lot, *, transfer_date, recorded_at):
    buyer = make_member()
    with (
        time_machine.travel(recorded_at, tick=False),
        mock.patch("community.tasks.notify_board.defer"),
    ):
        community.transfer_lot(
            lot,
            new_owners=[buyer.person],
            transfer_date=transfer_date,
            contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Test"},
            actor=SYSTEM,
        )
    return buyer


def _seen(user, lot):
    with time_machine.travel(_at(DAY + datetime.timedelta(days=3), 12), tick=False):
        roles = policy.roles_for(user)
        rows = Document.objects.unscoped("test: era").filter(lot=lot).filter(owner_era_q(roles))
        return set(rows.values_list("title", flat=True))


@pytest.fixture
def home():
    with time_machine.travel(_at(DAY - datetime.timedelta(days=200), 12), tick=False):
        lot = LotFactory(street_address="60 Sale Day Row")
        board = make_member(board=True)
        # A second home keeps the seller's login an owner after the sale.
        seller = make_member(lots=[lot, LotFactory(street_address="61 Kept Row")])
    return lot, board, seller


def test_a_record_made_on_the_sale_day_before_the_transfer_is_the_sellers(home):
    lot, board, seller = home
    _added(lot, board, "Seller's morning letter (test)", _at(DAY, 9))
    buyer = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 14))
    _added(lot, board, "Buyer's afternoon letter (test)", _at(DAY, 16))
    assert _seen(buyer, lot) == {"Buyer's afternoon letter (test)"}
    assert _seen(seller, lot) == {"Seller's morning letter (test)"}


def test_a_transfer_recorded_later_leaves_the_sale_day_to_both(home):
    lot, board, seller = home
    _added(lot, board, "Sale day letter (test)", _at(DAY, 9))
    buyer = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY + datetime.timedelta(days=2), 10))
    assert "Sale day letter (test)" in _seen(buyer, lot)
    assert "Sale day letter (test)" in _seen(seller, lot)


def test_a_first_owner_with_no_seller_keeps_their_whole_first_day():
    with time_machine.travel(_at(DAY, 8), tick=False):
        lot = LotFactory(street_address="62 New Row")
        board = make_member(board=True)
    _added(lot, board, "Early letter (test)", _at(DAY, 9))
    with time_machine.travel(_at(DAY, 14), tick=False):
        owner = make_member(lots=[lot], since=DAY)
    assert "Early letter (test)" in _seen(owner, lot)


def test_the_buyers_contact_splits_the_sale_day_where_the_buyer_does(home):
    """0.109.0 review EXP-003: a contact added on the sale day sees the
    buyer's part of the day, never the seller's morning."""
    from community.models import Account, ContactKind
    from core.scoping import system_access

    lot, board, _seller = home
    _added(lot, board, "Seller's morning letter (test)", _at(DAY, 9))
    _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 14))
    _added(lot, board, "Buyer's afternoon letter (test)", _at(DAY, 16))
    contact = make_member()
    with system_access("test: account"):
        account = Account.objects.filter(lot=lot, closed_on__isnull=True).get()
    with time_machine.travel(_at(DAY, 15), tick=False):
        community.add_account_contact(
            account,
            person=contact.person,
            kind=ContactKind.AUTHORIZED,
            start_date=DAY,
            actor=SYSTEM,
        )
    assert _seen(contact, lot) == {"Buyer's afternoon letter (test)"}
