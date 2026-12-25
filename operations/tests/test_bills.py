"""Upload a bill, check what was read, save a draft invoice (D-BILL-READ).

Every AI call is a fake (``core.ai.read_bill`` or ``_generate_json``
replaced), and the bills are made up here with fictional values.
"""

from __future__ import annotations

import datetime
import logging

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import ai, ai_usage, features, my_items
from core.policy import SYSTEM
from core.scoping import system_access
from documents import attachments as attachments_mod
from documents.models import Attachment, ScanResult
from documents.services import DocumentError
from operations import bill_reader, bills, pdf_text, reimbursements, services, spending
from operations.demo_files import attach_sample_invoice, text_pdf
from operations.models import (
    BillReading,
    BillState,
    Contract,
    ExpenseCategory,
    Invoice,
    ReimbursementClaim,
    Vendor,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

LAWNS = "Pretend Lawns LLC (test)"
ADDRESS = "PO Box 100, Nowhere, PA 19000"
DAY = datetime.date(2026, 6, 10)


def bill_pdf(*lines, name="bill.pdf") -> SimpleUploadedFile:
    """A made-up one-page bill with its own text."""
    lines = lines or (
        LAWNS, "Invoice PL-207", "Dated June 10, 2026", "Total due $1,250.00", ADDRESS
    )  # fmt: skip
    return text_pdf(name, lines)


def scanned(word="Scanned") -> SimpleUploadedFile:
    """A bill whose own text says nothing: the answer has nothing to fit."""
    return bill_pdf(word)


def answer(**over) -> dict:
    """What a well-behaved model returns for that bill."""
    values = {
        "document_kind": "bill",
        "vendor_name": LAWNS,
        "invoice_number": "PL-207",
        "invoice_date": "2026-06-10",
        "due_date": "2026-07-10",
        "period_start": "",
        "period_end": "",
        "new_charges": "$1,250.00",
        "previous_balance": "",
        "amount_due": "1,250.00",
        "currency": "USD",
        "summary": "June mowing",
        "pay_to_name": LAWNS,
        "pay_to_address": ADDRESS,
        "bank_details": "no",
        "payment_change": "no",
        "already_paid": "no",
        "bills_in_file": "1",
        **{k: v for k, v in over.items() if not isinstance(v, tuple)},
    }
    raw = {k: {"value": v, "confidence": 95} for k, v in values.items()}
    for key, value in over.items():
        if isinstance(value, tuple):
            raw[key] = {"value": value[0], "confidence": value[1]}
    return raw


@pytest.fixture
def reader(monkeypatch):
    """AI on, the scan clean, and the model's answer in ``reader.raw``."""

    class Fake:
        raw = answer()
        error = None
        calls = 0

        def __call__(self, data, content_type):
            self.calls += 1
            if self.error:
                raise self.error
            return self.raw

    fake = Fake()
    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *a: True)
    monkeypatch.setattr(ai, "read_bill", fake)
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (ScanResult.CLEAN, "test"))
    return fake


@pytest.fixture
def w():
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory()]),
        "vendor": Vendor.objects.create(name=LAWNS, address=ADDRESS),
        "cat": ExpenseCategory.objects.create(code="5200", name="Landscaping"),
        "other": ExpenseCategory.objects.create(code="5300", name="Insurance"),
    }


def _invoice(w, number="PL-150", cents=90_000, day=DAY - datetime.timedelta(days=40), **kw):
    fields = {"vendor": w["vendor"], "category": w["cat"], "actor": w["board"], **kw}
    return services.create_invoice(number=number, invoice_date=day, amount_cents=cents, **fields)


def _fields(w, **over):
    return {
        "vendor": w["vendor"],
        "number": "PL-207",
        "invoice_date": DAY,
        "amount_cents": 125_000,
        "category": w["cat"],
        **over,
    }


def _found(reading, w, **over):
    f = _fields(w, **over)
    return bills.warnings(
        reading,
        vendor=f["vendor"],
        number=f["number"],
        amount_cents=f["amount_cents"],
        invoice_date=f["invoice_date"],
        user=w["board"],
    )


def _ticks(found):
    return {g: bills.token(found, g) for g in (bills.PAYMENT, bills.DUPLICATE)}


def _post(w, **over):
    return {
        "vendor": w["vendor"].pk,
        "number": "PL-207",
        "invoice_date": "2026-06-10",
        "amount_cents": "1,250.00",
        "category": w["cat"].pk,
        "fund": "operating",
        **over,
    }


# --- The reader: the model's answer is hostile data -------------------------------------------


def test_a_bill_is_read_into_checked_values():
    bill = bill_reader.clean(answer(period_start="2026-06-01", period_end="2026-06-30"))
    assert (bill.vendor_name, bill.invoice_number) == (LAWNS, "PL-207")
    assert (bill.invoice_date, bill.due_date) == (DAY, datetime.date(2026, 7, 10))
    assert bill.total_cents == 125_000 and bill.month == datetime.date(2026, 6, 1)
    assert bill.unclear == () and bill.warnings == ()
    assert bill_reader.BillRead.from_json(bill.as_json()) == bill


@pytest.mark.parametrize(
    "raw",
    [None, [], "x", {}, {"new_charges": "5"}, {"new_charges": {"value": 5, "confidence": 99}}],
)
def test_a_malformed_answer_gives_nothing(raw):
    bill = bill_reader.clean(raw)
    assert bill.total_cents is None and bill.vendor_name == ""


@pytest.mark.parametrize(
    "value",
    ["-5.00", "1e6", "1,250.5", "1.250,00", "12,50.00", "1250 dollars", "0", "9,999,999.00"],
)
def test_amounts_are_exact_or_left_out(value):
    bill = bill_reader.clean(answer(new_charges=value, amount_due=""))
    assert bill.total_cents is None


def test_unsure_values_are_left_out_and_named():
    bill = bill_reader.clean(
        answer(vendor_name=(LAWNS, 40), invoice_number=("PL-207", 10), due_date="07/10/2026")
    )
    assert bill.vendor_name == "" and bill.invoice_number == "" and bill.due_date is None
    assert {"vendor_name", "invoice_number", "due_date"} <= set(bill.unclear)


def test_dates_that_make_no_sense_are_left_out():
    bill = bill_reader.clean(answer(due_date="2026-01-01"))
    assert bill.due_date is None and "due_date" in bill.unclear
    assert bill_reader.clean(answer(invoice_date="2031-01-01")).invoice_date is None
    backwards = answer(period_start="2026-06-30", period_end="2026-06-01")
    assert bill_reader.clean(backwards).period_start is None


@pytest.mark.parametrize(
    ("charges", "before", "due", "total"),
    [
        ("100.00", "", "100.00", 10_000),
        ("100.00", "50.00", "150.00", 10_000),  # a balance carried over is not this bill's
        ("", "50.00", "150.00", 10_000),
        ("100.00", "50.00", "100.00", 10_000),  # the earlier balance was paid
        ("100.00", "", "130.00", None),  # unexplained: never guessed
        ("100.00", "", "80.00", None),
        ("", "", "", None),
        ("", "", ("100.00", 20), None),
    ],
)
def test_only_this_bills_own_charges(charges, before, due, total):
    bill = bill_reader.clean(answer(new_charges=charges, previous_balance=before, amount_due=due))
    assert bill.total_cents == total
    assert (total is None) == ("total_cents" in bill.unclear) or not (charges or due)


def test_an_earlier_balance_is_never_dropped_in_silence():
    raw = answer(new_charges="150.00", previous_balance="50.00", amount_due="150.00")
    bill = bill_reader.clean(raw)
    assert bill.total_cents == 15_000
    assert "doesn't include it" in " ".join(bill.warnings)


def test_an_unsure_earlier_balance_leaves_the_amount_to_the_person():
    raw = answer(new_charges="", previous_balance=("50.00", 20), amount_due="150.00")
    bill = bill_reader.clean(raw)
    assert bill.total_cents is None and "total_cents" in bill.unclear


def test_another_currency_is_never_read_as_dollars():
    bill = bill_reader.clean(answer(currency="EUR"))
    assert bill.total_cents is None and "total_cents" in bill.unclear


def test_values_missing_from_the_files_own_text_are_left_out():
    text, whole = bill_reader.own_text(bill_pdf().read(), "application/pdf")
    assert whole
    good = bill_reader.clean(answer(), text=text)
    assert good.total_cents == 125_000 and good.invoice_number == "PL-207"
    made_up = bill_reader.clean(
        answer(invoice_number="PL-999", new_charges="9,250.00", amount_due="9,250.00"), text=text
    )
    assert made_up.total_cents is None and made_up.invoice_number == ""
    assert {"total_cents", "invoice_number"} <= set(made_up.unclear)
    # Part of a larger amount is not that amount.
    part = bill_reader.clean(answer(new_charges="250.00", amount_due="250.00"), text=text)
    assert part.total_cents is None


def test_a_scanner_apps_footer_is_not_the_bills_text():
    footer = bill_pdf("Scanned with a made-up phone app", "Scanned with a made-up phone app")
    text, whole = bill_reader.own_text(footer.read(), "application/pdf")
    assert whole and "Scanned" in text
    assert bill_reader.clean(answer(), text=text).total_cents == 125_000


def test_a_pdf_that_cannot_be_read_to_its_end_is_never_taken_as_a_scan(monkeypatch):
    data = bill_pdf().read()
    text, whole = pdf_text.pdf_text(data)
    assert whole and "PL-207" in text
    assert pdf_text.pdf_text(b"%PDF-1.4 broken") == ("", False)
    monkeypatch.setattr(pdf_text, "SECONDS", 0.001)
    assert pdf_text.pdf_text(data) == ("", False)
    bill = bill_reader.clean(answer(), text="", whole=False)
    assert "payment_change" in bill.unclear and bill.total_cents == 125_000
    # What was read before it stopped still counts.
    cut = bill_reader.clean(answer(), text="Our bank details have been changed", whole=False)
    assert cut.payment_change


@pytest.mark.parametrize(
    ("over", "key"),
    [
        ({"pay_to_address": "PO Box 7, Nowhere, PA 19000"}, "pay_to_address"),
        ({"pay_to_name": "Somebody Else"}, "pay_to_name"),
        ({"pay_to_address": ""}, "pay_to_address"),
        ({"pay_to_address": None}, "pay_to_address"),
        ({"vendor_name": ""}, "vendor_name"),
    ],
)
def test_an_answer_the_files_own_text_does_not_bear_out_is_unclear(over, key):
    text, _whole = bill_reader.own_text(bill_pdf().read(), "application/pdf")
    assert key in bill_reader.clean(answer(**over), text=text).unclear
    assert bill_reader.clean(answer(), text=text).unclear == ()


@pytest.mark.parametrize(
    ("data", "content_type"),
    [(b"%PDF-1.4\n%%EOF\n", "application/pdf"), (b"\x89PNG\r\n\x1a\n", "image/png")],
)
def test_a_scan_or_photo_has_no_text_to_compare(data, content_type):
    assert bill_reader.own_text(data, content_type)[0] == ""


@pytest.mark.parametrize(
    "value",
    [
        "Acct 123456789012",
        "Routing 021000021 mowing",
        "SSN 123-45-6789",
        "4111 1111 1111 1111",
        "4111.1111.1111.1111",
        "1234\u20135678\u20139012\u20133456",
        "EIN 12.3456789",
        "SSN 123\u201145\u20116789",
        "Acct 12345678",
        "Routing 0210 00021",
        "Pretend checking 12345678",
    ],
)
def test_account_card_and_tax_numbers_are_never_kept(value):
    bill = bill_reader.clean(answer(summary=value, pay_to_address=value, invoice_number="1" * 16))
    assert bill.summary == bill.pay_to_address == bill.invoice_number == ""
    assert "1111" not in str(bill.as_json()) and "123456" not in str(bill.as_json())


@pytest.mark.parametrize("value", ["123-45-6789", "12-3456789", "4111.1111.1111.1111"])
def test_an_invoice_number_in_a_tax_or_card_numbers_form_is_refused(value):
    bill = bill_reader.clean(answer(invoice_number=value))
    assert bill.invoice_number == "" and "invoice_number" in bill.unclear


@pytest.mark.parametrize(
    "value",
    ["Mowing 06/01/2026-06/30/2026", "June 1 - 30, 2026", "Policy 2026-07-01 to 2027-07-01"],
)
def test_dates_are_not_private_numbers(value):
    assert bill_reader.clean(answer(summary=value)).summary == value


@pytest.mark.parametrize(
    "words",
    [
        "Our payment details have changed", "Please use our new bank account details",
        "Our bank details have been changed", "Our remittance address has been updated",
        "We have changed our bank", "We have moved to a new bank", "We changed banks",
        "Please use our new account", "New account details below", "Our bank-details have changed",
        "Our bank details: changed", "We have updated our bank details",
        "Payment instructions have recently been updated",
        "Our bank account has changed", "Updated remittance address below",
        "Our remittance address is now PO Box 7", "Please update our banking information",
        "Send payments to our new address", "Please use the new account below", "We've moved!",
        "Please use the following account from now on",
    ],
)  # fmt: skip
def test_words_of_a_payment_change_count_whatever_the_model_says(words):
    text = f"Pretend Lawns PL-207 total 1,250.00. {words}. Thank you."
    assert bill_reader.clean(answer(), text=text).payment_change
    assert not bill_reader.clean(answer(), text=text.replace(words, "")).payment_change


@pytest.mark.parametrize(
    "words",
    [
        "Replaced each changed bulb",
        "each moved tree",
        "Statement of account\nUpdated 12/01/2026",
        "New sod on the basin bank",
        "Payment terms net 30",
        "Please update your service address",
    ],
)
def test_ordinary_words_are_no_payment_change(words):
    text = f"Pretend Lawns PL-207\n{words}\nTotal 1,250.00"
    assert not bill_reader.clean(answer(), text=text).payment_change


@pytest.mark.parametrize("value", ["", "maybe", "Yes."])
def test_an_answer_that_is_not_a_no_is_never_taken_as_no(value):
    bill = bill_reader.clean(answer(payment_change=value))
    assert bill.payment_change or "payment_change" in bill.unclear


@pytest.mark.parametrize(
    "value", ["Pretend Bank 12345678", "Pretend 41-11 11-11 11-11 11-11", "Pretend 1234 5678"]
)
def test_a_name_never_keeps_a_long_number(value):
    bill = bill_reader.clean(answer(vendor_name=value, pay_to_name=value))
    assert bill.vendor_name == bill.pay_to_name == ""
    assert {"vendor_name", "pay_to_name"} <= set(bill.unclear)


@pytest.mark.parametrize("value", ["24/7/365 Plumbing", "Water savings program 2026"])
def test_an_ordinary_name_with_figures_is_kept(value):
    assert bill_reader.clean(answer(vendor_name=value, summary=value)).vendor_name == value
    assert not bill_reader.holds_private_number(value)


@pytest.mark.parametrize(
    "words",
    [
        "Pay by ACH: Routing number on request",
        "Zelle to pay@example.test",
        "Wire details:",
        "ABA/Routing #: 111111111 Account #: 22222222",
        "Routing: 111111111",
        "SWIFT: PRETUS33",
        "Pay by ACH to account on file",
    ],
)
def test_printed_bank_details_count_whatever_the_model_says(words):
    text = f"Pretend Lawns PL-207 total 1,250.00. {words}"
    assert bill_reader.clean(answer(), text=text).bank_details
    assert not bill_reader.clean(answer(), text=text.replace(words, "")).bank_details


def test_a_change_past_the_text_limit_is_never_a_full_reading():
    from operations.demo_files import text_pdf

    lines = ["Pretend filler line " * 20] * 600 + ["Our bank details have changed"]
    text, whole = bill_reader.own_text(text_pdf("b.pdf", lines).read(), "application/pdf")
    assert text and not whole
    bill = bill_reader.clean(answer(), text=text, whole=whole)
    assert "payment_change" in bill.unclear


def test_a_number_cut_short_is_not_the_bills_number():
    text = "Pretend Lawns Invoice PL-207 Total 1,250.00"
    assert bill_reader.clean(answer(), text=text).invoice_number == "PL-207"
    for wrong in ("PL-20", "07", "PL-207" * 2_000):
        bill = bill_reader.clean(answer(invoice_number=wrong), text=text)
        assert bill.invoice_number == "" and "invoice_number" in bill.unclear


def test_a_masked_copy_keeps_no_name_from_a_bill():
    from core import maskcopy

    read = dict.fromkeys(bill_reader.TEXT_LIMITS, "alice")
    assert "alice" not in maskcopy._json_scrub(read).values()


def test_the_pdf_reader_gets_no_setting_of_the_portals(monkeypatch):
    from core.child_env import loader_env
    from operations import pdf_text

    monkeypatch.setenv("DJANGO_SECRET_KEY", "test-value-not-real")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/pretend/lib")
    handed = []

    def run(args, **kwargs):
        handed.append(kwargs["env"])
        return pdf_text.subprocess.CompletedProcess(args, 0, stdout=b"")

    monkeypatch.setattr(pdf_text.subprocess, "run", run)
    pdf_text.pdf_text(b"x")
    assert handed == [loader_env()] and set(handed[0]) == {"LD_LIBRARY_PATH"}


def test_an_endless_number_is_no_amount():
    text = "Pretend Lawns PL-207 total 1,250.00 and 1" + ",111" * 2000
    assert bill_reader.clean(answer(), text=text).total_cents == 125_000
    assert bill_reader.parse_cents("1" + ",111" * 2000) is None


def test_half_a_character_is_never_stored(w, reader):
    reader.raw = answer(summary="Mow\ud800ing")
    reading = bills.upload(scanned(), actor=w["manager"])
    reading.refresh_from_db()
    assert reading.state == BillState.READ
    assert bills.bill_of(reading).summary == "Mow ing"


def test_a_file_that_is_no_bill_says_so():
    assert "doesn't look like a bill" in " ".join(
        bill_reader.clean(answer(document_kind="other")).warnings
    )


def test_what_the_bill_itself_warns_about():
    raw = answer(
        document_kind="statement",
        previous_balance="50.00",
        amount_due="1,300.00",
        already_paid="yes",
        bills_in_file="3",
    )
    text = " ".join(bill_reader.clean(raw).warnings)
    for words in ("statement of account", "already paid", "$50.00 from an earlier", "3 bills"):
        assert words in text
    assert "credit" in " ".join(bill_reader.clean(answer(document_kind="credit")).warnings)
    assert "quote" in " ".join(bill_reader.clean(answer(document_kind="quote")).warnings)


def test_a_warning_counts_even_when_the_model_is_unsure():
    raw = answer(payment_change=("yes", 5), bank_details=("yes", 5))
    bill = bill_reader.clean(raw)
    assert bill.payment_change and bill.bank_details


def test_only_the_bill_and_a_fixed_instruction_are_sent(monkeypatch):
    sent = {}

    def fake(parts, schema, *, timeout, feature, **kwargs):
        sent.update(parts=parts, feature=feature)
        return answer()

    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *a: True)
    monkeypatch.setattr(ai, "_generate_json", fake)
    assert bill_reader.read(bill_pdf().read(), "bill.pdf").total_cents == 125_000
    assert sent["feature"] == "bill" and "bill" in ai_usage.FEATURES
    assert sent["parts"][0] == {"text": ai.BILL_PROMPT} and len(sent["parts"]) == 2
    assert set(sent["parts"][1]) == {"inline_data"}
    csv = b"Month,Total\nJune 2026,1250.00\nInvoice,PL-207\nVendor,Pretend Lawns\n"
    assert bill_reader.read(csv, "bill.csv").total_cents == 125_000
    assert set(sent["parts"][1]) == {"text"}
    with pytest.raises(ai.AIError):
        bill_reader.read(b"MZ\x00", "bill.exe")


# --- Upload: scanned first, private, nothing entered --------------------------------------------


def test_upload_reads_the_bill_and_enters_nothing(w, reader, caplog):
    caplog.set_level(logging.INFO)
    reading = bills.upload(bill_pdf(), actor=w["manager"])
    assert reading.state == BillState.READ and reader.calls == 1
    assert not Invoice.objects.exists() and Vendor.objects.count() == 1
    event = AuditEvent.objects.get(action="invoice.bill_read")
    assert "vendor_name" in event.metadata["fields"]
    said = str(event.metadata) + caplog.text
    for value in (LAWNS, "PL-207", "1,250", "125000", "PO Box"):
        assert value not in said


@pytest.mark.parametrize("scan", [ScanResult.ERROR, ScanResult.UNSCANNED])
def test_a_file_without_a_clean_scan_is_never_sent(w, reader, monkeypatch, scan):
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (scan, "test"))
    reading = bills.upload(bill_pdf(), actor=w["board"])
    assert reading.state == BillState.NOT_SCANNED and reader.calls == 0


def test_an_infected_or_wrong_file_is_refused_and_nothing_kept(w, reader, monkeypatch):
    with pytest.raises(DocumentError):
        bills.upload(SimpleUploadedFile("bill.pdf", b"MZ not a pdf"), actor=w["board"])
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (ScanResult.INFECTED, "test"))
    with pytest.raises(DocumentError):
        bills.upload(bill_pdf(), actor=w["board"])
    assert not BillReading.objects.exists() and reader.calls == 0


def test_ai_off_or_failing_leaves_hand_entry(client, w, reader, monkeypatch):
    reader.error = ai.AIError("This month's AI limit is reached.")
    failed = bills.upload(bill_pdf(), actor=w["board"])
    assert failed.state == BillState.FAILED and "AI limit" in failed.message
    monkeypatch.setattr(ai, "api_key", lambda: "")
    off = bills.upload(bill_pdf(), actor=w["board"])
    assert off.state == BillState.AI_OFF
    client.force_login(w["board"])
    page = client.get(reverse("invoice_bill", args=[off.pk])).content.decode()
    assert "enter the details by hand" in page and "What the bill says" not in page
    other = _post(w, number="H-1")
    # The same file is waiting twice here: that has to be confirmed.
    form = client.post(reverse("invoice_bill", args=[off.pk]), other)
    token = form.context["cautions"][0]["token"]
    done = client.post(
        reverse("invoice_bill", args=[off.pk]), {**other, "confirm_duplicate": token}
    )
    inv = Invoice.objects.get(number="H-1")
    assert done["Location"] == reverse("invoice_detail", args=[inv.pk])


def test_reading_again_after_a_failure(client, w, reader):
    reader.error = ai.AIError("busy")
    reading = bills.upload(bill_pdf(), actor=w["board"])
    reader.error = None
    client.force_login(w["manager"])
    client.post(reverse("invoice_bill_action", args=[reading.pk, "again"]))
    reading.refresh_from_db()
    assert reading.state == BillState.READ and reading.message == ""
    with pytest.raises(bills.BillError):
        bills.read_again(reading, actor=w["board"])
    assert reader.calls == 2


def test_a_slower_failed_try_never_replaces_a_good_reading(w, reader):
    reader.error = ai.AIError("busy")
    reading = bills.upload(bill_pdf(), actor=w["board"])
    stale = BillReading.objects.get(pk=reading.pk)
    reader.error, reader.raw = None, answer(payment_change="yes")
    bills.read_again(reading, actor=w["board"])
    events = AuditEvent.objects.filter(action="invoice.bill_read").count()
    reader.error = ai.AIError("busy")
    bills.read_again(stale, actor=w["board2"])  # began before the good one ended
    reading.refresh_from_db()
    assert reading.state == BillState.READ and bills.bill_of(reading).payment_change
    assert AuditEvent.objects.filter(action="invoice.bill_read").count() == events


@pytest.mark.parametrize("scan", [ScanResult.ERROR, ScanResult.INFECTED])
def test_a_file_that_cannot_be_opened_is_not_linked(client, w, reader, monkeypatch, scan):
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (ScanResult.ERROR, "test"))
    reading = bills.upload(bill_pdf(), actor=w["board"])
    monkeypatch.setattr(attachments_mod, "current_scan", lambda att: scan)
    bills.read_again(reading, actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("invoice_bill", args=[reading.pk])).content.decode()
    assert 'data-testid="open-bill"' not in page and "until its malware scan passes" in page
    assert ("ask the vendor for a new copy" in page) == (scan == ScanResult.INFECTED)


def test_start_from_bytes_keeps_the_same_rules(w, reader):
    reading = bills.start(bill_pdf().read(), "bill.pdf", actor=w["board"])
    assert reading.state == BillState.READ
    assert bills.check_url(reading) == reverse("invoice_bill", args=[reading.pk])
    with pytest.raises(PermissionDenied):
        bills.start(bill_pdf().read(), "bill.pdf", actor=w["owner"])


# --- What the form starts with --------------------------------------------------------------------


def test_the_vendors_usual_expense_line_and_fund(w, reader):
    _invoice(w, "PL-1", category=w["other"])
    _invoice(w, "PL-2", fund="reserve")
    _invoice(w, "PL-3", fund="reserve")
    Invoice.objects.update(state="approved")
    _invoice(w, "PL-4", category=w["other"], day=DAY)  # a draft no one has checked
    got = bills.suggest(bills.upload(bill_pdf(), actor=w["board"]))
    assert got["initial"]["vendor"] == w["vendor"].pk and got["exact"]
    assert got["initial"]["category"] == w["cat"].pk and got["initial"]["fund"] == "reserve"
    assert got["initial"]["amount_cents"] == 125_000


def test_the_contract_suggests_the_line_of_a_first_bill(w, reader):
    contract = Contract.objects.create(
        vendor=w["vendor"], title="Mowing", category=w["other"], schedule="monthly",
        amount_cap_cents=200_000, starts_on=DAY.replace(day=1), citation="2026-01",
        state="active", entered_by=w["board"],
    )  # fmt: skip
    got = bills.suggest(bills.upload(bill_pdf(), actor=w["board"]))["initial"]
    assert got["contract"] == contract.pk and got["category"] == w["other"].pk


@pytest.mark.parametrize(
    ("name", "matched", "exact"),
    [
        ("PRETEND LAWNS, L.L.C. (Test)", True, True),
        ("Pretend Lawns", True, False),
        ("Someone Else Paving", False, False),
        ("", False, False),
    ],
)
def test_vendors_are_matched_never_created(w, name, matched, exact):
    vendor, same = bills.match_vendor(name)
    assert (vendor is not None, same) == (matched, exact)
    assert Vendor.objects.count() == 1


def test_two_close_vendors_are_left_to_the_person(w):
    Vendor.objects.create(name="Pretend Lawns West (test)")
    assert bills.match_vendor("Pretend Lawns") == (None, False)
    Vendor.objects.update(active=False)
    assert bills.match_vendor(LAWNS) == (None, False)


def test_a_bill_without_a_number_uses_its_date(w, reader):
    reader.raw = answer(invoice_number="")
    got = bills.suggest(bills.upload(bill_pdf(), actor=w["board"]))
    assert got["initial"]["number"] == "Bill 2026-06-10" and "number" in got["why"]


@pytest.mark.parametrize(
    ("start", "end", "months"),
    [
        ("2026-06-15", "2027-06-15", 12),
        ("2026-07-01", "2027-06-30", 12),
        ("2026-06-01", "2026-06-30", 0),  # one month: an ordinary cost
        ("2026-03-01", "2026-05-31", 0),  # already over: not paid ahead
    ],
)
def test_only_a_cost_paid_ahead_gets_a_period(w, reader, start, end, months):
    reader.raw = answer(period_start=start, period_end=end)
    got = bills.suggest(bills.upload(bill_pdf(), actor=w["board"]))["initial"]
    assert got.get("covers_months", 0) == months


# --- Payment details that differ --------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "key"),
    [
        ({"pay_to_address": "99 Other St, Elsewhere, PA 19999"}, "pay_to_address"),
        ({"pay_to_name": "Quick Collections"}, "pay_to_name"),
        ({"payment_change": "yes"}, "payment_change"),
        ({"vendor_name": "Pretend Lawn Service"}, "vendor_name"),
        ({"pay_to_address": ("PO Box 9, Elsewhere, PA 19999", 60)}, "pay_to_unclear"),
        ({"pay_to_address": "PO Box 7781 1234567890, Elsewhere, PA 19999"}, "pay_to_unclear"),
        ({"pay_to_name": ("Quick Collections", 30)}, "pay_to_unclear"),
        ({"payment_change": "perhaps"}, "pay_to_unclear"),
        ({"bank_details": "yes"}, "bank_details"),
    ],
)
def test_different_payment_details_must_be_confirmed(w, reader, over, key):
    reader.raw = answer(**over)
    reading = bills.upload(scanned(), actor=w["board"])
    found = _found(reading, w)
    assert key in {c.key for c in found if c.group == bills.PAYMENT}
    with pytest.raises(bills.BillError):
        bills.confirm(reading, confirmed={}, actor=w["board"], **_fields(w))
    assert not Invoice.objects.exists()
    inv = bills.confirm(reading, confirmed=_ticks(found), actor=w["board"], **_fields(w))
    reading.refresh_from_db()
    assert key in reading.flags.split(",") and inv.state == "draft"
    w["vendor"].refresh_from_db()
    assert w["vendor"].address == ADDRESS  # the vendor's record never changes


@pytest.mark.parametrize(
    "address", ["P.O. Box 100\nNowhere PA 19000-1234", "PO BOX 100, NOWHERE, PA 19000", ADDRESS]
)
def test_the_same_address_written_differently_is_fine(w, reader, address):
    reader.raw = answer(pay_to_address=address)
    assert _found(bills.upload(scanned(), actor=w["board"]), w) == []


@pytest.mark.parametrize(
    "address",
    [
        "450 Elm St, PO Box 88, Elsewhere NJ 07001 Ref 19104",
        "450 Fraud Ave, Nowhere PA 19104",
        "450 Elm St Apt 9, Nowhere PA 19104",
        "PO Box 450, Nowhere PA 19104",
        "450 Elm St, Nowhere PA",
        "450 Elm Ln, Nowhere PA 19104",
        "450A Elm St, Nowhere PA 19104",
        "c/o Someone Else, 450 Elm St, Nowhere PA 19104",
    ],
)
def test_a_look_alike_address_is_different(address):
    record = "450 Elm Street, Nowhere, PA 19104"
    assert not bills.same_address(address, record)
    assert bills.same_address("450 ELM ST., Nowhere PA 19104-0001", record)


def test_a_vendor_without_an_address_is_asked_about_once(w, reader):
    Vendor.objects.update(address="")
    w["vendor"].refresh_from_db()
    reading = bills.upload(bill_pdf(), actor=w["manager"])
    assert [c.key for c in _found(reading, w)] == ["address_unknown"]


def test_a_box_covers_only_the_warnings_it_was_shown_with(w, reader):
    reader.raw = answer(payment_change="yes")
    reading = bills.upload(bill_pdf(), actor=w["board"])
    first = _ticks(_found(reading, w))
    other = Vendor.objects.create(name="Someone Else (test)")
    with pytest.raises(bills.BillError):
        bills.confirm(reading, confirmed=first, actor=w["board"], **_fields(w, vendor=other))


def test_bank_details_are_asked_about_until_the_board_approved_some(w, reader):
    reader.raw = answer(bank_details="yes")
    reading = bills.upload(bill_pdf(), actor=w["manager"])
    assert any("can't tell whether they changed" in n for n in bills.notes(reading))
    found = _found(reading, w)
    assert [c.key for c in found] == ["bank_details"]
    inv = bills.confirm(reading, confirmed=_ticks(found), actor=w["manager"], **_fields(w))
    later = {"number": "PL-300", "invoice_date": DAY + datetime.timedelta(days=30)}
    again = bills.upload(bill_pdf(LAWNS, "another month"), actor=w["manager"])
    inv.refresh_from_db()
    # Approved by no one, or by the system: still not known.
    Invoice.objects.filter(pk=inv.pk).update(state="approved")
    assert [c.key for c in _found(again, w, **later)] == ["bank_details"]
    Invoice.objects.filter(pk=inv.pk).update(state="draft")
    inv.refresh_from_db()
    services.INVOICE.apply(inv, "submit", actor=w["manager"])
    services.approve(inv, note="Called them", actor=w["board"])
    # Still asked each time (a swapped account can't be seen), but no longer
    # a warning the board must answer.
    found = _found(again, w, **later)
    assert [c.key for c in found] == ["bank_compare"]
    ticks = _ticks(found)
    second = bills.confirm(again, confirmed=ticks, actor=w["manager"], **_fields(w, **later))
    assert bills.approver_warnings(second) == []


def test_a_vendor_record_changed_lately_is_a_warning(w, reader):
    fields = {"name": LAWNS, "address": "PO Box 7781, Elsewhere, PA 19999"}
    reader.raw = answer(pay_to_address=fields["address"])
    reading = bills.upload(scanned(), actor=w["manager"])
    assert [c.key for c in _found(reading, w)] == ["pay_to_address"]
    # Making the record match the bill doesn't make the question go away.
    services.save_vendor(vendor=w["vendor"], actor=w["manager"], **fields)
    assert [c.key for c in _found(reading, w)] == ["vendor_changed"]


def test_a_number_used_before_is_named(client, w, reader):
    inv = _invoice(w, "PL-207", 125_000, DAY)
    services.INVOICE.apply(inv, "void", actor=w["board"], note="Wrong amount")
    reading = bills.upload(bill_pdf(), actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("invoice_bill", args=[reading.pk])).content.decode()
    assert "bill-number-taken" in page and "a number can be used once" in page
    assert ">Void<" in page.split("bill-number-taken")[1][:600]


def test_an_address_the_board_approved_is_known_next_time(w, reader):
    reader.raw = answer(pay_to_address="PO Box 7, Lockbox City, PA 19111")
    reading = bills.upload(scanned(), actor=w["manager"])
    ticks = _ticks(_found(reading, w))
    inv = bills.confirm(reading, confirmed=ticks, actor=w["manager"], **_fields(w))
    later = {"number": "PL-300", "invoice_date": DAY + datetime.timedelta(days=30)}
    again = bills.upload(scanned("Another"), actor=w["manager"])
    assert {c.key for c in _found(again, w, **later)} == {"pay_to_address"}
    services.INVOICE.apply(inv, "submit", actor=w["manager"])
    services.approve(inv, note="Called them", actor=w["board"])
    assert _found(again, w, **later) == []


# --- Duplicates -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("number", "cents", "days", "certain"),
    [
        ("INV PL 0207", 500, 300, None),
        ("Invoice PL-207", 500, 300, True),
        ("PL-206", 125_000, 5, False),
        ("PL-206", 125_000, 30, None),  # a monthly bill of the same amount
        ("PL-206", 99_000, 1, None),
    ],
)
def test_bills_already_entered_are_found(w, number, cents, days, certain):
    _invoice(w, number, cents, DAY - datetime.timedelta(days=days))
    found = bills.possible_duplicates(
        vendor=w["vendor"], number="PL-207", amount_cents=125_000, invoice_date=DAY
    )
    assert [d.certain for d in found] == ([] if certain is None else [certain])


def test_void_invoices_never_count(w):
    inv = _invoice(w, "PL-207", 125_000, DAY)
    services.INVOICE.apply(inv, "void", actor=w["board"], note="Entered twice")
    assert not bills.possible_duplicates(vendor=w["vendor"], number="PL-207")


def test_the_same_bill_under_another_vendor(w):
    other = Vendor.objects.create(name="Look Alike Lawns (test)")
    _invoice(w, "PL-207", 125_000, DAY, vendor=other)
    found = bills.possible_duplicates(vendor=w["vendor"], number="PL-207", amount_cents=125_000)
    assert len(found) == 1 and "another vendor" in found[0].text


def test_the_same_file_uploaded_twice(w, reader):
    first = bills.upload(bill_pdf(), actor=w["board"])
    second = bills.upload(bill_pdf(), actor=w["board2"])
    assert [c.key for c in _found(second, w)] == ["duplicate"]
    bills.set_aside(second, actor=w["board2"])
    assert _found(first, w) == []
    bills.confirm(first, confirmed={}, actor=w["board"], **_fields(w))
    third = bills.upload(bill_pdf(), actor=w["board"])
    assert "very same file" in _found(third, w, number="X-1", amount_cents=1)[0].text


def test_a_members_expense_claim_for_the_same_bill(w):
    with system_access("test"):
        person = w["board2"].person
        claim = ReimbursementClaim.objects.create(
            claimant=person, submitted_by=w["board2"], amount_cents=125_000,
            spent_on=DAY, payee="Pretend Lawns", category=w["cat"], description="Paid by card",
        )  # fmt: skip
    asked = {"vendor": w["vendor"], "amount_cents": 125_000, "invoice_date": DAY}
    for user in (None, w["board"]):
        assert [d.kind for d in bills.possible_duplicates(**asked, user=user)] == ["claim"]
    assert not bills.possible_duplicates(**asked, user=w["owner"])  # not theirs to see
    reimbursements.withdraw(claim, actor=w["board2"])
    assert not bills.possible_duplicates(**asked)


@pytest.mark.parametrize("name", ["PostGrid", "DocuPost", "Stripe, Inc."])
def test_costs_the_portal_books_by_itself(w, reader, name):
    vendor = Vendor.objects.create(name=name)
    reader.raw = answer(vendor_name=name, pay_to_name="", pay_to_address="")
    found = _found(bills.upload(scanned(), actor=w["board"]), w, vendor=vendor)
    assert [(c.key, c.group) for c in found] == [("service_posted", bills.DUPLICATE)]


def test_postgrids_bill_goes_to_its_own_page_and_makes_no_second_invoice(client, w, reader):
    """D-SEND-AUTHORIZES: each mailing is invoiced as it is sent."""
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    vendor = Vendor.objects.create(name="PostGrid")
    reader.raw = answer(vendor_name="PostGrid Inc.", pay_to_name="", pay_to_address="")
    reading = bills.upload(bill_pdf(), actor=w["board"])
    client.force_login(w["board"])
    sent = client.get(reverse("invoice_bill", args=[reading.pk]))
    assert sent["Location"] == f"{reverse('postgrid_bill')}?reading={reading.pk}"
    assert client.get(sent["Location"]).status_code == 200
    for chosen in (vendor, w["vendor"]):
        found = _found(reading, w, vendor=chosen)
        with pytest.raises(bills.BillError, match="monthly bill"):
            bills.confirm(
                reading, confirmed=_ticks(found), actor=w["board"], **_fields(w, vendor=chosen)
            )
    assert not Invoice.objects.exists()


# --- Confirming, and what the board sees ----------------------------------------------------------


def test_a_vendor_whose_name_only_starts_like_the_card_processor(w, reader):
    vendor = Vendor.objects.create(name="Stripe-Rite Markings (test)", address=ADDRESS)
    reader.raw = answer(vendor_name=vendor.name, pay_to_name="")
    assert _found(bills.upload(bill_pdf(), actor=w["board"]), w, vendor=vendor) == []


def test_the_board_is_told_when_a_bill_was_not_read(client, w, reader):
    reader.error = ai.AIError("busy")
    reading = bills.upload(bill_pdf(), actor=w["manager"])
    found = _found(reading, w)
    assert [c.key for c in found] == ["unread"]
    inv = bills.confirm(reading, confirmed=_ticks(found), actor=w["manager"], **_fields(w))
    services.INVOICE.apply(inv, "submit", actor=w["manager"])
    with pytest.raises(services.OperationsError):
        services.approve(inv, actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert "could not read this bill" in page


def test_confirming_makes_one_draft_with_the_bill_attached(client, w, reader):
    client.force_login(w["manager"])
    sent = client.post(reverse("invoice_bill_upload"), {"file": bill_pdf()})
    reading = BillReading.objects.get()
    url = reverse("invoice_bill", args=[reading.pk])
    assert sent["Location"] == url
    page = client.get(url).content.decode()
    assert 'value="PL-207"' in page and 'value="1250.00"' in page and "From the bill" in page
    assert not Invoice.objects.exists()
    done = client.post(url, _post(w))
    inv = Invoice.objects.get()
    assert done["Location"] == reverse("invoice_detail", args=[inv.pk])
    assert (inv.state, inv.amount_cents, inv.entered_by) == ("draft", 125_000, w["manager"])
    assert not inv.approvals.exists() and spending.has_clean_file(inv)
    assert client.get(url)["Location"] == done["Location"]
    client.post(url, _post(w, number="PL-208"))  # a second click makes no second invoice
    assert Invoice.objects.count() == 1
    with pytest.raises(bills.BillError):
        bills.confirm(reading, confirmed={}, actor=w["board"], **_fields(w, number="PL-209"))


def test_a_refused_file_leaves_no_invoice(w, reader, monkeypatch):
    reading = bills.upload(bill_pdf(), actor=w["board"])
    monkeypatch.setattr(attachments_mod, "scan", lambda f: (ScanResult.INFECTED, "test"))
    with pytest.raises(bills.BillError):
        bills.confirm(reading, confirmed={}, actor=w["board"], **_fields(w))
    reading.refresh_from_db()
    assert not Invoice.objects.exists() and reading.invoice_id is None


def test_the_page_asks_again_when_a_warning_is_not_confirmed(client, w, reader):
    reader.raw = answer(payment_change="yes")
    reading = bills.upload(bill_pdf(), actor=w["board"])
    url = reverse("invoice_bill", args=[reading.pk])
    client.force_login(w["board"])
    page = client.post(url, _post(w))
    assert page.status_code == 200 and not Invoice.objects.exists()
    assert "Read the warnings" in page.content.decode()
    client.post(url, _post(w, confirm_payment=page.context["cautions"][0]["token"]))
    assert Invoice.objects.count() == 1


def test_names_on_a_bill_are_never_markup(client, w, reader):
    evil = "Pretend Lawns LLC (test) <img src=x onerror=alert(1)>"
    reader.raw = answer(vendor_name=evil, pay_to_name=evil, pay_to_address=evil, summary=evil)
    reading = bills.upload(bill_pdf(), actor=w["board"])
    assert "vendor" in bills.suggest(reading)["why"]  # shown in a field's help text
    client.force_login(w["board"])
    for url in (reverse("invoice_bill", args=[reading.pk]), reverse("invoices")):
        page = client.get(url).content.decode()
        assert "<img src=x" not in page and "&lt;img src=x" in page


def test_the_board_sees_a_confirmed_warning_and_must_say_why(client, w, reader):
    reader.raw = answer(payment_change="yes")
    reading = bills.upload(bill_pdf(), actor=w["manager"])
    ticks = _ticks(_found(reading, w))
    inv = bills.confirm(
        reading, confirmed=ticks, actor=w["manager"], **_fields(w, amount_cents=130_000)
    )
    services.INVOICE.apply(inv, "submit", actor=w["manager"])
    inv.refresh_from_db()
    assert "bill_payment_change" in spending.warning_keys(inv)
    client.force_login(w["board"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert "payment details have changed" in page
    assert "read $1,250.00, but $1,300.00 was entered" in page
    with pytest.raises(services.OperationsError):
        services.approve(inv, actor=w["board"])
    services.approve(inv, note="Confirmed by phone", actor=w["board"])
    inv.refresh_from_db()
    assert inv.state == "approved"


def test_a_contract_never_pre_approves_a_confirmed_warning(w, reader):
    contract = services.create_contract(
        vendor=w["vendor"], title="Mowing", category=w["cat"], schedule="monthly",
        amount_cap_cents=200_000, starts_on=DAY.replace(day=1), citation="2026-01",
        actor=w["manager"],
    )  # fmt: skip
    services.approve_contract(contract, note="Minutes of June 1", actor=w["board"])
    states = []
    for number, flags in (("W-1", "vendor_changed"), ("W-2", "")):
        inv = services.create_invoice(
            actor=w["manager"], **_fields(w, number=number, contract=contract)
        )
        attach_sample_invoice(inv, w["manager"])
        Invoice.objects.filter(pk=inv.pk).update(entry_flags=flags)
        inv.refresh_from_db()
        services.INVOICE.apply(inv, "submit", actor=w["manager"])
        inv.refresh_from_db()
        states.append((inv.state, inv.contract_period))
    # The month's second bill needs the board too, although the first holds no period.
    assert states == [("pending_approval", ""), ("pending_approval", "")]


def test_an_uploaded_bill_is_approved_like_a_typed_in_invoice(w, reader):
    def new_contract(title):
        contract = services.create_contract(
            vendor=w["vendor"], title=title, category=w["cat"], schedule="monthly",
            amount_cap_cents=200_000, starts_on=DAY.replace(day=1), citation="2026-01",
            actor=w["manager"],
        )  # fmt: skip
        services.approve_contract(contract, note="Minutes of June 1", actor=w["board"])
        contract.refresh_from_db()
        assert contract.state == "active"
        return contract

    def uploaded(number, **over):
        reading = bills.upload(bill_pdf(), actor=w["manager"])
        fields = _fields(w, number=number, **over)
        found = bills.warnings(
            reading, user=w["manager"],
            **{k: fields[k] for k in ("vendor", "number", "amount_cents", "invoice_date")},
        )  # fmt: skip
        ticks = {g: bills.token(found, g) for g in (bills.PAYMENT, bills.DUPLICATE)}
        return bills.confirm(reading, confirmed=ticks, actor=w["manager"], **fields)

    def typed(number, **over):
        inv = services.create_invoice(actor=w["manager"], **_fields(w, number=number, **over))
        attach_sample_invoice(inv, w["manager"])
        return inv

    for enter in (uploaded, typed):
        name = enter.__name__
        contract = new_contract(name)
        # The month's first within the contract is pre-approved; a second one, one
        # over the cap and one outside any contract go to the board.
        states = []
        for n, over in enumerate(
            (
                {"contract": contract},
                {"contract": contract},
                {"contract": contract, "amount_cents": 200_001},
                {},
            )
        ):
            inv = enter(f"{name}-{n}", **over)
            assert inv.state == "draft"
            services.INVOICE.apply(inv, "submit", actor=w["manager"])
            inv.refresh_from_db()
            states.append((inv.state, inv.required_approvals == 0, bool(inv.contract_period)))
        assert states == [("approved", True, True)] + [("pending_approval", False, False)] * 3, name


def test_setting_a_bill_aside_keeps_its_file(client, w, reader):
    reading = bills.upload(bill_pdf(), actor=w["board"])
    client.force_login(w["board2"])
    client.post(reverse("invoice_bill_action", args=[reading.pk, "set_aside"]))
    reading.refresh_from_db()
    assert reading.set_aside_by == w["board2"] and not Invoice.objects.exists()
    assert Attachment.objects.filter(owner_id=str(reading.pk)).count() == 1
    assert client.get(reverse("invoice_bill", args=[reading.pk])).status_code == 302
    with pytest.raises(bills.BillError):
        bills.confirm(reading, confirmed={}, actor=w["board"], **_fields(w))
    with pytest.raises(PermissionError):
        reading.delete()


def test_the_database_refuses_a_bill_both_entered_and_set_aside(w, reader):
    reading = bills.upload(bill_pdf(), actor=w["board"])
    bills.confirm(reading, confirmed={}, actor=w["board"], **_fields(w))
    with pytest.raises(IntegrityError), transaction.atomic():
        BillReading.objects.filter(pk=reading.pk).update(set_aside_at=reading.created_at)


# --- Who may --------------------------------------------------------------------------------------


def test_only_those_who_enter_invoices(client, w, reader):
    reading = bills.upload(bill_pdf(), actor=w["board"])
    pages = [
        ("get", reverse("invoice_bill", args=[reading.pk])),
        ("get", reverse("invoice_bill_file", args=[reading.pk])),
        ("post", reverse("invoice_bill_upload")),
        ("post", reverse("invoice_bill_action", args=[reading.pk, "set_aside"])),
        ("post", reverse("invoice_bill_action", args=[reading.pk, "again"])),
    ]
    for who in ("owner", "auditor"):
        client.force_login(w[who])
        for method, url in pages:
            assert getattr(client, method)(url).status_code == 403, (who, url)
        for call in (bills.upload, bills.set_aside):
            with pytest.raises(PermissionDenied):
                call(bill_pdf() if call is bills.upload else reading, actor=w[who])
        with pytest.raises(PermissionDenied):
            bills.confirm(reading, confirmed={}, actor=w[who], **_fields(w))
    client.force_login(w["auditor"])
    assert "Upload a bill" not in client.get(reverse("invoices")).content.decode()
    client.force_login(w["manager"])
    shown = client.get(reverse("invoice_bill_file", args=[reading.pk]))
    assert shown.status_code == 200 and "no-store" in shown["Cache-Control"]
    assert client.get(reverse("invoice_bill", args=[reading.pk + 99])).status_code == 404


def test_waiting_bills_are_in_my_items_until_dealt_with(w, reader):
    reading = bills.upload(bill_pdf(), actor=w["board"])

    def titles(user):
        return [i.title for i in my_items.items_for(user) if "uploaded bill" in i.title]

    assert titles(w["manager"]) == titles(w["board2"]) == ["1 uploaded bill to check"]
    assert titles(w["owner"]) == titles(w["auditor"]) == []
    bills.set_aside(reading, actor=w["board"])
    assert titles(w["manager"]) == []


# --- Typed in by hand: the same warnings ----------------------------------------------------------


def _typed(w, **over):
    f = _fields(w, **over)
    keys = ("vendor", "number", "amount_cents", "invoice_date")
    return bills.typed_warnings(user=w["board"], **{k: f[k] for k in keys})


def _post(w, **over):
    return {
        "vendor": w["vendor"].pk,
        "number": "PL-207",
        "invoice_date": DAY.isoformat(),
        "amount_cents": "1250.00",
        "category": w["cat"].pk,
        "fund": "operating",
        **over,
    }


def test_a_typed_invoice_without_a_warning_saves_at_once(client, w):
    client.force_login(w["manager"])
    client.post(reverse("invoices"), _post(w))
    inv = Invoice.objects.get()
    assert inv.state == "draft" and inv.entry_flags == ""
    assert not AuditEvent.objects.filter(action="invoice.warnings_confirmed").exists()


def test_a_typed_duplicate_asks_before_saving(client, w):
    first = _invoice(w, "PL-206", 125_000, DAY - datetime.timedelta(days=5))
    client.force_login(w["manager"])
    page = client.post(reverse("invoices"), _post(w)).content.decode()
    assert Invoice.objects.count() == 1
    # The form comes back at its own section, where the warning is.
    assert 'class="panel" open id="by-hand"' in page and 'action="#by-hand"' in page
    assert "caution-duplicate" in page and reverse("invoice_detail", args=[first.pk]) in page
    assert 'value="PL-207"' in page and "caution-payment" not in page
    # A box checked for other warnings counts for nothing.
    client.post(reverse("invoices"), _post(w, confirm_duplicate="0" * 24))
    assert Invoice.objects.count() == 1
    client.post(reverse("invoices"), _post(w, confirm_duplicate=_ticks(_typed(w))["duplicate"]))
    inv = Invoice.objects.get(number="PL-207")
    assert inv.entry_flags == "duplicate"
    event = AuditEvent.objects.get(action="invoice.warnings_confirmed")
    assert event.metadata == {"warnings": "duplicate"}


def test_a_typed_invoice_of_a_vendor_changed_lately_asks_before_saving(w):
    services.save_vendor(
        vendor=w["vendor"], actor=w["manager"], name=LAWNS, address="PO Box 7, Elsewhere, PA 19999"
    )
    found = _typed(w)
    assert [(c.key, c.group) for c in found] == [("vendor_changed", bills.PAYMENT)]
    with pytest.raises(bills.BillError):
        bills.enter_by_hand(confirmed={}, actor=w["manager"], **_fields(w))
    inv = bills.enter_by_hand(confirmed=_ticks(found), actor=w["manager"], **_fields(w))
    assert inv.entry_flags == "vendor_changed"


def test_the_board_sees_what_was_confirmed_on_a_typed_invoice(client, w):
    _invoice(w, "PL-206", 125_000, DAY)
    inv = bills.enter_by_hand(confirmed=_ticks(_typed(w)), actor=w["manager"], **_fields(w))
    attach_sample_invoice(inv, w["manager"])
    services.INVOICE.apply(inv, "submit", actor=w["manager"])
    inv.refresh_from_db()
    assert "bill_duplicate" in spending.warning_keys(inv)
    client.force_login(w["board"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert "looked like one already entered" in page and "when entering the invoice" in page
    with pytest.raises(services.OperationsError):
        services.approve(inv, actor=w["board"])
    services.approve(inv, note="Two visits that week", actor=w["board"])


def test_a_typed_number_used_before_is_refused_not_confirmed(client, w):
    _invoice(w, "PL-207", 125_000, DAY)
    client.force_login(w["manager"])
    page = client.post(reverse("invoices"), _post(w)).content.decode()
    assert "already has an invoice with that number" in page and "caution-" not in page
    assert Invoice.objects.count() == 1


@pytest.mark.parametrize("who", ["owner", "auditor"])
def test_only_those_who_enter_invoices_type_one_in(client, w, who):
    with pytest.raises(PermissionDenied):
        bills.enter_by_hand(confirmed={}, actor=w[who], **_fields(w))
    client.force_login(w[who])
    assert client.post(reverse("invoices"), _post(w)).status_code == 403
    assert not Invoice.objects.exists()


def test_a_typed_invoice_already_uploaded_points_to_the_upload(w, reader):
    reading = bills.upload(bill_pdf(), actor=w["board"])
    by_number, by_amount = _typed(w, amount_cents=1), _typed(w, number="Other")
    for found in (by_number, by_amount):
        assert [(c.key, c.url) for c in found] == [("duplicate", bills.check_url(reading))]
    assert "same number" in by_number[0].text and "same amount" in by_amount[0].text
    assert not _typed(w, number="Other", amount_cents=1)
    next_month = DAY + datetime.timedelta(days=30)
    assert not _typed(w, number="Other", invoice_date=next_month)
    assert not [c for c in _found(reading, w) if c.group == bills.DUPLICATE]  # not of itself
    bills.set_aside(reading, actor=w["board"])
    assert not _typed(w)


def test_a_typed_invoice_with_a_mistyped_year_does_not_break_the_page(client, w):
    client.force_login(w["manager"])
    for day in ("0001-01-20", "9999-12-20"):
        page = client.post(reverse("invoices"), _post(w, invoice_date=day, number=day))
        assert page.status_code in (200, 302)


def test_a_typed_confirmation_stays_checked_when_something_else_is_refused(client, w):
    _invoice(w, "PL-206", 125_000, DAY)
    tick = _ticks(_typed(w))["duplicate"]
    client.force_login(w["manager"])
    data = _post(w, confirm_duplicate=tick, covers_months=3)
    page = client.post(reverse("invoices"), data).content.decode()
    assert "give both its first month" in page and f'value="{tick}" checked' in page
    assert Invoice.objects.count() == 1
