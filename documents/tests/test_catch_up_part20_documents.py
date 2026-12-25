"""Catch-up 0.174, documents: a copy sent to the signed-in Verify page never touches the
disk, and a page for the whole board never names a document one member may not open."""

from __future__ import annotations

from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from community.tests.factories import make_member
from core import maskcopy
from documents import esign, retention, services
from documents.models import Document, EnvelopeKind, StandingAcknowledgement
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db


def _upload(data: bytes):
    return {"copy": SimpleUploadedFile("copy.pdf", data, content_type="application/pdf")}


def test_a_copy_to_check_stays_in_memory(client, settings):
    settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 10  # everything would go to a temporary file
    client.force_login(make_member(board=True))
    with mock.patch(
        "django.core.files.uploadhandler.TemporaryUploadedFile",
        side_effect=AssertionError("written to the disk"),
    ):
        page = client.post(reverse("signature_verify"), _upload(b"%PDF-1.4 " + b"x" * 5000))
    assert page.status_code == 200
    assert 'data-testid="verify-unreadable"' in page.content.decode()


def test_a_copy_that_is_too_large_is_refused_before_it_is_read(client, monkeypatch):
    monkeypatch.setattr(esign, "VERIFY_MAX_BYTES", 1000)
    client.force_login(make_member(board=True))
    with mock.patch("documents.esign.verify_copy") as check:
        big = client.post(reverse("signature_verify"), _upload(b"x" * 200_000), follow=True)
        # The declared size is only a little over: the file itself is what is refused.
        small = client.post(reverse("signature_verify"), _upload(b"x" * 2000), follow=True)
    check.assert_not_called()
    for page in (big, small):
        assert "too large to be a signed document" in page.content.decode()


def test_the_signed_in_check_still_needs_the_form_of_this_site():
    client = Client(enforce_csrf_checks=True)
    client.force_login(make_member(board=True))
    page = client.post(reverse("signature_verify"), _upload(b"%PDF-1.4 x"))
    assert page.status_code == 403


def _hidden_from(monkeypatch, user, document):
    """As a recused member's papers are: ``user`` may not open ``document``."""
    real = Document.objects.for_user

    def for_user(who):
        rows = real(who)
        return rows.exclude(pk=document.pk) if who == user else rows

    monkeypatch.setattr(Document.objects, "for_user", for_user)


@pytest.fixture
def private_paper():
    board, other = make_member(board=True), make_member(board=True)
    document = services.create_document(
        title="Dispute with a neighbor",
        category="other",
        visibility="board",
        file=pdf("dispute.pdf"),
        actor=board,
    )
    return board, other, document


def test_a_hold_does_not_name_a_document_to_someone_who_may_not_open_it(
    client, monkeypatch, private_paper
):
    board, other, document = private_paper
    retention.place_hold(document=document, reason="Claim by the neighbor", actor=board)
    _hidden_from(monkeypatch, other, document)
    client.force_login(board)
    page = client.get(reverse("records_retention")).content.decode()
    assert document.title in page and "Claim by the neighbor" in page
    client.force_login(other)
    page = client.get(reverse("records_retention")).content.decode()
    assert document.title not in page and "Claim by the neighbor" not in page
    assert "A document you can&#x27;t open" in page or "A document you can't open" in page


def test_the_signatures_page_leaves_out_a_standing_paper_one_may_not_open(
    client, monkeypatch, private_paper
):
    board, other, document = private_paper
    StandingAcknowledgement.objects.create(
        document=document, kind=EnvelopeKind.values[0], added_by=board
    )
    _hidden_from(monkeypatch, other, document)
    client.force_login(board)
    assert document.title in client.get(reverse("signatures")).content.decode()
    client.force_login(other)
    assert document.title not in client.get(reverse("signatures")).content.decode()


def test_the_masked_copy_replaces_written_text_in_lower_case():
    row = {"description": "smith", "source_ref": "jones", "fund": "operating", "amount": 100}
    out = maskcopy._json_scrub({"rows": [row]})["rows"][0]
    assert "smith" not in out["description"] and "jones" not in out["source_ref"]
    assert (out["fund"], out["amount"]) == ("operating", 100)
    from operations.vendor_onboarding import TEXT_FIELDS

    form = dict.fromkeys(TEXT_FIELDS, "smith") | {"entity_type": "llc", "tin_last4": "4321"}
    out = maskcopy._json_scrub(form)
    assert out.pop("entity_type") == "llc"  # a code, not something typed
    assert out.pop("tin_last4") == "0000"
    assert "smith" not in out.values()


def test_the_retention_page_names_no_document_one_may_not_open(client, monkeypatch):
    """#560: only the holds left the name out; the lists of what is due, waiting and
    disposed of still gave it."""
    from documents.tests.test_retention import old_doc

    board, other = make_member(board=True), make_member(board=True)
    due, waiting, gone = (
        old_doc(board, "financial", f"{word} dispute papers", 9)
        for word in ("Alpha", "Bravo", "Carol")
    )
    for document in (waiting, gone):
        request = retention.propose(
            [document.current_version_id], reason=f"About {document.title}", actor=board
        )
    retention.decide(request, approve=True, actor=other)
    # One disposal of two files, of which the third member may open one.
    open_one, not_one = (
        old_doc(board, "financial", title, 9) for title in ("Old ledger", "Delta dispute papers")
    )
    both = [open_one.current_version_id, not_one.current_version_id]
    mixed = retention.propose(both, reason="Ledger and Delta dispute papers", actor=board)
    retention.decide(mixed, approve=True, actor=other)
    third = make_member(board=True)
    real = Document.objects.for_user
    hidden = [due.pk, waiting.pk, gone.pk, not_one.pk]
    monkeypatch.setattr(
        Document.objects,
        "for_user",
        lambda who: real(who).exclude(pk__in=hidden) if who == third else real(who),
    )
    client.force_login(board)
    page = client.get(reverse("records_retention"))
    assert page.content.decode().count("dispute papers") >= 6
    box = f'name="version" value="{due.current_version_id}"'
    assert f"{box} checked" in page.content.decode()
    client.force_login(third)
    page = client.get(reverse("records_retention")).content.decode()
    assert "dispute papers" not in page
    assert page.replace("&#x27;", "'").count("A document you can't open") == 4
    assert "Old ledger" in page and "it covers a document you can&#x27;t open" in page
    monkeypatch.setattr("core.delayed.open_for", lambda *a, **k: None)  # no notice running
    waiting_items = [i.detail for i in retention.my_items(third) if "Confirm" in i.title]
    assert waiting_items and "dispute papers" not in " ".join(waiting_items)
    assert box in page and f"{box} checked" not in page  # not chosen for them unseen
