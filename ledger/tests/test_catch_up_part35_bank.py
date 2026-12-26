"""Catch-up 0.179.3 (part 35), bank lines: open points of the CodeRabbit sweep
(#399). A feed stopped while the bank was answering, a match on an item of a
closed month, a request to reverse an import refused or taken back, balances
read during the day, OFX files of several accounts, and the smaller ones.
Fictional data only."""

from __future__ import annotations

import datetime
import time

import pytest
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import LotFactory
from core import background
from core.models import BackgroundRun
from core.policy import SYSTEM
from ledger import allocation, anomalies
from ledger import services as ledger_services
from ledger.bankfeeds import (
    connections,
    feed,
    imports,
    jobs,
    matching,
    ofx,
    reversal,
    services,
    simplefin,
    stripe_fa,
)
from ledger.bankfeeds.base import BalanceInfo, BankFeedError, TransactionInfo
from ledger.bankfeeds.models import (
    FeedConnection,
    ImportBatch,
    ImportReversalDecision,
    ImportStatus,
)
from ledger.books import close, funds
from ledger.books.models import (
    Fund,
    PeriodClose,
    PeriodReopenDecision,
    PeriodReopenRequest,
)
from ledger.models import BankBalance, BankTransaction, LedgerEntry
from ledger.tests import test_import_safety as files
from ledger.tests import test_simplefin as sfin
from ledger.tests.test_import_safety import (
    _commit,
    _csv,
    _deposit_and_matched_line,
    _import,
)
from ledger.tests.test_simplefin import _epoch, _mapped, bridge  # noqa: F401

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)


@pytest.fixture
def w():
    return files.w.__wrapped__()


@pytest.fixture
def fw(settings, bridge):  # noqa: F811
    return sfin.w.__wrapped__(settings, bridge)


def _close_month(month: int):
    first, last = files._month(month)
    return PeriodClose.objects.create(
        kind="month", period=f"2026-{month:02}", starts_on=first, ends_on=last, how="manual"
    )


# --- A feed changed while the bank was answering ---------------------------------------------


def _during_the_answer(monkeypatch, bridge, change):  # noqa: F811
    def transport(*a):
        answer = bridge(*a)
        change()
        return answer

    monkeypatch.setattr(simplefin, "transport", transport)


def test_an_account_whose_feed_was_stopped_meanwhile_gets_no_lines(fw, bridge, monkeypatch):  # noqa: F811
    conn = _mapped(fw)
    _during_the_answer(monkeypatch, bridge, lambda: feed.disconnect(conn, actor=fw["board"]))
    result = feed.sync(actor=fw["board"])
    assert result["new"] == 0 and not BankTransaction.objects.exists()
    assert not BankBalance.objects.exists()
    conn.refresh_from_db()
    assert conn.provider == "file" and conn.feed_id is None and conn.last_synced_at is None


def test_a_refused_key_does_not_mark_an_account_whose_feed_was_stopped(fw, bridge, monkeypatch):  # noqa: F811
    conn = _mapped(fw)
    bridge.status = 403
    _during_the_answer(monkeypatch, bridge, lambda: feed.disconnect(conn, actor=fw["board"]))
    with pytest.raises(BankFeedError):
        feed.sync(actor=fw["board"])
    conn.refresh_from_db()
    assert conn.status == "active" and conn.last_error_status is None


def test_an_account_is_never_linked_to_a_removed_connection(fw):
    feed.refresh_accounts(actor=fw["board"])
    row = feed.simplefin_accounts()[0]
    assert row.feed.removed_at is None  # as the page read it
    FeedConnection.objects.filter(pk=row.feed_id).update(removed_at=timezone.now())
    with pytest.raises(BankFeedError, match="was removed"):
        feed.map_account(row, actor=fw["board"])


def test_a_connection_whose_key_is_on_the_server_is_not_removed(fw):
    first = connections.ensure_first_simplefin()
    with pytest.raises(BankFeedError, match="server's own settings"):
        connections.remove(first, actor=fw["admin"])
    first.refresh_from_db()
    assert first.removed_at is None


def test_the_count_is_of_lines_really_added(w):
    line = TransactionInfo("sfin:1", datetime.date(2026, 3, 2), 100, "DEPOSIT", "")
    assert services.store_lines(w["conn"], [line], source="simplefin", actor=w["board"]) == (1, 0)
    assert services.store_lines(w["conn"], [line], source="simplefin", actor=w["board"]) == (0, 1)


# --- What the bridge is asked for ------------------------------------------------------------


def test_the_first_day_asked_for_includes_a_date_only_posting(fw, bridge):  # noqa: F811
    today = timezone.localdate()
    first = today - 5 * DAY
    midnight = datetime.datetime.combine(first, datetime.time(), tzinfo=datetime.UTC)
    evening = timezone.make_aware(datetime.datetime.combine(first - DAY, datetime.time(22)))
    bridge.accounts[0]["transactions"] = [
        {"id": "D", "posted": int(midnight.timestamp()), "amount": "1.00", "description": "A"},
        {"id": "E", "posted": int(evening.timestamp()), "amount": "2.00", "description": "B"},
    ]
    snap = simplefin.fetch(sfin.ACCESS, start=first, end=today + DAY)
    asked = bridge.calls[-1][1]
    assert f"start-date={int(midnight.timestamp())}" in asked
    # The evening before is answered too, and left out.
    assert [x.posted_on for x in snap.accounts[0].lines] == [first]


def test_the_window_stays_within_what_the_bridge_serves(fw, bridge):  # noqa: F811
    simplefin.fetch(sfin.ACCESS, start=datetime.date(2020, 1, 1))
    query = dict(p.split("=") for p in bridge.calls[-1][1].split("?")[1].split("&"))
    assert int(query["end-date"]) - int(query["start-date"]) <= simplefin.WINDOW_DAYS * 86_400


def test_an_unreadable_address_is_a_bad_token_not_an_error():
    import base64

    with pytest.raises(simplefin.SimpleFINError, match="Setup Token"):
        simplefin.decode_setup_token(base64.b64encode(b"https://[/claim/x").decode())
    with pytest.raises(simplefin.SimpleFINError):
        simplefin.parse_access_url("https://u:p@[/simplefin")


def test_a_list_longer_than_the_pages_read_is_refused_not_cut(monkeypatch):
    path = "/v2/money_management/transactions"
    monkeypatch.setattr(
        stripe_fa, "_get", lambda key, url: {"data": [{}], "next_page_url": f"{path}?page=2"}
    )
    with pytest.raises(stripe_fa.StripeFAError, match="more than the portal reads"):
        stripe_fa._list("rk_" + "test_TESTONLYfictional01", path, {})


# --- Balances read during the day ------------------------------------------------------------


def _sync_balance(w, day, cents, lines=()):
    rows = [TransactionInfo(f"sfin:{n}", d, c, "LINE", "") for n, d, c in lines]
    services.store_lines(w["conn"], rows, source="simplefin", actor=w["board"])
    services.store_balance(w["conn"], BalanceInfo(day, cents), "simplefin")


def test_a_balance_read_during_the_day_is_not_the_closing_balance(w):
    monday = datetime.date(2026, 3, 9)
    _sync_balance(w, monday, 1000)
    assert services.feed_balance(w["conn"], monday - DAY) == 1000
    # Monday afternoon's deposit arrives with Tuesday's sync.
    _sync_balance(w, monday + DAY, 1500, [("a", monday, 500)])
    assert services.feed_balance(w["conn"], monday - DAY) == 1000
    assert services.feed_balance(w["conn"], monday) == 1500
    assert services.feed_balance(w["conn"], monday + DAY) == 1500
    assert anomalies._bank_balances(monday - DAY) == []


def test_a_days_later_line_counts_also_from_a_statement_file(w):
    """The file's line is the one in the books, so the feed's copy never comes."""
    monday = datetime.date(2026, 3, 9)
    _sync_balance(w, monday, 1000)
    line = TransactionInfo("file:1", monday, 500, "DEPOSIT", "")
    services.store_lines(w["conn"], [line], source="csv", actor=w["board"])
    assert services.feed_balance(w["conn"], monday) is None  # part 41: until the next one
    _sync_balance(w, monday + DAY, 1500)
    assert services.feed_balance(w["conn"], monday) == 1500


def test_a_file_imported_again_is_not_added_to_a_balance_that_had_it(w):
    from ledger.bankfeeds.models import BankLineVoid, ImportReversal

    monday = datetime.date(2026, 3, 9)
    csv = b"Date,Description,Amount\n2026-03-09,DEPOSIT,5.00\n"
    _commit(w, _import(w, csv), confirm=True)
    _sync_balance(w, monday, 1000)
    batch = ImportBatch.objects.get(connection=w["conn"])
    reversal.reverse(batch, reason="Wrong columns chosen", actor=w["board"])
    assert ImportReversal.objects.exists() and BankLineVoid.objects.count() == 1
    line = TransactionInfo("file:again", monday, 500, "DEPOSIT", "")
    services.store_lines(w["conn"], [line], source="csv", actor=w["board"])
    assert services.feed_balance(w["conn"], monday) == 1000


def test_a_line_the_balance_already_had_is_not_added_twice(w):
    monday = datetime.date(2026, 3, 9)
    _sync_balance(w, monday, 1000, [("a", monday, 300)])
    assert services.feed_balance(w["conn"], monday) == 1000
    assert services.feed_balance(w["conn"], monday - DAY) == 700


def test_a_statements_closing_balance_stands_as_printed(w):
    monday = datetime.date(2026, 3, 9)
    services.store_balance(w["conn"], BalanceInfo(monday, 1000), "ofx")
    line = TransactionInfo("ofx:1", monday, 500, "LATE", "")
    services.store_lines(w["conn"], [line], source="ofx", actor=w["board"])
    assert services.feed_balance(w["conn"], monday) == 1000


# --- Items of a closed month -----------------------------------------------------------------


def _matched_on_another_account(w):
    """A September 30 deposit matched to an October 2 line of the reserve account."""
    from core.policy import SYSTEM

    second = services.add_file_account(display_name="Reserve", actor=w["board"])
    funds.save_account(
        second, fund=Fund.RESERVE, is_primary=False, opening_balance_cents=0, actor=SYSTEM
    )
    deposit = _deposit_and_matched_line(w, datetime.date(2026, 9, 30))
    csv = b"Date,Description,Amount\n2026-10-02,DEPOSIT D0042,40.00\n"
    imp = _import({**w, "conn": second}, csv)
    _commit(w, imp, confirm=True)
    line = BankTransaction.objects.get(statement_import=imp)
    match = matching.confirm(line, kind="deposit", object_id=deposit.pk, actor=w["board"])
    return match, ImportBatch.objects.get(statement=imp)


def test_a_match_on_an_item_of_a_closed_month_stays(w):
    match, batch = _matched_on_another_account(w)
    _close_month(9)
    with pytest.raises(BankFeedError, match="closed month; the match stays"):
        matching.undo(match, actor=w["board"])
    with pytest.raises(BankFeedError, match="matched item is in a closed month"):
        reversal.reverse(batch, reason="Wrong statement imported", actor=w["board"])
    assert matching.active_matches().filter(pk=match.pk).exists()


def test_the_same_match_can_be_undone_while_the_month_is_open(w):
    match, _batch = _matched_on_another_account(w)
    matching.undo(match, actor=w["board"])
    assert not matching.active_matches().exists()


def test_an_account_not_in_the_books_never_holds_an_item(w, monkeypatch):
    """Its matched items are in the primary account's books either way."""
    match, _batch = _matched_on_another_account(w)
    _close_month(9)
    assert close.undo_moves_closed_item(match)
    primary = funds.primary()
    monkeypatch.setattr(funds, "setup_for", lambda pk: primary if pk == primary.pk else None)
    assert not close.undo_moves_closed_item(match)


def test_every_kind_of_matched_item_has_a_date():
    from ledger.models import CASH_ITEM_KINDS

    for kind, _label in CASH_ITEM_KINDS:
        assert matching.item_date(kind, 0) is None


# --- A reversal request that is refused or taken back ----------------------------------------


def _requested(w, actor="manager"):
    imp = _import(w, _csv((2026, 10)))
    _commit(w, imp)
    batch = ImportBatch.objects.get(statement=imp)
    req = reversal.request_reversal(batch, reason="Looks like the wrong file", actor=w[actor])
    return imp, batch, req


def _held() -> list:
    october = close.evaluate_month("2026-10")
    return next(c for c in october.checks if c.key == "reversals").items


def test_a_refused_request_no_longer_holds_the_month(w):
    _imp, batch, req = _requested(w)
    assert _held()
    with pytest.raises(BankFeedError, match="Say why the import stays"):
        reversal.decide(req, reason="no", actor=w["board"])
    with pytest.raises(Exception, match=r"bank_feed\.reverse_import"):
        reversal.decide(req, reason="It is the right statement", actor=w["owner"])
    decision = reversal.decide(req, reason="It is the right statement", actor=w["board"])
    assert decision.outcome == ImportReversalDecision.REFUSED
    assert not _held() and not reversal.is_reversed(batch)
    with pytest.raises(BankFeedError, match="already decided"):
        reversal.decide(req, reason="It is the right statement", actor=w["board2"])
    # The board may still reverse it later, without that request.
    assert reversal.reverse(batch, reason="Wrong file after all", actor=w["board"]).request is None


def test_the_person_who_asked_may_take_it_back_and_others_may_not(client, w):
    from community.models import Role
    from community.tests.factories import make_member

    imp, _batch, req = _requested(w)
    page = reverse("bank_import_review", args=[imp.pk])
    post = {"action": "decide_reversal", "request": req.pk, "reason": "I read the wrong month"}
    other = make_member(roles=[Role.MANAGER])
    client.force_login(other)
    assert "Take back the request" not in client.get(page).content.decode()
    assert client.post(page, post).status_code == 403
    client.force_login(w["owner"])
    assert client.post(page, post).status_code in (403, 404)
    client.force_login(w["manager"])
    assert "Take back the request" in client.get(page).content.decode()
    client.post(page, post)
    assert req.decision.outcome == ImportReversalDecision.WITHDRAWN
    text = client.get(page).content.decode()
    assert "Withdrawn" in text and "I read the wrong month" in text
    assert "Take back the request" not in text


def test_a_board_member_sees_refuse_on_the_page(client, w):
    imp, _batch, req = _requested(w)
    page = reverse("bank_import_review", args=[imp.pk])
    client.force_login(w["board"])
    assert "Refuse the request" in client.get(page).content.decode()
    client.post(
        page, {"action": "decide_reversal", "request": req.pk, "reason": "The file is right"}
    )
    assert req.decision.outcome == ImportReversalDecision.REFUSED


# --- Statement files -------------------------------------------------------------------------


def _statement(last_four: str, fitid: str, cents: str) -> str:
    return (
        f"<STMTRS><BANKACCTFROM><ACCTID>00{last_four}</BANKACCTFROM><BANKTRANLIST><STMTTRN>"
        f"<TRNTYPE>CREDIT<DTPOSTED>20260302<TRNAMT>{cents}<FITID>{fitid}<NAME>DEPOSIT</STMTTRN>"
        "</BANKTRANLIST></STMTRS>"
    )


def test_two_accounts_of_one_ofx_file_may_use_the_same_bank_id():
    text = "<OFX>" + _statement("0101", "1", "10.00") + _statement("0202", "1", "20.00") + "</OFX>"
    parsed = ofx.parse(text.encode())
    assert [[t.amount_cents for t in a.transactions] for a in parsed.accounts] == [[1000], [2000]]


def test_a_file_of_unmatched_tags_is_read_quickly():
    text = "<OFX>" + "<A>" * 100_000 + "</B>" * 100_000 + _statement("0101", "1", "10.00")
    started = time.monotonic()
    assert len(ofx.parse(text.encode()).accounts) == 1
    assert time.monotonic() - started < 20  # minutes when every tag was looked for


def test_a_reopened_months_lines_are_ticked_again_and_shown_before_importing(w):
    closed = _close_month(10)
    imp = _import(w, _csv((2026, 10)))
    assert not imp.lines.filter(problem="").exists()
    _reopen(w, closed)
    with pytest.raises(BankFeedError, match="was reopened"):
        _commit(w, imp)
    assert imp.lines.filter(problem="", include=True).count() == files.HOMES
    assert _commit(w, imp)["new"] == files.HOMES


def test_a_line_left_out_stays_out_when_the_month_reopens(client, w):
    imp = _import(w, _csv((2026, 10)))
    left_out = imp.lines.first()
    imp.lines.filter(pk=left_out.pk).update(include=False)
    closed = _close_month(10)
    assert imports.recheck_closed_months(imp) == 0
    assert imp.lines.filter(problem=imports.CLOSED_MONTH).count() == files.HOMES - 1
    # One ticked although it looks like a line already here stays ticked.
    twin = imp.lines.filter(include=True).first()
    other = BankTransaction.objects.create(
        connection=w["conn"],
        source="csv",
        bank_id="file:twin",
        posted_on=twin.posted_on,
        amount_cents=twin.amount_cents,
        description="TWIN",
    )
    imp.lines.filter(pk=twin.pk).update(duplicate_of=other)
    _reopen(w, closed)
    client.force_login(w["board"])
    page = client.get(reverse("bank_import_review", args=[imp.pk])).content.decode()
    assert imports.REOPENED not in page  # nothing was ticked for them
    left_out.refresh_from_db()
    assert not left_out.include and imp.lines.filter(include=True).count() == files.HOMES - 1


def test_a_line_unticked_while_its_month_was_closed_stays_out(w):
    imp = _import(w, _csv((2026, 10)))
    closed = _close_month(10)
    imports.recheck_closed_months(imp)
    left_out = imp.lines.first()
    keep = imp.lines.exclude(pk=left_out.pk).values_list("pk", flat=True)
    imports.set_included(imp, keep, actor=w["board"])
    _reopen(w, closed)
    assert imports.recheck_closed_months(imp) == 0
    left_out.refresh_from_db()
    assert not left_out.include
    assert imp.lines.filter(problem="", include=True).count() == files.HOMES - 1


def test_a_line_the_feed_has_word_for_word_is_never_taken_by_another(w):
    """Two lines of one day and amount; the feed brings the second one."""
    day = "2026-10-05"
    csv = f"Date,Description,Amount\n{day},FIRST,5.00\n{day},SECOND,5.00\n".encode()
    closed = _close_month(10)
    imp = _import(w, csv)
    line = TransactionInfo("sfin:1", datetime.date(2026, 10, 5), 500, "SECOND", "")
    services.store_lines(w["conn"], [line], source="simplefin", actor=w["board"])
    _reopen(w, closed)
    assert imports.recheck_closed_months(imp) == 1
    first, second = imp.lines.order_by("row")
    assert first.include and first.duplicate_of is None
    assert not second.include and second.duplicate_kind == "same"


def test_a_page_opened_while_the_import_finishes_shows_it_finished(client, w, monkeypatch):
    imp = _import(w, _csv((2026, 10)))

    def finished(imp):
        type(imp).objects.filter(pk=imp.pk).update(status=ImportStatus.DISCARDED)
        raise BankFeedError("This import is finished and can no longer change.")

    monkeypatch.setattr(imports, "recheck_closed_months", finished)
    client.force_login(w["board"])
    page = client.get(reverse("bank_import_review", args=[imp.pk]), follow=True)
    assert page.status_code == 200 and page.redirect_chain


def _reopen(w, closed):
    req = PeriodReopenRequest.objects.create(
        close=closed, reason="A late statement", requested_by=w["board"]
    )
    PeriodReopenDecision.objects.create(request=req, approved=True, decided_by=w["board2"])


def _balance_rows(*rows):
    class Row:
        def __init__(self, day, amount, balance):
            self.posted_on, self.amount_cents, self.balance_cents = day, amount, balance

    return [Row(*r) for r in rows]


def test_lines_of_one_day_are_ordered_by_their_running_balance():
    day = datetime.date(2026, 3, 2)
    newest_first = _balance_rows((day, 300, 800), (day, 500, 500))
    oldest_first = _balance_rows((day, 500, 500), (day, 300, 800))
    unclear = _balance_rows((day, 500, 500), (day, 300, 900))
    assert imports._oldest_first(newest_first) is False
    assert imports._oldest_first(oldest_first) is True
    assert imports._oldest_first(unclear) is None
    assert imports._oldest_first(_balance_rows((day, 1, 1), (day + DAY, 1, 2))) is True


# --- Smaller ones ----------------------------------------------------------------------------


def test_a_check_number_in_its_own_field_finds_the_owner_check():
    line = BankTransaction(description="CHECK PAID", check_number="1234")
    assert matching._check_number_in(line, "Check #1234 · 1 Example Lane")
    assert not matching._check_number_in(line, "Check #1235 · 1 Example Lane")


def test_a_run_is_found_by_its_whole_key():
    BackgroundRun.objects.create(kind="x", key="x:10")
    assert background.latest("x", "1") is not None  # a prefix
    assert background.find("x", "1") is None
    assert background.find("x", "10") is not None


def _queue(monkeypatch, defer):
    from ledger import tasks

    class Task:
        pass

    Task.defer = staticmethod(defer)
    monkeypatch.setattr(tasks, "bank_feed_run", Task)


def test_a_sync_is_queued_behind_a_waiting_refresh(
    fw, monkeypatch, django_capture_on_commit_callbacks
):
    conn = _mapped(fw)
    source = connections.ensure_first_simplefin()
    asked = []
    _queue(monkeypatch, lambda **kw: asked.append(kw["action"]))
    with django_capture_on_commit_callbacks(execute=True):
        jobs.ask(jobs.REFRESH, actor=fw["board"], source=source)
        jobs.ask(jobs.REFRESH, actor=fw["board"], source=source)  # the same: one job
        jobs.ask(jobs.SYNC, actor=fw["board"], conn=conn)
        jobs.ask(jobs.REFRESH, actor=fw["board"], source=source)  # still waiting
    assert asked == [jobs.REFRESH, jobs.SYNC]
    # The refresh finishes first: the page still waits for the sync.
    assert jobs.run(jobs.REFRESH, fw["board"].pk, source.pk)
    shown = jobs.shown(source)
    assert shown["waiting"] and shown["action"] == jobs.SYNC
    assert jobs.run(jobs.SYNC, fw["board"].pk, source.pk, conn.pk)
    assert not jobs.shown(source)["waiting"]


def test_a_job_that_could_not_be_queued_is_not_shown_as_waiting(
    fw, monkeypatch, django_capture_on_commit_callbacks
):
    _mapped(fw)
    source = connections.ensure_first_simplefin()

    def broken(**_kw):
        raise RuntimeError("queue down")

    _queue(monkeypatch, broken)
    with (
        pytest.raises(RuntimeError, match="queue down"),
        django_capture_on_commit_callbacks(execute=True),
    ):
        jobs.ask(jobs.REFRESH, actor=fw["board"], source=source)
    assert jobs.shown(source) is None


def test_a_charge_posted_while_the_account_is_read_waits_for_the_next_look(w, monkeypatch):
    lot = LotFactory()
    day = datetime.date(2026, 3, 2)
    first = ledger_services.post_charge(
        lot=lot, kind="other_charge", amount_cents=500, posted_on=day, description="A", actor=SYSTEM
    )
    real = allocation.load_book

    def early(lot_id, exclude=None):
        book = real(lot_id, exclude=exclude)
        book.entries.pop(first.pk)
        return book

    monkeypatch.setattr(allocation, "load_book", early)
    assert allocation.charges(lot.pk) == []
    assert allocation.open_before(lot.pk, day + DAY) == 0
    assert LedgerEntry.objects.unscoped("test").filter(lot=lot).exists()


# --- Release review of 0.179.3 -----------------------------------------------------------------


def _day_line(w, bank_id, cents, words):
    line = TransactionInfo(bank_id, datetime.date(2026, 3, 9), cents, words, "")
    services.store_lines(w["conn"], [line], source="csv", actor=w["board"])


def _reversed_file(w, words=b"DEPOSIT"):
    csv = b"Date,Description,Amount\n2026-03-09," + words + b",5.00\n"
    _commit(w, _import(w, csv), confirm=True)
    batch = ImportBatch.objects.filter(connection=w["conn"]).latest("pk")
    return lambda: reversal.reverse(batch, reason="Wrong columns chosen", actor=w["board"])


def test_a_line_put_back_before_the_balance_does_not_hide_a_later_one(w):
    """Reversed and imported again, then the balance, then another equal deposit."""
    _reversed_file(w)()
    _day_line(w, "file:again", 500, "DEPOSIT")
    _sync_balance(w, datetime.date(2026, 3, 9), 1000)
    _day_line(w, "file:other", 500, "DEPOSIT")
    assert (
        services.feed_balance(w["conn"], datetime.date(2026, 3, 9)) is None
    )  # part 41: until the next one
    _sync_balance(w, datetime.date(2026, 3, 9) + DAY, 1500)
    assert services.feed_balance(w["conn"], datetime.date(2026, 3, 9)) == 1500


def test_one_of_two_equal_lines_imported_again_is_not_added(w):
    """Both were in the balance; one is reversed after it and comes in again."""
    undo = _reversed_file(w)
    _day_line(w, "file:twin", 500, "DEPOSIT")
    _sync_balance(w, datetime.date(2026, 3, 9), 1000)
    undo()
    _day_line(w, "file:again", 500, "DEPOSIT")
    assert services.feed_balance(w["conn"], datetime.date(2026, 3, 9)) == 1000


def test_a_twin_that_was_there_all_along_is_not_the_line_put_back(w):
    """One of two equal lines is reversed, then the balance has both, then it
    comes in again."""
    undo = _reversed_file(w)
    _day_line(w, "file:twin", 500, "DEPOSIT")
    undo()
    _sync_balance(w, datetime.date(2026, 3, 9), 1000)
    _day_line(w, "file:again", 500, "DEPOSIT")
    assert services.feed_balance(w["conn"], datetime.date(2026, 3, 9)) == 1000


def test_another_line_of_the_same_amount_counts_after_a_wrong_file(w):
    undo = _reversed_file(w, b"WRONG FILE")
    _sync_balance(w, datetime.date(2026, 3, 9), 1000)
    undo()
    _day_line(w, "file:real", 500, "DUES LOT 12")
    assert (
        services.feed_balance(w["conn"], datetime.date(2026, 3, 9)) is None
    )  # part 41: until the next one
    _sync_balance(w, datetime.date(2026, 3, 9) + DAY, 1500)
    assert services.feed_balance(w["conn"], datetime.date(2026, 3, 9)) == 1500


def test_an_older_answer_never_replaces_a_balance_stored_meanwhile(fw, bridge, monkeypatch):  # noqa: F811
    conn = _mapped(fw)
    feed.sync(actor=fw["board"])
    first = BankBalance.objects.get(connection=conn)
    # The next answer is slow; another sync stores its balance of that day meanwhile.
    newer = BalanceInfo(first.as_of, first.balance_cents + 500)
    _during_the_answer(
        monkeypatch, bridge, lambda: services.store_balance(conn, newer, first.source)
    )
    feed.sync(actor=fw["board"])
    assert BankBalance.objects.filter(connection=conn).count() == 2
    assert BankBalance.objects.latest("pk").balance_cents == newer.balance_cents


def test_a_request_closed_meanwhile_is_never_the_reason_of_a_reversal(w):
    _imp, batch, req = _requested(w)
    reversal.decide(req, reason="It is the right statement", actor=w["manager"])
    with pytest.raises(BankFeedError, match="was just closed"):
        reversal.reverse(batch, reason="Wrong file", actor=w["board"], from_request=req)
    assert not reversal.is_reversed(batch)


def test_reversing_from_a_page_whose_request_was_refused_since_does_nothing(client, w):
    imp, batch, req = _requested(w)
    url = reverse("bank_import_review", args=[imp.pk])
    client.force_login(w["board"])
    assert f'name="request" value="{req.pk}"' in client.get(url).content.decode()
    reversal.decide(req, reason="It is the right statement", actor=w["manager"])
    form = {"action": "reverse", "reason": "The wrong month", "request": req.pk}
    page = client.post(url, form, follow=True).content.decode()
    assert "was just closed" in page and not reversal.is_reversed(batch)
    # Read again, the page has no open request: the board may still reverse.
    client.post(url, {"action": "reverse", "reason": "The wrong month"})
    assert reversal.is_reversed(batch)


def test_a_refused_request_is_not_shown_as_waiting_on_bank_feed(client, w):
    _imp, _batch, req = _requested(w)
    client.force_login(w["board"])
    assert "reversal requested" in client.get(reverse("bank_feed")).content.decode()
    reversal.decide(req, reason="It is the right statement", actor=w["board"])
    assert "reversal requested" not in client.get(reverse("bank_feed")).content.decode()


def test_a_reopened_line_that_came_in_meanwhile_stays_out(w):
    closed = _close_month(10)
    imp = _import(w, _csv((2026, 10)))
    _reopen(w, closed)
    row = imp.lines.first()
    here = BankTransaction.objects.create(
        connection=w["conn"],
        source="csv",
        bank_id=row.bank_id,
        posted_on=row.posted_on,
        amount_cents=row.amount_cents,
        description=row.description,
    )
    assert imports.recheck_closed_months(imp) == files.HOMES - 1
    row.refresh_from_db()
    imp.refresh_from_db()
    assert not row.include and row.duplicate_of == here and row.duplicate_kind == "same"
    assert imp.duplicates == 1


def test_a_pdf_line_left_out_stays_out_after_the_figures_are_corrected(w):
    imp = _import(w, _csv((2026, 10)))
    type(imp).objects.filter(pk=imp.pk).update(kind="pdf")
    imp.refresh_from_db()
    left_out = imp.lines.first()
    imp.lines.filter(pk=left_out.pk).update(include=False)
    closed = _close_month(10)
    first, last = files._month(10)
    imports.set_figures(
        imp, period_start=first, period_end=last, opening_cents=0, closing_cents=1, actor=w["board"]
    )
    assert imp.lines.filter(problem=imports.CLOSED_MONTH).count() == files.HOMES - 1
    _reopen(w, closed)
    assert imports.recheck_closed_months(imp) == files.HOMES - 1
    left_out.refresh_from_db()
    assert not left_out.include
