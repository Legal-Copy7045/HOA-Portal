"""Find the difference (D113; owner: "an option to go to a transactions list
to look for discrepancies"): the reconciliation workbench for one account
and month, its totals adding up to the difference, its suggestions on the
44 x $40 fixture, the board's match and unmatch from it, who may see it, and
the close item's wording (the amount once, with its direction)."""

from __future__ import annotations

import datetime

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from ledger import accounting as acc
from ledger import services as ledger_services
from ledger.bankfeeds import imports, services
from ledger.bankfeeds.base import BalanceInfo, TransactionInfo
from ledger.books import close, coding, funds, workbench
from ledger.books.models import Fund, GLCategory
from ledger.models import AccountingSetup, BankTransaction

pytestmark = pytest.mark.django_db

HOMES = 44
TEXT = "MOBILE DEPOSIT HOA ASSESSMENT"
OCT = "2026-10"
OCT_END = datetime.date(2026, 10, 31)
START = datetime.date(2026, 9, 30)


@pytest.fixture
def w():
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.save()
    conn = services.add_file_account(display_name="Operating", actor=board)
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    rows = ["Date,Description,Amount"] + [
        f"2026-10-{1 + h % 9:02d},{TEXT},40.00" for h in range(HOMES)
    ]
    imp = imports.start(
        conn,
        SimpleUploadedFile("oct.csv", ("\n".join(rows) + "\n").encode()),
        actor=board,
    )
    imp = imports.set_mapping(imp, {"date": 0, "description": 1, "amount": 2}, actor=board)
    imports.commit(imp, actor=board)
    return {
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory()]),
        "conn": conn,
        "setup": funds.setup_for(conn.pk),
        "import": imp,
    }


def _balance(w, day, cents):
    services.store_balance(w["conn"], BalanceInfo(day, cents), "entered")


def _code_all_but(w, keep: int):
    category = GLCategory.objects.get(key="other_income")
    lines = list(BankTransaction.objects.filter(connection=w["conn"]).order_by("id"))
    for line in lines[keep:]:
        coding.code_line(line, category, actor=w["board"])
    return lines[:keep]


def test_the_two_totals_add_up_to_the_difference(w):
    _balance(w, OCT_END, HOMES * 4000 + 500)  # the bank also holds $5 no line shows
    bench = workbench.build(w["setup"], OCT)
    assert bench.difference == HOMES * 4000 + 500
    assert bench.unmatched_bank_total == HOMES * 4000 and bench.unexplained == 500
    assert bench.unmatched_bank_total + bench.unexplained == bench.difference
    assert len(bench.lines) == HOMES and not any(r["handled"] for r in bench.lines)
    assert bench.words == "bank is $1,765.00 higher than the books"


def test_one_unmatched_line_equal_to_the_difference_is_named(w):
    (left,) = _code_all_but(w, 1)
    _balance(w, OCT_END, HOMES * 4000)
    bench = workbench.build(w["setup"], OCT)
    assert bench.difference == 4000 and bench.unexplained == 0
    kinds = [s["kind"] for s in bench.suggestions]
    assert "single" in kinds
    single = next(s for s in bench.suggestions if s["kind"] == "single")
    assert single["line"].amount_cents == 4000
    only = workbench.build(w["setup"], OCT, workbench.Filters(unmatched_only=True))
    assert [r["line"].pk for r in only.lines] == [left.pk]


def test_two_lines_that_together_make_the_difference(w):
    category = GLCategory.objects.get(key="other_income")
    lines = list(BankTransaction.objects.filter(connection=w["conn"]).order_by("id"))
    services.store_lines(
        w["conn"],
        [TransactionInfo("csv:fee", OCT_END, -1500, "SERVICE CHARGE")],
        source="csv",
        actor=w["board"],
    )
    for line in lines[1:]:
        coding.code_line(line, category, actor=w["board"])
    _balance(w, OCT_END, HOMES * 4000 - 1500)
    bench = workbench.build(w["setup"], OCT)
    assert bench.difference == 4000 - 1500
    assert any(s["kind"] == "pair" for s in bench.suggestions)


def test_lines_twice_from_different_sources_lead_to_the_import(w):
    day = datetime.date(2026, 10, 1)
    services.store_lines(
        w["conn"],
        [TransactionInfo("sfin:x", day, 4000, TEXT)],
        source="simplefin",
        actor=w["board"],
    )
    bench = workbench.build(w["setup"], OCT)
    twice = [s for s in bench.suggestions if s["kind"] == "twice"]
    assert twice and twice[0]["import_id"] == w["import"].pk


def test_a_deposit_suggestion_needs_its_reference(w):
    lot = LotFactory()
    payment = ledger_services.record_payment(
        lot=lot, amount_cents=4000, received_on=datetime.date(2026, 10, 2), actor=w["manager"]
    )
    deposit = acc.create_deposit(
        entry_ids=[payment.pk],
        deposited_on=datetime.date(2026, 10, 2),
        bank_reference="D0099",
        actor=w["board"],
    )
    bench = workbench.build(w["setup"], OCT)
    assert not [s for s in bench.suggestions if s["kind"] == "match"]  # 44 x $40, no reference
    services.store_lines(
        w["conn"],
        [TransactionInfo("csv:d", datetime.date(2026, 10, 3), 4000, "DEPOSIT D0099")],
        source="csv",
        actor=w["board"],
    )
    bench = workbench.build(w["setup"], OCT)
    (match,) = [s for s in bench.suggestions if s["kind"] == "match"]
    assert match["candidate"].object_id == deposit.pk


def test_opening_balance_gap_is_named_on_the_bench_and_the_close(w):
    _code_all_but(w, 0)
    _balance(w, START, 10000)  # the bank had $100 at the start; the books say 0
    _balance(w, OCT_END, 10000 + HOMES * 4000)
    bench = workbench.build(w["setup"], OCT)
    assert bench.difference == 10000
    assert any(s["kind"] == "opening" for s in bench.suggestions)
    rec = next(c for c in close.evaluate_month(OCT).checks if c.key == "reconciliation")
    (item,) = rec.items
    assert item.title == "Operating: bank is $100.00 higher than the books"
    assert "opening balance may be wrong" in item.hint
    assert item.link == reverse("books_workbench", args=[w["conn"].pk]) + f"?period={OCT}"


def test_direction_words():
    assert workbench.direction(-36600) == "books are $366.00 higher than the bank"
    assert workbench.direction(26500) == "bank is $265.00 higher than the books"


def test_the_close_page_shows_the_amount_once_and_the_link(client, w):
    _code_all_but(w, 0)
    _balance(w, OCT_END, HOMES * 4000 + 26500)
    client.force_login(w["board"])
    page = client.get(reverse("books_close") + f"?period={OCT}").content.decode()
    assert "bank is $265.00 higher than the books" in page
    assert "off by $" not in page
    # The exception says the amount once (the reconciliation table has its own column).
    assert "higher than the books</strong> · $265.00" not in page
    assert "Find the difference" in page


def test_who_sees_and_who_matches(client, w):
    lot = LotFactory()
    payment = ledger_services.record_payment(
        lot=lot, amount_cents=4000, received_on=datetime.date(2026, 10, 2), actor=w["manager"]
    )
    deposit = acc.create_deposit(
        entry_ids=[payment.pk],
        deposited_on=datetime.date(2026, 10, 2),
        bank_reference="D0099",
        actor=w["board"],
    )
    services.store_lines(
        w["conn"],
        [TransactionInfo("csv:d", datetime.date(2026, 10, 3), 4000, "DEPOSIT D0099")],
        source="csv",
        actor=w["board"],
    )
    line = BankTransaction.objects.get(bank_id="csv:d")
    url = reverse("books_workbench", args=[w["conn"].pk]) + f"?period={OCT}"
    form = {
        "period": OCT,
        "action": "match",
        "line": line.pk,
        "kind": "deposit",
        "object_id": deposit.pk,
    }
    client.force_login(w["owner"])
    assert client.get(url).status_code in (403, 404)
    assert client.post(url, form).status_code in (403, 404)
    for who in ("manager", "auditor"):
        client.force_login(w[who])
        assert client.get(url).status_code == 200
        assert client.post(url, form).status_code == 403
    client.force_login(w["board"])
    page = client.get(url).content.decode()
    assert "Back to the close checklist" in page and "DEPOSIT D0099" in page
    client.post(url, form)
    event = AuditEvent.objects.get(action="bank_feed.match_confirmed")
    assert event.metadata["object_id"] == deposit.pk
    from ledger.bankfeeds.matching import active_matches

    match = active_matches().get()
    client.post(url, {"period": OCT, "action": "unmatch", "match": match.pk})
    assert not active_matches().exists()
    assert AuditEvent.objects.filter(action="bank_feed.match_undone").exists()
    # Another account's match id is not reachable from this account's page.
    assert (
        client.get(reverse("books_workbench", args=[999999]) + f"?period={OCT}").status_code == 404
    )
