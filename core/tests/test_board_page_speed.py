"""Board pages draw fast (D-SPEED-NAV, owner 2026-12-17): the menu's "waiting
for you" counts on the full demo community.

Every page works out My items (core.my_items.items_for) for its menu counts.
On the oak_creek demo a board member's took about 1,900 database reads and
2.7 s a page (the treasurer's dashboard 2,065 reads; owner pages 0.14 s):

* each invoice waiting for approval worked out the whole year's income
  statement again for its budget line, and an income statement read every
  source of the journal once per month (about 600 reads an invoice);
* the ARC reviewers' logins were read afresh, roles and all, for every open
  request (about 130 reads);
* the dashboard's note of the visit, half-way through drawing it, dropped
  everything the page had remembered (core.request_cache), so the money
  position and the rest were worked out twice.

Now one page's budget and books are shared by every invoice
(``ledger.services.budget_position``'s ``memo``), an income statement reads
the journal once and splits it by month (``ledger.books.journal.
activity_by_month``), the reviewers are read once, and the visit note keeps
what the page remembered (``request_cache.UNREMEMBERED_WRITES``): about 500
reads and 0.7 s (measured on the build machine; scratch measurement, not run
here). Nothing a person sees changes: the same items for every demo persona
(checked item by item before and after on the same seed), and the figures
below are checked against the reading they replace.

The run's demo seed is copied for this module (core/tests/seeded_copy.py) and
rolled back at its end, each test in its own savepoint.
"""

from __future__ import annotations

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import enroll_totp
from core import request_cache
from core.scoping import system_access
from core.tests import clock, seeded_copy

pytestmark = pytest.mark.django_db

BOARD = ("president", "vice_president", "treasurer", "secretary", "director")

# The most reads My items may take for a board member on the demo: measured
# about 500 (president 482, the other officers 500-504) against about 1,900
# before D-SPEED-NAV; the demo's waiting work moves a little with the date the
# seed is made, so the budget leaves room for that, not for a read per item.
# 0.185.0 and catch-up part 40: a few single reads more (601 for one officer).
MY_ITEMS_BUDGET = 620
# The treasurer's dashboard: measured 627 (2,065 before).
DASHBOARD_BUDGET = 760


@pytest.fixture(scope="module")
def _seeded(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock(), seeded_copy.demo_module() as ready:
        from community.tests.test_demo_coverage import _persona_users

        with system_access("board page speed"):
            users = _persona_users()
        for user in users.values():
            enroll_totp(user)
        yield users, ready


@pytest.fixture
def seeded(_seeded):
    users, ready = _seeded
    with clock.at(ready):
        yield users


def _reads(fn):
    """(result, reads) of ``fn()`` inside a page read's memo, as on a page."""
    token = request_cache._store.set({})
    try:
        with CaptureQueriesContext(connection) as q:
            result = fn()
    finally:
        request_cache._store.reset(token)
    return result, len(q.captured_queries)


@pytest.mark.parametrize("key", BOARD)
def test_my_items_for_a_board_member_stays_within_its_read_budget(seeded, key):
    from core import my_items

    items, n = _reads(lambda: my_items.items_for(seeded[key]))
    assert items, f"{key}: the demo puts board work in My items"
    assert n <= MY_ITEMS_BUDGET, (
        f"{key}: My items took {n} reads (budget {MY_ITEMS_BUDGET}): look for a read "
        "per item or per month first (D-SPEED-NAV)"
    )


def test_the_treasurers_dashboard_stays_within_its_read_budget(client, seeded):
    client.force_login(seeded["treasurer"])
    client.get(reverse("home"))  # the first visit's set-up reads
    with CaptureQueriesContext(connection) as q:
        response = client.get(reverse("home"))
    assert response.status_code == 200
    n = len(q.captured_queries)
    assert n <= DASHBOARD_BUDGET, f"the treasurer's dashboard took {n} reads"


def test_the_income_statement_is_worked_out_once_for_every_waiting_invoice(seeded, monkeypatch):
    from core import my_items
    from ledger.books import statements

    calls = []
    real = statements.income_statement
    monkeypatch.setattr(
        statements, "income_statement", lambda *a, **k: calls.append(a) or real(*a, **k)
    )
    with system_access("test"):
        from operations.models import Invoice

        waiting = Invoice.objects.filter(state="pending_approval").count()
    assert waiting > 1, "the demo has several invoices waiting for approval"
    _reads(lambda: my_items.items_for(seeded["treasurer"]))
    assert len(calls) <= 1


def test_shared_budget_reading_gives_each_invoice_the_same_figures(seeded):
    """``budget_view`` with one memo for many invoices (My items) gives the
    figures a fresh reading per invoice gives, the invoice itself left out as
    before (``exclude_invoice_id``, read from the database)."""
    from ledger import services as ledger_services
    from operations import spending
    from operations.models import Invoice

    with system_access("test"):
        invoices = list(Invoice.objects.order_by("pk"))
    assert len({i.state for i in invoices}) > 2, "the demo has invoices in several states"
    memo: dict = {}
    compared = 0
    for inv in invoices:
        fresh = ledger_services.budget_position(
            inv.category_id, inv.invoice_date, exclude_invoice_id=inv.pk
        )
        shared = ledger_services.budget_position(
            inv.category_id, inv.invoice_date, exclude_invoice=inv, memo=memo
        )
        assert shared == fresh, inv.pk
        assert spending.budget_view(inv, memo) == spending.budget_view(inv), inv.pk
        compared += bool(fresh and fresh.get("lines"))
    assert compared, "some demo invoices are coded to a budget line"


def _periods(start, end):
    from ledger.books import statements

    return statements._months(start, end)


@pytest.mark.parametrize("basis", ["accrual", "modified_cash"])
def test_the_journal_split_by_month_is_the_reading_per_month(seeded, basis):
    """``activity_by_month`` (one reading of the journal) is exactly
    ``activity`` read for each month, for every fund and account: whole years
    since the books began, a span starting mid-month and one starting before
    the books."""
    from ledger.books import funds, journal

    first = funds.books_start()
    assert first is not None, "the demo keeps books"
    today = timezone.localdate()
    spans = [
        (datetime.date(year, 1, 1), datetime.date(year, 12, 31))
        for year in range(first.year, today.year + 1)
    ]
    spans += [
        (first - datetime.timedelta(days=45), first + datetime.timedelta(days=75)),
        (today.replace(day=1) - datetime.timedelta(days=50), today),
        (datetime.date(today.year, 1, 17), today),
    ]
    lines_seen = 0
    for start, end in spans:
        periods = _periods(start, end)
        split = journal.activity_by_month(periods, basis)
        each = [journal.activity(s, e, basis) for s, e in periods]
        assert [b.net for b in split] == [b.net for b in each], (start, end)
        assert [b.kinds for b in split] == [b.kinds for b in each], (start, end)
        lines_seen += sum(len(b.net) for b in each)
    assert lines_seen, "the demo's books have activity"


def test_an_income_statement_is_the_same_as_one_built_month_by_month(seeded):
    from ledger.books import journal, statements

    today = timezone.localdate()
    start, end = datetime.date(today.year, 1, 1), datetime.date(today.year, 12, 31)
    for fund in (None, "operating", "reserve"):
        for basis in ("accrual", "modified_cash"):
            stmt = statements.income_statement(start, end, fund, basis)
            months = statements._months(start, end)
            by_hand: dict[str, int] = {}
            for s, e in months:
                b = journal.activity(s, e, basis)
                for account, net in b.by_kind(statements.EXPENSE, fund).items():
                    by_hand[account] = by_hand.get(account, 0) + net
            got = {r["account"]: r["total"] for r in stmt["expense_rows"] if r["total"]}
            assert got == {a: v for a, v in by_hand.items() if v}, (fund, basis)
