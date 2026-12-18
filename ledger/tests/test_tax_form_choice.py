"""The tax worksheet states the federal form the association files (D-TAX-FORM,
owner 2026-12-16): rule ``tax.federal_form`` (Form 1120-H by default), the
85% residential test beside the 60% and 90% tests, a warning only when a test
fails, and the Form 1120 comparison folded away."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger.books import close, funds, periods, tax
from ledger.models import AccountingSetup

pytestmark = pytest.mark.django_db

START = datetime.date(2026, 1, 1)


@pytest.fixture
def w():
    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.opening_cash_cents = 0
    setup.save()
    lots = [LotFactory(street_address=f"{n} Lakeview Way") for n in range(1, 21)]
    return {
        "board": make_member(board=True),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(),
        "lots": lots,
        "fy": periods.fiscal_year_of(START),
    }


def _set(key, value, citation="Board minutes 2026-12-16 (fictional)"):
    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


def test_every_lot_counts_as_a_home_by_default(w):
    h = tax.residential_test()
    assert h == {"passes": True, "percent": 100, "homes": 20, "lots": 20, "unknown": []}


def test_the_85_percent_test_counts_listed_lots_out(w):
    numbers = [lot.number for lot in w["lots"]]
    _set("tax.nonresidential_lots", " ".join(str(n) for n in numbers[:3]))
    h = tax.residential_test()
    assert (h["homes"], h["percent"], h["passes"]) == (17, 85, True)  # 85% exactly passes
    from community.models import Lot

    # A number no lot has (a fixed 999 can be a real lot later in a long run).
    with system_access("test"):
        missing = max(Lot.objects.unscoped("test").values_list("number", flat=True)) + 1000
    _set("tax.nonresidential_lots", " ".join(str(n) for n in numbers[:4]) + f" {missing}")
    h = tax.residential_test()  # a number with no lot is listed, not counted
    assert (h["homes"], h["percent"], h["passes"]) == (16, 80, False)
    assert h["unknown"] == [missing]


def test_the_default_form_is_1120h_and_says_so(w):
    sheet = tax.form_1120h(w["fy"])
    c = sheet["choice"]
    assert c["form"] == "Form 1120-H" and c["tone"] == "success" and not c["recorded"]
    assert "all three tests pass" in c["text"] and "default" in c["text"]
    assert sheet["qualifies"]


def test_the_boards_recorded_choice_is_named_with_its_citation(w):
    _set("tax.federal_form", "1120h")
    c = tax.form_1120h(w["fy"])["choice"]
    assert c["recorded"] and "the board's choice" in c["text"]
    assert c["citation"] == "Board minutes 2026-12-16 (fictional)"
    _set("tax.federal_form", "1120")
    c = tax.form_1120h(w["fy"])["choice"]
    assert c["form"] == "Form 1120" and c["tone"] == "info"


def test_a_failed_test_turns_the_choice_into_a_warning(w):
    _set("tax.federal_form", "1120h")
    _set("tax.nonresidential_lots", " ".join(str(lot.number) for lot in w["lots"][:10]))
    sheet = tax.form_1120h(w["fy"])
    c = sheet["choice"]
    assert not sheet["qualifies"]
    assert c["tone"] == "warning" and c["failing"] == ["85%"]
    assert "File Form 1120 instead" in c["text"]
    assert not sheet["comparison"]["rows"][0]["available"]


def test_the_year_close_lists_a_failed_85_percent_test(w):
    _set("tax.nonresidential_lots", " ".join(str(lot.number) for lot in w["lots"][:10]))
    ev = close.evaluate_year(w["fy"])
    check = next(c for c in ev.checks if c.key == "tax_tests")
    assert any(i.key == "eighty_five" for i in check.items)


def test_the_page_pdf_and_csv_show_the_choice_and_three_tests(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("tax_worksheet") + f"?year={w['fy']}").content.decode()
    assert 'data-testid="tax-form-choice"' in page
    assert "Federal tax return: Form 1120-H" in page
    assert "85% test: lots for residences" in page and "20 of 20 lots" in page
    # The comparison is folded away while every test passes.
    assert '<details class="panel" id="form-1120-comparison"' in page
    assert 'data-testid="form-1120-comparison" open' not in page
    assert "Record the board&#x27;s choice" in page or "Record the board's choice" in page
    rows = tax.worksheet_rows(tax.form_1120h(w["fy"]))
    flat = [" ".join(r) for r in rows]
    assert any("Files Form 1120-H" in r for r in flat)
    assert any(r.startswith("85% test") and "pass" in r for r in flat)
    paras = " ".join(str(p[1]) for p in tax.worksheet_paragraphs(tax.form_1120h(w["fy"])))
    assert "Files Form 1120-H" in paras and "85% lots for residences" in paras


def test_a_failing_year_opens_the_comparison(client, w):
    _set("tax.nonresidential_lots", " ".join(str(lot.number) for lot in w["lots"][:10]))
    client.force_login(w["board"])
    page = client.get(reverse("tax_worksheet") + f"?year={w['fy']}").content.decode()
    assert 'data-testid="form-1120-comparison" open' in page
    assert "is not available this year" in page


def test_the_auditor_reads_it_without_the_settings_link_and_owners_never(client, w):
    client.force_login(w["auditor"])
    page = client.get(reverse("tax_worksheet") + f"?year={w['fy']}")
    assert page.status_code == 200
    assert "Record the board" not in page.content.decode()
    client.force_login(w["owner"])
    assert client.get(reverse("tax_worksheet")).status_code in (403, 404)


def test_each_figure_names_its_box_or_line_on_the_2026_form(client, w):
    sheet = tax.form_1120h(w["fy"])
    refs = [r for r, _label, _c in sheet["line_rows"]]
    # The 2026 Form 1120-H's boxes and lines (FORM_URL, checked 2026-12-16).
    assert refs == [
        "Box B",
        "Box C",
        "Box D",
        "Line 2",
        "Line 7",
        "Line 8",
        "Line 15",
        "Line 16",
        "Line 17",
        "Line 18",
        "Line 19",
        "Line 20",
        "Line 22",
    ]
    by = {r: c for r, _l, c in sheet["line_rows"]}
    assert by["Box B"] == sheet["exempt_function_cents"]
    assert by["Box C"] == sheet["ninety"]["qualifying_cents"]
    assert by["Box D"] == sheet["ninety"]["total_cents"]
    assert by["Line 22"] == by["Line 20"] == sheet["tax_cents"]
    assert tax.FORM_URL == "https://www.irs.gov/pub/irs-pdf/f1120h.pdf"
    client.force_login(w["board"])
    page = client.get(reverse("tax_worksheet") + f"?year={w['fy']}").content.decode()
    assert 'href="https://www.irs.gov/pub/irs-pdf/f1120h.pdf"' in page
    assert "Box A" in page and "Residential real estate association" in page
    flat = [" ".join(r) for r in tax.worksheet_rows(sheet)]
    assert any(r.startswith("Box B ") for r in flat) and any(r.startswith("Line 22 ") for r in flat)
    paras = " ".join(str(p[1]) for p in tax.worksheet_paragraphs(sheet))
    assert "Box C:" in paras and tax.FORM_URL in paras


@pytest.mark.parametrize(
    "value",
    ["12-14", "12A", "1 \u00b2", "x", ","],
    ids=["range", "suffix", "other-digit", "word", "punctuation"],
)
def test_only_plain_lot_numbers_are_saved(w, value):
    # 0.125 review EXP-001 / BUG-004: ranges, suffixes and other digits are refused.
    with pytest.raises(ValueError):
        _set("tax.nonresidential_lots", value)
    assert tax.residential_test()["passes"]


def test_a_failing_share_never_reads_as_85_percent(w):
    # 0.125 review BUG-001: 22 of 26 lots is 84.6%: shown as 84%, never "85% · Fail".
    for n in range(21, 27):
        LotFactory(street_address=f"{n} Lakeview Way")
    _set("tax.nonresidential_lots", " ".join(str(lot.number) for lot in w["lots"][:4]))
    h = tax.residential_test()
    assert (h["homes"], h["lots"], h["percent"], h["passes"]) == (22, 26, 84, False)


def test_a_recorded_form_1120_raises_no_close_items(w):
    _set("tax.federal_form", "1120")
    _set("tax.nonresidential_lots", " ".join(str(lot.number) for lot in w["lots"][:10]))
    ev = close.evaluate_year(w["fy"])
    check = next(c for c in ev.checks if c.key == "tax_tests")
    assert check.items == []


def test_a_failing_year_heading_names_no_form_and_the_csv_has_the_link(client, w):
    _set("tax.nonresidential_lots", " ".join(str(lot.number) for lot in w["lots"][:10]))
    client.force_login(w["board"])
    page = client.get(reverse("tax_worksheet") + f"?year={w['fy']}").content.decode()
    assert "<h2>Federal tax return</h2>" in page
    flat = [" ".join(r) for r in tax.worksheet_rows(tax.form_1120h(w["fy"]))]
    assert any(tax.FORM_URL in r for r in flat)


def test_a_recorded_form_1120_reaches_the_exports_calendar_and_overview(w):
    # Aikido PR 186: every reminder names the board's recorded form.
    import datetime as dt

    from governance import govcal
    from ledger import finance_overview as fo

    _set("tax.federal_form", "1120")
    assert tax.chosen_form() == "Form 1120"
    sheet = tax.form_1120h(w["fy"])
    flat = " ".join(" ".join(r) for r in tax.worksheet_rows(sheet))
    assert "Files Form 1120 (the board's choice)" in flat and "for reference" in flat
    paras = " ".join(str(p[1]) for p in tax.worksheet_paragraphs(sheet))
    assert "Files Form 1120 (the board's choice)" in paras
    assert "Form 1120-H reference worksheet (the association files Form 1120)" in paras
    assert flat.startswith("Form 1120-H reference worksheet")
    due = govcal._tax_return(dt.date(2027, 2, 1))[0]
    assert due.title.endswith("(Form 1120)")

    class Ctx:
        today = dt.date(2027, 2, 1)

    assert fo._tax(Ctx()).startswith("Form 1120 for fiscal year")
