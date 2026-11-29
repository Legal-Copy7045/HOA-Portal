"""Voided bank lines (a reversed statement import, D123) count nowhere
(0.48.0 review BUG-004, BUG-005): they cannot be coded, matched or used to
clear a check (services and pages), and they are left out of the audit
export, the year-end package and the bank-balance anomaly check. Also the
month check's system context (BUG-007) and the commit's fresh closed-month
check (BUG-010)."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from core.scoping import _system_reason
from ledger import anomalies
from ledger.bankfeeds import imports, matching, reversal, services
from ledger.bankfeeds.base import BalanceInfo, BankFeedError
from ledger.bankfeeds.models import ImportBatch
from ledger.books import audit_export, close, coding, package
from ledger.books.funds import BooksError
from ledger.books.models import GLCategory, GLEntry, PeriodClose
from ledger.models import BankMatch, BankTransaction
from ledger.tests import test_import_safety as base
from ledger.tests.test_import_safety import (
    HOMES,
    TEXT,
    _commit,
    _csv,
    _deposit_and_matched_line,
    _import,
    _month,
)

pytestmark = pytest.mark.django_db
OCT = _month(10)


@pytest.fixture
def w():
    return base.w.__wrapped__()


def _reversed_october(w):
    imp = _import(w, _csv((2026, 10), extra=["2026-10-20,DEPOSIT D0042,40.00"]))
    _commit(w, imp)
    batch = ImportBatch.objects.get(statement=imp)
    reversal.reverse(batch, reason="Wrong statement imported", actor=w["board"])
    return imp


def test_a_voided_line_cannot_be_coded_or_matched(w):
    imp = _reversed_october(w)
    line = BankTransaction.objects.get(statement_import=imp, description="DEPOSIT D0042")
    assert services.is_voided(line.pk)
    category = GLCategory.objects.get(key="other_income")
    with pytest.raises(BooksError, match="import was reversed"):
        coding.code_line(line, category, actor=w["manager"])
    deposit = _deposit_and_matched_line(w, datetime.date(2026, 10, 20))
    with pytest.raises(BankFeedError, match="import was reversed"):
        matching.confirm(line, kind="deposit", object_id=deposit.pk, actor=w["manager"])
    assert not GLEntry.objects.filter(transaction=line).exists()
    assert not BankMatch.objects.filter(transaction=line).exists()


def test_a_voided_line_cannot_clear_a_check(w):
    from ledger import disbursements as disb

    imp = _reversed_october(w)
    line = BankTransaction.objects.filter(statement_import=imp).first()

    class _Check:  # refused before the check itself is read
        amount_cents = -line.amount_cents
        line_id = 0

    with pytest.raises(disb.DisbursementError, match="import was reversed"):
        disb.mark_cleared(_Check(), bank_transaction=line, actor=w["board"])


def test_the_pages_answer_404_for_a_voided_line(client, w):
    imp = _reversed_october(w)
    line = BankTransaction.objects.get(statement_import=imp, description="DEPOSIT D0042")
    deposit = _deposit_and_matched_line(w, datetime.date(2026, 10, 20))
    category = GLCategory.objects.get(key="other_income")
    client.force_login(w["board"])
    coded = client.post(
        reverse("books_action"), {"action": "code", "line": line.pk, "category": category.pk}
    )
    assert coded.status_code == 404
    matched = client.post(
        reverse("bank_match"),
        {"action": "confirm", "line": line.pk, "kind": "deposit", "object_id": deposit.pk},
    )
    assert matched.status_code == 404
    bench = client.post(
        reverse("books_workbench", args=[w["conn"].pk]) + "?period=2026-10",
        {"action": "match", "line": line.pk, "kind": "deposit", "object_id": deposit.pk},
    )
    assert bench.status_code == 404
    assert not GLEntry.objects.filter(transaction=line).exists()
    assert not BankMatch.objects.filter(transaction=line).exists()


def test_voided_lines_are_not_in_the_audit_export_or_the_year_end_package(w):
    _reversed_october(w)
    _commit(w, _import(w, _csv((2026, 11)), start=_month(11)[0], end=_month(11)[1]))
    start, end = datetime.date(2026, 1, 1), datetime.date(2026, 12, 31)
    unexplained = audit_export._unexplained(start, end).decode()
    assert "DEPOSIT D0042" not in unexplained
    assert "2026-10-" not in unexplained and unexplained.count("2026-11-") == HOMES
    lines = package._bank_lines(start, end, lambda _pk: "").decode()
    assert "DEPOSIT D0042" not in lines and "2026-10-" not in lines
    assert lines.count("2026-11-") == HOMES


def test_unexplained_lines_are_only_those_that_could_be_coded(w):
    from ledger.bankfeeds.base import TransactionInfo

    outside = services.add_file_account(display_name="Not in the books", actor=w["board"])
    services.store_lines(
        outside,
        [TransactionInfo("csv:x", datetime.date(2026, 3, 2), 500, "OUTSIDE THE BOOKS")],
        source="csv",
        actor=w["board"],
    )
    services.store_lines(
        w["conn"],
        [
            TransactionInfo("csv:y", datetime.date(2025, 12, 30), 700, "BEFORE THE START"),
            TransactionInfo("csv:z", datetime.date(2026, 3, 3), 900, "IN THE BOOKS"),
        ],
        source="csv",
        actor=w["board"],
    )
    text = audit_export._unexplained(datetime.date(2025, 12, 1), datetime.date(2026, 12, 31))
    text = text.decode()
    assert "IN THE BOOKS" in text
    assert "OUTSIDE THE BOOKS" not in text and "BEFORE THE START" not in text


def test_a_reversed_import_raises_no_bank_balance_finding(w):
    # The wrong file's closing balance and lines are reversed; the right one
    # moves the balance by exactly its own lines.
    services.store_balance(w["conn"], BalanceInfo(datetime.date(2026, 9, 30), 0), "csv")
    imp = _reversed_october(w)
    services.store_balance(w["conn"], BalanceInfo(OCT[1], 999_999), "csv", statement=imp)
    right = _import(w, _csv((2026, 10)))
    _commit(w, right, confirm=True)
    services.store_balance(w["conn"], BalanceInfo(OCT[1], HOMES * 4000), "csv", statement=right)
    found = anomalies._bank_balances(datetime.date(2026, 9, 30))
    assert found == [], [f.title for f in found]


def test_evaluate_month_runs_with_system_access(w, monkeypatch):
    seen = []
    real = close._reversal_check

    def spy(start, end):
        seen.append(_system_reason.get())
        return real(start, end)

    monkeypatch.setattr(close, "_reversal_check", spy)
    assert _system_reason.get() is None
    close.evaluate_month("2026-10")
    assert seen == ["books: evaluate_month"]


def test_commit_rechecks_closed_months_and_never_trusts_the_preview(w):
    imp = _import(w, ("Date,Description,Amount\n" + f"2026-10-30,{TEXT},40.00\n").encode())
    line = imp.lines.get()
    assert line.include and line.problem == ""  # the preview, built before the close
    PeriodClose.objects.create(
        kind="month",
        period="2026-10",
        starts_on=OCT[0],
        ends_on=OCT[1],
        how="manual",
    )
    with pytest.raises(BankFeedError, match="problem"):
        _commit(w, imp, confirm=True)
    line.refresh_from_db()
    assert "closed month" in line.problem  # the preview now shows why
    assert not BankTransaction.objects.filter(statement_import=imp).exists()
    imp.refresh_from_db()
    assert imp.status == "preview"


def test_commit_refuses_a_closed_month_even_if_the_flags_were_cleared(w, monkeypatch):
    imp = _import(w, ("Date,Description,Amount\n" + f"2026-10-30,{TEXT},40.00\n").encode())
    PeriodClose.objects.create(
        kind="month", period="2026-10", starts_on=OCT[0], ends_on=OCT[1], how="manual"
    )
    monkeypatch.setattr(imports, "_recheck_closed_months", lambda imp: None)
    with pytest.raises(BankFeedError, match="closed since the preview"):
        _commit(w, imp, confirm=True)
    assert not BankTransaction.objects.filter(statement_import=imp).exists()
