# ruff: noqa: F811
"""Corrected resale certificates and the certificate's own history (0.107.0,
owner 2026-12-13, D-RESALE-CORRECT and D-RESALE-HISTORY).

A corrected certificate supersedes the one issued: the original's stored
file, signer and answers are kept (append-only), the new one says what was
corrected and that the buyer's five days under 68 Pa.C.S. § 5407(d) start
again (owner: a corrected certificate restarts them), no fee is charged
again, only those who prepare certificates (never on their own home) can
issue it, and Verify still recognizes the superseded copy and says it was
replaced. The history shows every email, mailing and download: who, when
and which certificate. Fictional data only, no network."""

from __future__ import annotations

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from comms import document_send, papermail
from community import services as community
from community.models import ContactProfile
from community.tests.factories import days_ago
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.workflow import WorkflowError
from ledger import resale, resale_history, services
from ledger.models import EntryKind, LedgerEntry, ResaleCertificateRevision, ResaleRequest
from ledger.tests.test_resale_issue import (  # noqa: F401  (fixtures)
    _at_high_security_level,
    _issue,
    _person,
    _rules_before_0870,
    _text,
    _verify,
    no_network,
    ready,
    w,
)

pytestmark = pytest.mark.django_db

REASON = "Item 8 named a suit that was dismissed in November (test)"


def _correct(obj, user, note=REASON, request=None):
    with resale.issuing(request):
        return services.RESALE.apply(obj, "correct", actor=user, note=note, request=request)


def _fresh(obj):
    with system_access("test"):
        return ResaleRequest.objects.get(pk=obj.pk)


def _revisions(obj):
    with system_access("test"):
        return list(ResaleCertificateRevision.objects.filter(resale_id=obj.pk).order_by("number"))


def _read(revision) -> bytes:
    with system_access("test"), revision.attachment.file.open("rb") as fh:
        return fh.read()


def _download(client, user, obj, query="") -> bytes:
    client.force_login(user)
    response = client.get(reverse("resale_pdf", args=[obj.pk]) + query)
    assert response.status_code == 200
    return b"".join(response.streaming_content) if response.streaming else response.content


@pytest.fixture
def issued(ready, no_network):
    _issue(ready["obj"], ready["treasurer"])
    return {**ready, "obj": _fresh(ready["obj"])}


# --- Corrected certificates ---------------------------------------------------------------


def test_the_first_issue_is_certificate_1(issued):
    (first,) = _revisions(issued["obj"])
    assert first.number == 1 and first.reason == ""
    assert first.sha256 == issued["obj"].issued_sha256
    assert first.answers["unit_conditions_answer"] == "none_known"


def test_a_correction_supersedes_and_keeps_the_original(issued):
    obj = issued["obj"]
    original = _read(_revisions(obj)[0])
    services.save_disclosures(
        obj, "", actor=issued["treasurer"], answers={"judgments": "None (test)"}
    )
    _correct(_fresh(obj), issued["treasurer"])
    obj = _fresh(obj)
    first, second = _revisions(obj)
    assert obj.state == "issued" and second.number == 2 and second.reason == REASON
    # The original is exactly as issued, still stored and still served.
    assert _read(first) == original and first.sha256 == resale.sha256(original)
    assert obj.issued_sha256 == second.sha256 != first.sha256
    assert (
        first.answers["judgments"] != "None (test)" and second.answers["judgments"] == "None (test)"
    )
    text = _text(_read(second))
    assert "Corrected certificate (certificate 2 for this request)" in text
    assert REASON in text and "start again when this corrected certificate is provided" in text
    assert "Corrected certificate" not in _text(original)
    # Append-only: the revision can never change.
    with pytest.raises(AppendOnlyError):
        first.reason = "changed"
        first.save()


def test_a_correction_needs_a_note_and_charges_no_second_fee(issued):
    obj = issued["obj"]
    with pytest.raises(WorkflowError):
        _correct(obj, issued["treasurer"], note="  ")
    _correct(obj, issued["treasurer"])
    with system_access("test"):
        fees = LedgerEntry.objects.filter(lot_id=obj.lot_id, kind=EntryKind.RESALE_FEE)
        assert fees.count() == (1 if obj.fee_cents else 0)


def test_the_seller_and_owners_cannot_correct(issued):
    with pytest.raises(PermissionDenied):
        _correct(issued["obj"], issued["owner"])


def test_a_board_member_never_corrects_their_own_homes_certificate(issued):
    seller = issued["treasurer"]
    community.record_ownership(
        person=_person(seller), lot=issued["lot"], start_date=days_ago(400), actor=SYSTEM
    )
    with pytest.raises(WorkflowError):
        _correct(_fresh(issued["obj"]), seller)


def test_the_requester_is_told_the_five_days_start_again(
    issued, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _correct(issued["obj"], issued["treasurer"])
    (message,) = [m for m in mail.outbox if "Corrected resale certificate" in m.subject]
    assert "five days to cancel" in message.body and "start again" in message.body


def test_download_serves_the_current_and_each_earlier_certificate(client, issued):
    obj = issued["obj"]
    original = _read(_revisions(obj)[0])
    _correct(obj, issued["treasurer"])
    second = _read(_revisions(obj)[1])
    assert _download(client, issued["owner"], obj) == second
    assert _download(client, issued["owner"], obj, "?certificate=1") == original
    assert client.get(reverse("resale_pdf", args=[obj.pk]) + "?certificate=9").status_code == 404
    # An owner never gets a draft of a correction.
    assert _download(client, issued["owner"], obj, "?preview=1") == second


def test_the_page_lists_the_certificates_and_offers_the_correction(client, issued):
    obj = issued["obj"]
    _correct(obj, issued["treasurer"])
    client.force_login(issued["board"])
    page = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    assert 'data-testid="resale-certificate-1"' in page
    assert 'data-testid="resale-certificate-2"' in page and "Superseded" in page
    assert 'data-testid="resale-correct"' in page and "wf-step-correct" in page
    assert 'data-testid="resale-five-days"' in page and "starts the five days again" in page
    client.force_login(issued["owner"])
    page = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    assert 'data-testid="resale-certificate-2"' in page
    assert 'data-testid="resale-correct"' not in page and "wf-step-correct" not in page


def test_the_correction_draft_is_unsigned_and_says_so(client, issued):
    data = _download(client, issued["treasurer"], issued["obj"], "?preview=1")
    text = _text(data)
    assert "Corrected certificate (certificate 2" in text and "Signed electronically" not in text
    event = AuditEvent.objects.filter(action="resale.certificate_downloaded").latest("id")
    assert event.metadata["preview"] is True and event.metadata["revision"] is None


def test_verify_knows_a_superseded_certificate(client, issued):
    obj = issued["obj"]
    original = _read(_revisions(obj)[0])
    _correct(obj, issued["treasurer"])
    page = _verify(client, issued["board"], original)
    assert 'data-testid="verify-resale-genuine"' in page
    assert 'data-testid="verify-resale-superseded"' in page and "corrected certificate 2" in page
    page = _verify(client, issued["board"], _read(_revisions(obj)[1]))
    assert "(corrected certificate 2)" in page and "verify-resale-superseded" not in page


# --- The certificate's history ------------------------------------------------------------


def _consent(user):
    with system_access("test"):
        profile, _ = ContactProfile.objects.get_or_create(person=_person(user))
        profile.electronic_notice_consent = True
        profile.save()


def test_history_shows_each_email_mailing_and_download_with_its_certificate(client, issued):
    obj = issued["obj"]
    _consent(issued["owner"])
    _download(client, issued["owner"], obj)
    document_send.send("resale_certificate", str(obj.pk), channel="email", actor=issued["board"])
    _correct(obj, issued["treasurer"])
    document_send.send("resale_certificate", str(obj.pk), channel="email", actor=issued["board"])
    result = document_send.send(
        "resale_certificate", str(obj.pk), channel="mail", actor=issued["board"]
    )
    with system_access("test"):
        from comms.models import Mailing

        mailing = Mailing.objects.get(pk=result["mailing_id"])
    papermail.record_mailed(mailing, actor=issued["board"], mailed_on=days_ago(0))
    _download(client, issued["board"], obj, "?certificate=1")
    entries = resale_history.history(_fresh(obj), issued["board"])
    whats = [e.what for e in entries]
    assert "Downloaded certificate 1" in whats  # the owner's, then the board's
    assert whats.count("Downloaded certificate 1") == 2
    assert "Emailed certificate 1" in whats and "Emailed certificate 2" in whats
    assert "Sent certificate 2 by mail" in whats and "Mailed certificate 2" in whats
    assert "Certificate 1 issued" in whats and "Corrected certificate 2 issued" in whats
    emailed = next(e for e in entries if e.what == "Emailed certificate 2")
    assert emailed.who == issued["board"] and emailed.detail.startswith("To 1 person")
    # 0.107.0 review BUG-002: who marked it mailed is on the history.
    mailed = next(e for e in entries if e.what == "Mailed certificate 2")
    assert mailed.who == issued["board"]
    # Newest first.
    assert entries == sorted(entries, key=lambda e: e.at, reverse=True)
    # The page shows it.
    client.force_login(issued["board"])
    page = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    assert 'data-testid="resale-history"' in page and "Mailed certificate 2" in page


def test_an_owner_sees_sends_and_their_own_downloads_only(client, issued):
    obj = issued["obj"]
    _download(client, issued["board"], obj)
    _download(client, issued["owner"], obj)
    whats = [e.what for e in resale_history.history(_fresh(obj), issued["owner"])]
    assert whats.count("Downloaded certificate 1") == 1
    whats = [e.what for e in resale_history.history(_fresh(obj), issued["board"])]
    assert whats.count("Downloaded certificate 1") == 2


def test_a_download_before_issue_reads_as_a_draft(client, ready, no_network):
    _download(client, ready["treasurer"], ready["obj"])
    _issue(ready["obj"], ready["treasurer"])
    whats = [e.what for e in resale_history.history(_fresh(ready["obj"]), ready["board"])]
    assert "Draft downloaded (before issue)" in whats


# --- Review fixes (0.107.0 release review) -------------------------------------------------


def test_a_mailing_prepared_before_a_correction_records_the_certificate_it_holds(issued):
    """SEC-003/BUG-003: Paper mail prints and records the certificate the
    mailing was made for, even when a correction is issued meanwhile."""
    obj = issued["obj"]
    result = document_send.send(
        "resale_certificate", str(obj.pk), channel="mail", actor=issued["board"]
    )
    _correct(obj, issued["treasurer"])
    with system_access("test"):
        from comms.models import Mailing

        mailing = Mailing.objects.get(pk=result["mailing_id"])
    assert papermail.document_spec(mailing)["revision"] == 1
    letter = papermail.letters(mailing)[0]
    printed = document_send.render_letter(papermail.document_spec(mailing), letter, final=True)
    assert "Corrected certificate (certificate 2" not in _text(printed)
    papermail.record_mailed(mailing, actor=issued["board"], mailed_on=days_ago(0))
    whats = [e.what for e in resale_history.history(_fresh(obj), issued["board"])]
    assert "Mailed certificate 1" in whats and "Mailed certificate 2" not in whats


def test_no_correction_draft_on_ones_own_homes_certificate(client, issued):
    """SEC-001: the draft is offered as the page offers it, never on one's own home."""
    seller = issued["treasurer"]
    community.record_ownership(
        person=_person(seller), lot=issued["lot"], start_date=days_ago(400), actor=SYSTEM
    )
    client.force_login(seller)
    response = client.get(reverse("resale_pdf", args=[issued["obj"].pk]) + "?preview=1")
    data = b"".join(response.streaming_content) if response.streaming else response.content
    assert "Corrected certificate (certificate 2" not in _text(data)


def test_certificate_numbers_start_with_the_lot_number(client, issued):
    """Owner 2026-12-14: lot 117's certificates are 117-01, 117-02, ..."""
    from ledger.models import ResaleRequest

    obj = issued["obj"]
    lot_number = obj.lot.number
    with system_access("test"):
        order = list(ResaleRequest.objects.unscoped("t").filter(lot_id=obj.lot_id).order_by("pk"))
    assert obj.number_label == f"{lot_number}-{order.index(obj) + 1:02d}"
    client.force_login(issued["board"])
    page = client.get(reverse("resale_detail", args=[obj.pk])).content.decode()
    assert f"Resale certificate {obj.number_label}" in page
    listing = client.get(reverse("resales")).content.decode()
    assert obj.number_label in listing


def test_a_certificate_goes_through_the_print_and_mail_service(issued, settings, monkeypatch):
    """It names nobody it is mailed to, so a page with the name and address goes over it."""
    from comms.tests.service_mail import through_postgrid

    through_postgrid(
        settings, monkeypatch, issued["board"], "resale_certificate", str(issued["obj"].pk)
    )
