"""Board letters (D-LETTERS, owner 2026-12-21): write a letter to someone
outside the owner list, the board agrees the wording, it is signed in the
portal with the signers' pictures on its signature lines, then mailed by
PostGrid (a fake: nothing reaches the network) or by hand. Append-only
records, board-only pages, audit without the letter's words. Fictional data
only."""

from __future__ import annotations

import io

import pytest
from django.urls import reverse
from pypdf import PdfReader

from audit.models import AuditEvent
from comms import postgrid
from comms.tests.test_print_mail import TEST_KEY, FakePostGrid
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from documents import board_letters as bl
from documents import esign
from documents.models import (
    BoardLetter,
    BoardLetterEvent,
    BoardLetterVersion,
    SignatureEvent,
    SignerSlot,
)
from documents.tests.test_esign import fresh, name_of, person_of, signed_bytes
from documents.tests.test_esign_pictures import images_on
from operations import services as ops

pytestmark = pytest.mark.django_db

WORDING = {
    "recipient_name": "Lakeview Property Services",
    "recipient_address": "100 Example Road\nSuite 2\nAnytown, PA 19380",
    "subject": "Notice of termination of the management agreement",
    "salutation": "Dear Lakeview Property Services:",
    "body": "The board gives notice under section 9.\n\nThank you for your service.",
    "closing": "Sincerely,",
    "certified_note": True,
}


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """The High level: the writer never agrees their own wording alone."""


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def board2():
    return make_member(board=True)


def write(board, signers, **changes):
    lines = [f"person:{person_of(u).pk}" for u in signers]
    return bl.create(actor=board, **{**WORDING, **changes}, signers=lines)


def sign_all(client, envelope, users, picture="dancing"):
    for user in users:
        slot = SignerSlot.objects.unscoped("test").get(
            envelope=envelope, user=user, replaced_by__isnull=True
        )
        fresh(client, user)
        client.post(
            reverse("signature_sign", args=[slot.pk]),
            {
                "action": "sign",
                "consent": "on",
                "typed_name": name_of(user),
                "fingerprint": envelope.original_sha256,
                "picture": picture,
                "save_picture": "on",
            },
        )


def agreed_letter(board, board2, signers=None):
    letter = write(board, signers or [board, board2])
    bl.agree(letter, actor=board2, version_number=1)
    return letter


# --- Write and agree ------------------------------------------------------------------------


def test_a_new_letter_is_a_draft_the_writer_cannot_agree_alone(board, board2):
    letter = write(board, [board])
    st = bl.state(letter)
    assert letter.ref.startswith("L-") and st.status == bl.DRAFT and st.version.number == 1
    with pytest.raises(bl.LetterError, match="Another board member"):
        bl.agree(letter, actor=board, version_number=1)
    bl.agree(letter, actor=board2, version_number=1)
    assert bl.state(letter).status == bl.AGREED


def test_agreeing_is_bound_to_the_version_shown(board, board2):
    letter = write(board, [board])
    bl.revise(letter, actor=board, **{**WORDING, "subject": "Changed"}, signers=["board"])
    with pytest.raises(bl.LetterError, match="changed since you opened"):
        bl.agree(letter, actor=board2, version_number=1)


def test_a_change_after_agreeing_is_a_new_version_needing_agreement(board, board2):
    letter = agreed_letter(board, board2)
    v2 = bl.revise(
        letter, actor=board2, **{**WORDING, "body": "New words."}, signers=["office:president"]
    )
    st = bl.state(letter)
    assert v2.number == 2 and st.status == bl.DRAFT and st.agreed is None
    with pytest.raises(bl.LetterError):
        bl.send_for_signing(letter, actor=board)
    with pytest.raises(bl.LetterError, match="Nothing changed"):
        bl.revise(
            letter, actor=board2, **{**WORDING, "body": "New words."}, signers=["office:president"]
        )
    bl.agree(letter, actor=board, version_number=2)  # board2 wrote v2
    assert bl.state(letter).status == bl.AGREED
    assert BoardLetterVersion.objects.filter(letter=letter).count() == 2


@pytest.mark.parametrize(
    "change, words",
    [
        ({"recipient_name": " "}, "recipient"),
        ({"recipient_address": ""}, "address"),
        ({"subject": ""}, "subject"),
        ({"body": "  "}, "Write the letter"),
        ({"recipient_address": "1\n2\n3\n4\n5\n6"}, "five lines"),
    ],
    ids=["name", "address", "subject", "body", "long-address"],
)
def test_a_letter_needs_its_parts(board, change, words):
    with pytest.raises(bl.LetterError, match=words):
        write(board, [board], **change)


def test_a_letter_needs_a_signer_the_portal_knows(board):
    with pytest.raises(bl.LetterError):
        bl.create(actor=board, **WORDING, signers=[])
    with pytest.raises(bl.LetterError):
        bl.create(actor=board, **WORDING, signers=["somebody:else"])


def test_comments_are_kept_with_the_version(board, board2):
    letter = write(board, [board])
    bl.comment(letter, actor=board2, text="Say which section of the contract.")
    [c] = [e for e in bl.state(letter).events if e.kind == "comment"]
    assert c.version.number == 1 and c.actor == board2


# --- Sign -------------------------------------------------------------------------------------


def test_the_agreed_letter_is_signed_with_pictures_on_its_lines(client, board, board2):
    letter = agreed_letter(board, board2)
    envelope = bl.send_for_signing(letter, actor=board)
    slots = list(SignerSlot.objects.unscoped("test").filter(envelope=envelope))
    assert len(slots) == 2 and all(s.spot and s.spot[0] == 1 for s in slots)
    assert slots[0].spot_y > slots[1].spot_y  # the second line is below the first
    assert bl.state(letter).status == bl.SIGNING
    with pytest.raises(bl.LetterError):
        bl.revise(letter, actor=board, **WORDING, signers=["board"])
    sign_all(client, envelope, [board, board2])
    st = bl.state(letter)
    assert st.status == bl.SIGNED
    data = signed_bytes(envelope)
    assert images_on(data, 0) == 2  # both signatures on the letter
    text = PdfReader(io.BytesIO(data)).pages[0].extract_text()
    assert "Lakeview Property Services" in text and bl.CERTIFIED_LINE in text
    assert name_of(board) in text and name_of(board2) in text
    events = SignatureEvent.objects.filter(envelope=envelope, kind="signed")
    assert all(e.adopted is not None for e in events)


def test_a_decline_keeps_it_signing_until_the_signing_is_canceled(client, board, board2):
    letter = agreed_letter(board, board2, signers=[board2])
    envelope = bl.send_for_signing(letter, actor=board)
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    esign.decline(slot, actor=board2, reason="Wrong date")
    st = bl.state(letter)
    assert st.status == bl.SIGNING and st.envelope_status == esign.DECLINED
    with pytest.raises(bl.LetterError):  # the open signing could still complete
        bl.revise(letter, actor=board, **{**WORDING, "body": "Fixed."}, signers=["board"])
    with pytest.raises(bl.LetterError):
        bl.set_aside(letter, actor=board, reason="Not now")
    client.force_login(board)
    page = client.get(reverse("board_letter", args=[letter.pk]))
    assert b'data-testid="letter-declined"' in page.content
    esign.cancel(envelope, actor=board, reason="Wording changes")
    st = bl.state(letter)
    assert st.status == bl.DRAFT and st.sent is not None
    with pytest.raises(bl.LetterError, match="new version"):  # the canceled version stays canceled
        bl.agree(letter, actor=board2, version_number=1)
    bl.revise(letter, actor=board, **{**WORDING, "body": "Fixed."}, signers=["board"])
    assert bl.state(letter).status == bl.DRAFT


def test_a_replacement_signs_a_letter_on_the_certificate_only(client, board, board2):
    other = make_member(board=True)
    letter = agreed_letter(board, board2, signers=[board2])
    envelope = bl.send_for_signing(letter, actor=board)
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    assert slot.spot is not None
    new = esign.replace_signer(slot, actor=board, person=person_of(other), reason="Away")
    assert new.spot is None  # the letter prints the first signer's name under that line
    sign_all(client, envelope, [other])
    assert images_on(signed_bytes(envelope), 0) == 0


def test_a_letter_signing_never_takes_an_uploaded_new_version(board, board2):
    from django.core.files.uploadedfile import SimpleUploadedFile

    letter = agreed_letter(board, board2, signers=[board2])
    envelope = bl.send_for_signing(letter, actor=board)
    changed = SimpleUploadedFile("other.pdf", b"%PDF-1.4 other", content_type="application/pdf")
    with pytest.raises(esign.EsignError, match="board letter"):
        esign.new_version(envelope, actor=board, file=changed, reason="Other words")
    assert bl.state(letter).status == bl.SIGNING


def test_a_committee_never_signs_a_board_letter(board):
    from governance.models import Committee

    committee = Committee.objects.create(name="Landscaping", created_by=board)
    assert all(not v.startswith("committee:") for v, _ in bl.signer_choices())
    with pytest.raises(bl.LetterError, match="board members or officers"):
        bl.create(actor=board, **WORDING, signers=[f"committee:{committee.pk}"])


def test_preview_is_the_letter_as_printed(client, board, board2):
    letter = write(board, [board2])
    client.force_login(board2)
    response = client.get(reverse("board_letter_preview", args=[letter.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert response["Content-Security-Policy"].startswith("default-src 'none'")
    text = PdfReader(io.BytesIO(response.content)).pages[0].extract_text()
    assert "Notice of termination" in text


# --- Mail ---------------------------------------------------------------------------------


@pytest.fixture
def signed(client, board, board2):
    letter = agreed_letter(board, board2, signers=[board2])
    envelope = bl.send_for_signing(letter, actor=board)
    sign_all(client, envelope, [board2])
    assert bl.state(letter).status == bl.SIGNED
    return letter


def test_mailed_by_hand_once(board, signed):
    bl.mailed_by_hand(signed, actor=board, mailed_on=None, mail_class=bl.CERTIFIED)
    st = bl.state(signed)
    assert st.status == bl.MAILED and st.end.mail_class == bl.CERTIFIED
    with pytest.raises(bl.LetterError):
        bl.mailed_by_hand(signed, actor=board, mailed_on=None, mail_class=bl.FIRST_CLASS)
    with pytest.raises(bl.LetterError):
        bl.set_aside(signed, actor=board, reason="Changed our minds")


def test_only_a_signed_letter_is_mailed(board, board2):
    letter = agreed_letter(board, board2)
    with pytest.raises(bl.LetterError, match="signed"):
        bl.mailed_by_hand(letter, actor=board, mailed_on=None, mail_class=bl.FIRST_CLASS)


@pytest.fixture
def fake_postgrid(settings, monkeypatch):
    settings.POSTGRID_API_KEY = TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    profile = CommunityProfile.get()
    profile.legal_name = "Example Farms HOA"
    profile.letterhead = "Example Farms HOA\n9 Office Park\nAnytown, PA 19380\ninfo@example.com"
    profile.save()
    return fake


def test_postgrid_test_mode_takes_a_certified_letter_and_mails_nothing(
    board, signed, fake_postgrid
):
    ops.save_category(code="5350", name="Postage and printing", actor=board)
    event = bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED_RECEIPT)
    assert len(fake_postgrid.letters()) == 2  # certified and a First-Class copy
    assert event.live is False and event.invoice is None and event.mailed_on is None
    assert len(event.provider_orders.split()) == 2
    # Test mode mails nothing, so the letter is still ready to mail.
    st = bl.state(signed)
    assert st.status == bl.SIGNED and st.end is None
    audit = AuditEvent.objects.get(action="board_letter.closed")
    assert audit.metadata["how"] == "mailed_service" and audit.metadata["live"] is False
    bl.mailed_by_hand(signed, actor=board, mailed_on=None, mail_class=bl.CERTIFIED)
    assert bl.state(signed).status == bl.MAILED


def test_a_failure_after_postgrid_accepts_cancels_the_pieces(
    board, signed, fake_postgrid, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError("books refused")

    monkeypatch.setattr(bl, "_close", broken)
    with pytest.raises(bl.LetterError, match="2 of 2 piece"):
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    deletes = [c for c in fake_postgrid.calls if c["method"] == "DELETE"]
    assert len(deletes) == 2
    assert bl.state(signed).status == bl.SIGNED
    assert not BoardLetterEvent.objects.filter(letter=signed, kind="mailed_service").exists()


def test_an_unreadable_address_is_refused_before_anything_is_sent(
    client, board, board2, fake_postgrid
):
    letter = write(board, [board2], recipient_address="Somewhere nice")
    bl.agree(letter, actor=board2, version_number=1)
    envelope = bl.send_for_signing(letter, actor=board)
    sign_all(client, envelope, [board2])
    with pytest.raises(bl.LetterError, match="US address"):
        bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)
    assert fake_postgrid.letters() == []


def test_without_the_service_the_page_says_so_and_offers_printing(client, board, signed):
    client.force_login(board)
    page = client.get(reverse("board_letter", args=[signed.pk]))
    assert b'data-testid="service-not-ready"' in page.content
    assert b'data-testid="mailed-hand"' in page.content
    download = client.get(reverse("board_letter_signed", args=[signed.pk]))
    assert download.status_code == 200 and download["Content-Disposition"].startswith("attachment")
    opened = AuditEvent.objects.filter(action="esign.document_opened").last()
    assert opened is not None and opened.metadata["which"] == "signed"


# --- Pages, people, records ---------------------------------------------------------------


def test_the_whole_flow_through_the_pages(client, board, board2):
    client.force_login(board)
    response = client.post(
        reverse("board_letter_new"),
        {**WORDING, "certified_note": "on", "signer_1": f"person:{person_of(board2).pk}"},
    )
    letter = BoardLetter.objects.get()
    assert response.status_code == 302 and response["Location"] == reverse(
        "board_letter", args=[letter.pk]
    )
    page = client.get(reverse("board_letter", args=[letter.pk]))
    assert b"another board member agrees it" in page.content
    client.force_login(board2)
    assert any("Agree the wording" in i.title for i in items_for(board2))
    client.post(
        reverse("board_letter_action", args=[letter.pk]),
        {"action": "comment", "text": "Looks right."},
    )
    client.post(reverse("board_letter_action", args=[letter.pk]), {"action": "agree", "version": 1})
    assert bl.state(letter).status == bl.AGREED
    client.post(reverse("board_letter_action", args=[letter.pk]), {"action": "send"})
    assert bl.state(letter).status == bl.SIGNING


def test_owners_the_manager_and_committee_members_get_404(client, board):
    letter = write(board, [board])
    owner = make_member(lots=[LotFactory()])
    manager = make_member(roles=[Role.MANAGER])
    for who in (owner, manager):
        client.force_login(who)
        for name, args in (
            ("board_letters", []),
            ("board_letter_new", []),
            ("board_letter", [letter.pk]),
            ("board_letter_edit", [letter.pk]),
            ("board_letter_preview", [letter.pk]),
            ("board_letter_signed", [letter.pk]),
        ):
            assert client.get(reverse(name, args=args)).status_code == 404, (who, name)
        response = client.post(
            reverse("board_letter_action", args=[letter.pk]), {"action": "comment", "text": "x"}
        )
        assert response.status_code == 404
    assert not BoardLetterEvent.objects.filter(kind="comment").exists()


def test_records_are_append_only(board, board2):
    letter = agreed_letter(board, board2)
    version = letter.versions.get()
    event = BoardLetterEvent.objects.get(letter=letter)
    for row in (letter, version, event):
        with pytest.raises(AppendOnlyError):
            row.delete()
    with pytest.raises(AppendOnlyError):
        BoardLetterVersion.objects.filter(pk=version.pk).update(body="Other words")


def test_the_audit_never_carries_the_letters_words(board, board2):
    agreed_letter(board, board2)
    for event in AuditEvent.objects.filter(action__startswith="board_letter."):
        flat = repr(event.metadata)
        assert "Lakeview" not in flat and "termination" not in flat and "Example Road" not in flat


def test_the_feature_switch_hides_the_pages(client, board):
    features.set_feature("esign", False, actor=SYSTEM)
    client.force_login(board)
    assert client.get(reverse("board_letters")).status_code == 404
