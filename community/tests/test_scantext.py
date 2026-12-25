"""Scanned governing documents read twice and checked by the board
(D-SCAN-TEXT, owner 2026-12-21): the word-by-word comparison, the worker's
job (Tesseract and Gemini faked here, real Tesseract in the last tests), the
fallback to one reading, the searchable copy, the text the help assistant and
the amendment tools get (agreed and checked lines only), the board's check
list, who may use it, and audit without document text."""

from __future__ import annotations

import datetime
import io
from unittest import mock

import pytest
import time_machine
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from audit.models import AuditEvent
from community import docread, scancompare, scantext
from community.models import Role, ScanLine, ScanLineCheck, ScanPage, ScanReading
from community.tests.factories import LotFactory, make_member
from core import ai, pdf, pdf_reader
from core.append_only import AppendOnlyError

pytestmark = pytest.mark.django_db

PAGE_1 = (
    "Article IX. Architectural Review\n"
    "Section 9.2. The Architectural Review Committee shall decide\n"
    "within 45 days of a complete application.\n"
    "Section 9.3. A fence shall not exceed six feet."
)
PAGE_2 = "Section 9.4. Sheds require approval.\nSection 9.5. Colors follow the palette."
# Gemini's reading: "45" read as "46" on page 1; page 2 agrees.
GEMINI_1 = PAGE_1.replace("45 days", "46 days")


def _scan_pdf(pages: int = 2) -> bytes:
    """A fictional scan: pictures of blank pages, no text at all."""
    images = [Image.new("L", (850, 1100), 255) for _ in range(pages)]
    buf = io.BytesIO()
    images[0].save(buf, format="PDF", save_all=True, append_images=images[1:], resolution=100)
    return buf.getvalue()


def _searchable() -> bytes:
    return pdf.render([("para", "Searchable copy of the fictional Declaration.")])


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(user)
    return user


@pytest.fixture
def ai_key():
    with (
        mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
        mock.patch("core.ai.paid_key", return_value=True),
    ):
        yield


def _upload(board, data=None, kind="declaration"):
    data = data if data is not None else _scan_pdf()
    with mock.patch("community.tasks.read_scanned_document.defer"):
        return docread.upload(
            kind, SimpleUploadedFile("scan.pdf", data, content_type="application/pdf"), actor=board
        )


def _ocr(pages=(PAGE_1, PAGE_2), searchable=True):
    return mock.Mock(return_value=(list(pages), _searchable() if searchable else None))


def _reader(texts=(GEMINI_1, PAGE_2)):
    def read(data, count):
        # Each request is its own PDF of ``count`` pages, numbered from 1.
        start = read.seen
        read.seen += count
        return {i + 1: texts[start + i] for i in range(count) if start + i < len(texts)}

    read.seen = 0
    return mock.Mock(side_effect=read)


def _run(document, *, ocr=None, reader=None, picture=b"\x89PNG fake"):
    reading = ScanReading.objects.filter(document=document).order_by("-id").first()
    if reading is None or reading.state != ScanReading.State.QUEUED:
        reading = scantext.queue(document, again=True)
    ocr = ocr or _ocr()
    scantext.run(reading.pk, ocr=ocr, reader=reader, image=lambda data, n: picture)
    reading.refresh_from_db()
    document.refresh_from_db()
    return reading


# --- The comparison -------------------------------------------------------------------------


def test_two_readings_that_agree_have_nothing_to_check():
    assert scancompare.compare(PAGE_1, PAGE_1) == []
    # Line breaks, curly quotes, dashes and a word broken over a line end are alike.
    first = "The \u201cBoard\u201d \u2014 its assess-\nment is due."
    second = 'The "Board" - its assessment\nis due.'
    assert scancompare.compare(first, second) == []


def test_one_differing_word_flags_its_line_with_both_readings():
    runs = scancompare.compare(PAGE_1, GEMINI_1)
    assert len(runs) == 1
    run = runs[0]
    assert (run.first, run.count) == (2, 1)
    assert run.first_reading == "within 45 days of a complete application."
    assert run.second_reading == "within 46 days of a complete application."


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Section 5.1 applies.", "Section 5.7 applies."),  # a number
        ("See S 5.1 here.", "See \u00a7 5.1 here."),  # a section sign
        ("shall not", "shall"),  # a word only one reader has
        ("shall", "shall not"),
        ("The Owner shall pay.", "The owner shall pay."),  # capitals count
    ],
    ids=["number", "section-sign", "missing-word", "extra-word", "capitals"],
)
def test_numbers_section_signs_capitals_and_missing_words_are_differences(first, second):
    assert len(scancompare.compare(first, second)) == 1


def test_neighbouring_differences_make_one_run_and_far_ones_two():
    first = "one two\nthree four\nfive six\nseven eight\nnine ten"
    second = "one TWO\nthree FOUR\nfive six\nseven eight\nnine TEN"
    runs = scancompare.compare(first, second)
    assert [(r.first, r.count) for r in runs] == [(0, 2), (4, 1)]
    assert runs[0].second_reading == "one TWO three FOUR"
    assert runs[1].second_reading == "nine TEN"


def test_an_empty_first_reading_is_one_run():
    runs = scancompare.compare("", "Text only the second reader found")
    assert len(runs) == 1 and runs[0].second_reading == "Text only the second reader found"


def test_the_differing_words_are_marked_for_the_check_list():
    marked = scancompare.marked_words("within 45 days", "within 46 days")
    assert marked == [("within", False), ("45", True), ("days", False)]


# --- The job ----------------------------------------------------------------------------------


def test_listing_a_scan_queues_a_reading_after_its_malware_scan(board):
    with mock.patch("community.tasks.read_scanned_document.defer"):
        document = _upload(board)
    reading = ScanReading.objects.get(document=document)
    assert reading.state == ScanReading.State.QUEUED
    assert reading.version_id == document.current_version_id


def test_a_scan_is_read_twice_compared_and_a_searchable_copy_filed(board, ai_key):
    document = _upload(board)
    scan_version = document.current_version
    reader = _reader()
    reading = _run(document, reader=reader)
    assert reading.state == ScanReading.State.DONE
    assert reading.readers == ScanReading.Readers.BOTH
    assert (reading.pages, reading.lines_to_check) == (2, 1)
    # Two pages, one request (eight pages per request).
    assert reader.call_count == 1 and reader.call_args.args[1] == 2
    # The searchable copy is the document's next version, filed by the system.
    assert document.current_version.number == scan_version.number + 1
    assert document.current_version.uploaded_by is None
    assert "Searchable copy" in document.current_version.note
    assert reading.output_version_id == document.current_version_id
    line = ScanLine.objects.get(page__reading=reading)
    assert line.page.number == 1 and line.page.image  # the page's picture is kept
    assert not ScanPage.objects.get(reading=reading, number=2).image


def test_only_agreed_or_checked_text_is_used(board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    pages = scantext.pages_for(document.current_version)
    assert pages == scantext.pages_for(reading.version)  # the scan and its copy alike
    assert "Section 9.2. The Architectural Review Committee shall decide" in pages[0]
    assert scantext.PLACEHOLDER in pages[0]
    assert "45 days" not in pages[0] and "46 days" not in pages[0]
    assert pages[1] == PAGE_2
    line = ScanLine.objects.get(page__reading=reading)
    scantext.check_line(line, choice="tesseract", actor=board)
    assert "within 45 days of a complete application." in scantext.pages_for(reading.version)[0]
    # A correction is a newer check; the newest wins.
    scantext.check_line(line, choice="typed", typed="within 45 calendar days.", actor=board)
    text = scantext.pages_for(reading.version)[0]
    assert "within 45 calendar days." in text and scantext.PLACEHOLDER not in text
    assert ScanLineCheck.objects.filter(line=line).count() == 2


def test_the_help_assistant_and_amendment_library_read_the_checked_text(board, ai_key):
    from community import assistant
    from community.models import AssistantPassage

    document = _upload(board)
    reading = _run(document, reader=_reader())
    assistant.ensure_library()
    text = " ".join(
        AssistantPassage.objects.filter(document=document).values_list("text", flat=True)
    )
    assert "Sheds require approval" in text and scantext.PLACEHOLDER in text
    line = ScanLine.objects.get(page__reading=reading)
    scantext.check_line(line, choice="gemini", actor=board)
    assistant.ensure_library()  # a check changes the library's fingerprint
    text = " ".join(
        AssistantPassage.objects.filter(document=document).values_list("text", flat=True)
    )
    assert "within 46 days" in text and scantext.PLACEHOLDER not in text


def test_without_gemini_the_first_reading_is_used_and_flagged(board):
    document = _upload(board)
    reader = _reader()
    reading = _run(document, reader=reader)
    reader.assert_not_called()
    assert reading.readers == ScanReading.Readers.TESSERACT
    assert "Gemini isn't set up" in reading.second_note
    assert scantext.pages_for(document.current_version) == [PAGE_1, PAGE_2]
    status = scantext.status(document)
    # Nothing to gain from reading it again before Gemini is there (#612).
    assert status["once"] == 2 and not status["can_again"] and "read once" in status["text"]


def test_a_busy_gemini_falls_back_to_one_reading(board, ai_key):
    document = _upload(board)
    reader = mock.Mock(side_effect=ai.AIError("The reading service is busy right now."))
    reading = _run(document, reader=reader)
    assert reading.readers == ScanReading.Readers.TESSERACT
    assert "busy" in reading.second_note
    assert not ScanLine.objects.filter(page__reading=reading).exists()


def test_a_page_missing_from_gemini_is_read_once(board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader(texts=(PAGE_1,)))
    assert reading.readers == ScanReading.Readers.BOTH
    assert scantext.once_only_pages(reading) == 1
    assert reading.lines_to_check == 0


def test_long_scans_go_to_gemini_eight_pages_at_a_time(board, ai_key):
    texts = [f"Section {i}.1. Page {i} of the fictional rules." for i in range(1, 11)]
    document = _upload(board, data=_scan_pdf(10))
    reader = _reader(texts=texts)
    reading = _run(document, ocr=_ocr(pages=texts), reader=reader)
    assert [c.args[1] for c in reader.call_args_list] == [8, 2]
    assert reading.lines_to_check == 0 and reading.pages == 10


def test_reading_again_reuses_the_first_reading_and_the_copy(board, ai_key):
    document = _upload(board)
    first = _run(document, reader=mock.Mock(side_effect=ai.AIError("busy")))
    copy = document.current_version
    ocr = _ocr()
    again = scantext.request_again(document, actor=board)
    assert again.version_id == first.version_id  # the scan, not the searchable copy
    scantext.run(again.pk, ocr=ocr, reader=_reader(), image=lambda d, n: None)
    again.refresh_from_db()
    document.refresh_from_db()
    ocr.assert_not_called()
    assert again.output_version_id == copy.pk and document.current_version_id == copy.pk
    assert again.readers == ScanReading.Readers.BOTH and again.lines_to_check == 1
    assert scantext.reading_for(copy) == again


def test_a_file_with_text_is_not_read_as_a_scan(board, ai_key):
    paragraphs = [("para", f"Section {i}. Fictional words of the Declaration.") for i in range(3)]
    document = _upload(board, data=pdf.render(paragraphs))
    ocr = _ocr()
    reading = _run(document, ocr=ocr)
    ocr.assert_not_called()
    assert reading.pages == 0 and "has text already" in reading.error
    assert (
        scantext.status(document) is None and scantext.pages_for(document.current_version) is None
    )
    assert document.current_version.number == 1


def test_a_newer_upload_is_never_replaced_by_the_copy(board, ai_key):
    document = _upload(board)
    reading = ScanReading.objects.get(document=document)
    _upload(board)  # a new version of the listed Declaration
    scantext.run(reading.pk, ocr=_ocr(), reader=_reader(), image=lambda d, n: None)
    reading.refresh_from_db()
    document.refresh_from_db()
    assert reading.state == ScanReading.State.DONE and reading.output_version is None
    assert document.current_version.number == 2


def test_a_failed_reading_is_recorded_without_content_and_retried(board, ai_key, caplog):
    document = _upload(board)
    reading = _run(document, ocr=mock.Mock(side_effect=RuntimeError("secret words")))
    assert reading.state == ScanReading.State.FAILED
    assert "RuntimeError" in reading.error and "secret" not in reading.error
    assert "secret" not in caplog.text
    assert scantext.status(document)["can_again"]
    # The sweep tries again after an hour, at most four readings by itself.
    assert scantext.sweep() == 0
    ScanReading.objects.filter(pk=reading.pk).update(
        created_at=timezone.now() - datetime.timedelta(hours=2)
    )
    assert scantext.sweep() == 1


def test_a_second_run_of_the_same_job_does_nothing(board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    ocr = _ocr()
    assert scantext.run(reading.pk, ocr=ocr) == 0
    ocr.assert_not_called()


def test_audit_carries_counts_never_text(board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    line = ScanLine.objects.get(page__reading=reading)
    scantext.check_line(line, choice="typed", typed="within 45 days, as printed.", actor=board)
    events = AuditEvent.objects.filter(action__startswith="setup.scan_")
    assert {e.action for e in events} >= {
        "setup.scan_text_requested",
        "setup.scan_text_done",
        "setup.scan_line_checked",
    }
    for event in events:
        dumped = str(event.metadata)
        assert "45" not in dumped and "Architectural" not in dumped


def test_what_was_read_and_checked_is_append_only(board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    line = ScanLine.objects.get(page__reading=reading)
    check = scantext.check_line(line, choice="tesseract", actor=board)
    for row in (line, line.page, check):
        with pytest.raises(AppendOnlyError):
            row.save()
        with pytest.raises(AppendOnlyError):
            row.delete()
    with pytest.raises(PermissionError):
        reading.delete()


# --- Checking lines: who and what -------------------------------------------------------------


def test_checking_needs_a_choice_or_typed_text(board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    line = ScanLine.objects.get(page__reading=reading)
    with pytest.raises(scantext.ScanTextError):
        scantext.check_line(line, choice="typed", typed="  \x00 ", actor=board)
    with pytest.raises(scantext.ScanTextError):
        scantext.check_line(line, choice="nonsense", actor=board)
    check = scantext.check_line(line, choice="typed", typed="a\x07line\r\nhere", actor=board)
    assert check.text == "aline\nhere"


def test_an_older_reading_can_no_longer_be_checked(board, ai_key):
    document = _upload(board)
    old = _run(document, reader=_reader())
    again = scantext.request_again(document, actor=board)
    scantext.run(again.pk, ocr=_ocr(), reader=_reader(), image=lambda d, n: None)
    with pytest.raises(scantext.ScanTextError):
        scantext.check_line(ScanLine.objects.get(page__reading=old), choice="gemini", actor=board)


@pytest.mark.parametrize("who", ["manager", "owner", "sysadmin", "auditor", "arc_reviewer"])
def test_only_the_board_sees_and_checks_the_lines(client, board, ai_key, who):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    line = ScanLine.objects.get(page__reading=reading)
    roles = {
        "manager": [Role.MANAGER],
        "sysadmin": [Role.SYSADMIN],
        "auditor": [Role.AUDITOR],
        "arc_reviewer": [Role.ARC_REVIEWER],
        "owner": [],
    }[who]
    user = make_member(lots=[LotFactory(street_address="2 Bravo Way")], roles=roles)
    client.force_login(user)
    urls = [
        ("get", reverse("setup_scan_check", args=[reading.pk])),
        ("get", reverse("setup_scan_page_picture", args=[line.page.pk])),
        ("post", reverse("setup_scan_check_line", args=[line.pk])),
        ("post", reverse("setup_scan_read_again", args=[document.pk])),
    ]
    for method, url in urls:
        response = getattr(client, method)(url, {"choice": "gemini"})
        assert response.status_code == 403, url
    assert not ScanLineCheck.objects.exists()
    with pytest.raises(PermissionDenied):
        scantext.check_line(line, choice="gemini", actor=user)


def test_anonymous_visitors_are_sent_to_sign_in(client, board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    client.logout()
    response = client.get(reverse("setup_scan_check", args=[reading.pk]))
    assert response.status_code == 302 and "login" in response["Location"]


def test_the_board_checks_a_line_on_the_page(client, board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    line = ScanLine.objects.get(page__reading=reading)
    url = reverse("setup_scan_check", args=[reading.pk])
    page = client.get(url).content.decode()
    assert "1 line to check" in page and "<mark>45</mark>" in page and "<mark>46</mark>" in page
    assert reverse("setup_scan_page_picture", args=[line.page.pk]) in page
    picture = client.get(reverse("setup_scan_page_picture", args=[line.page.pk]))
    assert picture.status_code == 200 and picture["Content-Type"] == "image/png"
    assert picture["Cache-Control"] == "private, no-store"
    response = client.post(reverse("setup_scan_check_line", args=[line.pk]), {"choice": "gemini"})
    assert response.status_code == 302
    assert ScanLineCheck.objects.get(line=line).by == board
    assert "Every line is checked" in client.get(url).content.decode()


def test_the_documents_step_shows_the_scan_and_links_the_check_list(client, board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    page = client.get(reverse("setup_step", args=["documents"])).content.decode()
    assert "1 line to check against the page." in page
    assert reverse("setup_scan_check", args=[reading.pk]) in page


def test_a_document_taken_off_the_list_is_not_found(client, board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    docread.remove_source("declaration", document, actor=board)
    assert client.get(reverse("setup_scan_check", args=[reading.pk])).status_code == 404
    response = client.post(reverse("setup_scan_read_again", args=[document.pk]))
    assert response.status_code == 302
    assert not ScanReading.objects.filter(state=ScanReading.State.QUEUED).exists()


def test_files_waiting_for_their_malware_scan_are_read_later(board, settings):
    with mock.patch("documents.services.downloadable", return_value=False):
        _upload(board)
        assert not ScanReading.objects.exists()
        assert scantext.sweep() == 0
    assert scantext.sweep() == 1


# --- Gemini's answer --------------------------------------------------------------------------


def test_gemini_answers_are_checked_before_use(ai_key):
    answer = {
        "pages": [
            {"page": 1, "text": "Page one"},
            {"page": 1, "text": "A second page one is ignored"},
            {"page": 9, "text": "Out of range"},
            {"page": True, "text": "Not a number"},
            {"page": 2, "text": 42},
            "nonsense",
        ]
    }
    with mock.patch("core.ai._generate_json", return_value=answer) as call:
        assert ai.read_scanned_pages(b"%PDF-1.4", 2) == {1: "Page one"}
    assert call.call_args.kwargs["feature"] == "scan_text"
    with (
        mock.patch("core.ai._generate_json", return_value=["not", "an object"]),
        pytest.raises(ai.AIError),
    ):
        ai.read_scanned_pages(b"%PDF-1.4", 1)


def test_the_usage_page_names_the_feature():
    from core import ai_usage

    assert "scan_text" in ai_usage.FEATURES


# --- The real tools (installed in the image; run locally before a pull request) --------------

TOOLS = pdf_reader.tools_ready()
needs_tools = pytest.mark.skipif(not TOOLS, reason="ocrmypdf, tesseract and gs are not installed")


def _real_scan() -> bytes:
    """A fictional typed page, drawn to a picture (Ghostscript) and saved as
    an image-only PDF: what a scanner makes."""
    text = pdf.render(
        [
            ("title", "Declaration of Covenants"),
            ("para", "Section 9.2. The Architectural Review Committee shall decide within"),
            ("para", "forty-five days of a complete application."),
        ]
    )
    picture = scantext.page_image(text, 1)
    assert picture is not None
    image = Image.open(io.BytesIO(picture)).convert("L")
    buf = io.BytesIO()
    image.save(buf, format="PDF", resolution=scantext.IMAGE_DPI)
    return buf.getvalue()


@needs_tools
def test_tesseract_reads_a_scan_and_writes_a_searchable_copy():
    scan = _real_scan()
    assert docread.extract_pages(scan, "application/pdf") is None  # a true scan
    pages, searchable = scantext.tesseract(scan)
    assert len(pages) == 1
    words = " ".join(pages[0].split())
    assert "Architectural Review Committee" in words
    assert searchable is not None and searchable.startswith(b"%PDF")
    layer = " ".join(" ".join(docread.extract_pages(searchable, "application/pdf")).split())
    assert "Architectural Review Committee" in layer


@needs_tools
def test_a_page_picture_is_drawn():
    picture = scantext.page_image(_scan_pdf(1), 1)
    assert picture is not None and picture.startswith(b"\x89PNG")
    assert scantext.page_image(b"not a pdf", 1) is None


def test_site_search_finds_a_governing_document_by_its_checked_text(board, ai_key):
    from community import assistant
    from documents.search import documents as search_documents

    document = _upload(board)
    _run(document, reader=_reader())
    assistant.ensure_library()
    owner = make_member(lots=[LotFactory(street_address="3 Charlie Way")])
    found = search_documents(owner, "sheds require approval")
    assert [r.url for r in found] == [reverse("document_detail", args=[document.pk])]
    assert "Sheds require approval" in found[0].snippet
    # Not checked yet: the disputed words are not searchable.
    assert search_documents(owner, "within 45 days") == []
    # A board-only document's text is never found by an owner.
    document.visibility = "board"
    document.save(update_fields=["visibility"])
    assistant.ensure_library()
    assert search_documents(owner, "sheds require approval") == []


# --- Review fixes (stand-in SIR-001, 002, 003, 508, 510) ---------------------------------------


def test_a_page_starting_with_blank_lines_marks_the_right_line(board, ai_key):
    document = _upload(board)
    first = "\n\nThe fee is 30 dollars.\nSection 2. Other words."
    second = "The fee is 36 dollars.\nSection 2. Other words."
    reading = _run(document, ocr=_ocr(pages=(first, PAGE_2)), reader=_reader((second, PAGE_2)))
    text = scantext.pages_for(reading.version)[0]
    assert "30" not in text and text.startswith(scantext.PLACEHOLDER)
    assert "Section 2. Other words." in text


def test_a_reading_stopped_midway_is_ended_and_read_again(board, ai_key):
    document = _upload(board)
    stuck = ScanReading.objects.get(document=document)
    ScanReading.objects.filter(pk=stuck.pk).update(
        state=ScanReading.State.RUNNING, created_at=timezone.now() - datetime.timedelta(hours=9)
    )
    status = scantext.status(document)
    assert status["can_again"] and "stopped" in status["text"]
    assert scantext.sweep() == 1
    stuck.refresh_from_db()
    assert stuck.state == ScanReading.State.FAILED


def test_reading_again_keeps_the_boards_checks(board, ai_key):
    document = _upload(board)
    first = _run(document, reader=_reader())
    scantext.check_line(ScanLine.objects.get(page__reading=first), choice="tesseract", actor=board)
    again = scantext.request_again(document, actor=board)
    scantext.run(again.pk, ocr=_ocr(), reader=_reader(), image=lambda d, n: None)
    assert scantext.unchecked(again) == 0
    assert "within 45 days" in scantext.pages_for(document.current_version)[0]


def test_reading_again_is_refused_while_gemini_cannot_be_asked(board, ai_key):
    document = _upload(board)
    first = _run(document, reader=_reader(texts=(GEMINI_1,)))  # page 2 missing: read once
    assert scantext.status(document)["can_again"]
    with mock.patch("core.ai.paid_key", return_value=False):  # nobody confirmed the key in use
        assert not scantext.status(document)["can_again"]
        with pytest.raises(scantext.ScanTextError, match="is kept"):
            scantext.request_again(document, actor=board)
    assert scantext.reading_for(document.current_version) == first


@pytest.mark.parametrize("why", ["busy", "not confirmed"])
def test_a_page_gemini_does_not_answer_for_again_keeps_the_boards_checks(board, ai_key, why):
    """Asked again, Gemini is busy, or its key stopped counting after the reading was queued."""
    document = _upload(board)
    first = _run(document, reader=_reader())
    scantext.check_line(ScanLine.objects.get(page__reading=first), choice="tesseract", actor=board)
    again = scantext.request_again(document, actor=board)
    with mock.patch("core.ai.paid_key", return_value=why == "busy"):
        reader = mock.Mock(side_effect=ai.AIError("busy"))
        scantext.run(again.pk, ocr=_ocr(), reader=reader, image=lambda d, n: None)
    assert reader.called is (why == "busy")
    again.refresh_from_db()
    assert again.state == ScanReading.State.DONE and again.readers == ScanReading.Readers.BOTH
    assert scantext.reading_for(document.current_version) == again
    assert scantext.unchecked(again) == 0 and scantext.once_only_pages(again) == 0
    assert "within 45 days" in scantext.pages_for(document.current_version)[0]


def test_pages_gemini_read_before_it_failed_are_kept(board, ai_key):
    texts = [f"Section {i}.1. Page {i} of the fictional rules." for i in range(1, 11)]
    document = _upload(board, data=_scan_pdf(10))
    calls = []

    def reader(data, count):
        calls.append(count)
        if len(calls) > 1:
            raise ai.AIError("The reading service is busy right now.")
        return {i + 1: texts[i] for i in range(count)}

    reading = _run(document, ocr=_ocr(pages=texts), reader=reader)
    assert reading.readers == ScanReading.Readers.BOTH
    assert scantext.once_only_pages(reading) == 2 and "busy" in reading.second_note
    # Due again after six hours, for the two pages read once.
    ScanReading.objects.filter(pk=reading.pk).update(
        created_at=timezone.now() - datetime.timedelta(hours=7)
    )
    assert scantext.sweep() == 1


def test_a_file_with_text_records_its_outcome(board, ai_key):
    paragraphs = [("para", f"Section {i}. Fictional words of the Declaration.") for i in range(3)]
    document = _upload(board, data=pdf.render(paragraphs))
    _run(document)
    done = AuditEvent.objects.get(action="setup.scan_text_done")
    assert done.metadata["outcome"] == "has_text"


# --- Release review fixes (0.153.0) -----------------------------------------------------------


def test_a_reading_ended_meanwhile_stores_nothing_and_stays_failed(board, ai_key):
    document = _upload(board)
    reading = ScanReading.objects.get(document=document)

    def ocr_then_ended(data):
        ScanReading.objects.filter(pk=reading.pk).update(state=ScanReading.State.FAILED)
        return [PAGE_1, PAGE_2], _searchable()

    scantext.run(reading.pk, ocr=ocr_then_ended, reader=_reader(), image=lambda d, n: b"png")
    reading.refresh_from_db()
    assert reading.state == ScanReading.State.FAILED  # SIR-502: never turned back into done
    assert not ScanPage.objects.filter(reading=reading).exists()
    document.refresh_from_db()
    assert document.current_version.number == 1  # no searchable copy filed


def test_a_finished_reading_is_never_turned_into_a_failure(board, ai_key):
    document = _upload(board)
    reading = _run(document, reader=_reader())
    assert reading.state == ScanReading.State.DONE
    scantext._fail(reading, "late failure")
    reading.refresh_from_db()
    assert reading.state == ScanReading.State.DONE  # SIR-501


def test_a_refresh_already_waiting_never_fails_the_reading_or_the_check(board, ai_key):
    from procrastinate import exceptions as procrastinate_exceptions

    document = _upload(board)
    with mock.patch(
        "community.tasks.refresh_assistant_library.defer",
        side_effect=procrastinate_exceptions.AlreadyEnqueued("waiting"),
    ):
        reading = _run(document, reader=_reader())
        assert reading.state == ScanReading.State.DONE  # SIR-501
        line = ScanLine.objects.get(page__reading=reading)
        scantext.check_line(line, choice="tesseract", actor=board)
    assert ScanLineCheck.objects.filter(line=line).exists()


def test_a_file_over_the_page_limit_is_refused_before_ocr(board, ai_key):
    document = _upload(board)
    ocr = _ocr()
    with mock.patch.object(scantext, "MAX_PAGES", 1):
        reading = _run(document, ocr=ocr, reader=_reader())
    assert reading.state == ScanReading.State.FAILED and "at most 1" in reading.error
    ocr.assert_not_called()  # SIR-003
    # The same file is never retried by the sweep (stand-in SIR-603).
    ScanReading.objects.filter(pk=reading.pk).update(
        created_at=timezone.now() - datetime.timedelta(hours=2)
    )
    assert scantext.sweep() == 0


def test_a_file_that_cannot_be_split_keeps_the_first_reading(board, ai_key):
    document = _upload(board)
    with mock.patch("pypdf.PdfReader", side_effect=ValueError("broken xref")):
        reading = _run(document, reader=_reader())
    assert reading.state == ScanReading.State.DONE  # SIR-507
    assert reading.readers == ScanReading.Readers.TESSERACT
    assert "couldn't be split" in reading.second_note


# --- Catch-up #433 ---------------------------------------------------------------------------


def test_a_later_reading_finds_the_copy_an_earlier_one_filed(board, ai_key):
    """SIR-002: two readings ran together, and the newer one knew no searchable copy."""
    document = _upload(board)
    first = _run(document, reader=_reader())
    second = _run(document, reader=_reader())
    ScanReading.objects.filter(pk=second.pk).update(output_version=None)
    # The library's file is the copy; its reading is the newest one of the scan behind it.
    assert document.current_version_id == first.output_version_id
    assert scantext.reading_for(document.current_version) == second
    third = _run(document, reader=_reader())
    assert third.output_version_id == first.output_version_id


def test_the_boards_read_again_never_uses_up_the_sweeps_tries(board, ai_key):
    """SIR-506."""
    document = _upload(board)
    source = document.current_version
    ScanReading.objects.filter(document=document).delete()
    old = timezone.now() - datetime.timedelta(hours=9)
    for by in [board] * scantext.MAX_ATTEMPTS:
        ScanReading.objects.create(
            document=document,
            version=source,
            requested_by=by,
            state=ScanReading.State.FAILED,
            created_at=old,
        )
    assert scantext._due(source)
    ScanReading.objects.filter(document=document).update(requested_by=None)
    assert not scantext._due(source)


def _stored_pictures() -> set[str]:
    from community.models import ScanPage

    try:
        return set(ScanPage.image.field.storage.listdir("scantext")[1])
    except FileNotFoundError:
        return set()


def test_a_reading_that_is_not_kept_leaves_no_files(board, ai_key):
    """SIR-508: the page pictures already stored go when the rows roll back; those of a
    reading that is kept stay, also when a step after the commit fails."""
    document = _upload(board)
    before = _stored_pictures()
    with mock.patch.object(scantext, "_file_searchable_copy", side_effect=RuntimeError("away")):
        reading = _run(document, reader=_reader())
    assert reading.state == ScanReading.State.FAILED
    assert _stored_pictures() == before
    with mock.patch.object(scantext, "_refresh_library", side_effect=RuntimeError("away")):
        kept = _run(document, reader=_reader())
    assert kept.state == ScanReading.State.DONE
    assert len(_stored_pictures() - before) == 1


def test_opening_the_check_page_is_on_record_with_ids_only(client, board, ai_key):
    """SEC-001."""
    from audit.models import AuditEvent

    document = _upload(board)
    reading = _run(document, reader=_reader())
    client.force_login(board)
    assert client.get(reverse("setup_scan_check", args=[reading.pk])).status_code == 200
    event = AuditEvent.objects.get(action="setup.scan_pages_viewed")
    assert event.metadata == {"reading": reading.pk} and event.actor_id == board.pk
    history = client.get(reverse("document_access", args=[document.pk]))
    assert event in history.context["events"]
    assert "Looked at the scanned pages" in history.content.decode()
    assert client.get(reverse("setup_scan_check", args=[reading.pk])).status_code == 200
    # Its pictures add nothing; one opened by its own address in a new session does.
    picture = ScanPage.objects.filter(reading=reading).exclude(image="").first()
    url = reverse("setup_scan_page_picture", args=[picture.pk])
    assert client.get(url).status_code == 200
    assert AuditEvent.objects.filter(action="setup.scan_pages_viewed").count() == 1
    client.logout()
    client.force_login(board)
    assert client.get(url).status_code == 200 and client.get(url).status_code == 200
    assert AuditEvent.objects.filter(action="setup.scan_pages_viewed").count() == 2


def test_a_program_the_reader_starts_cannot_read_the_workers_keys():
    """#432 EXP-001: the same user's other processes could read /proc/<worker>/environ."""
    import ctypes
    import os
    import subprocess  # nosec B404

    pid = os.fork()
    if pid == 0:  # a process of its own: what is set here stays set
        code = 9
        try:
            if os.getuid() == 0:  # root reads everything; the container's user is not root
                os.setgid(65534)
                os.setuid(65534)
            ctypes.CDLL(None).prctl(pdf_reader.PR_SET_DUMPABLE, 1, 0, 0, 0)
            look = ["cat", f"/proc/{os.getpid()}/environ"]
            quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "check": False}
            before = subprocess.run(look, **quiet).returncode  # noqa: S603  # nosec B603
            pdf_reader.shut_out_children()
            after = subprocess.run(look, **quiet).returncode  # noqa: S603  # nosec B603
            code = 0 if before == 0 and after != 0 else 1
        finally:
            os._exit(code)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0


def test_the_reader_is_the_one_stopped_when_memory_runs_out(tmp_path):
    """#432 EXP-002: the worker and its other jobs stay."""
    out = tmp_path / "score"
    look = ["sh", "-c", f"cat /proc/self/oom_score_adj > {out}"]
    assert pdf_reader.run(look, cwd=str(tmp_path), timeout=10) == 0
    assert out.read_text().strip() == "1000"


def test_a_reader_that_is_away_uses_up_none_of_the_sweeps_tries(board):
    document = _upload(board)
    away = mock.Mock(side_effect=pdf_reader.ReaderAway("not running"))
    with mock.patch("core.pdf_reader.read_text", away):
        for _ in range(scantext.MAX_ATTEMPTS + 1):
            reading = _run(document, ocr=scantext.tesseract)
            assert reading.error.startswith(scantext.NO_READER)
    later = timezone.now() + datetime.timedelta(hours=2)
    with time_machine.travel(later, tick=False):
        assert scantext._due(reading.version)
    with mock.patch("core.pdf_reader.read_text", side_effect=pdf_reader.ReaderError("out of time")):
        for _ in range(scantext.MAX_ATTEMPTS):
            _run(document, ocr=scantext.tesseract)
    with time_machine.travel(later, tick=False):
        assert not scantext._due(reading.version)  # the file itself: not for ever


def test_pictures_never_undo_a_reading_that_was_paid_for():
    waits, asked = [], []

    def image(data, number):
        asked.append(number)
        if len(asked) == 1:
            raise pdf_reader.ReaderAway("busy")
        return b"\x89PNG fake"

    with mock.patch("community.scantext.time.sleep", waits.append):
        assert scantext._picture(image, b"", 1) and waits == [scantext.PICTURE_WAITS[0]]
        away = mock.Mock(side_effect=pdf_reader.ReaderAway("not running"))
        with pytest.raises(pdf_reader.ReaderAway):  # the caller stops asking for this reading
            scantext._picture(away, b"", 1)
        assert away.call_count == len(scantext.PICTURE_WAITS) + 1
        slow = mock.Mock(side_effect=pdf_reader.ReaderError("out of time"))
        assert scantext._picture(slow, b"", 1) is None and slow.call_count == 1


@pytest.mark.parametrize("case", ["away", "too much", "too slow"])
def test_a_reading_is_kept_without_its_pictures(case, monkeypatch, board, ai_key):
    monkeypatch.setattr(scantext, "PICTURE_WAITS", ())
    picture = mock.Mock(return_value=b"\x89PNG fake")
    if case == "away":
        picture.side_effect = pdf_reader.ReaderAway("not running")
    elif case == "too slow":
        clock = iter([0, 1, scantext.PICTURES_TIME + 1])  # the start, page 1, page 2
        monkeypatch.setattr(scantext, "time", mock.Mock(monotonic=lambda: next(clock)))
        picture.side_effect = pdf_reader.ReaderError("out of time")
    else:
        monkeypatch.setattr(scantext, "MAX_PICTURES", 5)
    document = _upload(board)
    reading = ScanReading.objects.get(document=document)
    both = _reader((GEMINI_1, PAGE_2.replace("Sheds", "Shads")))  # a line to check on each page
    scantext.run(reading.pk, ocr=_ocr(), reader=both, image=picture)
    reading.refresh_from_db()
    assert reading.state == ScanReading.State.DONE and reading.lines_to_check == 2
    assert picture.call_count == 1  # asked once, not for every page


def test_a_file_with_too_many_pages_offers_no_second_reading(board, ai_key):
    """Catch-up #433 (SIR-701): the same file can't get shorter."""
    document = _upload(board)
    with mock.patch.object(scantext, "MAX_PAGES", 1):
        reading = _run(document, ocr=_ocr(), reader=_reader())
    assert reading.error.startswith(scantext.TOO_LONG)
    assert scantext.status(document)["can_again"] is False
    with pytest.raises(scantext.ScanTextError, match="end the same way"):
        scantext.request_again(document, actor=board)
    # Any other failure may be tried again.
    ScanReading.objects.filter(pk=reading.pk).update(error="Reading failed.")
    assert scantext.status(document)["can_again"] is True


def test_page_pictures_stop_after_their_time(board, ai_key):
    """Catch-up #433 (SIR-201): the longest run stays under STALE_MINUTES."""
    from community.models_scantext import ScanPage

    document = _upload(board)
    with mock.patch.object(scantext, "PICTURES_TIME", 0):
        reading = _run(document, reader=_reader())
    assert reading.state == ScanReading.State.DONE and reading.lines_to_check
    assert not ScanPage.objects.filter(reading=reading).exclude(image="").exists()
    assert (pdf_reader.OCR_TIMEOUT + scantext.PICTURES_TIME) / 60 < scantext.STALE_MINUTES
