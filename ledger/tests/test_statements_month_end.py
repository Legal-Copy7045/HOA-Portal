"""The financial statements' month-end sections (owner 2026-12-12): cash flow
by fund, variance against the budget and earlier periods, owner balances by
home, what the association owes and what is coming up, the roll-forwards;
the page, PDF and CSV; and each closed month's statements filed in
Documents, board only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from core.policy import SYSTEM
from core.tests.pdftext import pdf_text
from ledger import services as ledger
from ledger.books import close, filing, month_end, periods, statements
from ledger.books.models import Fund
from ledger.tests.test_books import OCT, OCT_END, RUN_DAY, _october, _rules, w  # noqa: F401

pytestmark = pytest.mark.django_db

NOV = "2026-11"


def _close_october(w):  # noqa: F811
    _rules(w)
    _october(w)
    with mock.patch("ledger.tasks.file_month_statements.defer") as defer:
        from django.test import TestCase

        with TestCase.captureOnCommitCallbacks(execute=True):
            close.run(today=RUN_DAY)
    assert periods.is_closed(datetime.date(2026, 10, 1))
    return defer


def test_closing_a_month_queues_its_filing(w):  # noqa: F811
    defer = _close_october(w)
    defer.assert_called_once_with(period=OCT)


def test_cash_flow_adds_up_by_fund(w):  # noqa: F811
    _close_october(w)
    cf = month_end.cash_flow(datetime.date(2026, 10, 1), OCT_END, "accrual")
    op, rs = cf["funds"][Fund.OPERATING], cf["funds"][Fund.RESERVE]
    assert op["opening"] == 100000 and op["closing"] == 48500 and op["adds_up"]
    assert rs["opening"] == 500000 and rs["closing"] == 550125 and rs["adds_up"]
    op_rows, rs_rows = dict(op["rows"]), dict(rs["rows"])
    assert op_rows[month_end.FLOW_LABELS[month_end.OPERATING_OUT]] == -1500
    assert op_rows[month_end.FLOW_LABELS[month_end.FINANCING]] == -50000
    assert rs_rows[month_end.FLOW_LABELS[month_end.OPERATING_IN]] == 125
    assert rs_rows[month_end.FLOW_LABELS[month_end.FINANCING]] == 50000
    assert cf["closing"] == 48500 + 550125
    # One month of $15 spending: the operating cash covers many months.
    assert cf["runway"]["monthly_spending"] == 1500 and cf["runway"]["months"] > 30


def test_material_rule():
    assert not month_end.material(49999, 0)
    assert month_end.material(50000, 0)
    assert month_end.material(50000, 500000)  # exactly 10%
    assert not month_end.material(50000, 500001)
    assert month_end.material(-60000, 100000)
    assert month_end.percent(500, 0) is None and month_end.percent(-250, 1000) == -25


def test_variance_compares_with_the_month_before_and_a_year_earlier(w):  # noqa: F811
    _close_october(w)
    s = statements.statement_set(statements.period_for(month=OCT))
    v = s["month_end"]["variance"]
    prev, last_year = v["comparisons"]
    assert prev["label"] == "September 2026" and prev["available"] is False  # books began Sep 30
    assert last_year["label"] == "October 2025" and last_year["available"] is False
    fees = next(r for r in v["accounts"] if r["account"].startswith("6100"))
    assert fees["amount"] == 1500 and fees["against"] == [None, None]
    nov = statements.statement_set(statements.period_for(month=NOV))
    fees = next(r for r in nov["month_end"]["variance"]["accounts"] if "6100" in r["account"])
    against_october = fees["against"][0]
    assert against_october == {"amount": 1500, "change": -1500, "percent": -100, "material": False}


def test_roll_forward_and_owner_balances_by_home(w):  # noqa: F811
    _close_october(w)
    ledger.post_charge(
        lot=w["lot"],
        kind="other_charge",
        amount_cents=4000,
        description="Key fob",
        posted_on=datetime.date(2026, 11, 2),
        actor=SYSTEM,
    )
    s = statements.statement_set(statements.period_for(month=NOV))
    rf = s["month_end"]["roll_forwards"]
    for r in rf["accounts"]:
        assert r["adds_up"], r
    receivable = next(r for r in rf["accounts"] if r["added"] == 4000)
    assert receivable["opening"] == 0 and receivable["closing"] == 4000
    homes = s["aging"]["homes_rows"]
    assert [h["home"] for h in homes] == ["1 Alpha Way"] and homes[0]["total"] == 4000
    assert rf["loans"] == [] and rf["adjustments"] == []
    pa = s["month_end"]["payables"]
    assert [m.month for m in pa["months"]] == [12, 1, 2] and pa["upcoming_total"] == 0


def test_page_pdf_and_csv_show_the_month_end_sections(client, w):  # noqa: F811
    _close_october(w)
    client.force_login(w["board"])
    page = client.get(reverse("financial_statements") + "?month=2026-10").content.decode()
    for testid in ("cash-flow", "variance", "payables", "roll-forwards"):
        assert f'data-testid="{testid}"' in page, testid
    pdf_ = client.get(reverse("financial_statements_pdf") + "?month=2026-10")
    data = b"".join(pdf_.streaming_content) if pdf_.streaming else pdf_.content
    text = " ".join(pdf_text(data).split())
    for words in ("Cash flow", "Variance against the budget", "Roll-forwards", "owes vendors"):
        assert words in text, words
    csv_ = client.get(reverse("financial_statements_csv") + "?month=2026-10").content.decode()
    assert "Cash flow" in csv_ and "Roll-forward" in csv_ and "Coming up" in csv_


def test_owner_summaries_leave_out_the_month_end_sections(w):  # noqa: F811
    from ledger import money

    _close_october(w)
    s = money.latest_closed_statements(datetime.date(2026, 11, 10))
    assert s is not None and s["month_end"] is None
    text = " ".join(t for _style, t in money.statement_paragraphs(s))
    assert "Cash flow" not in text and "by home" not in text


def test_closed_month_is_filed_board_only_and_refiled_as_a_new_version(client, w):  # noqa: F811
    from documents.models import Document, Visibility

    _close_october(w)
    assert filing.file_month(NOV) is None  # not closed
    doc = filing.file_month(OCT)
    assert doc.title == "Financial statements: October 2026"
    assert doc.visibility == Visibility.BOARD and doc.folder.name == filing.FOLDER
    v1 = doc.current_version
    assert v1.number == 1 and v1.uploaded_by is None and v1.content_type == "application/pdf"
    again = filing.file_month(OCT)
    assert again.pk == doc.pk and again.current_version.number == 2
    event = AuditEvent.objects.filter(action="books.statements_filed").latest("id")
    assert event.metadata == {"period": OCT, "version": 2, "basis": "accrual"}
    # Board, manager and auditor see it; an owner does not.
    for who in ("board", "manager", "auditor"):
        assert Document.objects.for_user(w[who]).filter(pk=doc.pk).exists(), who
    assert not Document.objects.for_user(w["owner"]).filter(pk=doc.pk).exists()
    client.force_login(w["owner"])
    assert client.get(reverse("document_detail", args=[doc.pk])).status_code in (403, 404)
    client.force_login(w["board"])
    page = client.get(reverse("financial_statements") + "?month=2026-10").content.decode()
    assert 'data-testid="filed-statements"' in page


def test_the_task_files_the_month(w):  # noqa: F811
    from ledger.tasks import file_month_statements

    _close_october(w)
    assert file_month_statements(period=OCT) == 1
    assert filing.filed_document(OCT) is not None


def test_the_full_demo_books_have_owner_checks_and_the_budgets_spending():
    """The full demo's books (``seed_demo_books``, activity on): owners' checks
    deposited each month and matched, the budget's spending paid from
    operating, so the statements show a year of real figures."""
    import time_machine

    from community.tests.factories import LONG_AGO, make_member, owned_lot
    from ledger.demo_books import seed
    from ledger.models import BankTransaction, DepositBatch

    lots = [owned_lot(street_address=f"{n} Fictional Meadow Lane") for n in range(1, 11)]
    make_member(board=True, since=LONG_AGO, lots=[lots[0]])
    from community import services as community

    community.set_rule(key="dues.monthly_cents", value="30000", citation="Decl. 6.1", actor=SYSTEM)
    with time_machine.travel(datetime.datetime(2026, 11, 20, 12), tick=False):
        for month in range(1, 11):
            ledger.post_monthly_assessments(year=2026, month=month, actor=SYSTEM)
        result = seed(today=datetime.date(2026, 11, 20), activity=True)
        assert result["closed_months"] >= 12
        assert DepositBatch.objects.count() == 10
        assert BankTransaction.objects.filter(description__contains="LAWN CARE").count() == 7
        s = statements.statement_set(statements.period_for(month=OCT))
    op = s["month_end"]["cash_flow"]["funds"][Fund.OPERATING]
    rows = dict(op["rows"])
    assert rows[month_end.FLOW_LABELS[month_end.OPERATING_IN]] > 0
    assert rows[month_end.FLOW_LABELS[month_end.OPERATING_OUT]] < 0
    assert op["adds_up"] and op["closing"] > 0
    spent = {r["account"] for r in s["income"]["expense_rows"]}
    assert {"5200 Landscaping", "5500 Management", "5600 Utilities"} <= spent


def test_a_closed_month_whose_filing_failed_is_filed_by_the_daily_check(w):  # noqa: F811
    """#393: with the virus scanner down the statements were never filed."""
    from django.utils import timezone

    _close_october(w)
    later = timezone.now() + datetime.timedelta(hours=2)
    with mock.patch("ledger.tasks.file_month_statements.defer") as defer:
        assert filing.file_missing(now=timezone.now()) == 0  # its own job may be on its way
        assert filing.file_missing(now=later) == 1
    defer.assert_called_once_with(period=OCT)
    # Filed; and one filed at an earlier close, before the month was reopened.
    filed_now, filed_before = (
        mock.Mock(
            current_version=mock.Mock(uploaded_at=timezone.now() + datetime.timedelta(days=d))
        )
        for d in (1, -1)
    )
    with mock.patch("ledger.books.filing.filed_document", return_value=filed_now):
        assert filing.file_missing(now=later) == 0
    with (
        mock.patch("ledger.books.filing.filed_document", return_value=filed_before),
        mock.patch("ledger.tasks.file_month_statements.defer"),
    ):
        assert filing.file_missing(now=later) == 1
