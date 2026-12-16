"""Opening balances (D123; owner: "I can't set an opening balance on the
reserve account ... this should be locked"): every account, operating and
reserve, with an as-of date and evidence; locked once the account has bank
lines (feed or statement) or a month is closed, the Accounting setup figure
too; after the lock only an agreed, reversible correction entry."""

from __future__ import annotations

import datetime
import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from ledger import accounting
from ledger.bankfeeds import services as bank
from ledger.bankfeeds.base import TransactionInfo
from ledger.books import funds, journal, opening
from ledger.books.funds import BooksError
from ledger.books.models import Fund, OpeningBalance, OpeningCorrection, PeriodClose
from ledger.models import AccountingSetup, BankConnection

pytestmark = pytest.mark.django_db

START = datetime.date(2026, 9, 30)
PDF = b"%PDF-1.4\n% fictional bank letter\n%%EOF\n"


def _evidence():
    return SimpleUploadedFile("statement.pdf", PDF)


@pytest.fixture
def w():
    funds.ensure_default_categories()
    board = make_member(board=True)
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    rs = BankConnection.objects.create(provider="file", display_name="Reserve", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=None, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=None, actor=SYSTEM)
    return {
        "board": board,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory()]),
        "op": op,
        "rs": rs,
    }


def test_the_reserve_account_gets_an_opening_balance_with_date_and_evidence(w):
    assert funds.books_start() is None
    rec = opening.record(
        w["rs"], as_of=START, balance_cents=4000000, evidence=_evidence(), actor=w["board"]
    )
    assert funds.books_start() == START  # the first one sets the books' start
    assert funds.setup_for(w["rs"].pk).opening_balance_cents == 4000000
    assert opening.evidence_of(rec).content_type == "application/pdf"
    with pytest.raises(BooksError, match="start date"):
        opening.record(
            w["op"],
            as_of=START + datetime.timedelta(days=1),
            balance_cents=1,
            evidence=_evidence(),
            actor=w["board"],
        )
    with pytest.raises(BooksError, match="Attach the statement"):
        opening.record(w["op"], as_of=START, balance_cents=2500000, actor=w["board"])
    opening.record(
        w["op"], as_of=START, balance_cents=2500000, evidence=_evidence(), actor=w["board"]
    )
    opening_lines = journal.opening_lines()
    assert {
        (x.fund, x.debit) for x in opening_lines if x.debit and x.account != funds.OPENING_EQUITY
    } >= {
        ("reserve", 4000000),
        ("operating", 2500000),
    }
    meta = AuditEvent.objects.filter(action="books.opening_recorded").first().metadata
    assert set(meta) == {"connection_id", "opening_id", "evidence"}


def test_only_the_board_records_opening_balances(w):
    for who in ("manager", "auditor", "owner"):
        with pytest.raises(Exception, match=r"books\.setup"):
            opening.record(
                w["rs"], as_of=START, balance_cents=1, evidence=_evidence(), actor=w[who]
            )


def test_a_bank_line_locks_the_opening_balance(w):
    opening.record(w["op"], as_of=START, balance_cents=100, evidence=_evidence(), actor=w["board"])
    bank.store_lines(
        w["op"],
        [TransactionInfo("csv:1", START + datetime.timedelta(days=3), 500, "DEPOSIT")],
        source="csv",
        actor=w["board"],
    )
    assert opening.lock_reason(w["op"])
    assert not opening.lock_reason(w["rs"])  # per account
    with pytest.raises(BooksError, match="locked"):
        opening.record(
            w["op"], as_of=START, balance_cents=999, evidence=_evidence(), actor=w["board"]
        )
    with pytest.raises(BooksError, match="locked"):
        funds.save_account(
            w["op"],
            fund=Fund.OPERATING,
            is_primary=True,
            opening_balance_cents=999,
            actor=w["board"],
        )
    # Fund and chart account still change while no month is closed; the figure stays.
    funds.save_account(
        w["op"],
        fund=Fund.OPERATING,
        gl_account="1001 Checking",
        is_primary=True,
        opening_balance_cents=100,
        actor=w["board"],
    )
    assert funds.setup_for(w["op"].pk).opening_balance_cents == 100


def test_a_closed_month_locks_every_opening_balance_and_the_books_start(w):
    opening.record(w["rs"], as_of=START, balance_cents=100, evidence=_evidence(), actor=w["board"])
    PeriodClose.objects.create(
        kind="month",
        period="2026-10",
        starts_on=datetime.date(2026, 10, 1),
        ends_on=datetime.date(2026, 10, 31),
        how="manual",
    )
    assert "closed" in opening.lock_reason(w["op"])
    with pytest.raises(BooksError):
        opening.record(
            w["op"], as_of=START, balance_cents=1, evidence=_evidence(), actor=w["board"]
        )
    with pytest.raises(accounting.AccountingError, match="locked"):
        accounting.save_setup(
            gl_accounts="", opening_cash_cents=5, opening_cash_on=START, actor=w["board"]
        )


def test_accounting_setup_opening_locks_once_bank_lines_exist(w, client):
    setup = AccountingSetup.get()
    setup.opening_cash_on, setup.opening_cash_cents = START, 100
    setup.save()
    accounting.save_setup(
        gl_accounts="", opening_cash_cents=200, opening_cash_on=START, actor=w["board"]
    )
    bank.store_lines(
        w["rs"], [TransactionInfo("csv:9", START, 1, "X")], source="csv", actor=w["board"]
    )
    with pytest.raises(accounting.AccountingError, match="locked"):
        accounting.save_setup(
            gl_accounts="", opening_cash_cents=300, opening_cash_on=START, actor=w["board"]
        )
    # Saving the accounts with the same figure still works.
    accounting.save_setup(
        gl_accounts="", opening_cash_cents=200, opening_cash_on=START, actor=w["board"]
    )
    client.force_login(w["board"])
    page = client.get(reverse("accounting") + "?tab=setup").content.decode()
    assert "Locked." in page and 'name="opening_cash" value="2.00"' in page


def _locked(w):
    opening.record(
        w["op"], as_of=START, balance_cents=100000, evidence=_evidence(), actor=w["board"]
    )
    bank.store_lines(
        w["op"],
        [TransactionInfo("csv:1", START + datetime.timedelta(days=3), 500, "DEPOSIT")],
        source="csv",
        actor=w["board"],
    )


def test_after_the_lock_a_correction_needs_a_reason_and_another_board_member(w):
    with pytest.raises(BooksError, match="not locked"):
        opening.propose_correction(
            w["op"], amount_cents=100, reason="Bank letter shows more", actor=w["board"]
        )
    _locked(w)
    with pytest.raises(BooksError, match="reason"):
        opening.propose_correction(w["op"], amount_cents=100, reason="typo", actor=w["board"])
    with pytest.raises(Exception, match=r"books\.setup"):
        opening.propose_correction(
            w["op"], amount_cents=100, reason="Bank letter shows more", actor=w["manager"]
        )
    fix = opening.propose_correction(
        w["op"], amount_cents=2500, reason="September statement shows $1,025.00", actor=w["board"]
    )
    today = timezone.localdate()
    rec = journal.reconcile_account(funds.setup_for(w["op"].pk), today)
    assert rec.book_cents == 100000  # not in the books until agreed (the line is uncoded)
    with pytest.raises(BooksError, match="Another board member"):
        opening.agree(fix, actor=w["board"])
    with pytest.raises(Exception, match=r"books\.difference_agree"):
        opening.agree(fix, actor=w["manager"])
    opening.agree(fix, actor=w["board2"])
    rec = journal.reconcile_account(funds.setup_for(w["op"].pk), today)
    assert rec.book_cents == 100000 + 2500
    assert fix not in rec.outstanding  # never outstanding
    lines = [x for x in accounting.journal_lines(START, today) if x.journal == "Opening"]
    assert {(x.account, x.debit, x.credit) for x in lines} == {
        (funds.setup_for(w["op"].pk).gl_account, 2500, 0),
        (funds.OPENING_EQUITY, 0, 2500),
    }
    # Undo: a reversing correction, agreed again; nothing is edited.
    back = opening.reverse(fix, reason="Wrong month's statement", actor=w["board2"])
    assert back.amount_cents == -2500 and back.reverses_id == fix.pk
    opening.agree(back, actor=w["board"])
    assert journal.reconcile_account(funds.setup_for(w["op"].pk), today).book_cents == 100000
    fix.amount_cents = 1
    with pytest.raises(AppendOnlyError):
        fix.save()
    with pytest.raises(AppendOnlyError):
        OpeningBalance.objects.all().delete()
    dumped = json.dumps([e.metadata for e in AuditEvent.objects.all()])
    assert "September statement" not in dumped


def test_corrections_are_not_dated_in_a_closed_month(w):
    _locked(w)
    PeriodClose.objects.create(
        kind="month",
        period="2026-10",
        starts_on=datetime.date(2026, 10, 1),
        ends_on=datetime.date(2026, 10, 31),
        how="manual",
    )
    with pytest.raises(BooksError, match="closed month"):
        opening.propose_correction(
            w["op"],
            amount_cents=100,
            reason="October statement says so",
            posted_on=datetime.date(2026, 10, 15),
            actor=w["board"],
        )
    assert not OpeningCorrection.objects.exists()


def test_the_page_records_and_locks(client, w):
    client.force_login(w["board"])
    url = reverse("books_accounts")
    client.post(
        url,
        {
            "action": "opening",
            "connection": w["rs"].pk,
            "opening": "40000.00",
            "opening_on": START.isoformat(),
            "evidence": _evidence(),
        },
    )
    rec = OpeningBalance.objects.get(connection=w["rs"])
    assert rec.balance_cents == 4000000
    page = client.get(url).content.decode()
    assert reverse("books_opening_evidence", args=[rec.pk]) in page
    bank.store_lines(
        w["rs"], [TransactionInfo("csv:r", START, 1, "X")], source="csv", actor=w["board"]
    )
    page = client.get(url).content.decode()
    assert "Correct the opening balance" in page
    client.post(
        url,
        {"action": "opening", "connection": w["rs"].pk, "opening": "1.00", "evidence": _evidence()},
    )
    assert OpeningBalance.objects.filter(connection=w["rs"]).count() == 1
    client.post(
        url,
        {
            "action": "correct",
            "connection": w["rs"].pk,
            "amount": "-5.00",
            "reason": "Letter from the bank, Oct 2",
        },
    )
    fix = OpeningCorrection.objects.get()
    assert fix.amount_cents == -500
    client.force_login(w["board2"])
    client.post(url, {"action": "agree", "correction": fix.pk})
    assert hasattr(OpeningCorrection.objects.get(), "agreement")


def test_evidence_is_served_to_books_readers_only(client, w):
    rec = opening.record(
        w["rs"], as_of=START, balance_cents=1, evidence=_evidence(), actor=w["board"]
    )
    url = reverse("books_opening_evidence", args=[rec.pk])
    for who in ("board", "manager", "auditor"):
        client.force_login(w[who])
        response = client.get(url)
        assert response.status_code == 200 and b"".join(response.streaming_content) == PDF
    client.force_login(w["owner"])
    assert client.get(url).status_code in (403, 404)
    client.force_login(w["manager"])
    assert (
        client.post(
            reverse("books_accounts"), {"action": "correct", "connection": w["rs"].pk}
        ).status_code
        == 403
    )


def _titles(user):
    from core.my_items import items_for

    return [i.title for i in items_for(user)]


def test_a_waiting_correction_reaches_the_other_board_members_my_items(w):
    """2026-12-12 sweep (owner report on write-offs): a correction waiting for
    a second board member's agreement was shown nowhere but the accounts page."""
    _locked(w)
    fix = opening.propose_correction(
        w["op"], amount_cents=2500, reason="September statement shows $1,025.00", actor=w["board"]
    )
    title = "Agree an opening balance correction of $25.00"
    assert title in _titles(w["board2"])
    from core.my_items import items_for

    item = next(i for i in items_for(w["board2"]) if i.title == title)
    assert item.url == reverse("books_accounts") and "Operating" in item.detail
    assert title not in _titles(w["board"])  # the one who recorded it
    for other in (w["manager"], w["auditor"], w["owner"]):
        assert title not in _titles(other)
    opening.agree(fix, actor=w["board2"])
    assert title not in _titles(w["board2"])


def test_the_recorder_sees_waiting_and_agree_only_when_they_may_finish_alone(client, w):
    """Owner report 2026-12-12: no Agree button the service refuses; a row
    set to one board member (its notice ended) still offers it to the one
    who recorded it. In setup mode it is offered too (its setup-mode
    fallback, owner 2026-12-16: a single board member does everything)."""
    from unittest import mock

    from core import approval_rules, setup_mode

    _locked(w)
    opening.propose_correction(
        w["op"], amount_cents=2500, reason="September statement shows $1,025.00", actor=w["board"]
    )
    client.force_login(w["board"])
    page = client.get(reverse("books_accounts")).content.decode()
    assert "waiting for another board member" in page
    assert 'name="action" value="agree"' not in page
    with mock.patch.object(setup_mode, "on", return_value=True):
        page = client.get(reverse("books_accounts")).content.decode()
    assert 'name="action" value="agree"' in page
    with (
        mock.patch.object(approval_rules, "starter_may_approve", return_value=True),
        mock.patch.object(approval_rules, "notice_waiting", return_value=False),
    ):
        page = client.get(reverse("books_accounts")).content.decode()
    assert 'name="action" value="agree"' in page
    client.force_login(w["board2"])
    page = client.get(reverse("books_accounts")).content.decode()
    assert 'name="action" value="agree"' in page
