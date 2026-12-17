"""Adjusting journal entries (0.54.0): balanced proposals entered by the
board or the manager, approved by a different board member (never the one
who entered it, never the manager; alone in initial setup mode), posted to
the journal, the statements, the trial balance and the month close;
append-only, corrected by a reversing entry needing a second approver;
refused or withdrawn proposals kept; closed months and the books' start
refused; a My item; audit with ids only; the pages."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, InternalError, ProgrammingError, transaction
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa, security_level, setup_mode
from core.append_only import AppendOnlyError
from core.models import SoloApproval
from core.policy import SYSTEM
from ledger.books import adjustments, close, funds, journal, periods, statements
from ledger.books.adjustments import JournalError, LineInput
from ledger.books.models import Fund, PeriodKind
from ledger.models import AccountingSetup, BankConnection
from ledger.models_adjustments import JournalDecision, JournalEntry, JournalLine, Outcome

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2026, 11, 29)
START = datetime.date(2026, 9, 30)
OCT15, NOV10 = datetime.date(2026, 10, 15), datetime.date(2026, 11, 10)
EXPENSE, PREPAID = "6950 Adjustments", funds.PREPAID_ACCOUNT


@pytest.fixture(autouse=True)
def _today():
    with mock.patch("django.utils.timezone.localdate", return_value=TODAY):
        yield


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


@pytest.fixture
def w():
    funds.ensure_default_categories()
    board = make_member(board=True)
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    lot = LotFactory(street_address="1 Alpha Way")
    owner = make_member(lots=[lot])
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.opening_cash_cents = 1000000
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    rs = BankConnection.objects.create(provider="file", display_name="Reserve", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=1000000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=500000, actor=SYSTEM)
    return SimpleNamespace(
        board=board, board2=board2, manager=manager, auditor=auditor, owner=owner, lot=lot
    )


def _lines(cents=25000, debit=PREPAID, credit=EXPENSE, dfund=Fund.OPERATING, cfund=Fund.OPERATING):
    return [
        LineInput(debit, dfund, debit_cents=cents, memo="Insurance paid ahead"),
        LineInput(credit, cfund, credit_cents=cents),
    ]


def _enter(actor, day=NOV10, lines=None, **kw):
    return adjustments.enter(
        entry_on=day,
        reason="Year-end prepaid adjustment",
        lines=lines or _lines(),
        actor=actor,
        **kw,
    )


def _net(as_of, account, fund=Fund.OPERATING, basis="accrual"):
    return journal.balances_as_of(as_of, basis).net.get((fund, account), 0)


# --- Entering and approving ---------------------------------------------------------------------


@pytest.mark.parametrize("level", security_level.LEVELS)
def test_a_proposal_needs_a_different_board_member_at_every_level(w, level):
    if security_level.current() != level:
        security_level.set_initial(level)
    entry = _enter(w.board)
    assert adjustments.status(entry) == "waiting"
    assert _net(NOV10, PREPAID) == 0  # not in the books until approved
    with pytest.raises(JournalError, match="different board member"):
        adjustments.approve(entry, actor=w.board)
    adjustments.approve(entry, actor=w.board2)
    assert adjustments.status(entry) == Outcome.APPROVED
    assert _net(NOV10, PREPAID) == 25000 and _net(NOV10, EXPENSE) == -25000
    assert _net(OCT15, PREPAID) == 0  # from its date
    assert (
        __import__("core.approval_rules").approval_rules.REGISTRY["books.adjustment"].was_always_two
    )


def test_the_manager_prepares_but_never_approves(w):
    entry = _enter(w.manager)
    with pytest.raises(PermissionDenied):
        adjustments.approve(entry, actor=w.manager)
    other = _enter(w.board)
    with pytest.raises(PermissionDenied):
        adjustments.approve(other, actor=w.manager)
    with pytest.raises(PermissionDenied):
        adjustments.refuse(other, note="no", actor=w.manager)
    adjustments.approve(entry, actor=w.board)  # any board member: not the one who entered it
    assert adjustments.status(entry) == Outcome.APPROVED


def test_owners_and_the_auditor_cannot_enter(w):
    for who in (w.owner, w.auditor):
        with pytest.raises(PermissionDenied):
            _enter(who)


def test_the_entry_must_balance_and_use_listed_accounts(w):
    with pytest.raises(JournalError, match="does not balance"):
        _enter(
            w.board,
            lines=[LineInput(PREPAID, "operating", 100), LineInput(EXPENSE, "operating", 0, 90)],
        )
    with pytest.raises(JournalError, match="two lines"):
        _enter(w.board, lines=[LineInput(PREPAID, "operating", 100)])
    with pytest.raises(JournalError, match="debit or a credit"):
        _enter(
            w.board,
            lines=[
                LineInput(PREPAID, "operating", 100, 100),
                LineInput(EXPENSE, "operating", 0, 100),
            ],
        )
    cash = AccountingSetup.get().accounts()["cash"]
    receivable = AccountingSetup.get().accounts()["receivable"]
    for account in (cash, receivable, "9999 Made up", funds.INTERFUND_ACCOUNT):
        with pytest.raises(JournalError, match="from the list"):
            _enter(w.board, lines=_lines(debit=account))
    with pytest.raises(JournalError, match="reason"):
        adjustments.enter(entry_on=NOV10, reason="", lines=_lines(), actor=w.board)
    assert not JournalEntry.objects.exists()


def test_account_choices_are_one_function_without_controlled_accounts(w):
    accounts = {c.account for c in adjustments.account_choices()}
    assert PREPAID in accounts and EXPENSE in accounts and funds.PAYABLE_ACCOUNT in accounts
    assert AccountingSetup.get().accounts()["other_charge"] in accounts
    assert AccountingSetup.get().accounts()["cash"] not in accounts
    assert "1010 Reserve bank account" not in accounts


def test_dates_before_the_start_in_the_future_or_in_a_closed_month_are_refused(w):
    with pytest.raises(JournalError, match="books start"):
        _enter(w.board, day=START)
    with pytest.raises(JournalError, match="future"):
        _enter(w.board, day=TODAY + datetime.timedelta(days=1))
    periods.close_period(
        kind=PeriodKind.MONTH, key="2026-10", summary={}, how="manual", actor=SYSTEM
    )
    with pytest.raises(JournalError, match="closed month"):
        _enter(w.board, day=OCT15)


def test_the_database_refuses_a_proposal_or_an_approval_in_a_closed_month(w):
    entry = _enter(w.board, day=OCT15)
    periods.close_period(
        kind=PeriodKind.MONTH, key="2026-10", summary={}, how="manual", actor=SYSTEM
    )
    with pytest.raises(JournalError, match="closed month"):
        adjustments.approve(entry, actor=w.board2)
    with pytest.raises(IntegrityError), transaction.atomic():
        JournalDecision.objects.create(
            entry=entry, outcome=Outcome.APPROVED, posted_on=OCT15, decided_by=w.board2
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        JournalEntry.objects.create(entry_on=OCT15, reason="x", total_cents=1, entered_by=w.board)


def test_entries_between_funds_balance_each_fund(w):
    entry = _enter(
        w.board,
        lines=[
            LineInput(funds.TRANSFER_ACCOUNT, "reserve", 30000),
            LineInput(funds.TRANSFER_ACCOUNT, "operating", 0, 30000),
        ],
    )
    adjustments.approve(entry, actor=w.board2)
    b = journal.balances_as_of(NOV10, "accrual")
    for fund in funds.FUNDS:
        assert sum(v for (f, _a), v in b.net.items() if f == fund) == 0
    # Due to / due from, never fund balance (finance review F1).
    assert b.net[("reserve", funds.DUE_TO_OPERATING_ACCOUNT)] == -30000
    assert b.net[("operating", funds.DUE_FROM_RESERVE_ACCOUNT)] == 30000


def test_a_multi_line_entry_posts_as_balanced_pairs(w):
    entry = _enter(
        w.board,
        lines=[
            LineInput(PREPAID, "operating", 10000),
            LineInput(funds.PAYABLE_ACCOUNT, "operating", 5000),
            LineInput(EXPENSE, "operating", 0, 12000),
            LineInput("6100 Bank fees", "operating", 0, 3000),
        ],
    )
    adjustments.approve(entry, actor=w.board2)
    pairs = adjustments.journal_items(NOV10, NOV10, "accrual")
    assert sum(p[5] for p in pairs) == 15000
    assert {(p[3], p[4], p[5]) for p in pairs} == {
        (PREPAID, EXPENSE, 10000),
        (funds.PAYABLE_ACCOUNT, EXPENSE, 2000),
        (funds.PAYABLE_ACCOUNT, "6100 Bank fees", 3000),
    }


def test_an_accrual_only_entry_stays_out_of_the_modified_cash_view(w):
    entry = _enter(w.board, basis="accrual")
    adjustments.approve(entry, actor=w.board2)
    assert _net(NOV10, PREPAID, basis="accrual") == 25000
    assert _net(NOV10, PREPAID, basis="modified_cash") == 0
    both = _enter(w.board, day=datetime.date(2026, 11, 12))
    adjustments.approve(both, actor=w.board2)
    assert _net(datetime.date(2026, 11, 12), PREPAID, basis="modified_cash") == 25000


def test_approved_entries_are_in_the_statements_and_the_export(w):
    entry = _enter(w.board, lines=_lines(debit="6100 Bank fees", credit="4500 Interest income"))
    adjustments.approve(entry, actor=w.board2)
    from ledger.accounting import journal_rows

    rows = journal_rows(NOV10, NOV10)
    assert any(r[1] == adjustments.JOURNAL_NAME and r[2] == entry.number for r in rows)
    activity = journal.activity(datetime.date(2026, 11, 1), datetime.date(2026, 11, 30), "accrual")
    assert activity.net[("operating", "6100 Bank fees")] == 25000
    bs = statements.balance_sheet(datetime.date(2026, 11, 30), "accrual")
    assert bs["funds"]  # the statements still balance with the entry in them
    for f in bs["funds"].values():
        assert f["assets"] - f["liabilities"] == f["fund_balance"]


# --- Refused, withdrawn and reversed ------------------------------------------------------------


def test_refused_and_withdrawn_proposals_are_kept_with_their_reason(w):
    one = _enter(w.board)
    with pytest.raises(JournalError, match="why"):
        adjustments.refuse(one, note="", actor=w.board2)
    adjustments.refuse(one, note="Wrong account", actor=w.board2)
    two = _enter(w.manager)
    adjustments.refuse(two, note="", actor=w.manager)  # withdrawn by who entered it
    assert one.decision.outcome == Outcome.REFUSED and one.decision.note == "Wrong account"
    assert JournalEntry.objects.get(pk=two.pk).decision.outcome == Outcome.WITHDRAWN
    assert JournalEntry.objects.count() == 2
    assert _net(NOV10, PREPAID) == 0
    with pytest.raises(JournalError, match="already decided"):
        adjustments.approve(one, actor=w.board2)


def test_a_reversal_is_a_proposal_needing_a_second_approver(w):
    entry = _enter(w.board)
    adjustments.approve(entry, actor=w.board2)
    with pytest.raises(JournalError, match="approved entry"):
        adjustments.reverse(_enter(w.board), entry_on=TODAY, reason="x", actor=w.board)
    rev = adjustments.reverse(entry, entry_on=TODAY, reason="Entered in error", actor=w.board2)
    assert rev.reverses_id == entry.pk and adjustments.status(rev) == "waiting"
    assert [(ln.debit_cents, ln.credit_cents) for ln in rev.lines.all()] == [(0, 25000), (25000, 0)]
    with pytest.raises(JournalError, match="already waiting"):
        adjustments.reverse(entry, entry_on=TODAY, reason="again", actor=w.board)
    with pytest.raises(JournalError, match="different board member"):
        adjustments.approve(rev, actor=w.board2)
    adjustments.approve(rev, actor=w.board)
    assert _net(TODAY, PREPAID) == 0 and _net(NOV10, PREPAID) == 25000
    with pytest.raises(JournalError, match="not reversed again"):
        adjustments.reverse(rev, entry_on=TODAY, reason="x", actor=w.board)


def test_entries_are_append_only(w):
    entry = _enter(w.board)
    adjustments.approve(entry, actor=w.board2)
    line = entry.lines.first()
    for obj in (entry, line, entry.decision):
        with pytest.raises(AppendOnlyError):
            obj.save()
        with pytest.raises(AppendOnlyError):
            obj.delete()
    for model in (JournalEntry, JournalLine, JournalDecision):
        with pytest.raises((InternalError, ProgrammingError)), transaction.atomic():
            from django.db import connection

            with connection.cursor() as cursor:
                cursor.execute(f"DELETE FROM {model._meta.db_table}")  # nosec B608


# --- Setup mode, My items, month close, audit ---------------------------------------------------


def test_in_setup_mode_one_board_member_with_a_fresh_factor_completes_it_alone(w):
    setup_mode.start(reason="fresh install")
    entry = _enter(w.board, request=fresh(w.board))
    assert adjustments.status(entry) == Outcome.APPROVED and entry.decision.alone
    assert SoloApproval.objects.filter(action=adjustments.ACTION).exists()
    # Without a fresh factor, or as the manager, it stays a proposal.
    assert adjustments.status(_enter(w.board)) == "waiting"
    assert adjustments.status(_enter(w.manager, request=fresh(w.manager))) == "waiting"


def test_a_waiting_entry_is_a_my_item_for_the_other_board_members(w):
    _enter(w.board)
    assert adjustments.board_items(w.board2) and not adjustments.board_items(w.board)
    assert not adjustments.board_items(w.manager)
    from core.my_items import items_for

    assert any("journal entry" in i.title for i in items_for(w.board2))


def test_a_waiting_entry_holds_the_month_close(w):
    entry = _enter(w.board, day=datetime.date(2026, 10, 20))
    ev = close.evaluate_month("2026-10")
    check = next(c for c in ev.checks if c.key == "journal_entries")
    assert check.status == "fail" and check.items[0].link.endswith(f"/{entry.pk}/")
    adjustments.approve(entry, actor=w.board2)
    ev = close.evaluate_month("2026-10")
    check = next(c for c in ev.checks if c.key == "journal_entries")
    assert check.status == "pass" and "1 approved" in check.ok_text


def test_audit_events_carry_ids_only(w):
    entry = _enter(w.board)
    adjustments.approve(entry, actor=w.board2)
    entered = AuditEvent.objects.get(action="books.journal_entered")
    decided = AuditEvent.objects.get(action="books.journal_decided")
    assert entered.metadata["entry_id"] == entry.pk and entered.metadata["total_cents"] == 25000
    assert decided.metadata["outcome"] == "approved"
    text = str(entered.metadata) + str(decided.metadata)
    assert "prepaid" not in text.lower() and "Insurance" not in text


# --- Pages --------------------------------------------------------------------------------------


def _post(client, **extra):
    data = {
        "rows": "2",
        "entry_on": NOV10.isoformat(),
        "reason": "Prepaid insurance",
        "basis": "both",
        "account_0": PREPAID,
        "fund_0": "operating",
        "debit_0": "250.00",
        "account_1": EXPENSE,
        "fund_1": "operating",
        "credit_1": "250.00",
        **extra,
    }
    return client.post(reverse("journal_entries"), data)


def test_the_page_enters_and_a_second_board_member_approves(client, w):
    client.force_login(w.manager)
    page = client.get(reverse("journal_entries"))
    html = page.content.decode()
    assert page.status_code == 200 and "<h1>Journal entries</h1>" in html
    assert 'class="batch-table stack-sm"' in html and "data-add-row" in html
    doc = SimpleUploadedFile("evidence.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf")
    response = _post(client, document=doc)
    entry = JournalEntry.objects.get()
    assert response.status_code == 302 and response.url == reverse("journal_entry", args=[entry.pk])
    detail = client.get(response.url).content.decode()
    assert "Waiting for a second board member" in detail and ">Approve<" not in detail
    from documents.attachments import attachments_for

    assert adjustments.FILE_LABEL in {a.label for a in attachments_for(entry)}
    client.force_login(w.board)
    assert ">Approve<" in client.get(response.url).content.decode()
    client.post(response.url, {"action": "approve"})
    assert adjustments.status(JournalEntry.objects.get()) == Outcome.APPROVED
    assert 'data-testid="journal-reverse"' in client.get(response.url).content.decode()


def test_an_unbalanced_post_keeps_what_was_typed(client, w):
    client.force_login(w.board)
    response = _post(client, credit_1="200.00")
    assert response.status_code == 400 and "does not balance" in response.content.decode()
    assert 'value="250.00"' in response.content.decode()
    more = _post(client, more="1")
    assert more.status_code == 200 and more.context["row_count"] == 3
    assert not JournalEntry.objects.exists()


def test_owners_cannot_open_the_pages(client, w):
    entry = _enter(w.board)
    client.force_login(w.owner)
    for url in (reverse("journal_entries"), reverse("journal_entry", args=[entry.pk])):
        assert client.get(url).status_code in (403, 404)
    assert _post(client).status_code in (403, 404)
    assert client.post(
        reverse("journal_entry", args=[entry.pk]), {"action": "approve"}
    ).status_code in (403, 404)
    assert adjustments.status(entry) == "waiting"


def test_the_auditor_reads_but_cannot_act(client, w):
    entry = _enter(w.board)
    client.force_login(w.auditor)
    assert client.get(reverse("journal_entries")).status_code == 200
    html = client.get(reverse("journal_entry", args=[entry.pk])).content.decode()
    assert ">Approve<" not in html and 'data-testid="journal-new"' not in html
    assert _post(client).status_code == 403


def test_accounting_links_to_journal_entries(client, w):
    client.force_login(w.board)
    html = client.get(reverse("accounting")).content.decode()
    assert reverse("journal_entries") in html and ">Journal entries<" in html


# --- The chart of accounts (0.54.0 integration) -------------------------------------------------


def test_a_journal_entry_offers_the_chart_of_accounts(client, w):
    from ledger import chart
    from ledger.models_chart import AccountKind

    added = chart.add(
        number="6960", name="Audit adjustments", kind=AccountKind.EXPENSE, actor=w.board
    )
    choices = {c.account: c for c in adjustments.account_choices()}
    # Every active chart account but the ones another record keeps.
    expected = {a.label for a in chart.choices()} - {
        chart.canonical(a) for a in adjustments._controlled_accounts()
    }
    assert set(choices) == expected
    assert choices[added.label].kind == "expense" and choices[added.label].group == "Expense"
    assert funds.INTERFUND_ACCOUNT not in choices
    client.force_login(w.board)
    html = client.get(reverse("journal_entries")).content.decode()
    assert '<option value="6960 Audit adjustments"' in html
    # A retired account is no longer offered, and entering it is refused.
    chart.retire(added, actor=w.board)
    assert added.label not in {c.account for c in adjustments.account_choices()}
    with pytest.raises(JournalError, match="from the list"):
        _enter(w.board, lines=_lines(credit=added.label))


def test_a_renumbered_accounts_journal_lines_follow_it(w):
    from ledger import chart

    entry = _enter(w.board)
    adjustments.approve(entry, actor=w.board2)
    assert _net(NOV10, EXPENSE) == -25000
    account = chart.resolve(EXPENSE)
    chart.update(account, number="6955", name="Year-end adjustments", actor=w.board)
    new = "6955 Year-end adjustments"
    offered = {c.account for c in adjustments.account_choices()}
    assert new in offered and EXPENSE not in offered
    # The line keeps the label it was written with; the books show the new one.
    assert JournalLine.objects.filter(entry=entry, account=EXPENSE).exists()
    assert _net(NOV10, new) == -25000 and _net(NOV10, EXPENSE) == 0
    # A new entry stores the chart's current label; the old one is refused.
    with pytest.raises(JournalError, match="from the list"):
        _enter(w.board, lines=_lines(credit=EXPENSE))
    later = _enter(w.board, lines=_lines(credit=new))
    assert later.lines.get(position=2).account == new
    assert later.lines.get(position=2).account_kind == "expense"
