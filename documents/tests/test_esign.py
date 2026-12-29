"""Electronic signatures (D121): sending, signing with a fresh second factor,
declining, replacing and cancelling, append-only records, the signed PDF
(certificate page, footers, hashes), the digital seal, verification, the
standing acknowledgements, authorization and audit. No network."""

from __future__ import annotations

import datetime
import hashlib
import io
import socket
import time

import psycopg
import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent, AuditEventNetwork
from community import services as community
from community.models import Office, Person, Role, SeatType
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import pdf as portal_pdf
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from documents import esign, esign_pdf, esign_seal
from documents import services as documents
from documents.models import (
    Document,
    EventKind,
    SignatureEnvelope,
    SignatureEvent,
    SignedDocument,
    SignerSlot,
    StandingAcknowledgement,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path (the rows pinned below); the
    owner's starting values (D181 addendum) are tested in
    core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "keys.service_change")


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """These tests describe the High security level's rules (D111): built
    before the level existed, they keep its two-person and 5-minute rules."""


# --- helpers ------------------------------------------------------------------------------


def real_pdf(name="policy.pdf", pages=2, text="Board policy"):
    paragraphs = []
    for n in range(pages):
        if n:
            paragraphs.append(("pagebreak", ""))
        paragraphs.append(("heading", f"{text} page {n + 1}"))
        paragraphs.append(("normal", "Fictional text for the tests."))
    data = portal_pdf.render(paragraphs, title=text)
    return SimpleUploadedFile(name, data, content_type="application/pdf")


def person_of(user):
    with system_access("test"):
        return Person.objects.get(user=user)


def name_of(user):
    return person_of(user).display_name


def fresh(client, user, *, kind="totp", age=0, method="mfa"):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": method, "type": kind, "at": time.time() - age, "reauthenticated": True}
    ]
    session.save()


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def signer1():
    return make_member(board=True)


@pytest.fixture
def signer2():
    return make_member(board=True)


@pytest.fixture
def library_doc(board):
    return documents.create_document(
        title="Code of conduct",
        category="policies",
        visibility="board",
        file=real_pdf(),
        actor=board,
    )


def send(board, doc, signers, **kw):
    lines = [("person", person_of(u).pk) for u in signers]
    return esign.send(
        actor=board,
        title=kw.pop("title", "Code of conduct 2027"),
        kind=kw.pop("kind", "conduct"),
        lines=lines,
        document=doc,
        **kw,
    )


def sign_via_page(client, user, envelope):
    slot = SignerSlot.objects.unscoped("test").get(
        envelope=envelope, user=user, replaced_by__isnull=True
    )
    fresh(client, user)
    return client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": name_of(user),
            "fingerprint": envelope.original_sha256,
        },
    )


def signed_bytes(envelope) -> bytes:
    signed = SignedDocument.objects.get(envelope=envelope)
    with signed.version.file.open("rb") as fh:
        return fh.read()


def page_texts(data: bytes) -> list[str]:
    from pypdf import PdfReader

    return [p.extract_text() for p in PdfReader(io.BytesIO(data)).pages]


@pytest.fixture
def no_network(monkeypatch):
    """Any outside connection fails the test (the seal and verification are
    offline)."""

    def refuse(*args, **kwargs):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


# --- sending and signing -------------------------------------------------------------------


def test_parallel_flow_produces_the_signed_pdf_with_certificate_and_footers(
    client, board, signer1, signer2, library_doc, django_capture_on_commit_callbacks, no_network
):
    with django_capture_on_commit_callbacks(execute=True):
        envelope = send(board, library_doc, [signer1, signer2])
    assert {m.to[0] for m in mail.outbox} == {signer1.email, signer2.email}
    assert all(m.subject.startswith("[Board] ") for m in mail.outbox)
    assert (
        reverse("signature_sign", args=[envelope.slots.unscoped("test").first().pk])
        in mail.outbox[0].body
    )
    assert envelope.original_sha256 == library_doc.current_version.sha256
    assert envelope.original_pages == 2
    mail.outbox.clear()

    # Any order: the second signer may sign first.
    with django_capture_on_commit_callbacks(execute=True):
        assert sign_via_page(client, signer2, envelope).status_code == 302
    assert esign.state(envelope).status == esign.OPEN
    with django_capture_on_commit_callbacks(execute=True):
        sign_via_page(client, signer1, envelope)
    st = esign.state(envelope)
    assert st.status == esign.COMPLETED
    signed = SignedDocument.objects.get(envelope=envelope)
    data = signed_bytes(envelope)
    assert hashlib.sha256(data).hexdigest() == signed.sha256
    assert signed.document.visibility == "board"
    assert signed.document.title == "Code of conduct 2027 (signed)"
    assert not signed.sealed
    texts = page_texts(data)
    assert len(texts) == signed.pages >= 3
    for n, text in enumerate(texts, start=1):
        assert esign_pdf.footer_text(envelope.ref, n, len(texts), envelope.original_sha256) in text
    certificate = " ".join(texts[2:])
    assert "Signing Details" in certificate
    assert envelope.ref in certificate
    assert envelope.original_sha256 in certificate
    for user in (signer1, signer2):
        assert name_of(user) in certificate
    assert "while signed in to my own portal account" in certificate
    assert "confirmed with my passkey" not in certificate
    assert "not digitally sealed" in certificate
    assert "73 P.S." in certificate
    # The original pages are kept (their own text still there).
    assert "Board policy page 1" in texts[0] and "Board policy page 2" in texts[1]
    # Everyone is told, with a link to their copy.
    assert {m.to[0] for m in mail.outbox} >= {signer1.email, signer2.email, board.email}
    assert any(reverse("signature_signed", args=[envelope.pk]) in m.body for m in mail.outbox)


def test_the_consent_wording_is_versioned_and_never_rewrites_a_past_consent(
    client, monkeypatch, board, signer1, signer2, library_doc, no_network
):
    """D-CONSENT-WORDING (2026-12-21): the current wording describes what
    happens since D168 (the name typed while signed in, no passkey check);
    a signature keeps the version it agreed to, and the certificate prints
    the wording of every version its signers agreed to."""
    assert "passkey" not in esign.CONSENT_TEXT
    assert "authenticator" not in esign.CONSENT_TEXT
    assert esign.CONSENT_TEXTS[esign.CONSENT_VERSION] == esign.CONSENT_TEXT
    assert "confirmed with my passkey" in esign.CONSENT_TEXTS["2026-11-29"]
    envelope = send(board, library_doc, [signer1, signer2])
    monkeypatch.setattr(esign, "CONSENT_VERSION", "2026-11-29")
    sign_via_page(client, signer2, envelope)
    monkeypatch.undo()
    sign_via_page(client, signer1, envelope)
    versions = dict(
        SignatureEvent.objects.filter(envelope=envelope, kind=EventKind.SIGNED).values_list(
            "actor_id", "consent_version"
        )
    )
    assert versions == {signer2.pk: "2026-11-29", signer1.pk: esign.CONSENT_VERSION}
    certificate = " ".join(page_texts(signed_bytes(envelope))[2:])
    assert "Wording 2026-11-29" in certificate
    assert f"Wording {esign.CONSENT_VERSION}" in certificate
    assert "confirmed with my passkey" in certificate
    assert "while signed in to my own portal account" in certificate


def test_sequential_order_asks_the_next_signer_only_after_the_previous_signs(
    client, board, signer1, signer2, library_doc, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        envelope = send(board, library_doc, [signer1, signer2], order="sequential")
    assert [m.to[0] for m in mail.outbox] == [signer1.email]
    mail.outbox.clear()
    slot2 = SignerSlot.objects.unscoped("test").get(envelope=envelope, user=signer2)
    fresh(client, signer2)
    client.post(
        reverse("signature_sign", args=[slot2.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": name_of(signer2),
            "fingerprint": envelope.original_sha256,
        },
    )
    assert not SignatureEvent.objects.filter(slot=slot2, kind=EventKind.SIGNED).exists()
    with django_capture_on_commit_callbacks(execute=True):
        sign_via_page(client, signer1, envelope)
    assert [m.to[0] for m in mail.outbox] == [signer2.email]
    # The second signer sees the first signature before signing.
    fresh(client, signer2)
    page = client.get(reverse("signature_sign", args=[slot2.pk])).content.decode()
    assert "Signed so far" in page and name_of(signer1) in page
    sign_via_page(client, signer2, envelope)
    assert esign.state(envelope).status == esign.COMPLETED


def test_offices_resolve_from_todays_holdings_with_warnings(board, signer1, library_doc):
    community.record_office(
        person=person_of(signer1), office=Office.TREASURER, start_date=days_ago(3), actor=SYSTEM
    )
    lines = [("office", "treasurer"), ("office", "secretary"), ("person", person_of(signer1).pk)]
    signers, warnings = esign.resolve(lines)
    assert [s.person.pk for s in signers] == [person_of(signer1).pk]
    assert signers[0].office == "treasurer"
    assert any("secretary" in w for w in warnings)
    assert any("two signer slots" in w for w in warnings)
    with pytest.raises(esign.EsignError, match="Check the signers"):
        esign.send(actor=board, title="T", kind="general", lines=lines, document=library_doc)
    envelope = esign.send(
        actor=board, title="T", kind="general", lines=lines, document=library_doc, send_anyway=True
    )
    slot = envelope.slots.unscoped("test").get()
    assert slot.office == "treasurer" and slot.chosen_as == "office"


def test_all_board_and_committee_members_need_a_login(board, signer1, library_doc):
    from governance import services as governance

    lines = [("board", None)]
    signers, warnings = esign.resolve(lines)
    assert {s.user.pk for s in signers} == {board.pk, signer1.pk}
    committee = governance.create_committee(name="Pond committee", actor=board)
    owner = make_member(lots=[LotFactory(street_address="9 Test Way")])
    governance.appoint_committee_member(committee, person=person_of(owner), actor=board)
    no_login = PersonFactory()
    community.record_ownership(
        person=no_login,
        lot=LotFactory(street_address="10 Test Way"),
        start_date=days_ago(9),
        actor=SYSTEM,
    )
    governance.appoint_committee_member(committee, person=no_login, actor=board)
    signers, warnings = esign.resolve([("committee", committee.pk)])
    assert [s.user.pk for s in signers] == [owner.pk]
    assert any("no portal login" in w for w in warnings)
    with pytest.raises(esign.EsignError, match="Only current board members"):
        esign.resolve([("person", person_of(owner).pk)])


def test_signing_records_the_fresh_method_or_the_signed_in_session(
    client, board, signer1, library_doc
):
    """D168 (owner, 2026-12-01): signing needs only the signed-in session;
    a fresh passkey or app check, when there is one, is recorded as the
    method, else "Signed-in session". A password-only, emailed-code, old or
    recovery-code entry is never recorded as a second factor."""
    envelope = send(board, library_doc, [signer1])
    slot = envelope.slots.unscoped("test").get()
    url = reverse("signature_sign", args=[slot.pk])
    post = {
        "action": "sign",
        "consent": "on",
        "typed_name": name_of(signer1),
        "fingerprint": envelope.original_sha256,
    }
    for session in (
        {"method": "password", "type": "", "age": 0},
        {"method": "code", "type": "", "age": 0},
        {"method": "mfa", "type": "totp", "age": 20 * 60},
        {"method": "mfa", "type": "recovery_codes", "age": 0},
    ):
        fresh(client, signer1, kind=session["type"], age=session["age"], method=session["method"])
        assert client.get(url).status_code == 200  # no prompt first
    client.post(url, post)
    event = SignatureEvent.objects.get(slot=slot, kind=EventKind.SIGNED)
    assert event.method == "session"
    assert event.consent_version == esign.CONSENT_VERSION
    assert event.typed_name == name_of(signer1)
    assert event.original_sha256 == envelope.original_sha256
    assert event.office_label == "Board member"


def test_a_fresh_check_is_recorded_as_the_method(client, board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    slot = envelope.slots.unscoped("test").get()
    fresh(client, signer1)
    client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": name_of(signer1),
            "fingerprint": envelope.original_sha256,
        },
    )
    assert SignatureEvent.objects.get(slot=slot, kind=EventKind.SIGNED).method == "authenticator"


def test_a_passkey_is_recorded_as_the_method(board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    event = esign.sign(
        envelope.slots.unscoped("test").get(),
        actor=signer1,
        typed_name=name_of(signer1),
        consent=True,
        factor="webauthn",
        fingerprint=envelope.original_sha256,
    )
    assert event.method == "passkey"


def test_a_phone_code_session_never_signs(rf, monkeypatch, board, signer1, library_doc):
    """D164 (0.59.0 claims review, SEC-001): with no fresh passkey or app, a
    session whose second factor was a phone code is refused; nothing is
    recorded. A fresh passkey or app in the same session still signs."""
    from accounts import new_methods

    monkeypatch.setattr(new_methods, "phone_session", lambda request, user: True)
    envelope = send(board, library_doc, [signer1])
    slot = envelope.slots.unscoped("test").get()
    request = rf.post("/")
    request.user = signer1
    request.session = {}
    kwargs = {
        "actor": signer1,
        "typed_name": name_of(signer1),
        "consent": True,
        "fingerprint": envelope.original_sha256,
        "request": request,
    }
    with pytest.raises(esign.EsignError, match="phone code"):
        esign.sign(slot, factor=None, **kwargs)
    assert not SignatureEvent.objects.filter(slot=slot, kind=EventKind.SIGNED).exists()
    assert esign.sign(slot, factor="totp", **kwargs).method == "authenticator"


def test_name_consent_and_fingerprint_are_checked(board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    slot = envelope.slots.unscoped("test").get()
    good = {
        "actor": signer1,
        "typed_name": name_of(signer1),
        "consent": True,
        "factor": "totp",
        "fingerprint": envelope.original_sha256,
    }
    with pytest.raises(esign.EsignError, match="full name"):
        esign.sign(slot, **{**good, "typed_name": "Somebody Else"})
    with pytest.raises(esign.EsignError, match="Check"):
        esign.sign(slot, **{**good, "consent": False})
    with pytest.raises(esign.EsignError, match="changed"):
        esign.sign(slot, **{**good, "fingerprint": "0" * 64})
    # Case and spacing do not matter.
    esign.sign(slot, **{**good, "typed_name": "  " + name_of(signer1).upper() + " "})
    with pytest.raises(esign.EsignError):
        esign.sign(slot, **good)  # once only


def test_nobody_signs_for_someone_else(client, board, signer1, signer2, library_doc):
    envelope = send(board, library_doc, [signer1])
    slot = envelope.slots.unscoped("test").get()
    for other in (board, signer2):
        with pytest.raises(PermissionDenied):
            esign.sign(
                slot,
                actor=other,
                typed_name=name_of(signer1),
                consent=True,
                factor="totp",
                fingerprint=envelope.original_sha256,
            )
        fresh(client, other)
        url = reverse("signature_sign", args=[slot.pk])
        assert client.get(url).status_code == 404
        response = client.post(
            url,
            {
                "action": "sign",
                "consent": "on",
                "typed_name": name_of(signer1),
                "fingerprint": envelope.original_sha256,
            },
        )
        assert response.status_code == 404
    with pytest.raises(PermissionDenied):
        esign.sign(
            slot,
            actor=SYSTEM,
            typed_name="x",
            consent=True,
            factor="totp",
            fingerprint=envelope.original_sha256,
        )
    assert not SignatureEvent.objects.filter(kind=EventKind.SIGNED).exists()


def test_decline_then_replace_keeps_prior_signatures(
    client, board, signer1, signer2, library_doc, django_capture_on_commit_callbacks
):
    third = make_member(board=True)
    envelope = send(board, library_doc, [signer1, signer2])
    sign_via_page(client, signer1, envelope)
    slot2 = SignerSlot.objects.unscoped("test").get(envelope=envelope, user=signer2)
    with django_capture_on_commit_callbacks(execute=True):
        esign.decline(slot2, actor=signer2, reason="I was not at that meeting")
    assert esign.state(envelope).status == esign.DECLINED
    assert any(m.to == [board.email] for m in mail.outbox)
    from core.my_items import items_for

    assert any(i.title.startswith("Declined:") for i in items_for(board))
    with pytest.raises(esign.EsignError, match="why"):
        esign.replace_signer(slot2, actor=board, person=person_of(third), reason="")
    outsider = make_member()
    with pytest.raises(PermissionDenied):
        esign.replace_signer(slot2, actor=outsider, person=person_of(third), reason="x")
    new = esign.replace_signer(slot2, actor=board, person=person_of(third), reason="New member")
    assert new.replaces_id == slot2.pk and new.position == slot2.position
    st = esign.state(envelope)
    assert st.status == esign.OPEN
    assert esign.SIGNED in [s.status for s in st.slots]  # signer1's signature stands
    slot1 = SignerSlot.objects.unscoped("test").get(envelope=envelope, user=signer1)
    with pytest.raises(esign.EsignError, match="never taken back"):
        esign.replace_signer(slot1, actor=board, person=person_of(third), reason="x")
    sign_via_page(client, third, envelope)
    assert esign.state(envelope).status == esign.COMPLETED
    text = " ".join(page_texts(signed_bytes(envelope)))
    assert "declined: I was not at that meeting" in text
    assert "was replaced by" in text
    # The replaced signer has nothing left to sign.
    fresh(client, signer2)
    page = client.get(reverse("signature_sign", args=[slot2.pk])).content.decode()
    assert 'data-testid="sign-form"' not in page


def test_replace_with_the_new_office_holder(board, signer1, signer2, library_doc):
    community.record_office(
        person=person_of(signer1), office=Office.TREASURER, start_date=days_ago(30), actor=SYSTEM
    )
    envelope = esign.send(
        actor=board,
        title="Budget",
        kind="policy",
        lines=[("office", "treasurer")],
        document=library_doc,
    )
    slot = envelope.slots.unscoped("test").get()
    with system_access("test"):
        holding = person_of(signer1).offices.get()
    community.end_office(holding=holding, end_date=timezone.localdate(), actor=SYSTEM)
    community.record_office(
        person=person_of(signer2),
        office=Office.TREASURER,
        start_date=timezone.localdate(),
        actor=SYSTEM,
    )
    new = esign.replace_signer(slot, actor=board, use_office=True, reason="New treasurer seated")
    assert new.user == signer2 and new.office == "treasurer"
    assert AuditEvent.objects.filter(action="esign.signer_replaced").exists()


def test_cancel_and_remind(client, board, signer1, library_doc, django_capture_on_commit_callbacks):
    envelope = send(board, library_doc, [signer1])
    with django_capture_on_commit_callbacks(execute=True):
        assert esign.remind(envelope, actor=board) == 1
    with pytest.raises(esign.EsignError, match="hour"):
        esign.remind(envelope, actor=board)
    with pytest.raises(esign.EsignError):
        esign.cancel(envelope, actor=board, reason="")
    with django_capture_on_commit_callbacks(execute=True):
        esign.cancel(envelope, actor=board, reason="Wrong document")
    assert esign.state(envelope).status == esign.CANCELLED
    assert any("canceled" in m.subject for m in mail.outbox)
    with pytest.raises(esign.EsignError):
        esign.cancel(envelope, actor=board, reason="again")
    response = sign_via_page(client, signer1, envelope)
    assert response.status_code == 302
    assert not SignatureEvent.objects.filter(kind=EventKind.SIGNED).exists()


def test_automatic_reminders_every_few_days(board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    assert esign.send_reminders() == 0
    later = timezone.now() + datetime.timedelta(days=esign.REMIND_EVERY_DAYS + 1)
    assert esign.send_reminders(now=later) == 1
    assert (
        SignatureEvent.objects.filter(
            envelope=envelope, kind=EventKind.REMINDED, actor__isnull=True
        ).count()
        == 1
    )


def test_a_changed_document_is_a_new_envelope_and_signers_sign_again(
    client, board, signer1, signer2, library_doc
):
    envelope = send(board, library_doc, [signer1, signer2])
    sign_via_page(client, signer1, envelope)
    new = esign.new_version(envelope, actor=board, file=real_pdf(text="Changed policy"))
    assert new.supersedes_id == envelope.pk
    assert esign.state(envelope).status == esign.CANCELLED
    assert new.version.number == 2 and new.original_sha256 != envelope.original_sha256
    assert [s.status for s in esign.state(new).slots] == [esign.READY, esign.READY]
    with pytest.raises(esign.EsignError, match="newer version"):
        esign.new_version(envelope, actor=board, file=real_pdf())


def test_uploading_a_pdf_uses_the_normal_upload_path(board, signer1):
    envelope = esign.send(
        actor=board,
        title="Confidentiality agreement",
        kind="confidentiality",
        lines=[("person", person_of(signer1).pk)],
        file=real_pdf("nda.pdf"),
    )
    doc = envelope.document
    assert doc.visibility == "board" and doc.current_version.scans.exists()
    with pytest.raises(esign.EsignError, match="PDF"):
        esign.send(
            actor=board,
            title="x",
            kind="general",
            lines=[("person", person_of(signer1).pk)],
            file=SimpleUploadedFile("x.txt", b"hello"),
        )


# --- append-only ---------------------------------------------------------------------------


def test_records_are_append_only_at_every_layer(
    client, board, signer1, library_doc, app_role_connection
):
    from django.db import DatabaseError

    from core import db_roles

    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    rows = [
        envelope,
        envelope.slots.unscoped("test").get(),
        SignatureEvent.objects.filter(envelope=envelope).first(),
        SignedDocument.objects.get(envelope=envelope),
    ]
    for row in rows:
        with pytest.raises(AppendOnlyError):
            row.save()
        with pytest.raises(AppendOnlyError):
            row.delete()
        with pytest.raises(AppendOnlyError):
            type(row).objects.filter(pk=row.pk).update(pk=row.pk)
        table = type(row)._meta.db_table
        assert table in db_roles.append_only_tables()
        # The trigger refuses even the owner role ...
        for sql in (f'UPDATE "{table}" SET id = id', f'DELETE FROM "{table}"'):  # nosec B608 - fixed table names
            with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql)  # nosec B608 - fixed table names
        # ... and the runtime role has no UPDATE or DELETE grant at all.
        with app_role_connection.cursor() as cur, pytest.raises(psycopg.Error):
            cur.execute(f'DELETE FROM "{table}"')  # nosec B608 - fixed table names


# --- verification ---------------------------------------------------------------------------


@pytest.fixture
def completed(client, board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    return envelope


def test_the_longest_document_that_can_be_sent_can_be_completed():
    """Its signed copy is longer, by the certificate, than what may be sent, and Verify
    reads that copy whole (``test_a_document_of_the_longest_length_gets_its_signed_copy``
    signs one)."""
    from documents import esign_pdf

    assert esign_pdf.MAX_PAGES - esign_pdf.MAX_ORIGINAL >= 50
    longest = real_pdf(pages=esign_pdf.MAX_ORIGINAL).read()
    assert esign_pdf.page_count(longest) == esign_pdf.MAX_ORIGINAL
    with pytest.raises(esign_pdf.PdfProblem, match="more than 450 pages"):
        esign_pdf.page_count(real_pdf(pages=esign_pdf.MAX_ORIGINAL + 1).read())


def _check(client, user, data: bytes, name="copy.pdf"):
    client.force_login(user)
    return client.post(
        reverse("signature_verify"),
        {"copy": SimpleUploadedFile(name, data, content_type="application/pdf")},
    ).content.decode()


def test_verification_genuine_original_and_unknown(client, completed, no_network):
    owner = make_member(lots=[LotFactory(street_address="5 Verify Way")])
    documents_before = Document.objects.unscoped("t").count()
    page = _check(client, owner, signed_bytes(completed))
    assert 'data-testid="verify-genuine"' in page and completed.ref in page
    with completed.version.file.open("rb") as fh:
        page = _check(client, owner, fh.read())
    assert 'data-testid="verify-original"' in page
    page = _check(client, owner, portal_pdf.render([("normal", "Other")], title="x"))
    assert 'data-testid="verify-unknown"' in page
    page = _check(client, owner, b"not a pdf at all")
    assert 'data-testid="verify-unreadable"' in page
    assert Document.objects.unscoped("t").count() == documents_before  # nothing stored
    assert AuditEvent.objects.filter(action="esign.verified", metadata__outcome="genuine").exists()
    # D-VERIFY-PUBLIC (owner card 2026-12-21): the code of a completed signing
    # names its title to whoever holds it, as the public Verify page does.
    client.force_login(owner)
    page = client.get(reverse("signature_verify"), {"ref": completed.ref}).content.decode()
    assert 'data-testid="verify-by-id"' in page and completed.title in page
    page = client.get(reverse("signature_verify"), {"ref": "S-2222222222"}).content.decode()
    assert 'data-testid="verify-no-id"' in page


def _rewrite(data: bytes, keep) -> bytes:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(data))
    writer = PdfWriter()
    for i in keep(len(reader.pages)):
        writer.add_page(reader.pages[i])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_verification_says_which_pages_were_removed_or_added(client, board, completed):
    data = signed_bytes(completed)
    total = SignedDocument.objects.get(envelope=completed).pages
    removed = _rewrite(data, lambda n: [i for i in range(n) if i != 1])
    page = _check(client, board, removed)
    assert 'data-testid="verify-tampered"' in page
    assert "1 page(s) were removed" in page and "page 2 of the signed file" in page
    assert "carries the fingerprint of the document that was signed" in page
    added = _rewrite(data, lambda n: [*range(n), 0])
    page = _check(client, board, added)
    assert "1 page(s) were added" in page
    same = _rewrite(data, lambda n: list(range(n)))
    page = _check(client, board, same)
    assert 'data-testid="verify-tampered"' in page and "content differs" in page
    assert total == len(page_texts(same))
    appended = data + b"\n% an incremental update\n"
    page = _check(client, board, appended)
    assert "added to the end of the signed file" in page


def test_a_copy_longer_than_what_is_read_is_never_called_out_of_order(
    client, board, completed, monkeypatch
):
    """Footers are read from a limited number of pages; the pages after them are counted, not
    called missing, added without a footer or out of order (#558)."""
    data = signed_bytes(completed)
    monkeypatch.setattr(esign_pdf, "MAX_PAGES", 1)
    page = _check(client, board, _rewrite(data, lambda n: list(range(n))))
    assert "content differs" in page and "out of order" not in page
    assert "as many pages as the signed file" in page and "pages are all there" not in page
    assert len(page_texts(data)) == 3
    page = _check(client, board, _rewrite(data, lambda n: list(range(n - 1))))
    assert "1 page(s) were removed" in page and "of the signed file)" not in page
    page = _check(client, board, _rewrite(data, lambda n: [*reversed(range(n))]))
    assert "out of order" in page  # what was read is still compared


# --- the seal -------------------------------------------------------------------------------


@pytest.fixture
def seal_on(board):
    """A self-signed certificate made on Keys and connections and approved by
    a board member who did not make it."""
    from core import credentials

    admin = make_member(roles=[Role.SYSADMIN])
    change = esign_seal.save_certificate(admin, esign_seal.make_self_signed(), source="self_signed")
    if change.approvals_needed:
        credentials.decide(board, change, "approve")
    credentials.forget()
    info = esign_seal.configured()
    assert info is not None and info.self_signed
    return info


def test_a_sealed_document_validates_with_pyhanko(
    client, board, signer1, library_doc, seal_on, no_network
):
    from core import credentials

    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    signed = SignedDocument.objects.get(envelope=envelope)
    assert signed.sealed and signed.seal_certificate_sha256 == seal_on.sha256
    data = signed_bytes(envelope)
    status = esign_seal.validate(data, trust_pem=credentials.get(esign_seal.CERT_NAME))
    assert status.present and status.intact and status.trusted and status.unchanged
    assert status.certificate_sha256 == seal_on.sha256
    texts = page_texts(data)
    for n, text in enumerate(texts, start=1):
        assert esign_pdf.footer_text(envelope.ref, n, len(texts), envelope.original_sha256) in text
    assert "sealed with the association's document seal certificate" in _flat(" ".join(texts))
    page = _check(client, board, data)
    assert 'data-testid="verify-genuine"' in page and "digital seal is intact" in page
    # A change appended after the seal: the seal no longer covers the file.
    tampered = data + b"\n%%EOF\n"
    assert not esign_seal.validate(tampered).unchanged or not esign_seal.validate(tampered).intact
    assert "added to the end" in _check(client, board, tampered)


def test_without_a_certificate_the_page_says_the_seal_is_off(client, board):
    client.force_login(board)
    page = client.get(reverse("signatures")).content.decode()
    assert 'data-testid="seal-off"' in page


def test_the_certificate_is_made_on_keys_and_connections_with_a_fresh_check(client, board):
    from core.models import CredentialChange

    admin = make_member(roles=[Role.SYSADMIN])
    url = reverse("keys_service", args=["esign_seal"])
    client.force_login(board)
    assert client.get(url).status_code == 403  # sysadmins only
    client.force_login(admin)
    response = client.post(url, {"check": "keys-confirmed", "action": "make", "confirm": "on"})
    assert response.status_code == 302 and "reauthenticate" in response.url
    assert not CredentialChange.objects.filter(service="esign_seal").exists()
    fresh(client, admin)
    response = client.post(url, {"check": "keys-confirmed", "action": "make", "confirm": "on"})
    assert response.status_code == 302
    change = CredentialChange.objects.get(service="esign_seal")
    assert change.approvals_needed == 1  # another board member approves (D93)
    assert change.test_ok is True
    page = client.get(url).content.decode()
    assert "PRIVATE KEY" not in page
    saved = AuditEvent.objects.get(action="system.credential_saved", metadata__service="esign_seal")
    assert "BEGIN" not in str(saved.metadata)
    assert AuditEvent.objects.filter(action="esign.seal_certificate_saved").exists()


def test_a_ca_issued_pkcs12_certificate_can_be_uploaded(client, board):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import pkcs12

    from core.models import CredentialChange

    values = esign_seal.make_self_signed()
    key = serialization.load_pem_private_key(values[esign_seal.KEY_NAME].encode(), None)
    cert = x509.load_pem_x509_certificate(values[esign_seal.CERT_NAME].encode())
    p12 = pkcs12.serialize_key_and_certificates(
        b"seal", key, cert, None, serialization.BestAvailableEncryption(b"test-only-pass")
    )
    admin = make_member(roles=[Role.SYSADMIN])
    fresh(client, admin)
    url = reverse("keys_service", args=["esign_seal"])
    bad = client.post(
        url,
        {
            "check": "keys-confirmed",
            "action": "upload",
            "confirm": "on",
            "password": "wrong",  # nosec B105 - a test-only file password
            "pkcs12": SimpleUploadedFile("seal.p12", p12),
        },
        follow=True,
    )
    assert "could not be opened" in bad.content.decode()
    client.post(
        url,
        {
            "check": "keys-confirmed",
            "action": "upload",
            "confirm": "on",
            "password": "test-only-pass",  # nosec B105 - test-only
            "pkcs12": SimpleUploadedFile("seal.p12", p12),
        },
    )
    assert CredentialChange.objects.filter(service="esign_seal").count() == 1
    with pytest.raises(esign_seal.SealError):
        esign_seal.from_pkcs12(b"x" * 10, "")


# --- standing acknowledgements -------------------------------------------------------------


def test_new_board_members_get_the_standing_acknowledgements_once(
    board, library_doc, django_capture_on_commit_callbacks
):
    item = esign.add_standing(document=library_doc, kind="conduct", actor=board)
    with pytest.raises(esign.EsignError, match="already"):
        esign.add_standing(document=library_doc, kind="conduct", actor=board)
    newcomer = make_member()
    with django_capture_on_commit_callbacks(execute=True):
        seat = community.record_board_seat(
            person=person_of(newcomer),
            seat_type=SeatType.OWNER_ELECTED,
            term_start=timezone.localdate(),
            actor=SYSTEM,
        )
    envelope = SignatureEnvelope.objects.get(seat=seat, standing=item)
    assert envelope.slots.unscoped("test").get().user == newcomer
    assert envelope.due_on == timezone.localdate() + datetime.timedelta(days=30)
    assert any(m.to == [newcomer.email] for m in mail.outbox)
    assert esign.standing_sweep() == 0  # never twice
    # Existing board members are not sent it; a switched-off item is not sent.
    assert not SignatureEnvelope.objects.filter(slots__user=board).exists()
    esign.set_standing_active(item, active=False, actor=board)
    later = make_member()
    later_seat = community.record_board_seat(
        person=person_of(later),
        seat_type=SeatType.OWNER_ELECTED,
        term_start=timezone.localdate(),
        actor=SYSTEM,
    )
    assert esign.send_standing_for_seat(later_seat) == 0
    assert StandingAcknowledgement.history.count() >= 2


def test_a_future_seat_gets_them_when_it_starts(board, library_doc):
    esign.add_standing(document=library_doc, kind="confidentiality", actor=board)
    newcomer = make_member()
    seat = community.record_board_seat(
        person=person_of(newcomer),
        seat_type=SeatType.OWNER_ELECTED,
        term_start=timezone.localdate() + datetime.timedelta(days=5),
        actor=SYSTEM,
    )
    assert esign.send_standing_for_seat(seat) == 0
    import time_machine

    with time_machine.travel(timezone.now() + datetime.timedelta(days=6)):
        assert esign.standing_sweep() == 1


# --- authorization, My items, audit -----------------------------------------------------------


def test_owners_and_the_manager_get_404_and_signers_only_their_slot(
    client, board, signer1, library_doc
):
    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    owner = make_member(lots=[LotFactory(street_address="7 Owner Way")])
    manager = make_member(roles=[Role.MANAGER])
    slot = envelope.slots.unscoped("test").get()
    urls = [
        ("get", reverse("signatures")),
        ("get", reverse("signature_new")),
        ("get", reverse("signature_detail", args=[envelope.pk])),
        ("post", reverse("signature_action", args=[envelope.pk])),
        ("post", reverse("signature_standing")),
        ("get", reverse("signature_original", args=[envelope.pk])),
        ("get", reverse("signature_signed", args=[envelope.pk])),
        ("get", reverse("signature_sign", args=[slot.pk])),
    ]
    for user in (owner, manager):
        client.force_login(user)
        for method, url in urls:
            response = getattr(client, method)(url, {"action": "cancel", "reason": "x"})
            assert response.status_code == 404, (user, url)
    assert esign.state(envelope).status == esign.COMPLETED
    # The signer reaches their own slot, the document and their signed copy,
    # but not the board's pages (after confirming it's them, 0.52.0).
    fresh(client, signer1)
    assert client.get(reverse("signature_sign", args=[slot.pk])).status_code == 200
    assert client.get(reverse("signature_original", args=[envelope.pk])).status_code == 200
    assert client.get(reverse("signature_signed", args=[envelope.pk])).status_code == 200
    # Every signed-in role may verify.
    client.force_login(owner)
    assert client.get(reverse("signature_verify")).status_code == 200
    assert reverse("signature_verify") in client.get(reverse("documents")).content.decode()


def test_a_committee_member_signs_only_their_own_slot(client, board, library_doc):
    from governance import services as governance

    committee = governance.create_committee(name="Landscaping", actor=board)
    member = make_member(lots=[LotFactory(street_address="8 Leaf Way")])
    governance.appoint_committee_member(committee, person=person_of(member), actor=board)
    envelope = esign.send(
        actor=board,
        title="Committee charter",
        kind="policy",
        lines=[("committee", committee.pk)],
        document=library_doc,
    )
    client.force_login(member)
    assert client.get(reverse("signature_detail", args=[envelope.pk])).status_code == 404
    response = sign_via_page(client, member, envelope)
    assert response.status_code == 302
    assert esign.state(envelope).status == esign.COMPLETED
    signed = SignedDocument.objects.get(envelope=envelope)
    # The signed copy is board only: the member gets it from the signing page.
    assert not Document.objects.for_user(member).filter(pk=signed.document.pk).exists()


def test_my_items_lists_the_documents_to_sign(board, signer1, signer2, library_doc):
    from core.my_items import items_for

    envelope = send(
        board,
        library_doc,
        [signer1, signer2],
        order="sequential",
        due_on=timezone.localdate() + datetime.timedelta(days=3),
    )
    mine = [i for i in items_for(signer1) if i.area == "Signatures"]
    assert len(mine) == 1 and mine[0].title == f"Sign: {envelope.title}"
    assert mine[0].due == envelope.due_on
    assert not [i for i in items_for(signer2) if i.area == "Signatures"]  # not their turn


def test_audit_carries_ids_only_and_no_ip_for_signatures(client, board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    for action in ("esign.sent", "esign.signed", "esign.completed", "esign.document_opened"):
        if action == "esign.document_opened":
            client.get(reverse("signature_original", args=[envelope.pk]))
        assert AuditEvent.objects.filter(action=action).exists(), action
    signed_event = AuditEvent.objects.get(action="esign.signed")
    assert set(signed_event.metadata) <= {"envelope_id", "slot_id", "method", "picture"}
    assert not AuditEventNetwork.objects.filter(event=signed_event).exists()
    for event in AuditEvent.objects.filter(action__startswith="esign."):
        text = str(event.metadata)
        assert name_of(signer1) not in text and envelope.title not in text


def test_the_feature_switch_hides_the_pages(client, board):
    from core import features

    features.set_feature("esign", False, actor=board)
    client.force_login(board)
    assert client.get(reverse("signatures")).status_code == 404
    assert client.get(reverse("signature_verify")).status_code == 404


def test_send_form_warns_before_sending(client, board, signer1, library_doc):
    client.force_login(board)
    data = {
        "title": "Minutes of the March meeting",
        "kind": "minutes",
        "document": library_doc.pk,
        "category": "minutes",
        "order": "any",
        "signer_1": "office:secretary",
        "signer_2": f"person:{person_of(signer1).pk}",
    }
    page = client.post(reverse("signature_new"), data).content.decode()
    assert 'data-testid="signer-warnings"' in page and "secretary" in page
    assert not SignatureEnvelope.objects.exists()
    response = client.post(reverse("signature_new"), {**data, "send_anyway": "on"})
    envelope = SignatureEnvelope.objects.get()
    assert response.url == reverse("signature_detail", args=[envelope.pk])
    detail = client.get(response.url).content.decode()
    assert envelope.ref in detail and envelope.original_sha256 in detail


# --- D142: the capacity each signature was given in -----------------------------------------


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_the_signing_as_line_is_shown_recorded_and_on_the_certificate(
    client, board, signer1, signer2, library_doc, no_network
):
    from core.capacity import association_name

    assoc = association_name()
    community.record_office(
        person=person_of(signer1), office=Office.TREASURER, start_date=days_ago(3), actor=SYSTEM
    )
    envelope = send(board, library_doc, [signer1, signer2])
    slot1 = SignerSlot.objects.unscoped("test").get(envelope=envelope, user=signer1)
    fresh(client, signer1)
    page = client.get(reverse("signature_sign", args=[slot1.pk])).content.decode()
    assert f"You are signing as: <strong>Treasurer, {assoc}</strong>" in page
    sign_via_page(client, signer1, envelope)
    sign_via_page(client, signer2, envelope)
    first = SignatureEvent.objects.get(slot=slot1, kind=EventKind.SIGNED)
    second = SignatureEvent.objects.get(slot__user=signer2, kind=EventKind.SIGNED)
    assert (first.signing_kind, first.signing_as) == ("office", f"Treasurer, {assoc}")
    assert (second.signing_kind, second.signing_as) == ("director", f"Director, {assoc}")
    certificate = _flat(" ".join(page_texts(signed_bytes(envelope))[2:]))
    assert "Treasurer" in certificate and "Board member, signing as Director" in certificate
    assert f"Each signed for {assoc}." in certificate
    # Leaving office later changes nothing recorded.
    with system_access("test"):
        holding = person_of(signer1).offices.get()
    community.end_office(holding=holding, end_date=timezone.localdate(), actor=SYSTEM)
    first.refresh_from_db()
    assert first.signing_as == f"Treasurer, {assoc}"
    with pytest.raises(AppendOnlyError):
        SignatureEvent.objects.filter(pk=first.pk).update(signing_as="x")
    # The verification page shows it to those who may see the signers.
    page = _check(client, signer2, signed_bytes(envelope))
    assert f"Signing as: Treasurer, {assoc}" in page
    client.force_login(board)
    page = client.get(reverse("signature_verify"), {"ref": envelope.ref}).content.decode()
    assert 'data-testid="verify-signers"' in page and f"Director, {assoc}" in page
    # D-VERIFY-PUBLIC (owner card 2026-12-21): anyone holding a completed
    # signing's code sees its signers, as on the public Verify page.
    owner = make_member(lots=[LotFactory(street_address="6 Lookup Lane")])
    client.force_login(owner)
    page = client.get(reverse("signature_verify"), {"ref": envelope.ref}).content.decode()
    assert 'data-testid="verify-signers"' in page


def test_a_committee_slot_signs_as_a_member_of_the_committee(client, board, library_doc):
    from governance import services as governance

    committee = governance.create_committee(name="Architectural Review Committee", actor=board)
    member = make_member(lots=[LotFactory(street_address="9 Leaf Way")])
    governance.appoint_committee_member(committee, person=person_of(member), actor=board)
    envelope = esign.send(
        actor=board,
        title="Committee charter",
        kind="policy",
        lines=[("committee", committee.pk)],
        document=library_doc,
    )
    sign_via_page(client, member, envelope)
    event = SignatureEvent.objects.get(envelope=envelope, kind=EventKind.SIGNED)
    assert event.signing_as == "Member, Architectural Review Committee"
    assert "9 Leaf Way" not in event.signing_as


def test_a_signature_without_a_stored_capacity_shows_not_recorded(
    client, board, signer1, library_doc, monkeypatch
):
    from core import capacity

    # As a signature made before D142: nothing stored, nothing inferred.
    monkeypatch.setattr(esign, "signing_as", lambda slot: capacity.Capacity("", ""))
    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    event = SignatureEvent.objects.get(envelope=envelope, kind=EventKind.SIGNED)
    assert event.signing_as == "" and event.signing_as_display == "(capacity not recorded)"
    certificate = _flat(" ".join(page_texts(signed_bytes(envelope))[2:]))
    assert "signing as (capacity not recorded)" in certificate


def test_someone_elses_signing_link_says_so_and_lists_your_own(client, board, signer1, library_doc):
    # Owner, 0.52.0: a signing link from an older email or for another login
    # gave a bare "Page not found". Still a 404 and nothing about that slot,
    # but it says why and lists the person's own waiting signatures.
    envelope = send(board, library_doc, [signer1])
    slot = envelope.slots.unscoped("test").get()
    other = make_member(board=True)
    client.force_login(other)
    response = client.get(reverse("signature_sign", args=[slot.pk]))
    assert response.status_code == 404
    page = response.content.decode()
    assert "This signing link isn't for you" in page
    assert envelope.title not in page and envelope.ref not in page
    client.force_login(signer1)
    response = client.get(reverse("signature_sign", args=[slot.pk + 999]))
    page = response.content.decode()
    assert response.status_code == 404 and "Waiting for your signature" in page
    assert reverse("signature_sign", args=[slot.pk]) in page


def test_the_signer_sees_the_document_without_a_fresh_check(client, board, signer1, library_doc):
    # D168 (owner, 2026-12-01) replaced 0.52.0's check before the page.
    envelope = send(board, library_doc, [signer1])
    slot = envelope.slots.unscoped("test").get()
    client.force_login(signer1)
    assert client.get(reverse("signature_sign", args=[slot.pk])).status_code == 200
    assert client.get(reverse("signature_original", args=[envelope.pk])).status_code == 200


def test_a_recused_member_never_opens_the_packet_through_an_envelope(
    client, board, signer1, signer2, library_doc, monkeypatch
):
    """Aikido #52 (D197): the board's envelope list, detail page and the
    original follow the library's per-member scope; a signer keeps their own."""
    from documents import models as doc_models

    envelope = send(board, library_doc, [signer1])
    real = doc_models.packets_with_recused_copy_document_ids

    def recused(user):
        ids = list(real(user))
        return [*ids, library_doc.pk] if user.pk == signer2.pk else ids

    monkeypatch.setattr(doc_models, "packets_with_recused_copy_document_ids", recused)
    assert envelope not in list(esign.envelopes(signer2))
    assert envelope in list(esign.envelopes(board))
    assert not esign.may_open(signer2, envelope)
    fresh(client, signer2)
    assert client.get(reverse("signature_detail", args=[envelope.pk])).status_code == 404
    assert client.get(reverse("signature_original", args=[envelope.pk])).status_code == 404
    assert esign.may_open(signer1, envelope)


def test_a_signed_copy_keeps_its_sources_per_member_restrictions(completed, board, library_doc):
    """CodeRabbit sweep (uploads-pdf): minutes withheld from a recused member
    stay withheld when they are signed: the signed library copy is hidden
    from that member too, and the rest of the board still reads both."""
    import datetime

    from django.utils import timezone

    from documents.models import Document
    from governance import services as gov
    from governance.models_live import MinutesWithheld

    recused = make_member(board=True)
    meeting = gov.create_meeting(
        title="Board meeting",
        kind="board",
        starts_at=timezone.now() + datetime.timedelta(days=3),
        location="Library room",
        actor=board,
    )
    MinutesWithheld.objects.create(meeting=meeting, document=library_doc, member=recused)
    signed = SignedDocument.objects.get(envelope=completed).document
    mine = set(Document.objects.for_user(recused).values_list("pk", flat=True))
    assert library_doc.pk not in mine and signed.pk not in mine
    theirs = set(Document.objects.for_user(board).values_list("pk", flat=True))
    assert {library_doc.pk, signed.pk} <= theirs
