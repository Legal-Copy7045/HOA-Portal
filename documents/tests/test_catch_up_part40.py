"""Catch-up #617, #591 and #612: Add a document, bills and scans. Fictional data only."""
# ruff: noqa: F811 (other files' own fixtures are imported)

from __future__ import annotations

import datetime
import io
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import scantext
from community.tests import test_scantext as scans
from core import ai
from documents import add_document as adding
from documents import add_places as places
from documents import pdf_cut, services
from documents.attachments import attach
from documents.models import AddedDocument, Document, ScanResult
from documents.tests.helpers import real_pdf
from documents.tests.test_add_document import board, clean_scan, key, manager, put  # noqa: F401
from operations import bill_reader, bills
from operations.models import BillReading
from operations.tests.test_bills import DAY, _found, _invoice, answer, bill_pdf
from operations.tests.test_bills import reader as bill_ai  # noqa: F401
from operations.tests.test_bills import w as bills_w  # noqa: F401

pytestmark = pytest.mark.django_db

BILL = {"kind": "bill", "confidence": 90}


# --- A hand-over cut off by a restart -----------------------------------------


def _cut_off(added):
    late = timezone.now() - datetime.timedelta(hours=1)
    AddedDocument.objects.filter(pk=added.pk).update(state="handing", handed_at=late)


def test_a_restart_after_the_bill_was_made_never_makes_a_second(board, monkeypatch):
    monkeypatch.setattr(bills, "ai_ready", lambda: False)
    added = put(board, answer=BILL)
    ended = adding._end_hand_over
    monkeypatch.setattr(adding, "_end_hand_over", lambda *a, **k: None)  # the restart
    places.open_place(added, actor=board)
    monkeypatch.setattr(adding, "_end_hand_over", ended)
    added.refresh_from_db()
    reading = BillReading.objects.get()
    assert added.state == "handing" and added.filed_id == str(reading.pk)
    _cut_off(added)
    assert adding.for_user(added.pk, board) is None  # it isn't open any more
    added.refresh_from_db()
    assert added.state == "filed" and added.filed_id == str(reading.pk)
    with pytest.raises(adding.AddError):
        places.open_place(added, actor=board)
    assert BillReading.objects.count() == 1


def test_an_upload_given_back_meanwhile_is_not_taken_by_the_late_reader(board):
    """Only the attempt that holds the upload writes what became of it."""
    added = put(board, answer=BILL)

    def slow(file, made):
        AddedDocument.objects.filter(pk=added.pk).update(state="choose")  # took too long
        reading = BillReading.objects.create(created_by=board)
        made(reading)

    with pytest.raises(adding.AddError, match="given back"):
        adding.hand_over(added, slow, actor=board)
    added.refresh_from_db()
    assert added.state == "choose" and not added.filed_id


def test_an_infected_file_stays_on_record(board, monkeypatch):
    def infected(*args, **kw):
        raise services.InfectedUpload("Flagged by the malware scanner.")

    monkeypatch.setattr(services, "_store_version", infected)
    with pytest.raises(services.DocumentError):
        services.create_document(
            title="Fictional notice",
            category="other",
            visibility="board",
            file=real_pdf(),
            actor=board,
        )
    assert not Document.objects.unscoped("t").exists()
    assert AuditEvent.objects.filter(action="document.upload_blocked").count() == 1


@pytest.mark.parametrize("step", ["filing", "hand_over", "reworded"])
def test_an_infected_upload_stays_on_record_whatever_it_is_filed_as(board, monkeypatch, step):
    """A bill's, a quote's or a contract's file goes through ``attach``."""
    infected = (ScanResult.INFECTED, "test")
    monkeypatch.setattr("documents.attachments.scan", lambda *a, **k: infected)
    added = put(board)
    with pytest.raises(ValueError, match="malware"):
        if step == "filing":
            with adding.filing(added, actor=board) as filing:
                attach(board, filing.file, actor=board)
        elif step == "reworded":  # as a quote's and a statement's own service does
            with adding.filing(added, actor=board) as filing:
                try:
                    attach(board, filing.file, actor=board)
                except services.DocumentError as exc:
                    raise ValueError(f"The quote was not accepted: {exc}") from exc
        else:
            adding.hand_over(
                added, lambda file, made: attach(board, file, actor=board), actor=board
            )
    assert AuditEvent.objects.filter(action="document.upload_blocked").count() == 1
    added.refresh_from_db()
    assert added.is_open


def test_ai_that_came_on_after_the_page_was_shown_is_said_first(client, board, monkeypatch):
    sent = []
    monkeypatch.setattr(places, "open_place", lambda *a, **k: sent.append(1) or "/documents/")
    monkeypatch.setattr(ai, "api_key", lambda: "")
    added = put(board)
    places.choose(added, "bill", actor=board)
    client.force_login(board)
    url = reverse("added_document", args=[added.pk])
    assert "added-warn-ai" not in client.get(url).content.decode()
    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *_: True)
    data = {"action": "open", "place": "bill"}
    assert client.post(url, data).url == url and not sent
    assert 'name="warned"' in client.get(url).content.decode()
    client.post(url, {**data, "warned": "1"})
    assert sent


# --- What is cut out of a long PDF before it is sent ----------------------------------------------


@pytest.mark.parametrize(
    ("content", "used"),
    [
        (b"/Pic Do", {"Pic"}),
        (b"/F1\x0012 Tf", {"F1"}),
        (b"/F1 -9.5 Tf /Gs0 gs /P1 scn 0 0 1 /P2 SCN", {"F1", "Gs0", "P1", "P2"}),
        (b"/Fir#73t % a note\n Do", {"First"}),
        (b"/Late BMC (x) Tj EMC", set()),  # stands in the page, draws nothing
        (b"/Late /Pic Do", {"Pic"}),
        (b"[/Late] 0 d /Late Dogs", set()),
    ],
)
def test_only_names_a_drawing_uses_count(content, used):
    assert pdf_cut._names(content) == used


def test_a_name_that_is_not_ascii_is_kept_as_the_pdf_reader_writes_it():
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(72, 72)
    pictures = DictionaryObject()
    name = "/Bild\u00e9"
    pictures[NameObject(name)] = writer._add_object(DecodedStreamObject())
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): pictures})
    out = io.BytesIO()
    writer.write(out)
    (kept,) = PdfReader(io.BytesIO(out.getvalue())).pages[0]["/Resources"]["/XObject"]
    for spelled in (b"/Bild#C3#A9 Do", "/Bild\u00e9 Do".encode()):
        assert pdf_cut._names(spelled) == {kept[1:]}


# --- Bills ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "flagged"),
    [
        ("We have moved the irrigation heads by the gate.", False),
        ("Service at new address is billed monthly.", False),
        ("We have moved. Please update your records.", True),
        ("We have moved all payments to First Example Bank.", True),
        ("We have moved the deposits to another credit union.", True),
        ("We have moved all receipts to First National.", True),
        ("We have moved all direct debits to Example Finance.", True),
        ("We've moved the account we use for your payments.", True),
        ("We have moved the shop to 12 Lakeview Road.", True),
        ("We have moved the office. Mail checks to 12 Lakeview Road.", True),
        ("Our new address is 9 Hillcrest Road.", True),
    ],
)
def test_only_a_payment_change_reads_as_one(words, flagged):
    assert bool(bill_reader._CHANGE_WORDS.search(bill_reader._words_only(words))) is flagged


@pytest.mark.parametrize(
    "words", ["Routing 0210 0002 1", "SWIFT/BIC: see below", "Routing & account: below"]
)
def test_bank_details_in_other_spellings_are_found(words):
    assert bill_reader._BANK_WORDS.search(bill_reader._words_only(words))


@pytest.mark.parametrize(
    ("text", "there"),
    [
        ("Invoice PL-207", True),
        ("Invoice PL-207-B", False),
        ("Invoice PL-207B", False),
        ("Invoice PL-2071", False),
        ("Invoice PL-207 due", True),
    ],
)
def test_a_number_cut_at_a_letter_or_dash_is_not_the_bills(text, there):
    assert bill_reader._number_printed("PL-207", text) is there


@pytest.mark.parametrize(("printed", "total"), [("1250", 125_000), ("900", None)])
def test_a_table_of_whole_dollars_is_compared_with_the_answer(printed, total):
    text, _ = bill_reader.own_text(f"Item,Amount\nMowing,{printed}\n".encode(), "text/csv")
    assert bill_reader.clean(answer(), text=text, table=True).total_cents == total


def test_an_old_duplicate_is_found_however_many_came_since(bills_w, bill_ai):
    from operations.models import Invoice

    old = _invoice(bills_w, number="PL-207", day=DAY - datetime.timedelta(days=900))
    rows = []
    for n in range(510):
        rows.append(
            Invoice(
                vendor=bills_w["vendor"],
                number=f"N-{n}",
                invoice_date=DAY - datetime.timedelta(days=30),
                amount_cents=100 + n,
                category=old.category,
                entered_by=old.entered_by,
            )
        )
    Invoice.objects.bulk_create(rows)
    reading = bills.upload(bill_pdf(), actor=bills_w["manager"])
    found = _found(reading, bills_w)
    assert any("PL-207" in str(f.text) for f in found)


# --- Scans ----------------------------------------------------------------------------------------

scan_board, ai_key = scans.board, scans.ai_key


def test_a_scan_only_the_portal_read_is_not_offered_again_without_ai(scan_board):
    document = scans._upload(scan_board)
    reading = scans._run(document)  # no AI: the portal's own reader alone
    assert reading.readers != "both" and not scantext.status(document)["can_again"]
    with pytest.raises(scantext.ScanTextError, match="is kept"):
        scantext.request_again(document, actor=scan_board)


def test_a_page_keeps_its_picture_when_the_scan_reader_is_away(scan_board, ai_key):
    from community.models import ScanPage

    document = scans._upload(scan_board)
    first = scans._run(document, reader=scans._reader())
    before = ScanPage.objects.filter(reading=first).exclude(image="").count()
    assert before
    again = scans._run(document, reader=scans._reader(), picture=None)
    assert again.pk != first.pk
    kept = ScanPage.objects.filter(reading=again).exclude(image="")
    assert kept.count() == before
    with kept.first().image.open("rb") as handle:
        assert handle.read() == b"\x89PNG fake"
    page = ScanPage.objects.filter(reading=first).exclude(image="").first()
    with mock.patch.object(type(page.image), "open", side_effect=OSError("away")):
        assert scantext._kept_picture(page) is None
