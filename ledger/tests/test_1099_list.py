"""Year-end 1099 list (vendor tax forms, 0.55): the threshold rule, what is
left out (card payments, reimbursements, corporations), totals by paid date,
the filing CSV, the January checklist and who may see what. Fictional data."""

from __future__ import annotations

import csv
import datetime
import io
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.my_items import items_for
from ledger import accounting as acc
from ledger.books import tax
from operations.models import (
    ExpenseCategory,
    Invoice,
    InvoicePayment,
    Vendor,
    VendorProfile,
)

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()  # the clock stays on this day (conftest)
YEAR = TODAY.year - 1


@pytest.fixture
def w():
    return {
        "board": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory()]),
        "cat": ExpenseCategory.objects.create(code="5100", name="Grounds"),
    }


def _vendor(name, *, entity="smllc", vendor_type="landscaping", w9=True, last4="0003"):
    vendor = Vendor.objects.create(
        name=name, active=True, address="1 Demo Lane\nNowhere, PA 19000", w9_on_file=w9
    )
    VendorProfile.objects.create(
        vendor=vendor,
        status="active",
        vendor_type=vendor_type,
        entity_type=entity,
        legal_name=f"{name} LLC",
        approved_at=timezone.now(),
        w9_received_on=datetime.date(YEAR, 2, 1) if w9 else None,
        tin_type="ein",
        tin_last4=last4 if w9 else "",
    )
    return vendor


def _pay(w, vendor, cents, *, on=None, method="check"):
    inv = Invoice.objects.create(
        vendor=vendor,
        number=f"P-{Invoice.objects.count() + 1}",
        invoice_date=on or datetime.date(YEAR, 6, 1),
        amount_cents=abs(cents),
        category=w["cat"],
        entered_by=w["manager"],
        state="paid",
    )
    InvoicePayment.objects.create(
        invoice=inv,
        paid_on=on or datetime.date(YEAR, 6, 1),
        method=method,
        amount_cents=cents,
        recorded_by=w["board"],
    )
    return inv


def _names(year=YEAR):
    return [r["vendor"].name for r in tax.vendor_1099s(year)]


def test_the_threshold_is_the_rule_and_reaching_it_counts(w):
    a = _vendor("At (demo)")
    b = _vendor("Below (demo)")
    _pay(w, a, 200000)
    _pay(w, b, 199999)
    assert _names() == ["At (demo)"]
    community.set_rule(
        key="accounting.1099_threshold_cents",
        value="60000",
        citation="IRS Instructions for Forms 1099-MISC and 1099-NEC (demo)",
        actor=w["board"],
    )
    assert _names() == ["At (demo)", "Below (demo)"]


def test_totals_are_by_paid_date_in_the_calendar_year(w):
    v = _vendor("Dated (demo)")
    _pay(w, v, 150000, on=datetime.date(YEAR, 12, 31))
    _pay(w, v, 150000, on=datetime.date(YEAR + 1, 1, 2))
    assert _names() == []
    _pay(w, v, 60000, on=datetime.date(YEAR, 1, 1))
    assert [r["total_cents"] for r in tax.vendor_1099s(YEAR)] == [210000]


def test_card_payments_are_left_out_and_shown(w):
    v = _vendor("Card (demo)")
    _pay(w, v, 150000)
    _pay(w, v, 300000, method="card")
    row = acc.vendor_1099_totals(YEAR)[0]
    assert (row["total_cents"], row["card_cents"], row["listed"]) == (150000, 300000, False)
    data = acc.vendor_1099_csv(YEAR, actor=w["board"]).decode()
    assert "3000.00" in data and "Paid by card" in data


@pytest.mark.parametrize(
    ("entity", "vendor_type", "listed"),
    [
        ("c_corp", "landscaping", False),
        ("s_corp", "professional", False),
        ("llc_c", "contractor", False),
        ("exempt", "other", False),
        ("c_corp", "attorney", True),  # attorneys' fees whatever the entity
        ("smllc", "landscaping", True),
        ("individual", "professional", True),
        ("", "contractor", True),  # unknown: counted, so the treasurer reviews it
        ("smllc", "supplier", False),  # goods only
    ],
)
def test_non_reportable_entity_types_are_left_out(w, entity, vendor_type, listed):
    v = _vendor("Entity (demo)", entity=entity, vendor_type=vendor_type)
    _pay(w, v, 500000)
    assert (_names() == ["Entity (demo)"]) is listed
    assert acc.vendor_1099_totals(YEAR)[0]["over"]


def test_the_filing_csv_has_one_row_per_vendor_and_never_a_whole_tin(w):
    v = _vendor("Filer (demo)", last4="0007")
    _pay(w, v, 250000)
    data = tax.filing_csv(YEAR, actor=w["board"]).decode()
    rows = list(csv.reader(io.StringIO(data)))
    assert rows[0] == tax.FILING_HEADER
    row = dict(zip(rows[0], rows[1], strict=True))
    assert row["Recipient Name"] == "Filer (demo) LLC"
    assert (row["TIN Type"], row["TIN Last 4 (match to the W-9)"]) == ("EIN", "0007")
    assert (row["Address"], row["City"], row["State"], row["ZIP"]) == (
        "1 Demo Lane",
        "Nowhere",
        "PA",
        "19000",
    )
    assert row["1099-NEC Box 1 Nonemployee Compensation"] == "2500.00"
    event = AuditEvent.objects.get(action="tax.exported")
    assert event.metadata["format"] == "1099_csv" and event.metadata["count"] == 1
    assert "Filer" not in str(event.metadata)
    # The auditor reads the list but not even the last four digits.
    data = tax.filing_csv(YEAR, actor=w["auditor"]).decode()
    assert "0007" not in data
    for who in ("manager", "owner"):
        with pytest.raises(PermissionDenied):
            tax.filing_csv(YEAR, actor=w[who])


def test_iris_rows_carry_the_tin_type_and_w9_name_but_no_tin(w):
    v = _vendor("Iris (demo)")
    _pay(w, v, 250000)
    row = tax.iris_rows(YEAR)[0]
    assert (row[4], row[5], row[6]) == ("EIN", "", "Iris (demo) LLC")


def test_rents_and_other_income_keep_their_own_box_in_every_export(w):
    v = _vendor("Two boxes (demo)")
    _pay(w, v, 250000)  # services
    for code, cents in (("6100", 120000), ("6200", 30000)):
        cat = ExpenseCategory.objects.create(code=code, name=f"Category {code}")
        _pay({**w, "cat": cat}, v, cents)
    for key, value in (
        ("tax.1099_rent_categories", "6100"),
        ("tax.1099_misc_categories", "6100 6200"),  # a code on both lists is rent
    ):
        community.set_rule(
            key=key, value=value, citation="Tax preparer's advice (demo)", actor=w["board"]
        )
    row = tax.vendor_1099s(YEAR)[0]
    assert (row["nec_cents"], row["rent_cents"], row["other_cents"]) == (250000, 120000, 30000)
    data = tax.filing_csv(YEAR, actor=w["board"]).decode()
    header, line = list(csv.reader(io.StringIO(data)))
    filed = dict(zip(header, line, strict=True))
    assert filed["1099-MISC Box 1 Rents"] == "1200.00"
    assert filed["1099-MISC Box 3 Other Income"] == "300.00"
    iris = [dict(zip(tax.IRIS_HEADER, r, strict=True)) for r in tax.iris_rows(YEAR)]
    assert [(r["Form Type"], r["Box 1 Amount"], r["Box 3 Amount"]) for r in iris] == [
        ("1099-NEC", "2500.00", ""),
        ("1099-MISC", "1200.00", "300.00"),
    ]
    text = "\n".join(str(t) for _style, t in tax.recipient_paragraphs(YEAR))
    assert "Box 1 Rents: $1,200.00" in text
    assert "Box 3 Other income (or the box your preparer names): $300.00" in text


@pytest.mark.parametrize(
    ("typed", "parts"),
    [
        ("1 Demo Lane\nNowhere, PA 19000", ("1 Demo Lane", "Nowhere", "PA", "19000")),
        ("1 Demo Lane, Nowhere, PA 19000-1234", ("1 Demo Lane", "Nowhere", "PA", "19000-1234")),
        ("PO Box 1\nSuite 2\nNowhere PA 19000", ("PO Box 1, Suite 2", "Nowhere", "PA", "19000")),
        ("Somewhere abroad", ("Somewhere abroad", "", "", "")),
    ],
)
def test_addresses_are_split_for_filing_services(typed, parts):
    assert tax.split_address(typed) == parts


def test_the_january_checklist(w, client):
    v = _vendor("Missing (demo)", w9=False)
    Vendor.objects.filter(pk=v.pk).update(w9_on_file=False)
    _pay(w, v, 250000)
    steps = tax.checklist_1099(YEAR)
    assert steps[0]["done"] is False and "Missing (demo) LLC" in steps[0]["detail"]
    assert steps[3]["done"] is False
    tax.filing_csv(YEAR, actor=w["board"])
    assert tax.checklist_1099(YEAR)[3]["done"] is True
    jan = datetime.date(YEAR + 1, 1, 10)
    items = tax.my_items(w["board"], jan)
    assert [i.title for i in items] == [f"Forms 1099 for {YEAR}: due January 31"]
    assert items[0].due == datetime.date(YEAR + 1, 1, 31) and "1 without a W-9" in items[0].detail
    assert tax.my_items(w["board"], datetime.date(YEAR + 1, 2, 1)) == []
    for who in ("manager", "auditor", "owner"):
        assert tax.my_items(w[who], jan) == []
    # Wired into My items (next January: board seats are dated, so not a past one).
    next_jan = datetime.date(YEAR + 2, 1, 10)
    with mock.patch("django.utils.timezone.localdate", return_value=next_jan):
        titles = [i.title for i in items_for(w["board"])]
    assert f"Forms 1099 for {YEAR + 1}: due January 31" in titles
    client.force_login(w["board"])
    # A list from before rents had their own: the step links to where they go.
    community.set_rule(
        key="tax.1099_misc_categories",
        value="6200",
        citation="Tax preparer's advice (demo)",
        actor=w["board"],
    )
    page = client.get(reverse("tax_worksheet")).content.decode()
    assert "checklist-1099" in page and "1099 list CSV" in page
    assert "move it to the rents list" in page and "#rule-tax.1099_rent_categories" in page
    response = client.get(reverse("tax_download") + f"?year={YEAR}&format=1099_csv")
    assert response.status_code == 200 and response["Content-Type"].startswith("text/csv")
    for who, status in (("manager", 403), ("owner", 403), ("auditor", 200)):
        client.force_login(w[who])
        assert client.get(reverse("tax_worksheet")).status_code == status


def test_a_box_below_zero_is_left_empty_in_the_irs_file(w, monkeypatch):
    """Catch-up #524: a prior year's check voided this year."""
    v = _vendor("Below zero (demo)")
    _pay(w, v, 250000)
    row = tax.vendor_1099s(YEAR)[0] | {"rent_cents": 120000, "other_cents": -30000}
    monkeypatch.setattr(tax, "vendor_1099s", lambda *a, **k: [row])
    misc = [dict(zip(tax.IRIS_HEADER, r, strict=True)) for r in tax.iris_rows(YEAR)][1]
    assert (misc["Box 1 Amount"], misc["Box 3 Amount"]) == ("1200.00", "")


def test_the_checklist_names_pennsylvanias_copy_and_the_irs_access_code(w):
    steps = {s["label"]: s for s in tax.checklist_1099(YEAR, today=datetime.date(YEAR + 1, 1, 10))}
    copy = steps[f"Pennsylvania's copy of each form it asks for filed by January 31, {YEAR + 1}"]
    assert copy["done"] is None and "myPATH" in copy["detail"]
    assert "may mail the copy" in copy["detail"] and "PO Box" not in copy["detail"]
    assert any("access code" in label for label in steps)


def test_the_checklist_asks_about_tax_withheld_from_vendors_outside_pennsylvania(w):
    (step,) = [s for s in tax.checklist_1099(YEAR) if "withheld" in s["label"]]
    assert step["done"] is None and "$5,000" in step["detail"]


@pytest.mark.parametrize(("start_year", "asked"), [(YEAR, True), (YEAR - 1, False), (None, False)])
def test_the_portals_first_year_asks_for_the_managers_payments(w, start_year, asked):
    from ledger.models import AccountingSetup

    if start_year:
        setup, _ = AccountingSetup.objects.get_or_create(pk=1)
        AccountingSetup.objects.filter(pk=setup.pk).update(
            opening_cash_on=datetime.date(start_year, 4, 1)
        )
    labels = [s["label"] for s in tax.checklist_1099(YEAR)]
    assert (f"Vendor payments made outside the portal in {YEAR} added" in labels) is asked


def test_the_calendar_asks_about_the_irs_access_code_in_november():
    from governance import govcal

    (due,) = govcal.TOPICS["iris_access"].due(datetime.date(2026, 11, 2))
    assert due.due_on == datetime.date(2026, 12, 1) and "access code" in due.title
