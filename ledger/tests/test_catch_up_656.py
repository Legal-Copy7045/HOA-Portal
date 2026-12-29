"""A transfer to the reserve that covers more than one month pays them all
(#656, found by the practice first year). Fictional data only."""
# ruff: noqa: F811 (other files' own fixtures are imported)

from __future__ import annotations

import datetime

import pytest
import time_machine

from ledger import reserve_due
from ledger.bankfeeds import services as bank
from ledger.bankfeeds.base import TransactionInfo
from ledger.books import coding
from ledger.books.models import GLCategory
from ledger.models import ReserveDue, ReserveDueKind
from ledger.tests.test_reserve_due import (
    NOV,
    _adopt_through_the_agenda,
    _balances,
    _target,
    books,  # noqa: F401
    contribution,  # noqa: F401
    w,  # noqa: F401
)

pytestmark = pytest.mark.django_db

OCT = datetime.date(2027, 10, 5)  # January to September recorded: $1,800.00


@pytest.fixture
def move(w, books, contribution):
    """Move money to the reserve on a day and count it, as the daily run does."""

    def run(day, cents, *, op_day=None):
        with time_machine.travel(datetime.datetime.combine(day, datetime.time(16), datetime.UTC)):
            out = []
            for conn, amount, on in (("op", -cents, op_day or day), ("rs", cents, day)):
                bank.store_lines(
                    books[conn],
                    [TransactionInfo(f"csv:{conn}{day}", on, amount, "TO RESERVE")],
                    source="csv",
                    actor=w["board"][0],
                )
                (line,) = coding.unhandled_lines(connection_ids={books[conn].pk})
                out.append(
                    coding.code_line(
                        line, GLCategory.objects.get(key="transfer"), actor=w["board"][0]
                    )
                )
            reserve_due.sync()
        return out

    return run


def _on(day):
    with time_machine.travel(datetime.datetime.combine(day, datetime.time(16), datetime.UTC)):
        return reserve_due.sync()


def _settled(entry=None):
    rows = ReserveDue.objects.filter(kind=ReserveDueKind.SETTLED)
    return [
        (r.posted_on.isoformat(), r.amount_cents)
        for r in (rows.filter(gl_entry=entry) if entry else rows)
    ]


def _due_to(start, end):
    """What the journal says operating owes, from its own lines."""
    return sum(
        (cents if credit == reserve_due.DUE_TO_ACCOUNT else 0)
        for _d, _j, _r, _debit, credit, cents, *_ in reserve_due.journal_items(start, end)
    )


def test_a_transfer_across_two_months_pays_both(move):
    _on(OCT)
    move(datetime.date(2027, 10, 15), 190_000)  # $1,800.00 owed that day
    assert reserve_due.owed(datetime.date(2027, 10, 15)) == 0
    _on(datetime.date(2027, 11, 1))
    assert reserve_due.owed(datetime.date(2027, 11, 1)) == 10_000  # not 20_000
    assert _settled() == [("2027-10-15", 180_000), ("2027-10-31", 10_000)]
    assert _due_to(datetime.date(2027, 1, 1), datetime.date(2027, 11, 1)) == 10_000
    # The next day finds nothing more to count.
    assert _on(datetime.date(2027, 11, 2)) == {"accrued": 0, "settled": 0, "repaid": 0}


def test_a_transfer_bigger_than_two_months_is_never_counted_past_what_it_moved(move):
    _on(OCT)
    move(datetime.date(2027, 10, 15), 225_000)  # owed, October, November and $50.00 more
    for day in ((2027, 11, 1), (2027, 12, 1), (2028, 1, 1)):
        _on(datetime.date(*day))
    assert _settled() == [
        ("2027-10-15", 180_000),
        ("2027-10-31", 20_000),
        ("2027-11-30", 20_000),
        ("2027-12-31", 5_000),
    ]
    assert reserve_due.owed(datetime.date(2028, 1, 1)) == 15_000


def test_undoing_a_transfer_puts_back_every_part_of_it(w, move):
    _on(OCT)
    _op, entry = move(datetime.date(2027, 10, 15), 190_000)
    _on(datetime.date(2027, 11, 1))
    assert len(_settled(entry)) == 2
    with time_machine.travel(datetime.datetime(2027, 11, 3, 16, tzinfo=datetime.UTC)):
        coding.uncode(entry, reason="wrong line", actor=w["board"][0])
        assert reserve_due.owed() == 200_000
        assert _due_to(datetime.date(2027, 1, 1), datetime.date(2027, 11, 3)) == 200_000


def test_a_transfer_before_the_first_month_still_pays_it(move):
    move(datetime.date(2027, 1, 15), 25_000)
    assert _settled() == []
    _on(datetime.date(2027, 2, 1))
    assert _settled() == [("2027-01-15", 20_000)]
    _on(datetime.date(2027, 3, 1))
    assert _settled()[1:] == [("2027-02-28", 5_000)]
    assert reserve_due.owed(datetime.date(2027, 3, 1)) == 15_000


def test_books_that_left_a_part_out_are_put_right_by_the_next_run(move, monkeypatch):
    """Before the fix the unused part was dropped; the first run after it
    counts it in new rows dated the month each part pays for."""
    with monkeypatch.context() as m:
        m.setattr(reserve_due, "_carry", lambda g, today: [])
        for month in (1, 2, 3, 4):
            move(datetime.date(2027, month, 15), 18_000)
            _on(datetime.date(2027, month + 1, 1))
        before = _settled()
    owed = reserve_due.owed(datetime.date(2027, 5, 1))
    moved, recorded = 4 * 18_000, 4 * 20_000
    assert owed > recorded - moved  # the fault
    _on(datetime.date(2027, 5, 1))
    assert reserve_due.owed(datetime.date(2027, 5, 1)) == recorded - moved
    after = _settled()
    assert sum(c for _d, c in after) == moved
    assert all(row in after for row in before)  # nothing that stood was changed


def test_what_a_sweep_moves_beyond_what_is_owed_pays_nothing_later(w, books, contribution):
    from ledger import year_end

    _target(w, 2_000_000, 400_000)
    _on(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        _adopt_through_the_agenda(w, prop)
        for conn, cents in (("op", -1_500_000), ("rs", 1_500_000)):
            bank.store_lines(
                books[conn],
                [TransactionInfo(f"csv:{conn}", datetime.date(2027, 11, 6), cents, "SWEEP")],
                source="csv",
                actor=w["board"][0],
            )
    with time_machine.travel(NOV + datetime.timedelta(days=3), tick=False):
        assert year_end.run()["settled"] == 1
    out = _on(datetime.date(2027, 12, 1))
    assert out == {"accrued": 1, "settled": 0, "repaid": 0}
    assert reserve_due.owed(datetime.date(2027, 12, 1)) == 20_000


def test_a_sweep_with_nothing_owed_pays_no_later_month(w, books, move):
    """Stand-in SIR-4778: all of it was surplus."""
    from ledger import year_end

    _on(datetime.date(2027, 11, 5))
    move(datetime.date(2027, 11, 5), 200_000)
    _target(w, 2_000_000, 400_000)
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        _adopt_through_the_agenda(w, prop)
        cents = -prop.sweep.lines.get(connection=books["op"]).amount_cents
        for conn, amount in (("op", -cents), ("rs", cents)):
            bank.store_lines(
                books[conn],
                [TransactionInfo(f"csv:{conn}", datetime.date(2027, 11, 6), amount, "SWEEP")],
                source="csv",
                actor=w["board"][0],
            )
    with time_machine.travel(NOV + datetime.timedelta(days=3), tick=False):
        out = year_end.run()
        assert out["matched"] == 2 and out["settled"] == 0
    assert _on(datetime.date(2027, 12, 1)) == {"accrued": 1, "settled": 0, "repaid": 0}
    assert reserve_due.owed(datetime.date(2027, 12, 1)) == 20_000


def test_the_sweep_counts_only_what_is_left_after_a_straddling_transfer(w, books, move):
    from ledger import year_end

    _on(OCT)
    move(datetime.date(2027, 10, 15), 190_000)
    _on(datetime.date(2027, 11, 5))
    _target(w, 500_000, 400_000)  # the reserve is at its target: no room
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        assert prop.release_cents == 10_000


def test_a_part_left_out_before_never_pays_a_month_a_later_transfer_paid(move, monkeypatch):
    """That month's date would take what is owed below zero in between."""
    with monkeypatch.context() as m:
        m.setattr(reserve_due, "_carry", lambda g, today: [])
        _on(datetime.date(2027, 2, 1))
        move(datetime.date(2027, 2, 10), 40_000)  # January, and $200.00 more
        _on(datetime.date(2027, 3, 1))
        move(datetime.date(2027, 3, 10), 20_000)  # February
        _on(datetime.date(2027, 4, 1))
    assert reserve_due.owed(datetime.date(2027, 4, 1)) == 20_000
    _on(datetime.date(2027, 4, 2))
    assert reserve_due.owed(datetime.date(2027, 4, 2)) == 0
    assert _settled()[-1] == ("2027-03-31", 20_000)
    for day in range(1, 60):
        end = datetime.date(2027, 2, 1) + datetime.timedelta(days=day)
        assert reserve_due.owed(end) >= 0, end
