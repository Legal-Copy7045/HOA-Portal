"""Governing documents read into the Community setup wizard (D103): the
step, who may use it, uploads through the library's own path, listing and
removing, the reading (Gemini faked: no network), the server-side checks of
everything the reader returns, quote verification, confirming, editing and
rejecting proposals (append-only, audited without document text) and the
high-confidence bulk confirm."""

from __future__ import annotations

import io
import json
import zipfile
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from audit.models import AuditEvent
from community import docread, setup
from community.models import (
    DocumentReading,
    GoverningRule,
    GoverningSource,
    Role,
    RuleProposal,
    RuleProposalDecision,
)
from community.tests.factories import LotFactory, make_member
from core import pdf
from core.append_only import AppendOnlyError
from documents.models import Category, Document, Folder, Visibility

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def paid_plan():
    with mock.patch("core.ai.paid_key", return_value=True):
        yield


QUOTE = "A late fee of $25.00 is charged when an assessment is more than 15 days late"
DECLARATION = [
    ("heading", "Declaration of Covenants (FICTIONAL TEST)"),
    ("normal", "Article VI, Section 3. " + QUOTE + "."),
    *[("normal", f"Filler line {i}.") for i in range(60)],
    (
        "normal",
        "Article IX, Section 2. The Architectural Review Committee shall decide within 45 days.",
    ),
]


def _pdf(paras=DECLARATION, name="declaration.pdf"):
    return SimpleUploadedFile(name, pdf.render(paras), content_type="application/pdf")


@pytest.fixture
def board(client):
    user = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(user)
    return user


@pytest.fixture
def ai_key():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        yield


def step_url(key="documents"):
    return reverse("setup_step", args=[key])


def _listed(board, kind="declaration", paras=DECLARATION):
    return docread.upload(kind, _pdf(paras), actor=board)


def _read(board, items, **listed):
    """Run a reading with the reader faked to return ``items``."""
    if not docread.sources().count:
        _listed(board)
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        reading = docread.request_reading(actor=board)
        with mock.patch("core.ai.read_governing_documents", return_value=items) as fake:
            docread.run_reading(reading.pk)
    reading.refresh_from_db()
    return reading, fake


def _item(**kw):
    base = {
        "key": "late_fee.cents",
        "value": "25.00",
        "document": "D1",
        "section": "Art. VI, Sec. 3",
        "page": 1,
        "quote": QUOTE,
        "confidence": 92,
    }
    base.update(kw)
    return base


# --- The step ----------------------------------------------------------------------------


def test_the_step_is_in_the_first_group_with_its_key_service():
    # B5 (0.104.0): Documents open "Your community", after the required path.
    assert setup.SECTIONS[1][2][0] == "documents"
    assert setup.BY_KEY["documents"].kind == setup.DOCUMENTS
    assert setup.KEY_SERVICES["documents"] == ("ai",)


def test_step_says_gemini_reads_them_and_needs_the_key(client, board):
    page = client.get(step_url()).content.decode()
    assert "Google Gemini" in page
    assert 'data-testid="setup-documents-no-key"' in page
    assert "needs the Gemini key" in page
    assert "Declaration (covenants)" in page and "Rules and Regulations" in page
    assert 'type="password"' not in page


def test_step_offers_reading_once_a_key_and_a_document_are_there(client, board, ai_key):
    page = client.get(step_url()).content.decode()
    assert "Read the documents and propose settings" in page
    assert "disabled" in page  # nothing listed yet
    _listed(board)
    page = client.get(step_url()).content.decode()
    assert 'name="docs_action" value="read"><button type="submit">' in page


@pytest.mark.parametrize("who", ["manager", "owner", "sysadmin", "auditor", "arc_reviewer"])
def test_only_the_board_uses_the_step(client, who, board):
    _listed(board)
    lot = LotFactory(street_address="2 Bravo Way")
    roles = {
        "manager": [Role.MANAGER],
        "sysadmin": [Role.SYSADMIN],
        "auditor": [Role.AUDITOR],
        "arc_reviewer": [Role.ARC_REVIEWER],
        "owner": [],
    }[who]
    user = make_member(lots=[lot] if who == "owner" else [], roles=roles)
    client.force_login(user)
    assert client.get(step_url()).status_code == 403
    response = client.post(
        step_url(), {"docs_action": "upload", "kind": "bylaws", "file": _pdf(name="b.pdf")}
    )
    assert response.status_code == 403
    assert client.post(step_url(), {"docs_action": "read"}).status_code == 403
    assert client.post(step_url("charge"), {"proposal_action": "confirm:1"}).status_code == 403
    assert not GoverningSource.objects.filter(kind="bylaws").exists()


def test_the_manager_uploads_in_the_library_but_decides_nothing(board):
    manager = make_member(roles=[Role.MANAGER])
    with pytest.raises(PermissionDenied):
        docread.upload("declaration", _pdf(), actor=manager)
    reading, _ = _read(board, [_item()])
    proposal = RuleProposal.objects.get(reading=reading)
    with pytest.raises(PermissionDenied):
        docread.confirm(proposal, actor=manager)
    with pytest.raises(PermissionDenied):
        docread.reject(proposal, actor=manager)
    with pytest.raises(PermissionDenied):
        docread.request_reading(actor=manager)
    assert not RuleProposalDecision.objects.exists()


def test_anonymous_visitors_are_sent_to_sign_in(client):
    response = client.post(step_url(), {"docs_action": "read"})
    assert response.status_code == 302 and "login" in response["Location"]


# --- Uploading and listing ---------------------------------------------------------------


def test_upload_files_it_in_governing_documents_for_owners(client, board):
    response = client.post(
        step_url(),
        {"docs_action": "upload", "kind": "declaration", "title": "", "file": _pdf()},
    )
    assert response.status_code == 302
    document = docread.sources().single["declaration"]
    assert document.title == "Declaration"
    assert document.category == Category.GOVERNING
    assert document.visibility == Visibility.OWNERS
    assert document.folder == Folder.objects.get(name="Governing documents")
    assert document.folder.visibility == Visibility.OWNERS
    assert AuditEvent.objects.filter(action="document.version_uploaded").exists()
    event = AuditEvent.objects.get(action="setup.governing_document_added")
    assert event.metadata == {"kind": "declaration"}
    # The same kind again is a new version of the same library document.
    client.post(step_url(), {"docs_action": "upload", "kind": "declaration", "file": _pdf()})
    document.refresh_from_db()
    assert document.versions.count() == 2
    assert Document.objects.unscoped("t").filter(category=Category.GOVERNING).count() == 1
    page = client.get(step_url()).content.decode()
    assert "version 2" in page


def test_upload_board_only_and_rules_category(board):
    document = docread.upload("rules", _pdf(name="rules.pdf"), board_only=True, actor=board)
    assert document.visibility == Visibility.BOARD and document.folder is None
    assert document.category == Category.POLICIES
    assert docread.sources().single["rules"] == document


def test_a_hostile_upload_is_refused_on_the_form(client, board):
    fake = SimpleUploadedFile(
        "declaration.pdf", b"MZ\x90\x00not a pdf", content_type="application/pdf"
    )
    response = client.post(
        step_url(), {"docs_action": "upload", "kind": "declaration", "file": fake}
    )
    assert response.status_code == 200  # the form again, with the library's refusal
    assert b'class="alert danger"' in response.content
    assert docread.sources().count == 0
    assert not Document.objects.unscoped("t").exists()


def test_pick_and_remove_library_documents(client, board):
    from documents import services as documents

    existing = documents.create_document(
        title="Bylaws (fictional)",
        category="governing",
        visibility="owners",
        file=_pdf(name="bylaws.pdf"),
        actor=board,
    )
    lot_doc = documents.create_document(
        title="Plot plan",
        category="lot",
        visibility="lot",
        lot=LotFactory(street_address="3 Charlie Way"),
        file=_pdf(name="plot.pdf"),
        actor=board,
    )
    page = client.get(step_url()).content.decode()
    assert "Bylaws (fictional)" in page and "Plot plan" not in page
    client.post(step_url(), {"docs_action": "pick", "kind": "bylaws", "document": existing.pk})
    assert docread.sources().single["bylaws"] == existing
    response = client.post(
        step_url(), {"docs_action": "pick", "kind": "amendment", "document": lot_doc.pk}
    )
    assert response.status_code == 200 and b"Choose a document" in response.content
    assert docread.sources().amendments == []
    client.post(step_url(), {"docs_action": "remove", "kind": "bylaws", "document": existing.pk})
    assert docread.sources().single["bylaws"] is None
    assert Document.objects.unscoped("t").filter(pk=existing.pk, archived=False).exists()
    assert GoverningSource.objects.count() == 2  # added, then removed: append-only


def test_archived_documents_drop_off_the_list(board):
    from documents import services as documents

    document = _listed(board)
    documents.set_archived(document, archived=True, actor=board)
    assert docread.sources().single["declaration"] is None


# --- Reading ------------------------------------------------------------------------------


def test_reading_needs_the_key_and_a_document(board):
    with pytest.raises(docread.DocReadError, match="Gemini key"):
        docread.request_reading(actor=board)
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        with pytest.raises(docread.DocReadError, match="Declaration"):
            docread.request_reading(actor=board)
        _listed(board)
        reading = docread.request_reading(actor=board)
        assert reading.state == DocumentReading.State.QUEUED
        with pytest.raises(docread.DocReadError, match="already"):
            docread.request_reading(actor=board)


def test_the_job_is_queued_after_commit(board, ai_key, django_capture_on_commit_callbacks):
    _listed(board)
    with (
        mock.patch("community.tasks.read_governing_documents.defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        reading = docread.request_reading(actor=board)
    defer.assert_called_once_with(reading_id=reading.pk)


def test_reading_sends_the_files_and_the_rule_list_not_portal_data(board):
    reading, fake = _read(board, [_item()])
    assert reading.state == DocumentReading.State.DONE and reading.proposed == 1
    batch, catalogue = fake.call_args.args
    assert len(batch) == 1 and batch[0]["ref"] == "D1" and batch[0]["kind"] == "Declaration"
    assert batch[0]["data"].startswith(b"%PDF-")
    keys = {c["key"] for c in catalogue}
    assert "late_fee.cents" in keys
    assert not any(k.startswith(("recovery.", "monitoring.")) for k in keys)
    assert all(set(c) == {"key", "label", "kind", "help", "allowed"} for c in catalogue)
    assert reading.documents[0]["pages"] == 2 and reading.documents[0]["text"] is True
    event = AuditEvent.objects.get(action="setup.document_reading_done")
    assert event.metadata["outcome"] == "done" and event.metadata["proposals"] == 1


def test_a_second_run_of_the_job_does_nothing(board):
    reading, _ = _read(board, [_item()])
    with mock.patch("core.ai.read_governing_documents") as again:
        assert docread.run_reading(reading.pk) == 0
    again.assert_not_called()


def test_reader_failure_is_recorded_without_content(board, caplog):
    from core import ai

    _listed(board)
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        reading = docread.request_reading(actor=board)
    with mock.patch(
        "core.ai.read_governing_documents",
        side_effect=ai.AIError("The reading service could not be reached."),
    ):
        docread.run_reading(reading.pk)
    reading.refresh_from_db()
    assert reading.state == "failed" and "could not be reached" in reading.error
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        reading = docread.request_reading(actor=board)
    with mock.patch("core.ai.read_governing_documents", side_effect=KeyError(QUOTE)):
        docread.run_reading(reading.pk)
    reading.refresh_from_db()
    assert (
        reading.state == "failed" and reading.error == "Reading failed (KeyError). Try again later."
    )
    assert QUOTE not in caplog.text


def test_large_or_mixed_documents_are_sent_as_text_split_by_pages(board, monkeypatch):
    monkeypatch.setattr(docread, "INLINE_LIMIT", 10)
    monkeypatch.setattr(docread, "TEXT_BATCH", 300)
    _listed(board)
    reading, fake = _read(board, [_item()])
    assert fake.call_count >= 2
    first = fake.call_args_list[0].args[0][0]
    assert "data" not in first and first["text"].startswith("[Page 1]")
    later = fake.call_args_list[-1].args[0][0]
    assert "continued from page" in later["kind"]
    assert reading.proposed == 1


def test_files_waiting_for_their_scan_are_not_read(board, settings):
    settings.DOCUMENT_REQUIRE_CLEAN_SCAN = True  # tests store files "unscanned"
    _listed(board)
    ok, why = docread.readable(docread.sources().single["declaration"])
    assert not ok and "malware scan" in why
    with (
        mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
        pytest.raises(docread.DocReadError, match="malware scan"),
    ):
        docread.request_reading(actor=board)


# --- Checking what the reader returns -------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "not a list",
        {"key": "late_fee.cents"},
        [None, 1, "x", [], True],
        [_item(key="no.such.rule")],
        [_item(key="recovery.wait_hours", value="1")],  # never from documents
        [_item(document="D9")],
        [_item(document=None)],
        [_item(value="-5.00")],
        [_item(value="lots")],
        [_item(value={"nested": "dict"})],
        [_item(value="9" * 80)],
        [_item(key="vote.quorum_percent", value="150")],
        [_item(key="dues.due_day", value="ten")],
        [_item(key="dues.auto_post", value="maybe")],
        [_item(key="charge.term", value="<script>alert(1)</script>")],
        [_item(key="payments.credit_card_surcharge_bp", value="9")],  # above the card-network cap
    ],
)
def test_garbage_and_out_of_range_answers_are_dropped(board, answer):
    from community.rules import REGISTRY

    assert "late_fee.cents" in REGISTRY
    reading, _ = _read(board, answer)
    assert reading.state == "done"
    assert not RuleProposal.objects.filter(reading=reading).exists()


def test_values_are_parsed_with_the_rules_own_input_rules(board):
    from community.rules import REGISTRY

    items = [
        _item(value="$1,025"),
        _item(key="dues.due_day", value="15 days", quote="", confidence="high"),
        _item(key="dues.auto_post", value="Yes", confidence=250, page=99),
    ]
    if "vote.quorum_percent" in REGISTRY:
        items.append(_item(key="vote.quorum_percent", value="51%", confidence=-3))
    reading, _ = _read(board, items)
    got = {p.key: p for p in RuleProposal.objects.filter(reading=reading)}
    assert got["late_fee.cents"].value == "102500"
    assert got["dues.due_day"].value == "15" and got["dues.due_day"].confidence == 0
    assert got["dues.auto_post"].value == "true"
    assert got["dues.auto_post"].confidence == 0  # out of range is not trusted
    assert got["dues.auto_post"].page in (None, 1)  # page 99 does not exist
    if "vote.quorum_percent" in got:
        assert got["vote.quorum_percent"].value == "51"


def test_text_is_cut_to_size_and_kept_on_one_line(board):
    reading, _ = _read(
        board,
        [_item(section="Art. VI\n\nSec. 3 " + "x" * 200, quote=QUOTE + "\n" + "y" * 400)],
    )
    p = RuleProposal.objects.get(reading=reading)
    assert "\n" not in p.section and len(p.section) <= docread.MAX_SECTION
    assert "\n" not in p.quote and len(p.quote) <= docread.MAX_QUOTE
    assert len(p.citation) <= 200


def test_one_proposal_per_rule_a_verified_quote_first(board):
    reading, _ = _read(
        board,
        [
            _item(
                value="30.00", quote="A late fee of thirty dollars applies always", confidence=99
            ),
            _item(value="25.00", confidence=70),
        ],
    )
    p = RuleProposal.objects.get(reading=reading)
    assert p.value == "2500" and p.quote_check == "found"
    assert reading.dropped == 1


@pytest.mark.parametrize(
    ("quote", "page", "check", "final_page"),
    [
        (QUOTE, 1, "found", 1),
        ("a late fee of $25.00 is   CHARGED when an assessment", 1, "found", 1),
        ("The Architectural Review Committee shall decide within 45 days", 1, "other_page", 2),
        ("A late fee of $40.00 is charged on the first day", 1, "not_found", 1),
        ("15 days", 1, "not_found", 1),  # too short to prove anything
        ("", 1, "not_found", 1),
    ],
)
def test_quotes_are_checked_against_the_documents_text(board, quote, page, check, final_page):
    reading, _ = _read(board, [_item(quote=quote, page=page)])
    p = RuleProposal.objects.get(reading=reading)
    assert p.quote_check == check
    assert p.page == final_page
    assert p.citation == f"Declaration Art. VI, Sec. 3, p. {final_page}"


def test_a_document_without_text_is_marked_check_by_hand(board):
    from documents import services as documents

    png = SimpleUploadedFile(
        "scan.png",
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 64,
        content_type="image/png",
    )
    document = documents.create_document(
        title="Scanned declaration",
        category="governing",
        visibility="owners",
        file=png,
        actor=board,
    )
    docread.add_source("declaration", document, actor=board)
    reading, fake = _read(board, [_item()])
    p = RuleProposal.objects.get(reading=reading)
    assert p.quote_check == "no_text"
    assert fake.call_args.args[0][0]["content_type"] == "image/png"


def test_text_extraction_from_text_and_word_files():
    assert docread.extract_pages(b"Page one\fPage two", "text/plain") == ["Page one", "Page two"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Article II</w:t></w:r></w:p><w:p><w:r><w:t>Dues</w:t>"
            "</w:r></w:p></w:body></w:document>",
        )
    word = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert docread.extract_pages(buf.getvalue(), word) == ["Article II\nDues"]
    assert docread.extract_pages(b"%PDF-1.4 broken", "application/pdf") is None
    assert docread.extract_pages(b"PK broken", word) is None
    assert docread.extract_pages(b"\x89PNG", "image/png") is None


def test_the_reader_call_refuses_unexpected_answers(settings):
    from core import ai

    def answer(body):
        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return body

        return R()

    docs = [{"ref": "D1", "kind": "Declaration", "text": "[Page 1]\nText"}]
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        for body in (
            b"not json",
            json.dumps({"candidates": []}).encode(),
            json.dumps({"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}).encode(),
        ):
            with (
                mock.patch("urllib.request.urlopen", return_value=answer(body)),
                pytest.raises(ai.AIError),
            ):
                ai.read_governing_documents(docs, [])
        good = {"candidates": [{"content": {"parts": [{"text": json.dumps([{"key": "x"}])}]}}]}
        with mock.patch(
            "urllib.request.urlopen", return_value=answer(json.dumps(good).encode())
        ) as call:
            assert ai.read_governing_documents(docs, []) == [{"key": "x"}]
        request = call.call_args.args[0]
        assert request.get_header("X-goog-api-key") == "TESTONLY-gemini"
        assert "TESTONLY" not in request.full_url
    with mock.patch("core.ai.api_key", return_value=""), pytest.raises(ai.AIError):
        ai.read_governing_documents(docs, [])


# --- Proposals on the steps, confirming and rejecting ----------------------------------------


def test_the_proposal_shows_beside_its_setting(client, board):
    _read(board, [_item()])
    page = client.get(step_url("late_fees")).content.decode()
    assert 'data-proposal-key="late_fee.cents"' in page
    assert "From the governing documents" in page
    assert "Declaration Art. VI, Sec. 3, p. 1" in page
    assert QUOTE.replace("$", "$") in page.replace("&#x27;", "'")
    assert 'id="setup-proposal-actions"' in page
    assert "go to page 1" in page
    # And on the documents step, grouped by its step.
    page = client.get(step_url()).content.decode()
    assert "Proposals waiting (1)" in page


def test_confirm_saves_the_rule_with_its_citation_and_audit(client, board):
    reading, _ = _read(board, [_item()])
    p = RuleProposal.objects.get(reading=reading)
    response = client.post(
        step_url("late_fees"),
        {
            "proposal_action": f"confirm:{p.pk}",
            f"proposal-{p.pk}-value": "25.00",
            f"proposal-{p.pk}-citation": p.citation,
        },
    )
    assert response.status_code == 302 and response["Location"].endswith("#rule-late_fee.cents")
    rule = GoverningRule.objects.get(key="late_fee.cents")
    assert (rule.value, rule.citation) == ("2500", "Declaration Art. VI, Sec. 3, p. 1")
    assert rule.updated_by == board
    decision = RuleProposalDecision.objects.get(proposal=p)
    assert decision.action == "confirmed" and decision.by == board
    event = AuditEvent.objects.get(action="setup.rule_proposal_confirmed")
    assert event.metadata["key"] == "late_fee.cents" and event.metadata["edited"] is False
    assert AuditEvent.objects.filter(action="community.rule_changed").exists()
    for e in AuditEvent.objects.all():
        assert QUOTE not in json.dumps(e.metadata)
    assert "late_fee.cents" not in docread.pending()
    # Dealt with once only.
    with pytest.raises(docread.DocReadError, match="already"):
        docread.confirm(p, actor=board)


def test_edit_then_confirm_records_what_was_saved(client, board):
    reading, _ = _read(board, [_item()])
    p = RuleProposal.objects.get(reading=reading)
    client.post(
        step_url("late_fees"),
        {
            "proposal_action": f"confirm:{p.pk}",
            f"proposal-{p.pk}-value": "30.00",
            f"proposal-{p.pk}-citation": "Declaration §6.3 as amended",
        },
    )
    rule = GoverningRule.objects.get(key="late_fee.cents")
    assert (rule.value, rule.citation) == ("3000", "Declaration §6.3 as amended")
    decision = RuleProposalDecision.objects.get(proposal=p)
    assert decision.action == "edited" and decision.value == "3000"
    assert AuditEvent.objects.get(action="setup.rule_proposal_confirmed").metadata["edited"]


def test_a_bad_edit_shows_the_error_beside_the_proposal(client, board):
    reading, _ = _read(board, [_item()])
    p = RuleProposal.objects.get(reading=reading)
    response = client.post(
        step_url("late_fees"),
        {"proposal_action": f"confirm:{p.pk}", f"proposal-{p.pk}-value": "twelve"},
    )
    assert response.status_code == 200
    assert b"Enter the amount in dollars" in response.content
    assert not GoverningRule.objects.filter(key="late_fee.cents").exists()
    assert not RuleProposalDecision.objects.exists()


def test_reject_records_a_decision_and_changes_nothing(client, board):
    reading, _ = _read(board, [_item()])
    p = RuleProposal.objects.get(reading=reading)
    client.post(step_url("late_fees"), {"proposal_action": f"reject:{p.pk}"})
    assert RuleProposalDecision.objects.get(proposal=p).action == "rejected"
    assert not GoverningRule.objects.filter(key="late_fee.cents").exists()
    assert AuditEvent.objects.get(action="setup.rule_proposal_rejected").metadata == {
        "key": "late_fee.cents"
    }


def test_a_newer_reading_replaces_older_proposals(board):
    first, _ = _read(board, [_item()])
    old = RuleProposal.objects.get(reading=first)
    second, _ = _read(board, [_item(value="26.00", quote="")])
    assert docread.pending()["late_fee.cents"].reading_id == second.pk
    with pytest.raises(docread.DocReadError, match="newer reading"):
        docread.confirm(old, actor=board)


def test_unknown_proposal_ids_are_not_found(client, board):
    assert client.post(step_url("late_fees"), {"proposal_action": "confirm:999"}).status_code == 404
    assert client.post(step_url("late_fees"), {"proposal_action": "nonsense"}).status_code == 404


def test_confirm_shown_confirms_only_high_confidence_verified_items_shown(client, board):
    reading, _ = _read(
        board,
        [
            _item(),  # high and verified
            _item(
                key="dues.due_day",
                value="1",
                quote="due on the first of every month",
                confidence=95,
            ),
            _item(
                key="arc.review_days",
                value="45",
                section="Art. IX, Sec. 2",
                page=2,
                quote="The Architectural Review Committee shall decide within 45 days",
                confidence=60,
            ),
        ],
    )
    by_key = {p.key: p for p in RuleProposal.objects.filter(reading=reading)}
    page = client.get(step_url()).content.decode()
    assert "Confirm these 1 as proposed" in page
    shown = [p.pk for p in by_key.values()]  # even if every id came back
    client.post(step_url(), {"proposal_action": "confirm_shown", "shown": shown})
    assert set(RuleProposalDecision.objects.values_list("proposal__key", flat=True)) == {
        "late_fee.cents"
    }
    assert AuditEvent.objects.get(action="setup.rule_proposal_confirmed").metadata["bulk"]


def test_review_lists_the_documents_and_waiting_proposals(client, board):
    _read(board, [_item()])
    page = client.get(step_url("review")).content.decode()
    assert "Proposals from the documents not yet confirmed or rejected" in page
    assert "Not listed" in page  # Bylaws and Rules


def test_proposals_and_decisions_are_append_only(board):
    reading, _ = _read(board, [_item()])
    p = RuleProposal.objects.get(reading=reading)
    decision = docread.reject(p, actor=board)
    source = GoverningSource.objects.first()
    for obj in (p, decision, source):
        obj.save_attempt = True
        with pytest.raises(AppendOnlyError):
            obj.save()
        with pytest.raises(AppendOnlyError):
            obj.delete()
    with pytest.raises(AppendOnlyError):
        RuleProposal.objects.filter(pk=p.pk).update(value="1")
    with pytest.raises(PermissionError):
        reading.delete()


def test_the_demo_documents_are_fictional_and_read_through_the_same_checks(board):
    from community.demo import governing

    with mock.patch("core.ai.read_governing_documents") as gemini:
        assert governing.seed(board) == len(governing.ANSWER)
    gemini.assert_not_called()
    listed = docread.sources()
    assert listed.count == 3
    assert all("FICTIONAL DEMO" in d.title for _kind, d in listed.all())
    checks = {p.key: p.quote_check for p in docread.pending().values()}
    assert checks.pop("resale.fee_cents") == "not_found"
    assert set(checks.values()) == {"found"}


def test_a_proposal_that_loosens_a_control_is_not_confirmed_here(board):
    """0.60.1 (full-check review BUG-002): set_rule returns a waiting change
    for a loosening (D168 addendum) and records nothing, so the proposal is
    not recorded as confirmed: it stays to act on, with a note to use
    Community settings, and no waiting change is left behind."""
    from community import services
    from core import delayed, rule_guard

    services.set_rule(
        key="invoice.dual_approval_cents", value="200000", citation="Board resolution", actor=board
    )
    reading, _ = _read(
        board, [_item(key="invoice.dual_approval_cents", value="9000.00", confidence=95)]
    )
    p = RuleProposal.objects.get(reading=reading)
    with pytest.raises(docread.DocReadError, match="loosens a control"):
        docread.confirm(p, actor=board)
    assert GoverningRule.objects.get(key="invoice.dual_approval_cents").value == "200000"
    assert not RuleProposalDecision.objects.filter(proposal=p).exists()
    assert "invoice.dual_approval_cents" in docread.pending()
    assert not delayed.open_actions(rule_guard.KIND)
    # Confirm all shown leaves it for a person too.
    assert docread.confirm_shown([p.pk], actor=board) == 0


def test_in_initial_setup_mode_a_loosening_confirmed_alone_is_saved(board):
    """D112: in initial setup mode one board member with a fresh check
    completes a loosening alone, so the documents step saves it (0.60.1
    review EXP-002)."""
    import time

    from django.test import RequestFactory

    from community import services
    from core import setup_mode

    services.set_rule(
        key="invoice.dual_approval_cents", value="200000", citation="Board resolution", actor=board
    )
    if not setup_mode.on():
        setup_mode.start(reason="fresh install")
    request = RequestFactory().post("/")
    request.user = board
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    reading, _ = _read(
        board, [_item(key="invoice.dual_approval_cents", value="9000.00", confidence=95)]
    )
    p = RuleProposal.objects.get(reading=reading)
    docread.confirm(p, actor=board, request=request)
    assert GoverningRule.objects.get(key="invoice.dual_approval_cents").value == "900000"
    assert RuleProposalDecision.objects.filter(proposal=p).exists()
