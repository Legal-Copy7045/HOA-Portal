"""EXP-002 (0.107 review, built in 0.109): owner eras used to split a sale day
at midnight, so a record made for the seller earlier on the closing day fell
into the buyer's era. The day now splits at the moment the transfer was
recorded: before it the seller's, from it the buyer's. A transfer recorded
days later splits at that later moment (review 2026-12-28 D2); recorded ahead,
the whole sale day is the buyer's."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine

from community import services as community
from community.models import Ownership
from community.tests.factories import LotFactory, make_member
from core import policy
from core.policy import SYSTEM
from core.scoping import owner_era_q, system_access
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


def test_a_transfer_recorded_later_leaves_the_days_until_then_to_the_seller(home):
    """Review 2026-12-28 D2 (D-SALE-RECORDED-LATE): until the sale is recorded
    the seller is the owner on record; the buyer's time begins at that moment."""
    lot, board, seller = home
    _added(lot, board, "Sale day letter (test)", _at(DAY, 9))
    _added(lot, board, "Day after letter (test)", _at(DAY + datetime.timedelta(days=1), 9))
    buyer = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY + datetime.timedelta(days=2), 10))
    _added(lot, board, "Buyer's letter (test)", _at(DAY + datetime.timedelta(days=2), 11))
    assert _seen(buyer, lot) == {"Buyer's letter (test)"}
    assert _seen(seller, lot) == {"Sale day letter (test)", "Day after letter (test)"}
    # Notices keep their own rule for a late recording: by the deed's day.
    by_day = Document.objects.unscoped("test: era").filter(lot=lot)
    with time_machine.travel(_at(DAY + datetime.timedelta(days=3), 12), tick=False):
        late = owner_era_q(policy.roles_for(buyer), late=False)
    assert set(by_day.filter(late).values_list("title", flat=True)) == {
        "Sale day letter (test)",
        "Day after letter (test)",
        "Buyer's letter (test)",
    }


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


def test_after_a_resale_the_former_owner_still_never_sees_their_sellers_morning(home):
    """CodeRabbit scoping F008: B's own seller's morning came back to B once B had sold."""
    lot, board, _seller = home
    _added(lot, board, "First seller's morning letter (test)", _at(DAY, 9))
    middle = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 14))
    _added(lot, board, "Middle owner's afternoon letter (test)", _at(DAY, 16))
    later = DAY + datetime.timedelta(days=2)
    _sale(lot, transfer_date=later, recorded_at=_at(later, 14))
    _added(lot, board, "Last buyer's letter (test)", _at(later, 16))
    assert _seen(middle, lot) == {"Middle owner's afternoon letter (test)"}


def test_a_letter_about_the_morning_of_a_sale_names_the_seller(home):
    """CodeRabbit scoping F003: a notice sent before a same-day transfer was printed again
    with the buyer's name and mailing address, and the seller could download it."""
    lot, _board, seller = home
    buyer = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 14))
    with time_machine.travel(_at(DAY + datetime.timedelta(days=3), 12), tick=False):
        morning = community.lot_letter_recipient(lot, at=_at(DAY, 9))
        evening = community.lot_letter_recipient(lot, at=_at(DAY, 16))
    assert morning[0] == seller.person.display_name
    assert evening[0] == buyer.person.display_name
    # The people it is sent to are the ones it names.
    with time_machine.travel(_at(DAY + datetime.timedelta(days=3), 12), tick=False):
        assert community.letter_owner_ids(lot, _at(DAY, 9)) == [seller.person.pk]
        assert community.letter_owner_ids(lot, _at(DAY, 16)) == [buyer.person.pk]


def test_the_morning_is_the_sellers_also_before_the_buyer_is_recorded(home):
    """Only the seller's end was recorded on the sale day; the buyer came later."""
    lot, _board, seller = home
    with time_machine.travel(_at(DAY, 14), tick=False), system_access("t"):
        row = Ownership.objects.get(lot=lot, person=seller.person)
        row.end_date = DAY
        row.save()
    with time_machine.travel(_at(DAY + datetime.timedelta(days=1), 12), tick=False):
        assert community.letter_owner_ids(lot, _at(DAY, 9)) == [seller.person.pk]
        assert community.letter_owner_ids(lot, _at(DAY, 16)) == []


def test_a_home_resold_the_same_day_never_shows_the_first_sellers_morning(home):
    """0.168.0 EXP-003: the middle owner of one day read the first seller's records."""
    lot, board, _seller = home
    _added(lot, board, "First seller's morning letter (test)", _at(DAY, 9))
    middle = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 10))
    _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 15))
    assert "First seller's morning letter (test)" not in _seen(middle, lot)


def test_a_home_sold_twice_in_one_day_shows_each_owner_their_own_hours(home):
    """#512 (0.168.0 SIR-005/SIR-515): one moment served both sales, so the middle owner saw
    nothing of their own and the last buyer, once sold, the middle owner's hours."""
    lot, board, seller = home
    _added(lot, board, "First seller's (test)", _at(DAY, 9))
    middle = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 10))
    _added(lot, board, "Middle owner's (test)", _at(DAY, 12))
    last = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 15))
    _added(lot, board, "Last buyer's (test)", _at(DAY, 17))
    assert _seen(seller, lot) == {"First seller's (test)"}
    assert _seen(middle, lot) == {"Middle owner's (test)"}
    assert _seen(last, lot) == {"Last buyer's (test)"}
    later = DAY + datetime.timedelta(days=1)
    _sale(lot, transfer_date=later, recorded_at=_at(later, 14))
    assert _seen(last, lot) == {"Last buyer's (test)"}


def test_a_first_owner_who_sells_the_same_day_keeps_that_morning():
    """#522: with no seller before them the whole morning is theirs."""
    with time_machine.travel(_at(DAY, 8), tick=False):
        lot = LotFactory(street_address="62 Sale Day Row")
        board = make_member(board=True)
        first = make_member(lots=[LotFactory(street_address="63 Kept Row")])
    with time_machine.travel(_at(DAY, 11), tick=False), system_access("t"):
        community.record_ownership(
            lot=lot, person=first.person, ownership_type="sole", start_date=DAY, actor=SYSTEM
        )
    _added(lot, board, "Before it was recorded (test)", _at(DAY, 9))
    _added(lot, board, "After it was recorded (test)", _at(DAY, 12))
    _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 15))
    _added(lot, board, "The buyer's (test)", _at(DAY, 17))
    assert _seen(first, lot) == {"Before it was recorded (test)", "After it was recorded (test)"}


def test_a_letter_between_two_sales_of_one_day_names_the_middle_owner(home):
    """0.177.1 SEC-002: it named the last buyer."""
    lot, _board, seller = home
    middle = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 10))
    last = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 15))
    with time_machine.travel(_at(DAY + datetime.timedelta(days=3), 12), tick=False):
        for hour, owner in ((9, seller), (12, middle), (16, last)):
            assert community.letter_owner_ids(lot, _at(DAY, hour)) == [owner.person.pk], hour


def test_a_second_sale_recorded_the_next_day_leaves_the_sale_day_to_the_middle_owner(home):
    """0.177.1 SIR-556."""
    lot, _board, seller = home
    middle = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 10))
    _sale(lot, transfer_date=DAY, recorded_at=_at(DAY + datetime.timedelta(days=1), 9))
    with time_machine.travel(_at(DAY + datetime.timedelta(days=3), 12), tick=False):
        assert community.letter_owner_ids(lot, _at(DAY, 9)) == [seller.person.pk]
        assert community.letter_owner_ids(lot, _at(DAY, 12)) == [middle.person.pk]


def test_a_later_deed_change_that_keeps_the_account_moves_no_hours(home):
    """#597 point 7: adding a co-owner the same afternoon hid what came between the two from
    the household's contact."""
    from community.models import Account, ContactKind

    lot, board, _seller = home
    _added(lot, board, "Seller's (test)", _at(DAY, 9))
    buyer = _sale(lot, transfer_date=DAY, recorded_at=_at(DAY, 14))
    _added(lot, board, "Between (test)", _at(DAY, 16))
    contact, spouse = make_member(), make_member()
    with time_machine.travel(_at(DAY, 18), tick=False), system_access("test: deed"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
        community.add_account_contact(
            account,
            person=contact.person,
            kind=ContactKind.AUTHORIZED,
            start_date=DAY,
            actor=SYSTEM,
        )
        first = Ownership.objects.get(lot=lot, person=buyer.person)
        first.end_date = DAY
        first.save()
        for person in (buyer.person, spouse.person):
            Ownership.objects.create(
                lot=lot, person=person, account=account, ownership_type="joint", start_date=DAY
            )
    assert _seen(contact, lot) == {"Between (test)"}
