"""An approved transfer to the reserve that went another way, and what the sweep may count
(D-YEAR-END-TRANSFER; #825 points 1, 2 and 4; #830 points 36, 37 and B5). Fictional data."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core import my_items
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from ledger import accounting, reserve_due, special_assessments, year_end
from ledger import services as ledger
from ledger.bankfeeds import services as bank
from ledger.bankfeeds.base import TransactionInfo
from ledger.books import allowance, coding, tax
from ledger.books.models import GLCategory, GLEntry
from ledger.models import (
    BankTransaction,
    ExpectedTransferClose,
    ExpectedTransferMatch,
    ReserveSweep,
)
from ledger.tests import test_year_end_resolutions as ye
from operations import vendor_checks as vc
from operations.tests import test_payouts as payouts

pytestmark = pytest.mark.django_db
w, books = ye.w, ye.books
checks = payouts.w
NOV = ye.NOV
SWEPT = 1_500_000


@pytest.fixture
def swept(w, books):
    """The board adopted a transfer of $15,000.00 on November 5."""
    ye._target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        ye._balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        ye._adopt_through_the_agenda(w, prop)
    return ReserveSweep.objects.get()


def _lines(books, account, *rows):
    """Bank lines (day of the year, cents) on ``account``; the stored lines in that order."""
    before = set(BankTransaction.objects.values_list("pk", flat=True))
    bank.store_lines(
        books[account],
        [
            TransactionInfo(f"csv:{account}{day:%m%d}{cents}", day, cents, "ONLINE TRANSFER")
            for day, cents in rows
        ],
        source="csv",
        actor=SYSTEM,
    )
    return list(BankTransaction.objects.exclude(pk__in=before).order_by("posted_on", "pk"))


def _book(w, *lines):
    transfer = GLCategory.objects.get(key="transfer")
    return [coding.code_line(line, transfer, actor=w["board"][0]) for line in lines]


def _day(month, day):
    return datetime.date(2027, month, day)


def _later(days):
    return time_machine.travel(NOV + datetime.timedelta(days=days), tick=False)


def _expected(books, account):
    return next(x for x in year_end.open_expected() if x.connection_id == books[account].pk)


# --- Found by the portal ----------------------------------------------------------------------


@pytest.mark.parametrize("days", [2, 45], ids=["soon", "after-the-month"])
def test_a_transfer_somebody_booked_by_hand_is_the_approved_one(w, books, swept, days):
    when = (NOV + datetime.timedelta(days=days)).date()
    with _later(days + 1):
        _book(w, *_lines(books, "op", (when, -SWEPT)), *_lines(books, "rs", (when, SWEPT)))
        assert year_end.in_transit_to_reserve() == SWEPT
        assert year_end.match_expected_transfers() == 2
        assert year_end.match_expected_transfers() == 0
        assert year_end.in_transit_to_reserve() == 0 and not year_end.open_expected()
    assert GLEntry.objects.count() == 2  # linked, not booked a second time
    assert set(ExpectedTransferMatch.objects.values_list("matched_by", flat=True)) == {None}


def test_another_amount_an_earlier_day_or_an_undone_booking_is_not_taken(w, books, swept):
    with _later(10):
        other, early, undone = _book(
            w,
            *_lines(
                books,
                "op",
                (_day(10, 20), -SWEPT),
                (_day(11, 8), -SWEPT + 100),
                (_day(11, 9), -SWEPT),
            ),
        )
        coding.uncode(undone, reason="Wrong line", actor=w["board"][0])
        # The line whose booking was taken back is free again, so it is coded and matched.
        assert year_end.match_expected_transfers() == 1
    assert {other.pk, early.pk, undone.pk}.isdisjoint(
        ExpectedTransferMatch.objects.values_list("gl_entry_id", flat=True)
    )


# --- Settled by the board ---------------------------------------------------------------------


def test_a_transfer_made_in_parts_arrives_part_by_part(w, books, swept):
    board = w["board"][0]
    with _later(40):
        first, second = _book(
            w, *_lines(books, "rs", (_day(11, 10), 900_000), (_day(12, 10), 600_000))
        )
        assert year_end.match_expected_transfers() == 0  # no single line of that amount
        x = _expected(books, "rs")
        assert [g.pk for g in year_end.booked_transfers(x)] == [first.pk, second.pk]
        assert year_end.choose_lines(x.pk, [str(first.pk)], actor=board) == 1
        assert year_end.in_transit_to_reserve() == 600_000
        # The rest is one line of exactly what is left: the portal finds it.
        assert year_end.match_expected_transfers() == 1
        assert year_end.in_transit_to_reserve() == 0
        with pytest.raises(year_end.YearEndError, match="isn't waiting"):
            year_end.choose_lines(x.pk, [str(second.pk)], actor=board)
    chosen, found = ExpectedTransferMatch.objects.order_by("pk")
    assert (chosen.matched_by, found.matched_by) == (board, None)
    event = AuditEvent.objects.filter(action="year_end.transfer_matched").first()
    assert set(event.metadata) == {"sweep_id", "line_id", "expected_id"}


def test_only_booked_transfers_of_that_account_can_be_chosen(w, books, swept):
    board = w["board"][0]
    with _later(5):
        (op,) = _book(w, *_lines(books, "op", (_day(11, 8), -900_000)))
        x = _expected(books, "rs")
        for wrong in ([], ["x"], [str(op.pk)], ["999999"]):
            with pytest.raises(year_end.YearEndError):
                year_end.choose_lines(x.pk, wrong, actor=board)
    assert not ExpectedTransferMatch.objects.exists()


def test_a_transfer_that_was_not_made_is_on_its_way_no_more(w, books, swept):
    board = w["board"][0]
    with _later(35):
        available, _rows = year_end.operating_available()
        with pytest.raises(year_end.YearEndError, match="Say why"):
            year_end.close_transfer(swept.pk, reason="  ", actor=board)
        assert year_end.close_transfer(swept.pk, reason="The board waits a year", actor=board) == 2
        assert not year_end.open_expected() and year_end.in_transit_to_reserve() == 0
        after, _rows = year_end.operating_available()
        assert after == available + SWEPT
        assert year_end.reserve_now()[0] == 500_000
        with pytest.raises(year_end.YearEndError, match="isn't waiting"):
            year_end.close_transfer(swept.pk, reason="Again", actor=board)
    row = ExpectedTransferClose.objects.first()
    assert row.closed_by == board and row.reason == "The board waits a year"
    event = AuditEvent.objects.filter(action="year_end.transfer_closed").first()
    assert event.actor == board and "The board" not in str(event.metadata)
    row.reason = "Changed"
    with pytest.raises(AppendOnlyError):
        row.save()


def test_a_wrong_line_taken_back_puts_the_transfer_on_its_way_again(w, books, swept):
    """The booking undone, the approved transfer waits again, and the line booked once more
    can be counted once more."""
    board = w["board"][0]
    with _later(6):
        (line,) = _lines(books, "rs", (_day(11, 9), 900_000))
        (wrong,) = _book(w, line)
        x = _expected(books, "rs")
        year_end.choose_lines(x.pk, [str(wrong.pk)], actor=board)
        assert year_end.in_transit_to_reserve() == 600_000
        assert year_end.booked_transfers(x) == []
        coding.uncode(wrong, reason="Another transfer", actor=board)
        assert year_end.in_transit_to_reserve() == SWEPT
        assert year_end.match_expected_transfers() == 0
        (again,) = _book(w, line)
        year_end.choose_lines(x.pk, [str(again.pk)], actor=board)
        assert year_end.in_transit_to_reserve() == 600_000
    assert ExpectedTransferMatch.objects.filter(transaction=line).count() == 2


def test_a_line_a_person_took_back_is_never_booked_again_by_the_portal(w, books, swept):
    with _later(4):
        (line,) = _lines(books, "rs", (_day(11, 8), SWEPT))
        assert year_end.match_expected_transfers() == 1
        coding.uncode(
            GLEntry.objects.get(transaction=line), reason="Another one", actor=w["board"][0]
        )
        assert year_end.match_expected_transfers() == 0


def test_the_portal_never_matches_what_the_board_settled_meanwhile(w, books, swept, monkeypatch):
    board = w["board"][0]
    with _later(2):
        _book(w, *_lines(books, "rs", (_day(11, 6), SWEPT)))
        before = year_end.open_expected()
        year_end.close_transfer(swept.pk, reason="Not made", actor=board)
        reads = iter([before])
        real = year_end.open_expected
        monkeypatch.setattr(
            year_end, "open_expected", lambda *a, **kw: next(reads, None) or real(*a, **kw)
        )
        assert year_end.match_expected_transfers() == 0
    assert not ExpectedTransferMatch.objects.exists()


def test_my_items_asks_nothing_while_the_reserve_page_is_off(w, books, swept):
    from core import features

    with _later(40):
        assert year_end.board_items(w["board"][0])
        features.set_feature("reserves", False, actor=SYSTEM)
        assert not year_end.board_items(w["board"][0])


def test_only_the_board_settles_a_transfer(w, books, swept, client):
    owner, manager = w["owners"][0], make_member(roles=[Role.MANAGER])
    x = _expected(books, "op")
    for who in (owner, manager):
        with pytest.raises(PermissionDenied):
            year_end.choose_lines(x.pk, ["1"], actor=who)
        with pytest.raises(PermissionDenied):
            year_end.close_transfer(swept.pk, reason="No", actor=who)
        client.force_login(who)
        for data in (
            {"action": "transfer_lines", "expected": x.pk, "entry": "1"},
            {"action": "transfer_close", "sweep": swept.pk, "reason": "No"},
        ):
            assert client.post(reverse("reserve_minimum_action"), data).status_code in (403, 404)
        assert not year_end.board_items(who)
    assert not ExpectedTransferClose.objects.exists()


def test_the_board_settles_it_on_the_reserve_page(w, books, swept, client):
    board = w["board"][0]
    with _later(36):
        (part,) = _book(w, *_lines(books, "rs", (_day(11, 20), 1_000_000)))
        client.force_login(board)
        page = client.get(reverse("reserve_plan")).content.decode()
        assert "was made another way, or not made" in page and "$10,000.00 ONLINE TRANSFER" in page
        url = reverse("reserve_minimum_action")
        x = _expected(books, "rs")
        client.post(url, {"action": "transfer_lines", "expected": x.pk, "entry": part.pk})
        assert year_end.in_transit_to_reserve() == 500_000
        assert client.post(url, {"action": "transfer_lines", "expected": "x"}).status_code == 404
        client.post(url, {"action": "transfer_close", "sweep": swept.pk, "reason": "Rest stays"})
        page = client.get(reverse("reserve_plan")).content.decode()
        assert 'data-testid="transfers-waiting"' not in page
    assert not year_end.open_expected()


def test_my_items_asks_once_a_month_has_passed(w, books, swept):
    board = w["board"][0]

    def asked():
        return [i for i in my_items.items_for(board) if "$15,000.00 to the reserve" in i.title]

    with _later(30):
        assert not asked()
    with _later(31):
        (item,) = asked()  # one for the two accounts' lines
        assert item.url.endswith("#transfers-waiting")
        year_end.close_transfer(swept.pk, reason="Not made", actor=board)
        assert not asked()


# --- What homes have not paid is no money to move ---------------------------------------------


def _levy(w, cents_each=100_000):
    with time_machine.travel(datetime.datetime(2027, 10, 1, 15, tzinfo=datetime.UTC), tick=False):
        special_assessments.levy(
            title="Basin repair",
            purpose="Basin",
            total_cents=cents_each * 2,
            due_dates=[_day(10, 1)],
            fund="reserve",
            resolution_ref="R-7",
            actor=w["board"][0],
        )
        special_assessments.post_due()


def test_the_sweep_moves_only_what_homes_paid_of_a_reserve_assessment(w, books):
    ye._target(w, 9_000_000, 400_000)
    _levy(w)
    from community.models import Lot
    from core.scoping import system_access

    with time_machine.travel(NOV, tick=False):
        ye._balances(books, 2_100_000, 500_000)
        owed = reserve_due.owed_in_all()
        assert owed == 200_000 == reserve_due.unpaid_by_homes()
        nobody = year_end.sweep_working(2027)
        assert nobody["held"] == 0
        assert ["Room under the reserve target", 8_500_000] in nobody["working"]
        assert reserve_due.operating_short()[0] == 200_000  # the books still owe it
        with system_access("test"):
            lot = Lot.objects.order_by("pk").first()
        ledger.record_payment(
            lot=lot, amount_cents=100_000, received_on=_day(11, 2), reference="1", actor=SYSTEM
        )
        assert reserve_due.unpaid_by_homes() == 100_000
        one = year_end.sweep_working(2027)
        assert reserve_due.owed_in_all() == owed  # the books' balance is not touched
    assert one["held"] == 100_000
    rows = {r[0]: r[1] for r in one["working"]}
    assert rows[
        "Reserve charges homes have not paid yet: moved by a later transfer, once paid"
    ] == (100_000)


def test_unpaid_installments_are_not_operating_using_the_reserves_money(w, books, monkeypatch):
    _levy(w)
    with time_machine.travel(NOV, tick=False):
        monkeypatch.setattr(year_end, "operating_available", lambda: (0, []))
        assert reserve_due.operating_short() == (200_000, 0)


def test_the_surplus_leaves_out_what_the_board_expects_never_to_get(w, monkeypatch):
    from ledger.books import statements

    monkeypatch.setattr(statements, "owner_receivables", lambda on: 90_000)
    monkeypatch.setattr(allowance, "held", lambda on: 25_000)
    assert year_end.owner_receivables(_day(11, 5)) == 65_000
    monkeypatch.setattr(allowance, "held", lambda on: 95_000)
    assert year_end.owner_receivables(_day(11, 5)) == 0


# --- The 1099 figures -------------------------------------------------------------------------


def test_a_check_voided_the_next_year_counts_in_neither(checks):
    inv = payouts._approved_invoice(checks, amount=240_000)
    year = payouts.TODAY.year
    dec = datetime.datetime(year, 12, 30, 15, tzinfo=datetime.UTC)
    with time_machine.travel(dec, tick=False):
        (check,) = vc.issue(
            [inv.pk], first_number="1042", issued_on=dec.date(), actor=checks["manager"]
        )
        before = accounting.vendor_1099_totals(year)
        assert [r["total_cents"] for r in before] == [240_000]
    january = dec + datetime.timedelta(days=10)
    with time_machine.travel(january, tick=False):
        vc.void_check(check, reason="Lost", actor=checks["board2"])
        assert not accounting.vendor_1099_totals(year)
        assert not accounting.vendor_1099_totals(year + 1)
        inv.refresh_from_db()
        vc.issue([inv.pk], first_number="1051", actor=checks["manager"], issued_on=january.date())
        assert not accounting.vendor_1099_totals(year) and not tax.vendor_1099s(year)
        assert [r["total_cents"] for r in accounting.vendor_1099_totals(year + 1)] == [240_000]


def _no_bill_rows(year):
    return [r for r in tax.checklist_1099(year) if "without an invoice" in r["label"]]


def test_costs_booked_straight_from_the_bank_are_a_line_of_the_1099_checklist(w, books):
    board = w["board"][0]
    with _later(0):
        plow = _lines(books, "op", (_day(1, 5), -70_000), (_day(1, 12), -70_000))
        rest = _lines(
            books, "op", (_day(2, 1), -1_200), (_day(2, 2), -500_000), (_day(2, 3), 9_000)
        )
        assert not _no_bill_rows(2027)
        snow = GLCategory.objects.get(key="utilities")
        first, _second = [coding.code_line(line, snow, actor=board) for line in plow]
        for line, key in zip(rest, ("bank_fees", "transfer", "interest_income"), strict=True):
            coding.code_line(line, GLCategory.objects.get(key=key), actor=board)
        (row,) = _no_bill_rows(2027)
        assert row["done"] is None and "General ledger" in row["detail"]
        assert "2, $1,400.00 in all" in row["label"]
        assert not _no_bill_rows(2026)
        coding.uncode(first, reason="Wrong", actor=board)
        assert "1, $700.00 in all" in _no_bill_rows(2027)[0]["label"]
