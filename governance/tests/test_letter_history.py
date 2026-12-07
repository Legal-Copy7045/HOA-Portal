"""The Annual Board Letter facts sheet and imported history (owner report
2026-12-04): a year wholly in the imported history takes its money facts
from it, a year that straddles the books' start joins history (to the day
before the books start) and the books (from then on) with nothing counted
twice, a year wholly in the books and a portal with no history are
unchanged, the historic basis is named when it differs from the books'
official basis (D138), facts the history cannot give say so, and only the
board opens the draft. Fictional data only; integer cents."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from governance import letter_facts
from governance import presidents_letter as service
from ledger.books import funds
from ledger.historic import services as historic
from ledger.models import AccountingSetup
from ledger.tests import historic_helpers as h

pytestmark = pytest.mark.django_db

INCOME = "1000.00"  # operating assessments each month
INTEREST = "5.00"  # reserve interest each month
LAWN = "400.00"  # operating expense each month
TRANSFER = "100.00"  # operating to reserve each month
RESERVE_BEFORE = 2000000  # cents in the reserve fund before the first month


@pytest.fixture
def w():
    from operations.models import ExpenseCategory

    ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Lawn care"})
    funds.ensure_default_categories()
    pres = make_member(board=True)
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    owner_a = make_member()
    owner_b = make_member()
    for user, lot in ((owner_a, lot_a), (owner_b, lot_b)):
        community.record_ownership(
            person=user.person, lot=lot, start_date=datetime.date(2022, 12, 1), actor=SYSTEM
        )
    community.set_rule(key="dues.monthly_cents", value="15000", citation="Decl. 6.1", actor=SYSTEM)
    return {"pres": pres, "owner_a": owner_a, "lot_a": lot_a, "lot_b": lot_b}


def _months(year, first=1, last=12):
    return [f"{year}-{m:02d}" for m in range(first, last + 1)]


def _tables(months, *, before="2022-12", odd=None, budgets=(), collections=True):
    """Every month: assessments in, lawn care out, a transfer to the reserve
    and reserve interest, with month-end bank balances; ``odd`` months carry
    a distinct income figure (to catch double counting)."""
    lines, balances, colls = [], [h.balance(before, "reserve", "20000.00")], []
    rs = RESERVE_BEFORE
    for m in months:
        income = (odd or {}).get(m, INCOME)
        lines += [
            h.line(m, "operating", "income", "assessments", income),
            h.line(m, "operating", "expense", "lawn-care", LAWN),
            h.line(m, "operating", "transfer_out", "reserve-transfer", TRANSFER, ref=f"T{m}"),
            h.line(m, "reserve", "transfer_in", "reserve-transfer", TRANSFER, ref=f"T{m}"),
            h.line(m, "reserve", "income", "reserve-interest", INTEREST),
        ]
        rs += 10000 + 500
        balances += [h.balance(m, "reserve", f"{rs // 100}.{rs % 100:02d}")]
        if collections:
            colls.append(h.collection(m, "2", "2", "1", "150.00", "0.00", "0", "150.00"))
    tables = {"lines": lines, "balances": balances, "collections": colls}
    if budgets:
        tables["budgets"] = list(budgets)
    if not colls:
        del tables["collections"]
    return tables


def _import(tables, start, end, actor, basis="accrual"):
    from django.core.files.uploadedfile import SimpleUploadedFile

    data = historic.build_zip(tables, start=start, end=end, basis=basis)
    with h.clean_scan():
        record = historic.upload(
            SimpleUploadedFile("historic.zip", data, content_type="application/zip"), actor=actor
        )
    h.map_all(record, actor)
    view = historic.preview(record)
    return historic.commit(record, expect=view.fingerprint(), actor=actor)


def _start_books(day):
    setup = AccountingSetup.get()
    setup.opening_cash_on = day
    setup.opening_cash_cents = 0
    setup.save()


def _assess(year, months):
    from ledger import services as ledger

    for m in months:
        ledger.post_monthly_assessments(year=year, month=m, actor=SYSTEM)


def _items(sheet) -> dict:
    return {i["key"]: i for s in sheet["sections"] for i in s["items"]}


def _facts(sheet) -> dict:
    return {k: i["value"] for k, i in _items(sheet).items()}


MONEY_KEYS = (
    "income_actual",
    "spending_actual",
    "operating_income",
    "operating_spending",
    "reserve_contributions",
    "operating_result",
    "reserve_added",
    "reserve_interest",
    "reserve_spent",
)


# --- A year wholly in the imported history --------------------------------------------------


def test_a_year_wholly_in_history_takes_every_money_fact_from_it(w):
    budgets = [
        h.budget_row(2023, None, "operating", "income", "assessments", "12000.00"),
        h.budget_row(2023, None, "operating", "expense", "lawn-care", "4500.00"),
        h.budget_row(2023, None, "reserve", "transfer_in", "reserve-transfer", "1200.00"),
        h.budget_row(2024, None, "operating", "income", "assessments", "13200.00"),
        h.budget_row(2024, None, "operating", "expense", "lawn-care", "5000.00"),
        h.budget_row(2024, None, "reserve", "transfer_in", "reserve-transfer", "1500.00"),
    ]
    _import(_tables(_months(2023), budgets=budgets), "2022-12", "2023-12", w["pres"])
    sheet = letter_facts.build(2023)
    f, items = _facts(sheet), _items(sheet)
    assert sheet["history"] == "history"
    # Budget against actual: 12 x ($1,000.00 + $5.00) in; 12 x ($400.00 + $100.00) out.
    assert f["income_budget"] == "$12,000.00"
    assert f["spending_budget"] == "$5,700.00"
    assert f["income_actual"] == "$12,060.00"
    assert f["spending_actual"] == "$6,000.00"
    assert len(f["largest_variances"]) == 1
    assert f["largest_variances"][0].endswith(
        "$4,800.00 against a budget of $4,500.00 ($300.00 over)"
    )
    assert items["income_budget"]["note"] == "budget from imported history"
    # The operating fund: $12,000.00 - $4,800.00 - $1,200.00 to reserves.
    assert f["operating_income"] == "$12,000.00"
    assert f["operating_spending"] == "$4,800.00"
    assert f["reserve_contributions"] == "$1,200.00"
    assert f["operating_result"] == "$6,000.00"
    assert items["operating_result"]["label"] == "Operating result (surplus)"
    assert f["year_closed"] == "Not kept in the portal"
    # The reserve fund from the imported bank balances.
    assert f["reserve_start"] == "$20,000.00"
    assert f["reserve_end"] == "$21,260.00"
    assert f["reserve_added"] == "$1,200.00"
    assert f["reserve_interest"] == "$60.00"
    assert f["reserve_spent"] == "$0.00"
    # Per-home facts the history cannot give say so; the month-end count it has is used.
    assert f["homes"] == "2"
    assert f["homes_current"] == "1"
    assert f["assessments_collected"].startswith("Not in the imported history")
    assert "assessments_charged" not in f and "collection_rate" not in f
    assert f["owner_credits"].startswith("Not in the imported history")
    assert "imported history does not list" in f["special_assessments"]
    # The coming year's budget from the imported history; no per-home amount in it.
    assert f["next_budget_status"] == "From the imported history"
    assert f["next_budget_income"] == "$13,200.00"
    assert f["next_budget_spending"] == "$6,500.00"
    assert f["next_reserve_contribution"] == "$1,500.00"
    assert f["next_assessment"].startswith("Not in the imported history")
    assert f["plan_contribution"].startswith("No reserve plan in the portal")
    for key in MONEY_KEYS:
        assert items[key]["note"] == "from imported history", key


def test_a_partial_history_year_says_how_many_months(w):
    _import(_tables(_months(2023, 1, 6)), "2022-12", "2023-06", w["pres"])
    items = _items(letter_facts.build(2023))
    assert items["income_actual"]["note"] == "from imported history (6 of 12 months)"
    assert items["income_actual"]["value"] == "$6,030.00"


# --- A year that straddles the books' start -------------------------------------------------


def test_a_year_straddling_the_books_start_joins_history_and_books(w):
    # History January to October 2024; the books start on September 30, so
    # October is the books' (its imported figure, $7,777.00, must not count).
    tables = _tables(_months(2024, 1, 10), before="2023-12", odd={"2024-10": "7777.00"})
    _import(tables, "2023-12", "2024-10", w["pres"])
    _start_books(datetime.date(2024, 9, 30))
    _assess(2024, (10, 11, 12))  # 2 homes x 3 x $150.00 in the books
    s = letter_facts.span(datetime.date(2024, 1, 1), datetime.date(2024, 12, 31), 2024)
    assert s.mode == "combined" and s.books_from == datetime.date(2024, 10, 1)
    assert [m.month.month for m in s.months] == list(range(1, 10))
    sheet = letter_facts.build(2024)
    f, items = _facts(sheet), _items(sheet)
    assert sheet["history"] == "combined"
    # Income: 9 x ($1,000.00 + $5.00) imported + $900.00 in the books.
    assert f["budget_adopted"] == "No"
    assert f["income_actual"] == "$9,945.00"
    assert f["spending_actual"] == "$3,600.00"
    assert f["operating_income"] == "$9,900.00"
    assert f["operating_spending"] == "$3,600.00"
    assert f["reserve_contributions"] == "$900.00"
    assert f["operating_result"] == "$5,400.00"
    assert f["reserve_start"] == "$20,000.00"
    assert f["reserve_added"] == "$900.00"
    assert f["reserve_interest"] == "$45.00"
    for key in ("income_actual", "operating_income", "reserve_added"):
        assert items[key]["note"] == "imported history and the books", key
    # The homes' accounts in the portal hold the books' months: used, and said.
    assert f["assessments_charged"] == "$900.00"
    assert items["assessments_charged"]["note"] == letter_facts.PORTAL_HOMES_NOTE


def test_no_double_counting_at_the_boundary(w):
    """Every imported month the books also cover is left out: the year's
    figure is the imported months before the books' first month plus the
    books, whatever the imported later months say."""
    late = dict.fromkeys(_months(2024, 10, 12), "9999.00")
    tables = _tables(_months(2024, 1, 12), before="2023-12", odd=late)
    _import(tables, "2023-12", "2024-12", w["pres"])
    _start_books(datetime.date(2024, 9, 30))
    _assess(2024, (10, 11, 12))
    f = _facts(letter_facts.build(2024))
    assert f["income_actual"] == "$9,945.00"
    assert f["operating_income"] == "$9,900.00"
    # Moving the start a month on moves exactly one month from history to the books.
    _start_books(datetime.date(2024, 10, 31))
    f = _facts(letter_facts.build(2024))
    # 10 imported months (October's $9,999.00 now counts) + November and December's $600.00.
    assert f["operating_income"] == "$19,599.00"


# --- The basis (D138) -----------------------------------------------------------------------


def test_the_historic_basis_is_named_when_it_differs_from_the_books(w):
    _import(_tables(_months(2023)), "2022-12", "2023-12", w["pres"], basis="modified_cash")
    items = _items(letter_facts.build(2023))
    note = items["income_actual"]["note"]
    assert note.startswith("from imported history (")
    assert "imported months: modified cash basis" in note
    assert "the books' official basis: accrual basis" in note


def test_the_same_basis_is_not_mentioned(w):
    _import(_tables(_months(2023)), "2022-12", "2023-12", w["pres"], basis="accrual")
    assert _items(letter_facts.build(2023))["income_actual"]["note"] == "from imported history"


# --- Unchanged: a year wholly in the books, no history at all ------------------------------


def test_a_year_wholly_in_the_books_is_unchanged_by_history(w):
    _start_books(datetime.date(2024, 9, 30))
    _assess(2025, range(1, 13))
    before = letter_facts.build(2025)
    _import(_tables(_months(2024, 1, 9), before="2023-12"), "2023-12", "2024-09", w["pres"])
    after = letter_facts.build(2025)
    assert after == before
    assert after["history"] == ""
    assert _facts(after)["assessments_charged"] == "$3,600.00"


def test_no_history_at_all_keeps_the_sheet_as_before(w):
    _start_books(datetime.date(2024, 12, 31))
    _assess(2025, range(1, 13))
    sheet = letter_facts.build(2025)
    assert sheet["history"] == ""
    assert not any("note" in i for i in _items(sheet).values())
    f = _facts(sheet)
    assert f["assessments_charged"] == "$3,600.00"
    assert f["budget_adopted"] == "No"
    assert "plan_contribution" not in f


# --- Privacy and permissions unchanged ------------------------------------------------------


def test_the_history_sheet_holds_no_personal_data(w):
    _import(_tables(_months(2023)), "2022-12", "2023-12", w["pres"])
    sheet = letter_facts.build(2023)
    terms = letter_facts.personal_terms()
    for text in letter_facts.all_text(sheet):
        assert not letter_facts.find_personal(text, terms), text
    for item in _items(sheet).values():
        assert not letter_facts.find_personal(item.get("note", ""), terms)


def test_the_board_sees_the_notes_and_nobody_else_opens_the_draft(client, w):
    _import(_tables(_months(2023)), "2022-12", "2023-12", w["pres"])
    letter = service.start(2023, actor=w["pres"])
    assert letter.facts["history"] == "history"
    client.force_login(w["pres"])
    page = client.get(reverse("presidents_letter", args=[letter.pk])).content.decode()
    assert 'data-testid="facts-history"' in page
    assert "From imported history" in page
    others = [
        w["owner_a"],
        make_member(roles=[Role.MANAGER]),
        make_member(roles=[Role.ARC_REVIEWER]),
        make_member(roles=[Role.AUDITOR]),
    ]
    for user in others:
        client.force_login(user)
        for name, args in (
            ("presidents_letter", [letter.pk]),
            ("presidents_letter_pdf", [letter.pk]),
            ("presidents_letters", []),
        ):
            response = client.get(reverse(name, args=args))
            assert response.status_code in (403, 404), (name, user)
        response = client.post(reverse("presidents_letter_action", args=[letter.pk, "refresh"]))
        assert response.status_code in (403, 404)
        with pytest.raises(PermissionDenied):
            service.refresh_facts(letter, actor=user)
