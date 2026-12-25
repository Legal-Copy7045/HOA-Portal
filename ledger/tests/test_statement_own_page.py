"""A mailed statement on its own first page (D-ONE-SHEET, owner 2026-12-23):
the last twelve months of activity, or fewer when that saves a page, with what
came before in the balance brought forward; everything still owed is listed
whatever its age; the amount due and how to pay on page one."""

from __future__ import annotations

import datetime

import pytest
from django.utils import timezone

from community.tests.factories import LotFactory, make_member
from core import pdf
from core.money import format_cents
from core.policy import SYSTEM
from ledger import letters, services

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def _month(back: int) -> datetime.date:
    day = TODAY.replace(day=1)
    for _ in range(back):
        day = (day - datetime.timedelta(days=1)).replace(day=1)
    return day


@pytest.fixture
def home():
    lot = LotFactory(street_address="3 Gamma Way\nAnytown, PA 19380")
    make_member(lots=[lot], since=TODAY - datetime.timedelta(days=1200))
    return lot


def _charge(lot, cents, text, on):
    services.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=cents,
        description=text,
        posted_on=on,
        actor=SYSTEM,
    )


def _paid(lot, cents, on, board):
    services.record_payment(
        lot=lot,
        amount_cents=cents,
        received_on=on,
        method="ach",
        reference=f"{on:%y%m%d}",
        actor=board,
    )


def _statement(lot, layout=pdf.STAMPED):
    with pdf.layout(layout):
        return letters.statement_paragraphs(
            lot, recipient=("Casey Morgan", "3 Gamma Way\nAnytown, PA 19380"), mailed=True
        )


def _text(paragraphs) -> str:
    return "\n".join(x for _style, x in paragraphs if isinstance(x, str))


def test_older_activity_is_in_the_balance_brought_forward(home):
    board = make_member(board=True)
    _charge(home, 7700, "Old assessment", _month(20))
    _paid(home, 5700, _month(19), board)
    _charge(home, 6500, "This month's assessment", _month(0))
    paragraphs, balance = _statement(home)
    text = _text(paragraphs)
    assert balance == 8500 and f"Amount due: {format_cents(8500)}" in text
    assert "This shows activity since" in text
    [forward] = [x for x in text.splitlines() if "Balance brought forward" in x]
    assert forward.rstrip().endswith(format_cents(2000))
    # Still owed from before the twelve months: listed all the same.
    made_of = text.split("Account activity")[0]
    assert "Old assessment" in made_of
    # The activity ends at the amount due.
    last = [x for x in text.splitlines() if "This month's assessment" in x][-1]
    assert last.rstrip().endswith(format_cents(8500))


def test_a_short_history_is_shown_whole(home):
    _charge(home, 6500, "This month's assessment", _month(0))
    text = _text(_statement(home)[0])
    assert "This shows activity since" not in text


def test_the_other_copies_keep_the_whole_history(home):
    board = make_member(board=True)
    _charge(home, 7700, "Old assessment", _month(20))
    _paid(home, 5700, _month(19), board)
    _charge(home, 6500, "This month's assessment", _month(0))
    for layout in (pdf.PLAIN, pdf.WINDOW):
        text = _text(_statement(home, layout)[0])
        assert "This shows activity since" not in text


def test_fewer_months_only_when_that_saves_a_page_and_never_under_six(home):
    board = make_member(board=True)
    for back in range(15, -1, -1):
        day = _month(back)
        _charge(home, 6500, f"Monthly assessment - {day:%B %Y}", day)
        if back:
            _paid(home, 6500, day + datetime.timedelta(days=5), board)
    paragraphs, _balance = _statement(home)
    text = _text(paragraphs)
    assert pdf.part_pages(("flow", paragraphs, letters.STATEMENT_MARGIN)) == 1
    shown = [b for b in range(16) if f"{_month(b):%B %Y}" in text.split("Account activity")[1]]
    assert set(range(6)) <= set(shown) and 15 not in shown
