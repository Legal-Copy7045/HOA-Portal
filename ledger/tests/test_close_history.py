"""Close the history in one go (D-HISTORY-CLOSE, owner 2026-12-15).

History runs from November 2025 to January 2026; the books start where it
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

MONTHS = ("2025-11", "2025-12", "2026-01")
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
    return h.import_package(h.quarter(MONTHS, lawn=lawn), "2025-11", "2026-01", w.board)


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
    assert plan.months == ["2025-11", "2025-12", "2026-01"]
    assert plan.years == ["FY2025"]  # FY2026 has not ended by January 2026
    assert plan.books_months == [] and plan.exceptions == {}


def test_two_board_members_close_it_all_at_once(w):
    _history(w)
    _start(w)
    decision = _close(w)
    assert decision.approved and decision.how == "agreed"
    assert (decision.closed_months, decision.closed_years) == (3, 1)
    closes = PeriodClose.objects.filter(how=CloseHow.PAST)
    assert sorted(c.period for c in closes) == ["2025-11", "2025-12", "2026-01", "FY2025"]
    assert all(c.summary["history_close_request"] == decision.request_id for c in closes)
    assert periods.is_closed(datetime.date(2025, 12, 15))
    assert periods.is_closed_period("FY2025", PeriodKind.YEAR)
    assert not periods.is_closed(datetime.date(2026, 2, 1))
    event = AuditEvent.objects.get(action="books.history_closed")
    assert event.metadata["months"] == 3 and event.metadata["years"] == 1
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
        period="2025-11",
        starts_on=datetime.date(2025, 11, 1),
        ends_on=datetime.date(2025, 11, 30),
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
    record = h.upload(h.quarter(MONTHS, lawn="1200.00"), "2025-11", "2026-01", w.board)
    h.map_all(record, w.board)
    view = historic.preview(record)
    assert view.closed == ["2025-11", "2025-12", "2026-01"] and not view.can_commit
    with pytest.raises(historic.HistoricError, match="closed periods"):
        historic.commit(record, expect=view.fingerprint(), actor=w.board)
    # The same figures again import as skipped rows.
    same = h.upload(h.quarter(MONTHS), "2025-11", "2026-01", w.board)
    assert historic.preview(same).closed == []
    # The books' start no longer moves.
    assert "closed" in start_history.plan().refusal


def test_a_correction_in_a_closed_month_is_not_accepted(w):
    _history(w)
    _start(w)
    h.import_package(h.quarter(MONTHS, lawn="1200.00"), "2025-11", "2026-01", w.board)
    correction = historic.pending_corrections().first()
    assert correction is not None
    _close(w)
    with pytest.raises(historic.HistoricError, match="closed periods"):
        historic.decide(correction, accept=True, reason="Report p.3", actor=w.board)
    historic.decide(correction, accept=False, reason="", actor=w.board)


def test_months_of_the_portals_books_close_with_their_exceptions_counted(w, monkeypatch):
    """A board may close through a month the portal's books cover; open
    exceptions are counted on the request and each close, never hidden."""
    _history(w)
    _start(w)
    monkeypatch.setattr(close_history, "_exceptions", lambda keys: dict.fromkeys(keys, 2))
    plan = close_history.plan(datetime.date(2026, 2, 1))
    assert plan.books_months == ["2026-02"] and plan.exceptions == {"2026-02": 2}
    req = close_history.ask(
        through=plan.through, expect=plan.key(), actor=w.board, request=fresh(w.board)
    )
    assert req.exceptions == {"2026-02": 2}
    close_history.confirm(req, actor=w.board2, request=fresh(w.board2))
    feb = PeriodClose.objects.get(period="2026-02")
    assert feb.how == CloseHow.PAST and feb.summary["exceptions"] == 2
    assert feb.summary["source"] == "books"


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
