"""The 1099 steps for a year whose vendor payments the portal doesn't have (D-1099-BEFORE).
Fictional data only."""

import datetime

import pytest
import time_machine

from community.tests.factories import make_member
from ledger.books import tax
from ledger.models import AccountingSetup

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("start", "asked"),
    [(None, True), (datetime.date(2027, 3, 31), True), (datetime.date(2025, 3, 31), False)],
)
def test_the_board_is_sent_to_the_previous_manager_for_a_year_before_the_portal(start, asked):
    with time_machine.travel(datetime.datetime(2027, 1, 8, 15, tzinfo=datetime.UTC), tick=False):
        board = make_member(board=True)
        setup = AccountingSetup.get()
        setup.opening_cash_on = start
        setup.save()
        (item,) = tax.my_items(board)
        steps = [s["label"] for s in tax.checklist_1099(2026)]
    assert any("outside the portal" in s for s in steps) is asked
    assert ("ask the previous manager" in item.detail) is asked
    assert ("0 vendors on the list" in item.detail) is not asked
