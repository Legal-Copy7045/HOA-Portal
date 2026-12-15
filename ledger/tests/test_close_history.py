"""Close the history in one go (D-HISTORY-CLOSE, owner 2026-12-15).

History runs from January 2025 to January 2026; the books start where it
ends after "Start the books where the history ends". One board member asks
to close every month and year of the history and a different one confirms:
each month and FY2025 become ``PeriodClose`` rows with how=past, nothing
can be posted into them, a later historic import cannot change their
figures and the books' start is fixed. Fictional data only."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa
from core.policy import SYSTEM
from ledger.books import close_history, funds, opening, periods, start_history
from ledger.books.funds import BooksError
from ledger.books.models import (
    CloseHow,
    Fund,
    HistoryCloseDecision,
    PeriodClose,
    PeriodKind,
)
from ledger.historic import services as historic
from ledger.models import BankConnection
from ledger.tests import historic_helpers as h

pytestmark = pytest.mark.django_db

MONTHS = (*(f"2025-{m:02d}" for m in range(1, 13)), "2026-01")
JAN = datetime.date(2026, 1, 1)


@pytest.fixture(autouse=True)
def _two_people(monkeypatch):
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "books.start_history")


def fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def _account(name, fund, board, primary=False):
    conn = BankConnection.objects.create(provider="file", display_name=name, created_by=board)
    funds.save_account(
        conn, fund=fund, is_primary=primary, opening_balance_cents=None, actor=SYSTEM
    )
    return conn


@pytest.fixture
def w():
    from operations.models import ExpenseCategory

    ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Lawn care"})
    funds.ensure_default_categories()
    board = make_member(board=True)
    op = _account("Operating", Fund.OPERATING, board, primary=True)
    rs = _account("Reserve", Fund.RESERVE, board)
    start = datetime.date(2026, 3, 31)
    opening.record(op, as_of=start, balance_cents=100, actor=SYSTEM, evidence_required=False)
    opening.record(rs, as_of=start, balance_cents=100, actor=SYSTEM, evidence_required=False)
    return SimpleNamespace(
        board=board,
        board2=make_member(board=True),
        manager=make_member(roles=[Role.MANAGER]),
        owner=make_member(lots=[LotFactory()]),
    )


def _history(w, lawn="1000.00"):
    return h.import_package(h.quarter(MONTHS, lawn=lawn), "2025-01", "2026-01", w.board)


def _start(w):
    req = start_history.ask(
        expect=start_history.plan().key(), actor=w.board, request=fresh(w.board)
    )
    start_history.confirm(req, actor=w.board2, request=fresh(w.board2))


def _ask(w, actor=None, through=None):
    actor = actor or w.board
    plan = close_history.plan(through)
    return close_history.ask(
        through=plan.through, expect=plan.key(), actor=actor, request=fresh(actor)
    )


def _close(w):
    req = _ask(w)
    return close_history.confirm(req, actor=w.board2, request=fresh(w.board2))


def test_nothing_to_close_without_history(w):
    plan = close_history.plan()
    assert plan.missing and "Historic data" in plan.missing and not plan.offered


def test_the_books_must_start_where_the_history_ends_first(w):
    _history(w)
    plan = close_history.plan()
    assert plan.start_first and "Start the books" in plan.refusal
    with pytest.raises(BooksError, match="Start the books"):
        _ask(w)
    _start(w)
    plan = close_history.plan()
    assert plan.can_ask and not plan.refusal


def test_plan_lists_every_month_and_ended_year_through_the_last_history_month(w):
    _history(w)
    _start(w)
    plan = close_history.plan()
    assert plan.through == JAN and plan.history_last == JAN
    assert plan.months == list(MONTHS)
    assert plan.years == ["FY2025"]  # FY2026 has not ended by January 2026


def test_two_board_members_close_it_all_at_once(w):
    _history(w)
    _start(w)
    decision = _close(w)
    assert decision.approved and decision.how == "agreed"
    assert (decision.closed_months, decision.closed_years) == (13, 1)
    closes = PeriodClose.objects.filter(how=CloseHow.PAST)
    assert sorted(c.period for c in closes) == [*MONTHS, "FY2025"]
    assert all(c.summary["history_close_request"] == decision.request_id for c in closes)
    assert periods.is_closed(datetime.date(2025, 12, 15))
    assert periods.is_closed_period("FY2025", PeriodKind.YEAR)
    assert not periods.is_closed(datetime.date(2026, 2, 1))
    event = AuditEvent.objects.get(action="books.history_closed")
    assert event.metadata["months"] == 13 and event.metadata["years"] == 1
    assert AuditEvent.objects.filter(action="books.period_closed").count() == 14
    # The year keeps the basis in force (D138), like an ordinary year close.
    assert PeriodClose.objects.get(period="FY2025").summary["basis"] == "accrual"
    assert AuditEvent.objects.filter(action="books.history_close_requested").count() == 1
    # Nothing left to close; the page says so.
    assert "already closed" in close_history.plan().refusal


def test_the_asker_never_confirms_and_only_the_board_asks(w):
    _history(w)
    _start(w)
    for who in (w.manager, w.owner):
        with pytest.raises(Exception, match=r"books\.close"):
            _ask(w, actor=who)
    req = _ask(w)
    with pytest.raises(BooksError, match="Another board member"):
        close_history.confirm(req, actor=w.board, request=fresh(w.board))
    with pytest.raises(BooksError, match="already waiting"):
        _ask(w, actor=w.board2)
    assert not PeriodClose.objects.exists()


def test_decline_needs_a_reason_and_the_asker_withdraws(w):
    _history(w)
    _start(w)
    req = _ask(w)
    with pytest.raises(BooksError, match="Say why"):
        close_history.decline(req, actor=w.board2)
    close_history.decline(req, actor=w.board)  # withdrawn, no reason needed
    assert not HistoryCloseDecision.objects.get(request=req).approved
    assert not PeriodClose.objects.exists()
    assert close_history.pending() is None


def test_a_change_before_confirmation_stops_it(w):
    _history(w)
    _start(w)
    req = _ask(w)
    PeriodClose.objects.create(
        kind="month",
        period="2025-01",
        starts_on=datetime.date(2025, 1, 1),
        ends_on=datetime.date(2025, 1, 31),
        how=CloseHow.MANUAL,
        summary={},
    )
    with pytest.raises(BooksError, match="changed"):
        close_history.confirm(req, actor=w.board2, request=fresh(w.board2))


def test_closed_history_is_reference_only(w):
    _history(w)
    _start(w)
    _close(w)
    with pytest.raises(periods.PeriodError, match="closed month"):
        periods.refuse_closed(datetime.date(2025, 12, 10))
    # A later package changing a closed month's figure is refused.
    record = h.upload(h.quarter(MONTHS, lawn="1200.00"), "2025-01", "2026-01", w.board)
    h.map_all(record, w.board)
    view = historic.preview(record)
    assert view.closed == list(MONTHS) and not view.can_commit
    with pytest.raises(historic.HistoricError, match="closed periods"):
        historic.commit(record, expect=view.fingerprint(), actor=w.board)
    # The same figures again import as skipped rows.
    same = h.upload(h.quarter(MONTHS), "2025-01", "2026-01", w.board)
    assert historic.preview(same).closed == []
    # The books' start no longer moves.
    assert "closed" in start_history.plan().refusal


def test_a_correction_in_a_closed_month_is_not_accepted(w):
    _history(w)
    _start(w)
    h.import_package(h.quarter(MONTHS, lawn="1200.00"), "2025-01", "2026-01", w.board)
    correction = historic.pending_corrections().first()
    assert correction is not None
    _close(w)
    with pytest.raises(historic.HistoricError, match="closed periods"):
        historic.decide(correction, accept=True, reason="Report p.3", actor=w.board)
    historic.decide(correction, accept=False, reason="", actor=w.board)


def test_the_portals_own_months_never_close_here(w):
    """0.112 review: only history before the books start; the portal's own
    months close on Month and year close with their checks."""
    _history(w)
    _start(w)
    plan = close_history.plan()
    assert max(plan.choices) == JAN  # the books start in February 2026
    with pytest.raises(BooksError, match="before the portal's books start"):
        close_history.plan(datetime.date(2026, 2, 1))


def test_a_year_the_history_starts_part_way_through_stays_open(w):
    h.import_package(h.quarter(("2024-11", "2024-12", "2025-01")), "2024-11", "2025-01", w.board)
    plan = close_history.plan()
    assert plan.months == ["2024-11", "2024-12", "2025-01"] and plan.years == []


def test_step_two_must_be_done_not_just_refused(w):
    """0.112 review: a history close fixes the start for good, so a start
    that is still to do (refused or missing) refuses it too."""
    from ledger.books.models import BankAccountSetup

    _history(w)
    BankAccountSetup.objects.all().delete()  # no account in the books: step 2 can't run
    plan = close_history.plan()
    assert plan.start_first and "Start the books" in plan.refusal


def test_a_fresh_check_is_asked(w):
    from types import SimpleNamespace as NS

    _history(w)
    _start(w)
    plan = close_history.plan()
    with pytest.raises(BooksError, match="fresh check"):
        close_history.ask(
            through=plan.through,
            expect=plan.key(),
            actor=w.board,
            request=NS(user=w.board, session={}, META={}, path="/"),
        )


def test_history_closes_are_not_the_portals_own(w):
    """Figures, owner pages and letters read the portal's own closes; the
    history close still fixes the books' start and opening balances."""
    from ledger.books import opening as opening_mod

    _history(w)
    _start(w)
    _close(w)
    assert periods.last_closed_month() is None and periods.own_closes() == {}
    assert opening_mod.books_start_lock_reason()


def test_my_items_and_the_board_mail(w, mailoutbox, django_capture_on_commit_callbacks):
    _history(w)
    _start(w)
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _ask(w)
    assert close_history.board_items(w.board) == []
    items = close_history.board_items(w.board2)
    assert len(items) == 1 and "closing the history" in items[0].title.lower()
    assert any("second board member" in m.subject for m in mailoutbox)


def test_page_for_board_manager_and_owner(w, client):
    _history(w)
    _start(w)
    url = reverse("books_close_history")
    client.force_login(w.manager)
    page = client.get(url)
    assert page.status_code == 200 and b"Close the history" in page.content
    assert b"close-history-ask" not in page.content
    assert client.post(url, {"action": "ask"}).status_code == 403
    client.force_login(w.owner)
    assert client.get(url).status_code in (403, 404)
    client.force_login(w.board)
    page = client.get(url)
    assert b"close-history-ask" in page.content and b"FY2025" in page.content
    # The close page links to it.
    assert b"history-close-card" in client.get(reverse("books_close")).content
