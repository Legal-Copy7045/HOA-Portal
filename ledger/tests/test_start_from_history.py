"""Start the books where the history ends (owner's decision, 2026-11-29).

The last historic month is October 2026; the books started on November 28
with test opening balances. One board action (fresh second factor) moves the
start to the end of October (the books cover from November 1) and records
each account's opening balance from October's imported closings, as new
records: the old ones stay. Fictional data only."""

from __future__ import annotations

import datetime
import json
import time
from types import SimpleNamespace

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from ledger.bankfeeds import services as bank
from ledger.bankfeeds.base import TransactionInfo
from ledger.books import close, coding, funds, journal, opening, start_history
from ledger.books.funds import BooksError
from ledger.books.models import (
    BooksStartDecision,
    BooksStartFromHistory,
    BooksStartRequest,
    Fund,
    GLCategory,
    OpeningBalance,
    PeriodClose,
)
from ledger.historic import services as historic
from ledger.models import AccountingSetup, BankConnection, BankTransaction
from ledger.tests import historic_helpers as h

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "books.start_history")


MONTHS = ("2026-08", "2026-09", "2026-10")
OLD_START = datetime.date(2026, 11, 28)
OCT31 = datetime.date(2026, 10, 31)
NOV1 = datetime.date(2026, 11, 1)
# h.quarter(): operating closes October at $25,300.00, reserve at $21,500.00.
OP_CLOSE, RS_CLOSE = 2530000, 2150000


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


def stale(user):
    return SimpleNamespace(user=user, session={}, META={}, path="/")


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
    # The books started on November 28 with test values.
    opening.record(op, as_of=OLD_START, balance_cents=560000, actor=SYSTEM, evidence_required=False)
    opening.record(
        rs, as_of=OLD_START, balance_cents=1250000, actor=SYSTEM, evidence_required=False
    )
    return SimpleNamespace(
        board=board,
        board2=make_member(board=True),
        manager=make_member(roles=[Role.MANAGER]),
        auditor=make_member(roles=[Role.AUDITOR]),
        owner=make_member(lots=[LotFactory()]),
        op=op,
        rs=rs,
    )


def _history(w):
    return h.import_package(h.quarter(MONTHS), "2026-08", "2026-10", w.board)


def _ask(w, actor=None, split=None, request=None):
    actor = actor or w.board
    plan = start_history.plan(split)
    return start_history.ask(
        expect=plan.key(), split=split, actor=actor, request=request or fresh(actor)
    )


def _start(w, actor=None, split=None, request=None, confirmer=None):
    """One board member asks, a different one confirms (both fresh)."""
    actor = actor or w.board
    req = _ask(w, actor=actor, split=split, request=request)
    confirmer = confirmer or (w.board2 if actor != w.board2 else w.board)
    return start_history.confirm(req, actor=confirmer, request=fresh(confirmer))


# --- When it is offered and refused ----------------------------------------------------------


def test_refused_without_a_committed_historic_import(w):
    plan = start_history.plan()
    assert plan.missing and "No historic import" in plan.missing and not plan.offered
    # An uploaded but not imported package is not a committed history.
    h.upload(h.quarter(MONTHS), "2026-08", "2026-10", w.board)
    assert start_history.plan().missing
    with pytest.raises(BooksError, match="No historic import"):
        _start(w)


def test_offered_when_the_openings_or_the_start_differ_and_not_once_matching(w):
    _history(w)
    plan = start_history.plan()
    assert plan.offered and plan.can_confirm
    assert plan.last_month == datetime.date(2026, 10, 1) and plan.new_start == OCT31
    assert plan.first_day == NOV1 and plan.old_first_day == datetime.date(2026, 11, 29)
    _start(w)
    assert not start_history.plan().offered


def test_only_the_board_may_start_the_books_from_history(w):
    _history(w)
    for who in (w.owner, w.manager, w.auditor):
        with pytest.raises(Exception, match=r"books\.start_from_history"):
            _start(w, actor=who)
    assert not BooksStartFromHistory.objects.exists()
    _start(w, actor=w.board2)
    assert BooksStartFromHistory.objects.count() == 1


def test_a_fresh_check_is_asked_unless_its_rule_says_otherwise(w):
    """D181 (the inventory's finding: the comment promised it): asking needs
    a fresh check; the approval rule may switch it off."""
    from core import approval_rules

    _history(w)
    with pytest.raises(BooksError, match="fresh check"):
        _ask(w, request=stale(w.board))
    approval_rules._record(
        "books.start_history", approval_rules.FRESH, False, actor=None, how="test"
    )
    _start(w, request=stale(w.board))
    assert funds.books_start() == OCT31


def test_refused_once_a_month_is_closed(w):
    _history(w)
    PeriodClose.objects.create(
        kind="month",
        period="2026-12",
        starts_on=datetime.date(2026, 12, 1),
        ends_on=datetime.date(2026, 12, 31),
        how="board",
        summary={},
    )
    plan = start_history.plan()
    assert plan.offered and "closed" in plan.refusal and "two board members" in plan.refusal
    with pytest.raises(BooksError, match="closed"):
        _start(w)
    assert funds.books_start() == OLD_START


def test_a_later_start_that_would_leave_posted_lines_before_it_is_refused(w):
    # The books start on September 30 here; a bank line on October 15 is in them.
    acc = AccountingSetup.get()
    acc.opening_cash_on = datetime.date(2026, 9, 30)
    acc.save()
    bank.store_lines(
        w.op,
        [TransactionInfo("csv:oct", datetime.date(2026, 10, 15), 4000, "DEPOSIT")],
        source="csv",
        actor=SYSTEM,
    )
    _history(w)
    plan = start_history.plan()
    assert "before the start" in plan.refusal
    with pytest.raises(BooksError, match="before the start"):
        _start(w)


def test_a_change_since_the_page_was_shown_stops_the_confirmation(w):
    _history(w)
    stale_key = start_history.plan().key()
    acc = AccountingSetup.get()
    acc.opening_cash_on = datetime.date(2026, 11, 27)
    acc.save()
    with pytest.raises(BooksError, match="changed since"):
        start_history.ask(expect=stale_key, actor=w.board, request=fresh(w.board))


# --- What it does ----------------------------------------------------------------------------


def test_the_start_moves_to_the_day_after_the_last_month_and_openings_equal_the_closings(w):
    batch = _history(w)
    # The November 29 feed line had locked the openings (D123); this is the way past it.
    bank.store_lines(
        w.op,
        [TransactionInfo("csv:nov", datetime.date(2026, 11, 29), 4000, "DEPOSIT")],
        source="csv",
        actor=SYSTEM,
    )
    assert opening.lock_reason(w.op)
    record = _start(w)
    assert funds.books_start() == OCT31  # balances as at the end of October 31
    assert funds.first_month() == NOV1  # the books cover from November 1
    assert funds.setup_for(w.op.pk).opening_balance_cents == OP_CLOSE
    assert funds.setup_for(w.rs.pk).opening_balance_cents == RS_CLOSE
    assert AccountingSetup.get().opening_cash_cents == OP_CLOSE
    by_fund = dict.fromkeys(funds.FUNDS, 0)
    for s in funds.accounts():
        by_fund[s.fund] += s.opening_balance_cents
    assert by_fund == {"operating": OP_CLOSE, "reserve": RS_CLOSE}
    # The evidence: the batch, the last month and the per-fund closings.
    assert record.batch_id == batch.pk and record.last_month == datetime.date(2026, 10, 1)
    assert record.closings == {"operating": OP_CLOSE, "reserve": RS_CLOSE}
    assert record.old_start == OLD_START and record.new_start == OCT31
    lines = {
        (x.fund, x.debit) for x in journal.opening_lines() if x.account != funds.OPENING_EQUITY
    }
    assert {("operating", OP_CLOSE), ("reserve", RS_CLOSE)} <= lines


def test_old_records_are_kept_and_nothing_is_edited_in_place(w):
    _history(w)
    before = list(OpeningBalance.objects.order_by("id").values_list("id", "as_of", "balance_cents"))
    record = _start(w)
    after = list(OpeningBalance.objects.order_by("id").values_list("id", "as_of", "balance_cents"))
    assert after[: len(before)] == before  # the old figures stay as they were
    new = after[len(before) :]
    assert {(d, c) for _i, d, c in new} == {(OCT31, OP_CLOSE), (OCT31, RS_CLOSE)}
    assert opening.in_force(w.op).balance_cents == OP_CLOSE
    assert [o.balance_cents for o in opening.history(w.rs)] == [RS_CLOSE, 1250000]
    assert {a["old_cents"] for a in record.accounts} == {560000, 1250000}
    assert {a["opening_id"] for a in record.accounts} == {i for i, _d, _c in new}
    record.new_start = NOV1
    with pytest.raises(AppendOnlyError):
        record.save()
    with pytest.raises(AppendOnlyError):
        BooksStartFromHistory.objects.all().delete()


def test_the_database_refuses_changes_to_the_record(w, app_role_connection):
    _history(w)
    record = _start(w)
    with pytest.raises(Exception, match=r"append-only|permission"):
        app_role_connection.execute(
            "UPDATE ledger_booksstartfromhistory SET new_start = %s WHERE id = %s",
            [NOV1, record.pk],
        )


def test_several_accounts_in_a_fund_split_with_the_primary_taking_the_total(w):
    second = _account("Reserve CD", Fund.RESERVE, w.board)
    opening.record(second, as_of=OLD_START, balance_cents=0, actor=SYSTEM, evidence_required=False)
    _history(w)
    plan = start_history.plan()
    reserve = next(f for f in plan.funds if f.fund == Fund.RESERVE)
    assert reserve.split and [a.new for a in reserve.accounts] == [RS_CLOSE, 0]
    # A split that does not add up to the closing is refused.
    with pytest.raises(BooksError, match="add up"):
        _start(w, split={w.rs.pk: 2000000, second.pk: 100000})
    _start(w, split={w.rs.pk: 1500000, second.pk: 650000})
    assert funds.setup_for(w.rs.pk).opening_balance_cents == 1500000
    assert funds.setup_for(second.pk).opening_balance_cents == 650000
    assert funds.setup_for(w.op.pk).opening_balance_cents == OP_CLOSE


def test_audited_with_ids_and_counts_and_the_board_is_told(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    batch = _history(w)
    with django_capture_on_commit_callbacks(execute=True):
        record = _start(w)
    ev = AuditEvent.objects.get(action="books.started_from_history")
    assert ev.metadata["record_id"] == record.pk and ev.metadata["batch_id"] == batch.pk
    assert ev.metadata["last_month"] == "2026-10" and ev.metadata["new_start"] == "2026-10-31"
    assert ev.metadata["accounts"] == 2 and ev.metadata["changed"] == 2
    dumped = json.dumps(ev.metadata)
    assert str(OP_CLOSE) not in dumped and str(RS_CLOSE) not in dumped and "25,300" not in dumped
    sent = [m for m in mailoutbox if "history ends" in m.subject]
    assert sent
    recipients = {r for m in sent for r in m.to + m.bcc}
    assert {w.board.email, w.board2.email} <= recipients
    assert "November 1, 2026" in sent[0].body and "$25,300.00" in sent[0].body


def test_the_go_live_comparison_then_shows_matching(w):
    _history(w)
    upload = historic.HistoricUpload.objects.get()
    view = historic.preview(upload)
    assert view.go_live["ok"] is False and view.go_live["notes"]  # Oct against Nov 28
    _start(w)
    view = historic.preview(upload)
    assert view.go_live["ok"] is True and not view.go_live["notes"]
    assert all(r["difference"] == 0 for r in view.go_live["rows"])
    assert view.go_live["first_day"] == NOV1


def test_the_first_months_reconciliation_works_from_the_new_opening(w):
    _history(w)
    _start(w)
    # November's interest arrives on the reserve statement and is coded.
    bank.store_lines(
        w.rs,
        [TransactionInfo("csv:int", datetime.date(2026, 11, 5), 125, "INTEREST")],
        source="csv",
        actor=SYSTEM,
    )
    line = BankTransaction.objects.get(connection=w.rs)
    coding.code_line(line, GLCategory.objects.get(key="interest_income"), actor=w.board)
    nov20 = datetime.date(2026, 11, 20)
    close.enter_balance(w.rs, as_of=nov20, balance_cents=RS_CLOSE + 125, actor=w.board)
    rec = journal.reconcile_account(funds.setup_for(w.rs.pk), nov20)
    assert rec.book_cents == RS_CLOSE + 125
    assert rec.difference == 0


# --- The pages -------------------------------------------------------------------------------


def test_the_page_by_role_and_the_confirmation_through_it(client, w):
    _history(w)
    url = reverse("books_start_from_history")
    for who in (w.owner, w.manager, w.auditor):
        client.force_login(who)
        assert client.get(url).status_code == 403
    client.force_login(w.board)
    page = client.get(url).content.decode()
    assert 'data-testid="start-history-plan"' in page and "November 1, 2026" in page
    assert "$25,300.00" in page and "$5,600.00" in page  # new and current
    assert "bank feed or a statement import" in page
    key = start_history.plan().key()
    # A fresh check (D181, its approval rule).
    import time

    def check(user):
        client.force_login(user)
        session = client.session
        session["account_authentication_methods"] = [
            {"method": "mfa", "type": "totp", "at": time.time()}
        ]
        session.save()

    check(w.board)
    r = client.post(url, {"action": "ask", "expect": key})
    assert r.status_code == 302 and funds.books_start() == OLD_START  # asked, not done
    req = BooksStartRequest.objects.get()
    page = client.get(url).content.decode()
    assert 'data-testid="start-history-waiting"' in page and "Withdraw" in page
    assert 'data-testid="start-history-confirm"' not in page  # not for the asker
    client.post(url, {"action": "confirm", "request": req.pk})
    assert funds.books_start() == OLD_START
    check(w.board2)
    page = client.get(url).content.decode()
    assert 'data-testid="start-history-confirm"' in page
    r = client.post(url, {"action": "confirm", "request": req.pk})
    assert r.status_code == 302 and funds.books_start() == OCT31
    assert 'data-testid="start-history-matching"' in client.get(url).content.decode()


def _freshen(client):
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def test_the_historic_page_and_bank_accounts_offer_it_to_the_board(client, w):
    _history(w)
    upload = historic.HistoricUpload.objects.get()
    client.force_login(w.board)
    page = client.get(reverse("historic_upload", args=[upload.pk])).content.decode()
    assert 'data-testid="start-history-link"' in page
    assert (
        'data-testid="start-history-offer"'
        in client.get(reverse("books_accounts")).content.decode()
    )
    client.force_login(w.manager)
    page = client.get(reverse("historic_upload", args=[upload.pk])).content.decode()
    assert 'data-testid="start-history-link"' not in page


# --- Two board members (owner, 2026-11-29) ---------------------------------------------------


def test_the_asker_cannot_confirm_their_own_request(w):
    _history(w)
    req = _ask(w)
    assert funds.books_start() == OLD_START and not BooksStartFromHistory.objects.exists()
    with pytest.raises(BooksError, match="Another board member"):
        start_history.confirm(req, actor=w.board, request=fresh(w.board))
    for who in (w.manager, w.auditor, w.owner):
        with pytest.raises(Exception, match=r"books\.start_from_history"):
            start_history.confirm(req, actor=who, request=fresh(who))
    assert funds.books_start() == OLD_START
    with pytest.raises(BooksError, match="already waiting"):
        _ask(w, actor=w.board2)


def test_a_second_board_member_confirms_with_a_fresh_check(w):
    _history(w)
    req = _ask(w)
    with pytest.raises(BooksError, match="fresh check"):
        start_history.confirm(req, actor=w.board2, request=stale(w.board2))
    record = start_history.confirm(req, actor=w.board2, request=fresh(w.board2))
    assert record.request_id == req.pk and record.recorded_by == w.board2
    assert req.requested_by == w.board
    assert BooksStartDecision.objects.get(request=req).approved is True
    assert funds.books_start() == OCT31
    with pytest.raises(BooksError, match="already decided"):
        start_history.confirm(req, actor=w.board2, request=fresh(w.board2))


def test_it_needs_two_people_at_every_security_level(w):
    from core import security_level
    from core.approval_rules import REGISTRY

    assert REGISTRY["books.start_history"].was_always_two
    _history(w)
    for level in security_level.LEVELS:
        security_level.set_initial(level)
        req = _ask(w)
        with pytest.raises(BooksError, match="Another board member"):
            start_history.confirm(req, actor=w.board, request=fresh(w.board))
        start_history.decline(req, actor=w.board, request=fresh(w.board))


def test_in_setup_mode_one_board_member_completes_it_alone_recorded(w):
    from core import setup_mode
    from core.models import SoloApproval

    _history(w)
    setup_mode.start(reason="fresh install")
    # Without a fresh second factor it is refused (its fresh check, D181).
    with pytest.raises(BooksError, match="fresh check"):
        _ask(w, request=stale(w.board))
    req = _ask(w)
    assert funds.books_start() == OCT31 and start_history.completed(req)
    assert SoloApproval.objects.filter(action="books.start_from_history").exists()
    assert setup_mode.approved_alone(req, "books.start_from_history")
    ev = AuditEvent.objects.get(action="books.started_from_history")
    assert ev.metadata["how"] == "alone"
    assert AuditEvent.objects.filter(action="setup_mode.approved_alone").exists()


def test_refusals_are_checked_again_at_confirmation(w):
    _history(w)
    req = _ask(w)
    PeriodClose.objects.create(
        kind="month",
        period="2026-12",
        starts_on=datetime.date(2026, 12, 1),
        ends_on=datetime.date(2026, 12, 31),
        how="board",
        summary={},
    )
    with pytest.raises(BooksError, match="closed"):
        start_history.confirm(req, actor=w.board2, request=fresh(w.board2))
    assert funds.books_start() == OLD_START
    assert not BooksStartDecision.objects.filter(request=req).exists()


def test_a_change_after_asking_stops_the_confirmation(w):
    _history(w)
    req = _ask(w)
    # The books change between asking and confirming (another start date).
    acc = AccountingSetup.get()
    acc.opening_cash_on = datetime.date(2026, 11, 27)
    acc.save()
    with pytest.raises(BooksError, match="changed since this was asked"):
        start_history.confirm(req, actor=w.board2, request=fresh(w.board2))
    assert funds.books_start() == datetime.date(2026, 11, 27)


def test_the_confirmation_uses_the_split_that_was_asked_for(w):
    second = _account("Reserve CD", Fund.RESERVE, w.board)
    opening.record(second, as_of=OLD_START, balance_cents=0, actor=SYSTEM, evidence_required=False)
    _history(w)
    req = _ask(w, split={w.rs.pk: 1500000, second.pk: 650000})
    start_history.confirm(req, actor=w.board2, request=fresh(w.board2))
    assert funds.setup_for(second.pk).opening_balance_cents == 650000


def test_decline_and_withdraw_change_nothing_and_are_audited(w):
    _history(w)
    req = _ask(w)
    with pytest.raises(BooksError, match="Say why"):
        start_history.decline(req, actor=w.board2, request=fresh(w.board2))
    start_history.decline(req, note="Wait for the bank letter", actor=w.board2)
    assert funds.books_start() == OLD_START
    assert BooksStartDecision.objects.get(request=req).approved is False
    req2 = _ask(w)
    start_history.decline(req2, actor=w.board)  # the asker withdraws
    hows = list(
        AuditEvent.objects.filter(action="books.start_from_history_declined")
        .order_by("id")
        .values_list("metadata__how", flat=True)
    )
    assert hows == ["declined", "withdrawn"]
    assert "bank letter" not in json.dumps([e.metadata for e in AuditEvent.objects.all()])


def test_the_audit_trail_names_the_request_and_the_confirmation(w):
    _history(w)
    req = _ask(w)
    asked = AuditEvent.objects.get(action="books.start_from_history_requested")
    assert asked.metadata["request_id"] == req.pk and asked.metadata["alone"] is False
    assert asked.actor == w.board
    start_history.confirm(req, actor=w.board2, request=fresh(w.board2))
    done = AuditEvent.objects.get(action="books.started_from_history")
    assert done.actor == w.board2 and done.metadata["request_id"] == req.pk
    assert done.metadata["how"] == "agreed"
    for ev in (asked, done):
        assert str(OP_CLOSE) not in json.dumps(ev.metadata)


def test_the_request_and_decision_are_append_only(w):
    _history(w)
    req = _ask(w)
    req.new_start = NOV1
    with pytest.raises(AppendOnlyError):
        req.save()
    with pytest.raises(AppendOnlyError):
        BooksStartRequest.objects.all().delete()
    start_history.decline(req, actor=w.board)
    with pytest.raises(AppendOnlyError):
        BooksStartDecision.objects.all().update(approved=True)


def test_my_items_ask_the_other_board_members_to_decide(w):
    from core.my_items import items_for

    _history(w)
    _ask(w)
    titles = [i.title for i in items_for(w.board2)]
    assert any("starting the books where the history ends" in t for t in titles)
    assert not any("starting the books" in t for t in (i.title for i in items_for(w.board)))


def test_the_boards_own_division_that_adds_up_is_kept(w):
    """CodeRabbit sweep: 60/40 across two operating accounts read as a mismatch."""
    second = _account("Operating 2", Fund.OPERATING, w.board)
    _history(w)
    _start(w, split={w.op.pk: OP_CLOSE - 1_000_000, second.pk: 1_000_000})
    plan = start_history.plan()
    assert not plan.offered
    assert {a.setup.connection_id: a.new for a in plan.accounts}[second.pk] == 1_000_000


def test_an_opening_changed_since_the_request_stops_it(w):
    _history(w)
    req = _ask(w)
    opening.record(
        w.op, as_of=OLD_START, balance_cents=570000, actor=SYSTEM, evidence_required=False
    )
    with pytest.raises(BooksError):
        start_history.confirm(req, actor=w.board2, request=fresh(w.board2))
    assert funds.books_start() == OLD_START
