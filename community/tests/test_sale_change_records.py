"""Whose records are whose after a sale is moved or called off (D-SALE-CHANGED-ERA).
Fictional data only."""

import datetime

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from arc import services as arc
from arc.models import ArcRequest
from community import sale_change, services
from community.tests.factories import LotFactory, make_member
from ledger import services as ledger
from ledger.models import ResaleRequest

pytestmark = pytest.mark.django_db
EXEMPT = {"method": "exempt", "exemption": "other", "exemption_reason": "test"}
DAY = datetime.timedelta(days=1)
T0 = datetime.datetime(2026, 11, 28, 15, tzinfo=datetime.UTC)


def at(n):
    return time_machine.travel(T0 + n * DAY, tick=True)


def d(n):
    return timezone.localdate(T0 + n * DAY)


@pytest.fixture
def w():
    with at(-5):
        board = make_member(board=True, mfa=True)
        lot = LotFactory(street_address="12 Juniper Court")
        seller = make_member(lots=[lot], mfa=True, since=d(-400))
        buyer = make_member(mfa=True)
    return board, lot, seller, buyer


def sell(w, on):
    board, lot, _s, buyer = w
    return services.transfer_lot(
        lot, new_owners=[buyer.person], transfer_date=d(on), actor=board, contribution=EXEMPT
    )


def change(w, was, to):
    return sale_change.change(w[1], to=None if to is None else d(to), expected=d(was), actor=w[0])


def file(lot, owner, who):
    a = arc.create_request(lot=lot, title=f"{who} pergola", description="plan", actor=owner)
    r = ledger.request_resale(lot=lot, requester_name=f"{who} Agent", actor=owner)
    return a, r


def sees(user, a, r):
    user = type(user).objects.get(pk=user.pk)
    return (
        ArcRequest.objects.for_user(user).filter(pk=a.pk).exists(),
        ResaleRequest.objects.for_user(user).filter(pk=r.pk).exists(),
    )


def test_moved_later_after_it_began(w):
    _board, lot, seller, buyer = w
    with at(0):
        sell(w, 0)
    with at(5):
        a, r = file(lot, buyer, "Buyer")
    with at(12):
        change(w, 0, 10)
        assert sees(seller, a, r) == (False, False)
        assert sees(buyer, a, r) == (True, True)


def test_called_off_after_it_began(w, client):
    _board, lot, seller, buyer = w
    with at(0):
        sell(w, 0)
    with at(5):
        a, r = file(lot, buyer, "Buyer")
    with at(12):
        change(w, 0, None)
        assert sees(buyer, a, r) == (True, True)
        client.force_login(seller)
        assert client.get(reverse("arc_detail", args=[a.pk])).status_code == 404
        assert sees(seller, a, r) == (False, False)


@pytest.mark.parametrize("planned", [20, 8])
def test_moved_to_an_earlier_day_already_past(w, planned):
    _board, lot, seller, buyer = w
    with at(0):
        sell(w, planned)
    with at(5):
        a, r = file(lot, seller, "Seller")
    with at(7):
        change(w, planned, 3)
        assert sees(buyer, a, r) == (False, False)
        assert sees(seller, a, r) == (True, True)


def test_wrong_buyer_called_off_then_right_one_recorded(w):
    board, lot, seller, _buyer = w
    with at(-1):
        right = make_member(mfa=True)
    with at(0):
        sell(w, 0)
    with at(2):
        change(w, 0, None)
    with at(3):
        a, r = file(lot, seller, "Seller")
    with at(6):
        services.transfer_lot(
            lot, new_owners=[right.person], transfer_date=d(0), actor=board, contribution=EXEMPT
        )
        assert sees(right, a, r) == (False, False)
        assert sees(seller, a, r) == (True, True)


def test_a_buyer_whose_late_recorded_sale_is_called_off_reads_the_sellers_days(w):
    """Recorded on day 5 for day 0; what the seller filed on day 3 was theirs."""
    _board, lot, seller, buyer = w
    with at(3):
        a, r = file(lot, seller, "Seller")
    with at(5):
        sell(w, 0)
        assert sees(buyer, a, r) == (False, False)  # while the sale stands
    with at(12):
        change(w, 0, None)
        assert sees(buyer, a, r) == (False, False)


@pytest.mark.parametrize("to", [10, None])
def test_a_notice_sent_to_the_buyer(w, to):
    from compliance import services as compliance
    from compliance.models import Violation

    board, lot, seller, buyer = w
    with at(0):
        sell(w, 0)
    with at(5):
        v = compliance.report(lot=lot, category="parking", description="trailer", actor=board)
        compliance.VIOLATION.apply(v, "send_notice", actor=board)
    with at(12):
        change(w, 0, to)
        got = [
            Violation.objects.for_user(type(u).objects.get(pk=u.pk)).filter(pk=v.pk).exists()
            for u in (seller, buyer)
        ]
        assert got == [False, True]


def test_two_changes_in_a_row_keep_what_each_side_filed(w):
    """Recorded ahead, moved to a day already past, then to a later one: every filing
    stays with whoever was on record when it was made."""
    _board, lot, seller, buyer = w
    with at(0):
        sell(w, 20)
    with at(5):
        first = file(lot, seller, "Seller")
    with at(7):
        change(w, 20, 3)
    with at(8):
        second = file(lot, buyer, "Buyer")
    with at(9):
        change(w, 3, 12)
        third = file(lot, seller, "Seller again")
    with at(14):
        fourth = file(lot, buyer, "Buyer again")
        for filed, theirs in ((first, 1), (second, 0), (third, 1), (fourth, 0)):
            assert sees(seller, *filed) == ((True, True) if theirs else (False, False))
            assert sees(buyer, *filed) == ((False, False) if theirs else (True, True))
    lot.refresh_from_db()
    assert len(lot.record_spans) == 2


def test_messages_and_the_notice_letter_follow_who_was_on_record(w):
    from comms import threads
    from community.services import letter_owner_ids

    _board, lot, seller, buyer = w
    with at(0):
        sell(w, 0)
    with at(12):
        change(w, 0, 10)
        lot.refresh_from_db()
        moment = T0 + 5 * DAY
        users = [type(u).objects.get(pk=u.pk) for u in (seller, buyer)]
        assert [threads.in_owners_era(lot.pk, moment, u) for u in users] == [False, True]
        assert letter_owner_ids(lot, moment) == [buyer.person.pk]


def test_an_open_notice_to_buyers_whose_sale_is_called_off_is_set_aside(w):
    """The home's owners never see a notice sent to somebody else; the daily pass gives it
    back to the board to send again."""
    from compliance import services as compliance
    from compliance.models import Violation
    from core.models import WorkflowEvent

    board, lot, seller, _buyer = w
    with at(0):
        sell(w, 0)
    with at(5):
        v = compliance.report(lot=lot, category="parking", description="trailer", actor=board)
        compliance.VIOLATION.apply(v, "send_notice", actor=board)
    with at(12):
        change(w, 0, 20)
        assert compliance.home_sold() == 1
        v = Violation.objects.unscoped("t").get(pk=v.pk)
        assert v.state == "open"
        note = WorkflowEvent.objects.filter(object_id=str(v.pk), action="home_sold").get().note
        assert note.startswith("The sale recorded for the home was changed on")
        reader = type(seller).objects.get(pk=seller.pk)
        assert not Violation.objects.for_user(reader).filter(pk=v.pk).exists()


def test_a_co_owner_who_left_before_the_sale_never_reads_what_came_after(w):
    """Casey owned the home with the seller and left long before: being on the same
    account doesn't put them on record in the days a changed sale moved."""
    from community.models import Ownership
    from core.policy import SYSTEM

    board, lot, seller, _buyer = w
    with at(-5):
        gone = make_member(mfa=True)
        row = services.record_ownership(
            person=gone.person, lot=lot, start_date=d(-300), actor=SYSTEM
        )
        row = row if isinstance(row, Ownership) else Ownership.objects.unscoped("t").latest("pk")
        account = Ownership.objects.unscoped("t").get(person=seller.person).account_id
        assert row.account_id == account
        services.end_ownership(row, end_date=d(-6), actor=board)
    with at(0):
        sell(w, 20)
    with at(5):
        filed = file(lot, seller, "Seller")
        moment = timezone.now()
    with at(7):
        change(w, 20, 3)
    with at(8):
        assert sees(seller, *filed) == (True, True)
        assert sees(gone, *filed) == (False, False)
        lot.refresh_from_db()
        assert services.letter_owner_ids(lot, moment) == [seller.person.pk]


@pytest.mark.parametrize(("sold", "left"), [(None, 12), (20, 20)])
def test_the_day_the_noticed_owners_left_is_when_they_really_did(w, sold, left):
    """A sale moved while its buyers stay the owners took nobody away."""
    board, lot, _seller, _buyer = w
    with at(0):
        sell(w, 0)
    with at(12):
        change(w, 0, 10 if sold else None)
    with at(20):
        if sold:
            services.transfer_lot(
                lot,
                new_owners=[make_member(mfa=True).person],
                transfer_date=d(sold),
                actor=board,
                contribution=EXEMPT,
            )
    with at(22):
        assert services.owners_all_left(lot.pk, T0 + 5 * DAY) == d(left)


def test_a_co_owners_last_day_is_no_longer_theirs(w):
    from core.policy import SYSTEM

    board, lot, seller, _buyer = w
    with at(-5):
        gone = make_member(mfa=True)
        row = services.record_ownership(
            person=gone.person, lot=lot, start_date=d(-300), actor=SYSTEM
        )
    with at(1):
        services.end_ownership(row, end_date=d(5), actor=board)
        sell(w, 20)
    with at(5):
        filed = file(lot, seller, "Seller")
    with at(7):
        change(w, 20, 5)
    with at(8):
        assert sees(seller, *filed) == (True, True)
        assert sees(gone, *filed) == (False, False)
