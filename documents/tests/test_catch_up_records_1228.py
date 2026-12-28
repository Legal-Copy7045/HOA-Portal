"""Catch-up 0.218.0: files that are refused, undone or read apart, and a home's own letters."""

from __future__ import annotations

import datetime
import io
import zipfile

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import docread, docx_text
from community import services as community
from community.tests.factories import LotFactory, days_ago, make_member
from compliance import services as compliance
from core.policy import SYSTEM
from documents import add_document as adding
from documents import board_letters as bl
from documents import services
from documents.attachments import attach
from documents.home_documents import for_home
from documents.models import Attachment, Document, DocumentVersion, ScanResult
from documents.tests.helpers import real_pdf
from documents.tests.test_add_document import board, clean_scan, key, manager, put  # noqa: F401
from documents.tests.test_board_letters import WORDING
from operations.tests.test_payouts import w as payouts_w  # noqa: F401

pytestmark = pytest.mark.django_db
# ruff: noqa: F811 (other files' own fixtures are imported)

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


# --- An upload whose filing fails (#513 SEC-007) -------------------------------------------


@pytest.mark.parametrize("fails", [True, False], ids=["fails", "saved"])
def test_the_stored_copy_goes_with_a_filing_that_fails(board, fails):
    added = put(board)
    kept = []

    def file_it():
        with adding.filing(added, actor=board) as filing:
            document = services.create_document(
                title="Fictional notice",
                category="other",
                visibility="board",
                file=filing.file,
                actor=board,
            )
            kept.append(DocumentVersion.objects.get(document=document).file)
            kept.append(attach(board, real_pdf(), actor=board).file)
            if fails:
                raise RuntimeError("something unexpected")
            filing.record = document

    if fails:
        with pytest.raises(RuntimeError):
            file_it()
        assert not Document.objects.unscoped("t").exists() and not Attachment.objects.exists()
    else:
        file_it()
    assert [f.storage.exists(f.name) for f in kept] == [not fails] * 2


# --- A flagged file sent straight to a form (#768 point 2) ---------------------------------


def test_a_flagged_file_is_on_record_whichever_form_it_came_through(board, monkeypatch):
    infected = (ScanResult.INFECTED, "test")
    monkeypatch.setattr("documents.attachments.scan", lambda *a, **k: infected)
    with pytest.raises(services.InfectedUpload):
        attach(board, real_pdf(), actor=board)
    event = AuditEvent.objects.filter(action="document.upload_blocked").get()
    assert event.actor == board and event.metadata == {"reason": "malware"}
    assert not Attachment.objects.exists()


def test_a_flagged_receipt_is_on_record_though_the_claim_was_undone(client, monkeypatch, payouts_w):
    """SIR-002: the claim's own transaction took the record of the flagged file with it."""
    monkeypatch.setattr("documents.attachments.scan", lambda *a, **k: (ScanResult.INFECTED, "t"))
    client.force_login(payouts_w["member"])
    page = client.post(
        reverse("reimbursement_new"),
        {
            "amount_cents": "42.50",
            "spent_on": days_ago(3).isoformat(),
            "payee": "Fictional Hardware",
            "category": payouts_w["category"].pk,
            "description": "Paint",
            "receipts": real_pdf(),
        },
    )
    assert "flagged by the malware scanner" in page.content.decode()
    event = AuditEvent.objects.filter(action="document.upload_blocked").get()
    assert event.actor == payouts_w["member"] and event.metadata == {"reason": "malware"}
    assert not Attachment.objects.exists()


@pytest.mark.parametrize("undone", [True, False], ids=["undone", "kept"])
def test_the_record_of_a_flagged_file_is_made_once(board, rf, monkeypatch, undone):
    """SIR-002: whatever the form does with its own transaction."""
    from django.db import transaction
    from django.http import HttpResponse

    infected = (ScanResult.INFECTED, "test")
    monkeypatch.setattr("documents.attachments.scan", lambda *a, **k: infected)

    def view(request):
        with pytest.raises(services.InfectedUpload), services.keeps_infected(board):
            if undone:
                with transaction.atomic():
                    attach(board, real_pdf(), actor=board)
            attach(board, real_pdf(), actor=board)
        return HttpResponse()

    services.FlaggedUploadsMiddleware(view)(rf.post("/"))
    assert AuditEvent.objects.filter(action="document.upload_blocked").count() == 1


# --- Word files are read in a process of their own (#513 SEC-004) --------------------------


def _docx(body: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", f'<w:document xmlns:w="{NS}">{body}</w:document>')
    return out.getvalue()


def test_a_word_file_is_read_apart_and_as_before(monkeypatch):
    good = _docx("<w:p><w:r><w:t>First\u2019s</w:t></w:r></w:p><w:p><w:t>Second</w:t></w:p>")
    assert docread.extract_pages(good, DOCX) == ["First\u2019s\nSecond"]
    calls = []
    real = docx_text.subprocess.run

    def run(args, **kw):
        calls.append((args, kw))
        return real(args, **kw)

    monkeypatch.setattr(docx_text.subprocess, "run", run)
    docread.extract_pages(good, DOCX)
    ((args, kw),) = calls
    assert args[1] == "-I" and args[2].endswith("docx_text.py")
    assert kw["timeout"] == docx_text.SECONDS
    assert not {"DATABASE_URL", "DJANGO_SECRET_KEY"} & set(kw["env"])


@pytest.mark.parametrize("bad", [b"not a zip", _docx("<w:p>")], ids=["not a zip", "cut off"])
def test_a_broken_word_file_has_no_text(bad):
    assert docread.extract_pages(bad, DOCX) is None


def test_a_word_file_that_never_ends_gives_the_worker_back(monkeypatch):
    monkeypatch.setattr(docx_text, "SECONDS", 0.001)  # its reading takes longer than that
    assert docread.extract_pages(_docx("<w:p><w:t>Words</w:t></w:p>"), DOCX) is None
    monkeypatch.undo()
    assert docread.extract_pages(_docx("<w:p><w:t>Words</w:t></w:p>"), DOCX) == ["Words"]


# --- The home's letters for a co-owner added later (#765 point 10) -------------------------


def test_a_co_owner_added_after_the_notice_finds_the_later_letters():
    lot = LotFactory()
    by = make_member(board=True)
    owner = make_member(lots=[lot], since=days_ago(100))
    with time_machine.travel(timezone.now() - datetime.timedelta(days=10)):
        v = compliance.report(lot=lot, category="parking", description="Fictional boat", actor=by)
        v = compliance.VIOLATION.apply(v, "send_notice", actor=by)
    joined = make_member()
    community.record_ownership(
        person=joined.person, lot=lot, start_date=community.today(), actor=SYSTEM
    )
    v = compliance.VIOLATION.apply(v, "schedule_hearing", actor=by, note="January 5, 7 PM (test)")

    letter = reverse("violation_letter", args=[v.pk])

    def parts(user):
        urls = [d.url for _key, _label, docs in for_home(lot, user) for d in docs]
        return {u.partition("?letter=")[2] or "notice" for u in urls if u.startswith(letter)}

    assert parts(owner) == {"notice", "hearing"}
    assert parts(joined) == {"hearing"}


# --- A board letter to its own writer (#788 point 8) ----------------------------------------


@pytest.mark.parametrize("own", [True, False], ids=["to the writer", "to another"])
def test_the_letters_page_says_why_somebody_else_agrees_it(client, own, high_security_level):
    writer, reader = make_member(board=True), make_member(board=True)
    letter = bl.create(
        actor=writer,
        **{**WORDING, **({"recipient_name": writer.person.display_name} if own else {})},
        signers=[f"person:{reader.person.pk}"],
    )
    client.force_login(writer)
    page = client.get(reverse("board_letter", args=[letter.pk])).content.decode()
    assert ('data-testid="letter-own"' in page) is own
