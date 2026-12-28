"""The budget's reserve contribution is due to the reserve and held in
operating until the sweep moves it (0.111.0, D-RESERVE-DUE, owner
2026-12-15: "due to reserve, cash held"; "the target caps it all")."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse

from audit.models import AuditEvent
from ledger import accounting, reserve_due, year_end
from ledger import services as ledger
from ledger.bankfeeds import services as bank
from ledger.bankfeeds.base import TransactionInfo
from ledger.books import coding
from ledger.books.models import GLEntry
from ledger.models import ReserveDue, ReserveDueKind
from ledger.tests import test_year_end_resolutions as ye
from operations.models import ExpenseCategory

pytestmark = pytest.mark.django_db

# The year-end tests' fixtures and helpers.
w, books = ye.w, ye.books
NOV, _adopt_through_the_agenda, _balances, _target = (
    ye.NOV,
    ye._adopt_through_the_agenda,
    ye._balances,
    ye._target,
)


@pytest.fixture
def contribution(w, books):
    """FY2027's adopted budget with $2,400 more income, so its reserve
    contribution (Balance to Zero) is $2,400: $200 a month."""
    from ledger import budget_versions
    from ledger.models import BUDGET_RESTATING, Budget, BudgetLine, LineRole

    budget = Budget.objects.get(fiscal_year=2027)
    token = BUDGET_RESTATING.set(True)
    BudgetLine.objects.filter(budget=budget, name="Assessments").update(
        annual_cents=1_440_000, month_cents=[]
    )
    reserve = budget.lines.filter(role=LineRole.RESERVE_CONTRIBUTION).first()
    if reserve is None:
        BudgetLine.objects.create(
            budget=budget,
            kind="expense",
            name="Reserve contribution",
            role=LineRole.RESERVE_CONTRIBUTION,
            annual_cents=240_000,
        )
    else:
        BudgetLine.objects.filter(pk=reserve.pk).update(annual_cents=240_000, month_cents=[])
    BUDGET_RESTATING.reset(token)
    assert budget_versions.summary(budget)["reserve_total"] == 240_000
    return budget


def _sync(day):
    with time_machine.travel(datetime.datetime.combine(day, datetime.time(15), datetime.UTC)):
        return reserve_due.sync()


def test_each_ended_month_is_recorded_as_due_once(contribution):
    out = _sync(datetime.date(2027, 11, 5))
    assert out["accrued"] == 10  # January to October
    assert _sync(datetime.date(2027, 11, 6))["accrued"] == 0
    rows = ReserveDue.objects.filter(kind=ReserveDueKind.ACCRUED)
    assert {r.amount_cents for r in rows} == {20_000}
    assert rows.first().posted_on == datetime.date(2027, 1, 31)
    assert reserve_due.owed(datetime.date(2027, 11, 5)) == 200_000
    assert AuditEvent.objects.filter(action="reserve_due.recorded").count() == 10


def test_the_journal_balances_with_due_to_and_due_from(contribution):
    _sync(datetime.date(2027, 11, 5))
    lines = accounting.journal_lines(datetime.date(2027, 1, 1), datetime.date(2027, 11, 5))
    due = [x for x in lines if x.journal == reserve_due.JOURNAL]
    assert sum(x.debit for x in due) == sum(x.credit for x in due) == 400_000
    by_account = {}
    for x in due:
        by_account.setdefault((x.account, x.fund), 0)
        by_account[(x.account, x.fund)] += x.debit - x.credit
    assert by_account[(reserve_due.DUE_TO_ACCOUNT, "operating")] == -200_000
    assert by_account[(reserve_due.DUE_FROM_ACCOUNT, "reserve")] == 200_000


def test_the_sweep_shows_the_held_contribution_and_moves_it(w, books, contribution):
    _target(w, 2_000_000, 400_000)
    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        work = year_end.sweep_working(2027)
    assert work["due"] == 200_000 and work["release"] == 0
    assert work["amount"] == 1_500_000 and work["credit"] == 200_000
    assert any("due to the reserve" in r[0] and r[1] == 200_000 for r in work["working"])


def test_the_transfer_reaching_the_reserve_settles_what_is_due(w, books, contribution):
    _target(w, 2_000_000, 400_000)
    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        _adopt_through_the_agenda(w, prop)
        bank.store_lines(
            books["op"],
            [TransactionInfo("csv:o", datetime.date(2027, 11, 6), -1_500_000, "TO RESERVE")],
            source="csv",
            actor=w["board"][0],
        )
        bank.store_lines(
            books["rs"],
            [TransactionInfo("csv:r", datetime.date(2027, 11, 6), 1_500_000, "TRANSFER IN")],
            source="csv",
            actor=w["board"][0],
        )
    day = NOV + datetime.timedelta(days=3)
    with time_machine.travel(day, tick=False):
        on_its_way = year_end.reserve_now()[0]
        out = year_end.run()
        assert out["matched"] == 2 and out["settled"] == 1
        # Matched in a month not closed yet: the money is counted once, as before.
        assert year_end.reserve_now()[0] == on_its_way
        assert reserve_due.owed() == 0
        settled = ReserveDue.objects.get(kind=ReserveDueKind.SETTLED)
        assert settled.amount_cents == 200_000 and settled.gl_entry.amount_cents == 1_500_000
        # Uncoding the transfer puts it back as due.
        line, category = settled.gl_entry.transaction, settled.gl_entry.category
        coding.uncode(settled.gl_entry, reason="wrong line", actor=w["board"][0])
        assert reserve_due.owed() == 200_000
        # Coded again: the undone entry no longer holds the transfer's other side.
        coding.code_line(line, category, actor=w["board"][0])
        reserve_due.settle()
        assert reserve_due.owed() == 0


def test_at_target_the_contribution_is_released_and_credited(w, books, contribution):
    # Owner 2026-12-15: the target caps it all.
    _target(w, 2_000_000, 400_000)
    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_200_000, 2_000_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
        assert (prop.amount_cents, prop.release_cents) == (0, 200_000)
        assert prop.credit_cents == 1_800_000
        assert "re-designates $2,000.00 of the reserve contribution" in year_end.motion(prop)
        _adopt_through_the_agenda(w, prop)
        assert reserve_due.owed() == 0
    released = ReserveDue.objects.get(kind=ReserveDueKind.RELEASED)
    assert released.proposal == prop and released.amount_cents == 200_000


def test_operating_using_the_reserves_money_is_flagged(w, books, contribution):
    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        _balances(books, 50_000, 0)
        owed, short = reserve_due.operating_short()
    assert (owed, short) == (200_000, 150_000)


def test_the_month_close_checks_the_due_not_a_monthly_transfer(w, books, contribution):
    from ledger.books import close

    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        check = close._reserve_check(datetime.date(2027, 10, 1), datetime.date(2027, 10, 31))
        assert check.items and "not recorded as due yet" in check.items[0].title
        reserve_due.sync()
        check = close._reserve_check(datetime.date(2027, 10, 1), datetime.date(2027, 10, 31))
    assert not check.items and not check.skipped


def test_the_reserve_page_shows_the_held_contribution(client, w, books, contribution):
    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        client.force_login(w["board"][0])
        page = client.get(reverse("reserve_plan")).content.decode()
    assert 'data-testid="reserve-due"' in page
    assert "Due to the reserve now, held in the operating account" in page
    assert "Restate the sweep" in page or "Work out the sweep now" in page


def test_owners_never_see_the_reserve_due(client, w, books, contribution):
    _sync(datetime.date(2027, 11, 5))
    client.force_login(w["owners"][0])
    r = client.get(reverse("reserve_plan"))
    assert r.status_code in (302, 403, 404) or 'data-testid="reserve-due"' not in r.content.decode()


def test_the_base_calendar_puts_the_sweep_on_the_calendar(w):
    from governance import opcal

    with time_machine.travel(datetime.datetime(2027, 1, 10, 15, tzinfo=datetime.UTC)):
        plan = opcal.plan(2027)
    (line,) = [ln for ln in plan.lines if ln.key == "november-sweep"]
    assert line.on == datetime.date(2027, 11, 30) and line.kind == "deadline"
    assert "restate it at any time" in line.note
    assert "October 2027 is closed" in line.note


def test_no_reserve_due_rows_without_the_books(w):
    cat = ExpenseCategory.objects.create(code="5300", name="Snow")
    b = ledger.create_budget(fiscal_year=2027, actor=w["board"][0])
    ledger.add_line(
        b, kind="expense", name="Snow", annual_cents=1000, category=cat, actor=w["board"][0]
    )
    assert _sync(datetime.date(2027, 11, 5)) == {"accrued": 0, "settled": 0, "repaid": 0}
    assert not GLEntry.objects.exists()


def test_a_transfer_that_did_not_leave_operating_pays_nothing(w, books, contribution):
    """Review BUG-001: only money that left the operating account settles."""
    from ledger.books.models import GLCategory

    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        bank.store_lines(
            books["rs"],
            [TransactionInfo("csv:z", datetime.date(2027, 11, 5), 100_000, "FROM CD")],
            source="csv",
            actor=w["board"][0],
        )
        (line,) = coding.unhandled_lines(connection_ids={books["rs"].pk})
        coding.code_line(line, GLCategory.objects.get(key="transfer"), actor=w["board"][0])
        assert reserve_due.settle() == 0
        assert reserve_due.owed() == 200_000


def test_what_is_due_moves_before_the_operating_minimum(w, books, contribution):
    """Review BUG-002: the reserve's money is never kept back to hold
    operating's minimum."""
    _target(w, 2_000_000, 400_000)
    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        _balances(books, 500_000, 500_000)  # $1,000 above the minimum, $2,000 due
        work = year_end.sweep_working(2027)
    assert work["amount"] == 200_000 and work["credit"] == 0
    assert ["Operating's own fund balance (less what is due to the reserve)", 300_000] in work[
        "working"
    ]


def test_the_sweep_working_reads_as_a_table_on_the_agenda(w, books, contribution):
    from core.templatetags.portal import figures

    _target(w, 2_000_000, 400_000)
    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        _balances(books, 2_100_000, 500_000)
        prop = year_end.propose_sweep(2027, actor=w["board"][0])
    html = str(figures(year_end.working_text(prop)))
    assert 'data-testid="figures"' in html and '<td class="num">$15,000.00</td>' in html
    assert "<table" not in str(figures("Plain words.\nMore words."))


def test_the_year_reads_start_plus_recorded_less_paid(w, books, contribution):
    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        d = reserve_due.year_to_date(2027)
    assert d["earlier"] + d["accrued"] - d["settled"] - d["released"] == d["owed"] == 200_000


def test_a_plain_description_renders_as_paragraphs_not_tag_text():
    """0.118: a description that isn't figures shows as paragraphs (the
    filter left "<p>" as visible text since 0.111), its own markup escaped."""
    from django.template import engines

    t = engines["django"].from_string("{% load portal %}{{ d|figures }}")
    html = t.render({"d": "Due by January 31.\n\nSee <b>this</b>."})
    assert html.startswith("<p>Due by January 31.</p>")
    assert "&lt;p&gt;" not in html and "&lt;b&gt;this&lt;/b&gt;" in html


def test_one_operating_transfer_pays_once_however_many_runs(w, books, contribution):
    """CodeRabbit sweep: a later run paired the same operating line again."""
    from ledger.books.models import GLCategory

    transfer = GLCategory.objects.get(key="transfer")

    def code(conn, bank_id, cents):
        bank.store_lines(
            books[conn],
            [TransactionInfo(bank_id, datetime.date(2027, 11, 5), cents, "TRANSFER")],
            source="csv",
            actor=w["board"][0],
        )
        (line,) = coding.unhandled_lines(connection_ids={books[conn].pk})
        coding.code_line(line, transfer, actor=w["board"][0])

    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(NOV, tick=False):
        code("op", "csv:o1", -100_000)
        code("rs", "csv:r1", 100_000)
        reserve_due.settle()
        assert reserve_due.owed() == 100_000
        code("rs", "csv:r2", 100_000)  # from another reserve account
        assert reserve_due.settle() == 0 and reserve_due.owed() == 100_000
        code("op", "csv:o2", -100_000)  # a second transfer that did leave operating
        assert reserve_due.settle() == 1 and reserve_due.owed() == 0


def test_a_transfer_is_not_left_out_because_an_earlier_one_could_have_had_its_line(
    w, books, contribution
):
    """#527: the first run paired its transfer with the only operating line
    there was; an earlier-dated one that came later must not leave the next
    transfer without a partner."""
    from ledger.books.models import GLCategory

    transfer = GLCategory.objects.get(key="transfer")

    def code(conn, bank_id, day, cents):
        bank.store_lines(
            books[conn],
            [TransactionInfo(bank_id, datetime.date(2027, 11, day), cents, "TRANSFER")],
            source="csv",
            actor=w["board"][0],
        )
        (line,) = coding.unhandled_lines(connection_ids={books[conn].pk})
        coding.code_line(line, transfer, actor=w["board"][0])

    _sync(datetime.date(2027, 11, 5))
    with time_machine.travel(datetime.datetime(2027, 11, 25, 12, tzinfo=datetime.UTC), tick=False):
        code("op", "csv:o2", 16, -100_000)
        code("rs", "csv:r1", 16, 100_000)
        assert reserve_due.settle() == 1 and reserve_due.owed() == 100_000
        code("op", "csv:o1", 12, -100_000)  # read late: r1 could have left by it too
        code("rs", "csv:r2", 10, 100_000)  # only o1 is near enough
        assert reserve_due.settle() == 1 and reserve_due.owed() == 0
