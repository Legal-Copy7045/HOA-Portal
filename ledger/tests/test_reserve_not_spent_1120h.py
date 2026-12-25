"""Form 1120-H: money moved to the reserve is not an expenditure (Treas. Reg.
§ 1.528-6(a)), so it stays out of Boxes C and D and is shown on its own line;
and the two 60% figures agree when insurance proceeds came in (review of the
rest of the portal, 2026-12-25, issue 708)."""

import datetime

import pytest

from community.tests.factories import make_member, owned_lot
from core.policy import SYSTEM
from ledger.books import coding, funds, statements, tax
from ledger.books.models import Fund, GLCategory, LineSign
from ledger.models import AccountingSetup, BankConnection, BankTransaction

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    funds.ensure_default_categories()
    board = make_member(board=True)
    owned_lot(street_address="1 Alpha Way")
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2026, 9, 30)
    setup.opening_cash_cents = 100000
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Operating", created_by=board)
    rs = BankConnection.objects.create(provider="file", display_name="Reserve", created_by=board)
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=100000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=500000, actor=SYSTEM)
    return {"board": board, "op": op, "rs": rs, "n": 0}


def _line(w, conn, day, cents, text):
    w["n"] += 1
    return BankTransaction.objects.create(
        connection=conn,
        bank_id=f"line{w['n']}",
        posted_on=day,
        amount_cents=cents,
        description=text,
        source="csv",
    )


def _rule(w, text, sign, key):
    coding.save_rule(
        name=text,
        contains=text,
        sign=sign,
        category=GLCategory.objects.get(key=key),
        actor=w["board"],
        apply_now=False,
    )


def _move_to_reserve(w):
    _rule(w, "SERVICE CHARGE", LineSign.OUT, "bank_fees")
    _rule(w, "TRANSFER TO SAVINGS", LineSign.OUT, "transfer")
    _rule(w, "TRANSFER FROM CHECKING", LineSign.IN, "transfer")
    _line(w, w["op"], datetime.date(2026, 10, 6), -1500, "MONTHLY SERVICE CHARGE")
    _line(w, w["op"], datetime.date(2026, 10, 15), -50000, "TRANSFER TO SAVINGS 1234")
    _line(w, w["rs"], datetime.date(2026, 10, 15), 50000, "TRANSFER FROM CHECKING 9876")
    coding.apply_rules()


def test_money_moved_to_the_reserve_is_not_in_boxes_c_and_d(w):
    _move_to_reserve(w)
    sheet = tax.form_1120h(2026)
    box = {n: c for n, _label, c in sheet["lines"]}
    assert box["D"] == 1500  # the bank fee only
    assert box["C"] == 1500
    assert sheet["ninety"]["total_cents"] == 1500
    # ... and it is still shown, on its own line, for the preparer.
    assert sheet["ninety"]["reserves_cents"] == 50000


def test_the_csv_and_the_pdf_show_the_reserve_on_its_own_line(w):
    _move_to_reserve(w)
    sheet = tax.form_1120h(2026)
    rows = tax.worksheet_rows(sheet)
    assert [tax.RESERVE_LINE, "500.00", ""] in rows
    assert not any("reserves included" in str(cell) for row in rows for cell in row)
    text = " ".join(str(part) for _style, part in tax.worksheet_paragraphs(sheet))
    assert "not an expenditure, Treas. Reg. § 1.528-6(a)" in text and "$500.00" in text


def test_the_page_shows_the_reserve_line_to_the_board(w, client):
    _move_to_reserve(w)
    client.force_login(w["board"])
    from django.urls import reverse

    page = client.get(reverse("tax_worksheet") + "?year=2026").content.decode()
    assert 'data-testid="tax-reserve-moved"' in page
    assert "reserves included" not in page


def test_spending_out_of_the_reserve_counts_in_the_year_it_is_spent(w):
    _rule(w, "BASIN REPAIR", LineSign.OUT, "bank_fees")
    _line(w, w["rs"], datetime.date(2026, 11, 3), -20000, "BASIN REPAIR CO")
    coding.apply_rules()
    box = {n: c for n, _label, c in tax.form_1120h(2026)["lines"]}
    assert box["D"] == 20000


def test_the_statements_60_percent_figure_leaves_out_insurance_proceeds_too(w):
    if not GLCategory.objects.filter(key="insurance_proceeds").exists():
        pytest.fail("the default categories no longer include insurance proceeds")
    _rule(w, "CLAIM PAYMENT", LineSign.IN, "insurance_proceeds")
    _line(w, w["op"], datetime.date(2026, 10, 20), 900000, "CLAIM PAYMENT 77")
    coding.apply_rules()
    sheet = tax.form_1120h(2026)
    figures = statements.tax_worksheet(2026)
    assert figures["passes_60_percent"] == sheet["sixty"]["passes"]
    assert figures["exempt_share_percent"] == sheet["sixty"]["percent"]
