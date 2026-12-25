"""The first year's tax figures say which months they miss (D-PRACTICE-YEAR, #655 point 3)."""

from __future__ import annotations

import datetime
import html

import pytest
from django.urls import reverse

from community.tests.factories import make_member
from ledger.books import funds, tax
from ledger.models import AccountingSetup
from ledger.tests.historic_helpers import import_package, quarter

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 6, 15)
D = datetime.date


def _books_from(day: D | None):
    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on = day
    setup.opening_cash_cents = 0
    setup.save()


@pytest.mark.parametrize("start", [D(2026, 12, 31), D(2027, 1, 1), D(2025, 6, 30), None])
def test_books_that_cover_the_year_say_nothing(start):
    _books_from(start)
    assert tax.missing_months(D(2027, 1, 1), D(2027, 12, 31)) is None


def test_the_worksheet_names_the_missing_months_everywhere(client):
    _books_from(D(2027, 3, 31))
    w = tax.form_1120h(2027)
    assert w["missing"]["months"] == "January to March 2027"
    assert w["missing"]["history"] is None
    assert (
        "The books start on April 1, 2027, so January to March 2027 are not" in w["missing"]["text"]
    )
    assert w["choice"]["tone"] == "warning"
    assert "all three tests pass this year" not in w["choice"]["text"]
    assert "January to March 2027 is missing" in w["choice"]["text"]
    rows = " ".join(" ".join(r) for r in tax.worksheet_rows(w))
    paras = " ".join(str(p) for p in tax.worksheet_paragraphs(w))
    assert w["missing"]["text"] in rows and w["missing"]["text"] in paras
    client.force_login(make_member(board=True))
    page = html.unescape(client.get(reverse("tax_worksheet") + "?year=2027").content.decode())
    assert w["missing"]["text"] in page
    assert "are in this list only when they were recorded here as paid invoices" in page


def test_the_next_year_has_no_warning(client):
    _books_from(D(2027, 3, 31))
    assert tax.missing_months(D(2028, 1, 1), D(2028, 12, 31)) is None


def test_one_missing_month_reads_right():
    _books_from(D(2027, 1, 31))
    m = tax.missing_months(D(2027, 1, 1), D(2027, 12, 31))
    assert m["months"] == "January 2027" and "so January 2027 is not in" in m["text"]


@pytest.mark.parametrize("whole", [True, False])
def test_imported_history_for_all_of_the_months_is_named(whole):
    board = make_member(board=True)
    months = ("2027-01", "2027-02", "2027-03")
    kept = months if whole else months[1:]
    import_package(quarter(kept), kept[0], kept[-1], board)
    _books_from(D(2027, 3, 31))
    m = tax.missing_months(D(2027, 1, 1), D(2027, 12, 31))
    if whole:
        assert m["history"] == {"income": 3 * 660000, "expense": 3 * 100000}
        assert "the imported history has $19,800.00 received and $3,000.00 spent" in m["text"]
    else:
        assert m["history"] is None


def test_a_failed_test_on_part_of_the_year_names_no_other_form():
    _books_from(D(2027, 3, 31))
    w = tax.form_1120h(2027)
    w["sixty"] = {**w["sixty"], "passes": False}
    text = tax.form_choice(w)["text"]
    assert "Check the tests on the whole year before" in text and "File Form 1120 inst" not in text


def test_missing_months_over_new_year_name_both_years():
    _books_from(D(2026, 3, 31))
    m = tax.missing_months(D(2025, 7, 1), D(2026, 6, 30))
    assert m["months"] == "July 2025 to March 2026"
