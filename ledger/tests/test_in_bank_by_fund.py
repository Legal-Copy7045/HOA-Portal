"""Finance overview, In the bank by purpose (owner, 2026-12-02): one card per
fund with its books and bank figures side by side (never added together),
the difference with a link to reconcile, the fund's accounts as rows, and
one line of totals; no "Operating fund fund cash". Fictional data only."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest
from django.template.loader import render_to_string

from ledger.bank_position import FEED, HISTORIC, BankFigure
from ledger.finance_overview import fund_cards

pytestmark = pytest.mark.django_db

OCT31 = datetime.date(2026, 10, 31)
NOV30 = datetime.date(2026, 11, 30)


def _row(name, fund, cents=None, on=None, source=FEED, reconcile=""):
    fig = BankFigure(cents, on, source) if cents is not None else None
    return {
        "key": name,
        "name": name,
        "last_four": "1234",
        "fund": fund,
        "bank": fig,
        "bank_label": f"Bank feed, {on:%b %d}" if on else "",
        "reconcile_url": reconcile,
        "connect_url": "",
        "import_url": "",
    }


def _fund(key, label, cash, invested=0):
    return {
        "fund": key,
        "label": label,
        "cash": cash + invested,
        "bank_cash": cash,
        "invested": invested,
        "url": "/finance/accounting/",
    }


FUND = {
    "funds": [
        _fund("operating", "Operating fund", 500000),
        _fund("reserve", "Reserve fund", 900000),
    ],
    "funds_label": "From the books, Dec 1, 2026 (no month closed yet)",
}


def test_two_accounts_in_one_fund_make_one_card():
    bank = {
        "accounts": [
            _row("Operating checking", "operating", 300000, NOV30, reconcile="/rec/1/"),
            _row("Operating savings", "operating", 152000, OCT31),
            _row("Reserve savings", "reserve", 900000, NOV30, source=HISTORIC),
        ]
    }
    out = fund_cards(FUND, bank)
    assert [c["fund"] for c in out["cards"]] == ["operating", "reserve"]
    op, res = out["cards"]
    assert len(op["accounts"]) == 2 and op["bank"] == 452000
    assert op["bank_on"] == OCT31  # the oldest of the fund's figures
    assert op["books"] == 500000 and op["difference"] == 48000
    assert op["reconcile_url"] == "/rec/1/"
    assert res["difference"] == 0
    # Totals: books and bank each, never added together.
    assert out["total"] == {"books": 1400000, "bank": 1352000, "missing": 0}


def test_no_difference_while_an_account_has_no_figure_and_unassigned_accounts_stay():
    bank = {
        "accounts": [
            _row("Operating checking", "operating", 300000, NOV30),
            _row("Operating savings", "operating"),
            _row("New account", ""),
        ]
    }
    out = fund_cards(FUND, bank)
    op = out["cards"][0]
    assert op["missing"] == 1 and op["difference"] is None
    assert out["cards"][-1]["label"] == "Not in the books yet"
    assert len(out["cards"][-1]["accounts"]) == 1


def test_the_card_says_which_figure_is_which_and_the_difference():
    bank = {"accounts": [_row("Operating checking", "operating", 452000, OCT31)]}
    out = fund_cards(FUND, bank)
    html = render_to_string("ledger/_fund_cards.html", {"in_bank": out})
    html += render_to_string("ledger/_fund_total.html", {"in_bank": out})
    assert "In the books" in html and "At the bank" in html
    assert "$480.00 more in the books than the bank's Oct 31 figure" in html
    assert (
        "All funds: $14,000.00 in the books · $4,520.00 at the bank" in html
    )  # bank: operating only
    assert html.count('data-testid="fund-card"') == 2


def test_no_doubled_fund_word():
    text = Path("templates/ledger/finance_overview.html").read_text()
    assert "fund cash" not in text
