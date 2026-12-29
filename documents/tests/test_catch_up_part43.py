"""Catch-up part 43, signers who left, and Verify (#685)."""
# ruff: noqa: F811

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import BoardSeat, OfficeHolding, Person
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from documents import esign
from documents.models import SignedDocument, SignerSlot
from documents.tests.test_esign import (  # noqa: F401
    _at_high_security_level,
    _rules_before_0870,
    board,
    library_doc,
    name_of,
    page_texts,
    person_of,
    real_pdf,
    send,
    sign_via_page,
    signed_bytes,
    signer1,
    signer2,
)

pytestmark = pytest.mark.django_db


def _leave(user):
    with system_access("t"):
        seats = list(BoardSeat.objects.filter(person__user=user))
        offices = list(OfficeHolding.objects.filter(person__user=user))
    del offices
    for seat in seats:
        community.end_board_seat(seat, reason="resigned", actor=SYSTEM)


def _office(user, office):
    return community.record_office(
        person=person_of(user), office=office, start_date=timezone.localdate(), actor=SYSTEM
    )


def test_signed_in_verify_tells_no_owner_an_executive_sessions_title_and_signers(
    client,
    board,
    signer1,
    library_doc,
    monkeypatch,
):
    envelope = send(board, library_doc, [signer1], title="Settlement with the Zebra Lane owner")
    sign_via_page(client, signer1, envelope)
    client.logout()
    monkeypatch.setattr("documents.models.executive_session_document_ids", lambda: [library_doc.pk])
    public = client.post(reverse("public_verify"), {"code": envelope.ref}).content.decode()
    assert "Zebra" not in public and 'data-testid="verify-no-match"' in public
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    page = client.get(reverse("signature_verify"), {"ref": envelope.ref}).content.decode()
    assert "Zebra" not in page and name_of(signer1) not in page


def test_a_director_who_left_is_not_asked_again_to_sign(
    client,
    board,
    signer1,
    signer2,
    library_doc,
    django_capture_on_commit_callbacks,
):
    envelope = send(board, library_doc, [signer1, signer2])
    _leave(signer2)
    slot = SignerSlot.objects.unscoped("t").get(envelope=envelope, user=signer2)
    client.force_login(signer2)
    r = client.get(reverse("signature_sign", args=[slot.pk]))
    can = r.status_code == 200 and b"can no longer sign this" not in r.content
    assert not can
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        esign.send_reminders(now=timezone.now() + datetime.timedelta(days=30))
    assert signer1.email in [a for m in mail.outbox for a in m.to]
    assert signer2.email not in [a for m in mail.outbox for a in m.to]


def test_the_board_is_told_an_envelope_waits_for_someone_who_left(
    client,
    board,
    signer1,
    library_doc,
):
    envelope = send(board, library_doc, [signer1])
    _leave(signer1)
    assert any(envelope.title in i.title for i in esign.my_items(board))


def test_verify_says_a_replaced_signing_was_replaced(
    client,
    board,
    signer1,
    library_doc,
):
    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    new = esign.new_version(envelope, actor=board, file=real_pdf(text="Changed"), reason="Fixed")
    client.logout()
    page = client.post(reverse("public_verify"), {"code": envelope.ref}).content.decode()
    assert 'data-testid="verify-genuine"' in page
    # Outside, nobody learns of a signing that isn't finished (D-VERIFY-PUBLIC).
    assert "verify-replaced" not in page and new.ref not in page
    # The correction had a mistake too: it was corrected before anyone signed it (SIR-504).
    esign.new_version(new, actor=board, file=real_pdf(text="Again"), reason="Typo")
    assert esign.state(new).status == esign.CANCELLED
    assert "A changed version was sent" in esign.replaced_words(envelope)


def test_signed_in_verify_names_the_signer_as_signed(
    client,
    board,
    signer1,
    library_doc,
):
    envelope = send(board, library_doc, [signer1])
    old = name_of(signer1)
    sign_via_page(client, signer1, envelope)
    with system_access("t"):
        Person.objects.filter(user=signer1).update(display_name="Quinn Newname")
    client.force_login(board)
    page = client.get(reverse("signature_verify"), {"ref": envelope.ref}).content.decode()
    assert old in page


def test_the_certificate_names_who_signed_as_they_signed(
    client,
    board,
    signer1,
    signer2,
    library_doc,
):
    envelope = send(board, library_doc, [signer1, signer2])
    old = name_of(signer1)
    sign_via_page(client, signer1, envelope)
    with system_access("t"):
        Person.objects.filter(user=signer1).update(display_name="Quinn Newname")
    sign_via_page(client, signer2, envelope)
    text = " ".join(" ".join(page_texts(signed_bytes(envelope))[2:]).split())
    assert old in text and "Quinn Newname" not in text


def test_the_request_email_describes_the_check_that_is_asked(
    client,
    board,
    signer1,
    library_doc,
    django_capture_on_commit_callbacks,
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        send(board, library_doc, [signer1])
    assert "with your passkey or authenticator app" not in mail.outbox[0].body


# --- CHECKED ----------------------------------------------------------------------------------


def test_a_director_who_left_cannot_sign(client, board, signer1, library_doc):
    envelope = send(board, library_doc, [signer1])
    _leave(signer1)
    sign_via_page(client, signer1, envelope)
    assert not SignedDocument.objects.filter(envelope=envelope).exists()


def test_the_replaced_signer_cannot_sign_the_new_one_can(
    client,
    board,
    signer1,
    signer2,
    library_doc,
):
    envelope = send(board, library_doc, [signer1])
    slot = SignerSlot.objects.unscoped("t").get(envelope=envelope)
    esign.replace_signer(slot, actor=board, person=person_of(signer2), reason="Left")
    client.force_login(signer1)
    client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": name_of(signer1),
            "fingerprint": envelope.original_sha256,
        },
    )
    assert not SignedDocument.objects.filter(envelope=envelope).exists()
    sign_via_page(client, signer2, envelope)
    assert SignedDocument.objects.filter(envelope=envelope).exists()


def test_the_public_page_says_when_the_newer_version_was_signed(
    client, board, signer1, library_doc
):
    envelope = send(board, library_doc, [signer1])
    sign_via_page(client, signer1, envelope)
    new = esign.new_version(envelope, actor=board, file=real_pdf(text="Changed"), reason="Fixed")
    sign_via_page(client, signer1, new)
    client.logout()
    page = client.post(reverse("public_verify"), {"code": envelope.ref}).content.decode()
    assert "Replaced by a newer version, signed by" in page and new.ref not in page
    # A third version still waiting for signatures doesn't hide the signed second one.
    esign.new_version(new, actor=board, file=real_pdf(text="Again"), reason="Fixed again")
    page = client.post(reverse("public_verify"), {"code": envelope.ref}).content.decode()
    assert "Replaced by a newer version, signed by" in page
