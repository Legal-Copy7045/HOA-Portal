"""Area scenarios (B084, governance part C): electronic signatures and the
digital seal (D121), the capacity each signature is given in (D142:
e-signatures, written consents, payment-plan agreements), the Annual Board
Letter's workflow (D128) and the governing documents read into the setup
wizard (D103).

Every persona is decided for every function (the decision table is in the
B084 handback): who may act does it through the real pages, signed in with
the authenticator app, and the records, state, emails, PDFs and audit rows are
asserted; everyone else gets the exact refusal the policy gives (404 for the
board-only e-signature pages and someone else's signing link, 403 for the
letter, consent, keys and setup pages, the sign-in page for anyone without a
signed-in session) and nothing is recorded or sent. Services are called
directly only to set a scenario up, or to run the worker's own job, and say so.

Variants (the settings that change these functions) are walked with local
fixtures until matrix.py's ``variants`` lands: the e-signature switch on and
off, the security level (High, Medium, Low) for the seal certificate, the
Gemini key present or absent for the governing documents and the letter's
draft, and the pre-launch mail hold for the letter's email.
"""

from __future__ import annotations

import hashlib
import io
import json
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from regression.scenarios import personas as P
from regression.scenarios import variants

pytestmark = pytest.mark.django_db

# People who reach no page signed in: no login at all, or the signed-out visitor.
C_NO_SESSION = tuple(k for k in P.KEYS if k not in P.LOGINS)
# Logins with a second factor that hold no board seat.
C_SIGNED_NOT_BOARD = tuple(k for k in P.LOGINS if k not in P.BOARD and k != "unenrolled")
# Refused before any page: no session, or a login that never enrolled a second factor.
C_SENT_AWAY = (*C_NO_SESSION, "unenrolled")
C_SIGN_IN = "/accounts/login/"
C_SETUP_EXPIRED = "/account/setup-expired/"


def _c_name(world, key) -> str:
    return world[key].person.display_name


def _c_pdf(name="policy.pdf", text="Board policy (persona)", pages=2):
    from core import pdf as portal_pdf

    paragraphs = []
    for n in range(pages):
        if n:
            paragraphs.append(("pagebreak", ""))
        paragraphs.append(("heading", f"{text} page {n + 1}"))
        paragraphs.append(("normal", "Fictional text for the persona suite."))
    return SimpleUploadedFile(
        name, portal_pdf.render(paragraphs, title=text), content_type="application/pdf"
    )


def _c_texts(data: bytes) -> list[str]:
    from pypdf import PdfReader

    return [p.extract_text() for p in PdfReader(io.BytesIO(data)).pages]


def _c_flat(text: str) -> str:
    return " ".join(text.split())


def _c_rows(model, **filters) -> list:
    """Rows of ``model`` read outside any persona's scope (assertions only)."""
    from core.scoping import system_access

    with system_access("persona scenario"):
        return list(model._default_manager.filter(**filters).order_by("pk"))


def _c_sent_away(world, client_factory, key, method, url, data=None):
    """A persona without a signed-in session asks for ``url`` once: they are
    sent to sign in (the unenrolled login to its expired invitation)."""
    client = client_factory()
    if key == "unenrolled":
        P.sign_in(client, world[key])
    response = getattr(client, method)(url, data or {})
    assert response.status_code == 302, (key, response.status_code)
    expected = C_SETUP_EXPIRED if key == "unenrolled" else C_SIGN_IN
    assert response["Location"].startswith(expected), (key, response["Location"])


# =============================================================================================
# Electronic signatures (esign.yaml)
# =============================================================================================


@pytest.fixture
def c_esign_on(world):
    """The e-signature switch on (the community's setting, as SYSTEM)."""
    from core import features
    from core.policy import SYSTEM

    features.set_feature("esign", True, actor=SYSTEM)


@pytest.fixture
def c_library_doc(world, c_esign_on):
    """Set-up: a board-only PDF in the library (through the documents service)."""
    from documents import services as documents

    return documents.create_document(
        title="Code of conduct (persona)",
        category="policies",
        visibility="board",
        file=_c_pdf(),
        actor=world.user("president"),
    )


def _c_send(world, sender, doc, signers=(), **kw):
    """Set-up: an envelope sent through the e-signature service."""
    from documents import esign

    return esign.send(
        actor=world.user(sender),
        title=kw.pop("title", "Code of conduct 2027 (persona)"),
        kind=kw.pop("kind", "conduct"),
        lines=kw.pop("lines", None) or [("person", world[k].person.pk) for k in signers],
        document=doc,
        **kw,
    )


@pytest.fixture
def c_to_treasurer(world, c_library_doc):
    """An envelope the president sent to the treasurer alone."""
    return _c_send(world, "president", c_library_doc, ["treasurer"])


@pytest.fixture
def c_committee_envelope(world, c_library_doc):
    """A charter sent to the landscaping committee (both members have logins)."""
    return _c_send(
        world,
        "president",
        c_library_doc,
        title="Committee charter (persona)",
        kind="policy",
        lines=[("committee", world.committees["landscaping"].pk)],
    )


def _c_slot(envelope, user):
    from documents.models import SignerSlot

    [slot] = _c_rows(SignerSlot, envelope=envelope, user=user, replaced_by__isnull=True)
    return slot


def _c_sign_data(world, key, envelope, **override):
    return {
        "action": "sign",
        "consent": "on",
        "typed_name": _c_name(world, key),
        "fingerprint": envelope.original_sha256,
        **override,
    }


def _c_sign(client, world, key, envelope, **override):
    slot = _c_slot(envelope, world.user(key))
    return client.post(
        reverse("signature_sign", args=[slot.pk]), _c_sign_data(world, key, envelope, **override)
    )


def _c_signed(envelope):
    """The signed document's record and its bytes."""
    from core.scoping import system_access
    from documents.models import SignedDocument

    with system_access("persona signed"):
        signed = SignedDocument.objects.get(envelope=envelope)
        with signed.version.file.open("rb") as fh:
            return signed, fh.read()


def _c_events(envelope, kind):
    from documents.models import SignatureEvent

    return _c_rows(SignatureEvent, envelope=envelope, kind=kind)


def _c_status(envelope):
    from documents import esign

    return esign.state(envelope).status


def _c_send_form(world, doc, signer="treasurer"):
    return {
        "title": "Code of conduct 2027 (persona)",
        "kind": "conduct",
        "document": doc.pk,
        "category": "minutes",
        "order": "any",
        "signer_1": f"person:{world[signer].person.pk}",
    }


# --- Sending ----------------------------------------------------------------------------------


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_sends_a_library_pdf_and_only_the_signers_are_emailed(
    world, as_, effects, c_library_doc, who
):
    from documents.models import SignatureEnvelope

    signers = [k for k in P.BOARD if k != who][:2]
    form = _c_send_form(world, c_library_doc, signers[0])
    form["signer_2"] = f"person:{world[signers[1]].person.pk}"
    effects.mark()
    response = as_(who).post(reverse("signature_new"), form)
    [envelope] = _c_rows(SignatureEnvelope)
    assert response.status_code == 302
    assert response["Location"] == reverse("signature_detail", args=[envelope.pk])
    assert (envelope.title, envelope.kind) == ("Code of conduct 2027 (persona)", "conduct")
    assert envelope.original_sha256 == c_library_doc.current_version.sha256
    assert envelope.original_pages == 2
    for key in signers:
        [message] = effects.emailed(key)
        assert message.subject.startswith("[Board] ")
        assert envelope.title in message.subject and envelope.ref in message.subject
        assert reverse("signature_sign", args=[_c_slot(envelope, world.user(key)).pk]) in (
            message.body
        )
    assert len(effects.emails) == 2, "only the two signers are emailed"
    [sent] = effects.audit("esign.sent")
    assert sent.actor_id == world.user(who).pk
    assert envelope.title not in json.dumps(sent.metadata)


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", C_SIGNED_NOT_BOARD)
def test_c_a_login_off_the_board_gets_404_on_every_board_signature_page_and_sends_nothing(
    world, as_, effects, c_to_treasurer, c_library_doc, who
):
    from documents.models import SignatureEnvelope

    client = as_(who)
    effects.mark()
    for url in (
        reverse("signatures"),
        reverse("signature_new"),
        reverse("signature_detail", args=[c_to_treasurer.pk]),
        reverse("signature_original", args=[c_to_treasurer.pk]),
    ):
        assert client.get(url).status_code == 404, (who, url)
    response = client.post(reverse("signature_new"), _c_send_form(world, c_library_doc))
    assert response.status_code == 404
    response = client.post(
        reverse("signature_action", args=[c_to_treasurer.pk]),
        {"action": "cancel", "reason": "Persona"},
    )
    assert response.status_code == 404
    assert [e.pk for e in _c_rows(SignatureEnvelope)] == [c_to_treasurer.pk]
    assert _c_status(c_to_treasurer) == "open"
    assert effects.emails == [] and effects.audit("esign.sent") == []
    assert effects.audit("esign.cancelled") == []


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_signed_in_session_is_sent_away_from_the_send_page(
    world, client_factory, effects, c_library_doc, who
):
    from documents.models import SignatureEnvelope

    effects.mark()
    _c_sent_away(
        world,
        client_factory,
        who,
        "post",
        reverse("signature_new"),
        _c_send_form(world, c_library_doc),
    )
    assert _c_rows(SignatureEnvelope) == [] and effects.emails == []


# --- Signing ----------------------------------------------------------------------------------


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_signs_their_own_slot_and_the_signature_is_recorded(
    world, as_, effects, c_library_doc, who
):
    from core.my_items import items_for
    from documents.models import EventKind

    sender = "secretary" if who != "secretary" else "president"
    other = "director" if who != "director" else "treasurer"
    envelope = _c_send(world, sender, c_library_doc, [who, other])
    assert f"Sign: {envelope.title}" in [i.title for i in items_for(world.user(who))]
    effects.mark()
    slot = _c_slot(envelope, world.user(who))
    response = _c_sign(as_(who), world, who, envelope)
    assert response.status_code == 302
    assert response["Location"] == reverse("signature_sign", args=[slot.pk])
    [event] = _c_events(envelope, EventKind.SIGNED)
    assert (event.slot_id, event.typed_name) == (slot.pk, _c_name(world, who))
    assert event.method == "authenticator"  # the persona's sign-in app code is fresh
    assert event.original_sha256 == envelope.original_sha256
    [audited] = effects.audit("esign.signed")
    assert audited.actor_id == world.user(who).pk
    assert set(audited.metadata) <= {"envelope_id", "slot_id", "method"}
    assert _c_status(envelope) == "open", "the other signer has not signed yet"
    assert f"Sign: {envelope.title}" not in [i.title for i in items_for(world.user(who))]


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", ["committee_chair", "committee_member"])
def test_c_a_committee_member_signs_their_own_slot_of_a_committee_envelope(
    world, as_, effects, c_committee_envelope, who
):
    from documents.models import EventKind

    assert (
        as_(who).get(reverse("signature_detail", args=[c_committee_envelope.pk])).status_code == 404
    )
    effects.mark()
    assert _c_sign(as_(who), world, who, c_committee_envelope).status_code == 302
    [event] = _c_events(c_committee_envelope, EventKind.SIGNED)
    assert event.typed_name == _c_name(world, who)
    assert effects.audit("esign.signed")[0].actor_id == world.user(who).pk
    assert _c_status(c_committee_envelope) == "open", "the other member has not signed"


@pytest.mark.scenario("esign.envelope", persona="secretary")
def test_c_the_last_signature_completes_a_certified_pdf_filed_for_the_board(
    world, as_, effects, c_library_doc
):
    from documents import esign_pdf
    from documents.models import Visibility

    envelope = _c_send(world, "president", c_library_doc, ["treasurer", "secretary"])
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    effects.mark()
    _c_sign(as_("secretary"), world, "secretary", envelope)
    assert _c_status(envelope) == "completed"
    signed, data = _c_signed(envelope)
    assert hashlib.sha256(data).hexdigest() == signed.sha256
    assert signed.document.title == "Code of conduct 2027 (persona) (signed)"
    assert signed.document.visibility == Visibility.BOARD
    assert signed.sealed is False  # no seal certificate in this community
    texts = _c_texts(data)
    assert len(texts) == signed.pages == 3  # two original pages and the certificate
    for n, text in enumerate(texts, start=1):
        assert esign_pdf.footer_text(envelope.ref, n, 3, envelope.original_sha256) in text
    certificate = _c_flat(texts[2])
    assert "Certificate of completion" in certificate
    assert envelope.ref in certificate and envelope.original_sha256 in certificate
    for key in ("treasurer", "secretary"):
        assert _c_flat(_c_name(world, key)) in certificate
    # The sender and every signer are told it is complete.
    told = {k for k in ("president", "treasurer", "secretary") if effects.emailed(k)}
    assert told == {"president", "treasurer", "secretary"}
    assert all(envelope.ref in m.subject for m in effects.emails)
    [completed] = effects.audit("esign.completed")
    assert (
        completed.metadata["envelope_id"] == envelope.pk and completed.metadata["sealed"] is False
    )


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in ("treasurer", "unenrolled")])
def test_c_nobody_signs_the_treasurers_slot_for_them_the_sender_included(
    world, as_, effects, c_to_treasurer, who
):
    from documents.models import EventKind

    slot = _c_slot(c_to_treasurer, world.user("treasurer"))
    url = reverse("signature_sign", args=[slot.pk])
    client = as_(who)
    page = client.get(url)
    assert page.status_code == 404
    assert c_to_treasurer.title not in page.content.decode()
    effects.mark()
    response = client.post(url, _c_sign_data(world, "treasurer", c_to_treasurer))
    assert response.status_code == 404
    assert _c_events(c_to_treasurer, EventKind.SIGNED) == []
    assert effects.audit("esign.signed") == [] and _c_status(c_to_treasurer) == "open"


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", ["other_committee", "president"])
def test_c_a_committee_slot_is_not_signed_by_someone_outside_that_committee(
    world, as_, effects, c_committee_envelope, who
):
    from documents.models import EventKind

    slot = _c_slot(c_committee_envelope, world.user("committee_chair"))
    client = as_(who)
    effects.mark()
    response = client.post(
        reverse("signature_sign", args=[slot.pk]),
        _c_sign_data(world, "committee_chair", c_committee_envelope),
    )
    assert response.status_code == 404
    assert _c_events(c_committee_envelope, EventKind.SIGNED) == []
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("esign.envelope", persona="treasurer")
@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("typed_name", "Somebody Else (persona)", "full name"),
        ("consent", "", "Check"),
        ("fingerprint", "0" * 64, "changed"),
    ],
    ids=["wrong-name", "no-consent", "changed-fingerprint"],
)
def test_c_the_signer_is_refused_without_their_name_consent_or_the_matching_fingerprint(
    world, as_, effects, c_to_treasurer, field, value, error
):
    from documents.models import EventKind

    effects.mark()
    response = _c_sign(as_("treasurer"), world, "treasurer", c_to_treasurer, **{field: value})
    assert response.status_code == 302
    page = as_("treasurer").get(response["Location"]).content.decode()
    assert error in page
    assert _c_events(c_to_treasurer, EventKind.SIGNED) == []
    assert effects.audit("esign.signed") == [] and _c_status(c_to_treasurer) == "open"


# --- The board's steps: decline, replace, cancel, remind ----------------------------------


@pytest.mark.scenario("esign.envelope", persona="secretary")
def test_c_a_signer_declines_with_a_reason_and_the_sender_is_told(
    world, as_, effects, c_library_doc
):
    from core.my_items import items_for
    from documents.models import EventKind

    envelope = _c_send(world, "president", c_library_doc, ["treasurer", "secretary"])
    slot = _c_slot(envelope, world.user("secretary"))
    effects.mark()
    response = as_("secretary").post(
        reverse("signature_sign", args=[slot.pk]),
        {"action": "decline", "reason": "I was not at that meeting"},
    )
    assert response.status_code == 302
    assert _c_status(envelope) == "declined"
    [declined] = _c_events(envelope, EventKind.DECLINED)
    assert declined.slot_id == slot.pk and declined.reason == "I was not at that meeting"
    [message] = effects.emailed("president")
    assert envelope.ref in message.subject and envelope.title in message.subject
    assert reverse("signature_detail", args=[envelope.pk]) in message.body  # the reason is there
    assert not effects.emailed("treasurer")
    titles = [i.title for i in items_for(world.user("president"))]
    assert any(t.startswith("Declined:") and envelope.title in t for t in titles)
    assert [e.actor_id for e in effects.audit("esign.declined")] == [world.user("secretary").pk]


@pytest.fixture
def c_declined(world, as_, c_library_doc):
    """The treasurer signed; the secretary declined (through the signing pages)."""
    envelope = _c_send(world, "president", c_library_doc, ["treasurer", "secretary"])
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    as_("secretary").post(
        reverse("signature_sign", args=[_c_slot(envelope, world.user("secretary")).pk]),
        {"action": "decline", "reason": "I was not at that meeting"},
    )
    return envelope


@pytest.mark.scenario("esign.envelope", persona="president")
def test_c_the_board_replaces_a_declined_signer_and_the_earlier_signature_stands(
    world, as_, effects, c_declined
):
    from documents.models import EventKind

    old = _c_slot(c_declined, world.user("secretary"))
    effects.mark()
    response = as_("president").post(
        reverse("signature_action", args=[c_declined.pk]),
        {
            "action": "replace",
            "slot": old.pk,
            "signer": f"person:{world['director'].person.pk}",
            "reason": "Director signs instead (persona)",
        },
    )
    assert response.status_code == 302
    new = _c_slot(c_declined, world.user("director"))
    assert (new.replaces_id, new.position) == (old.pk, old.position)
    assert _c_status(c_declined) == "open"
    assert len(_c_events(c_declined, EventKind.SIGNED)) == 1, "the treasurer's signature stays"
    [asked] = effects.emailed("director")
    assert c_declined.ref in asked.subject
    assert reverse("signature_sign", args=[new.pk]) in asked.body
    _c_sign(as_("director"), world, "director", c_declined)
    assert _c_status(c_declined) == "completed"
    _signed, data = _c_signed(c_declined)
    certificate = " ".join(_c_texts(data))
    assert "declined: I was not at that meeting" in certificate
    assert "was replaced by" in certificate


@pytest.mark.scenario("esign.envelope", persona="president")
def test_c_a_replacement_without_a_reason_changes_nothing(world, as_, effects, c_declined):
    old = _c_slot(c_declined, world.user("secretary"))
    effects.mark()
    as_("president").post(
        reverse("signature_action", args=[c_declined.pk]),
        {"action": "replace", "slot": old.pk, "signer": f"person:{world['director'].person.pk}"},
    )
    assert _c_slot(c_declined, world.user("secretary")).pk == old.pk
    assert _c_status(c_declined) == "declined" and effects.emails == []


@pytest.mark.scenario("esign.envelope", persona="director")
def test_c_a_board_member_cancels_with_a_reason_and_the_waiting_signer_is_told(
    world, as_, effects, c_to_treasurer
):
    from documents.models import EventKind

    url = reverse("signature_action", args=[c_to_treasurer.pk])
    effects.mark()
    as_("director").post(url, {"action": "cancel", "reason": ""})
    assert _c_status(c_to_treasurer) == "open" and effects.emails == []
    as_("director").post(url, {"action": "cancel", "reason": "Wrong document (persona)"})
    assert _c_status(c_to_treasurer) == "cancelled"
    [message] = effects.emailed("treasurer")
    assert "canceled" in message.subject.lower() and c_to_treasurer.ref in message.subject
    assert [e.actor_id for e in effects.audit("esign.cancelled")] == [world.user("director").pk]
    # A canceled envelope records no signature.
    _c_sign(as_("treasurer"), world, "treasurer", c_to_treasurer)
    assert _c_events(c_to_treasurer, EventKind.SIGNED) == []


@pytest.mark.scenario("esign.envelope", persona="secretary")
def test_c_a_board_member_reminds_the_signer_at_most_once_an_hour(
    world, as_, effects, c_to_treasurer
):
    from documents.models import EventKind

    url = reverse("signature_action", args=[c_to_treasurer.pk])
    effects.mark()
    as_("secretary").post(url, {"action": "remind"})
    [message] = effects.emailed("treasurer")
    assert c_to_treasurer.ref in message.subject
    assert len(_c_events(c_to_treasurer, EventKind.REMINDED)) == 1
    as_("secretary").post(url, {"action": "remind"})  # again at once: refused
    assert len(effects.emailed("treasurer")) == 1
    assert len(_c_events(c_to_treasurer, EventKind.REMINDED)) == 1


@pytest.mark.scenario("esign.envelope", persona="treasurer")
def test_c_signature_records_cannot_be_changed_or_deleted(world, as_, effects, c_to_treasurer):
    from core.append_only import AppendOnlyError
    from documents.models import EventKind, SignatureEvent, SignerSlot

    _c_sign(as_("treasurer"), world, "treasurer", c_to_treasurer)
    [event] = _c_events(c_to_treasurer, EventKind.SIGNED)
    slot = _c_slot(c_to_treasurer, world.user("treasurer"))
    effects.mark()
    for model, row in ((SignatureEvent, event), (SignerSlot, slot)):
        with pytest.raises(AppendOnlyError):
            model.objects.filter(pk=row.pk).update(pk=row.pk)
        with pytest.raises(AppendOnlyError):
            row.delete()
    [again] = _c_events(c_to_treasurer, EventKind.SIGNED)
    assert again.typed_name == _c_name(world, "treasurer")
    assert _c_slot(c_to_treasurer, world.user("treasurer")).pk == slot.pk
    assert effects.nothing_changed(), effects.changes()


# --- Variant: the e-signature switch ---------------------------------------------------------


@pytest.mark.scenario("esign.envelope")
@variants.cases("esign.envelope")
@pytest.mark.parametrize("who", ["president", "treasurer", "sole_owner"])
def test_c_with_the_switch_off_every_signature_page_is_404_and_on_they_open(
    world, as_, effects, c_to_treasurer, variant, who
):
    # c_to_treasurer (which switches e-signatures on) is set up before the variant applies.
    from core import features
    from documents.models import EventKind

    on = variant.on("feature:esign")
    assert features.enabled("esign") is on
    client = as_(who)
    slot = _c_slot(c_to_treasurer, world.user("treasurer"))
    expected = {
        "signatures": 200 if who in P.BOARD else 404,
        "signature_verify": 200,
        "signature_sign": 200 if who == "treasurer" else 404,
    }
    for name, on_status in expected.items():
        args = [slot.pk] if name == "signature_sign" else []
        status = client.get(reverse(name, args=args)).status_code
        assert status == (on_status if on else 404), (who, name, str(variant), status)
    if not on:  # the signer's link is closed: nothing can be signed
        as_("treasurer").post(
            reverse("signature_sign", args=[slot.pk]),
            _c_sign_data(world, "treasurer", c_to_treasurer),
        )
        assert _c_events(c_to_treasurer, EventKind.SIGNED) == []
        assert _c_status(c_to_treasurer) == "open"
        assert effects.nothing_changed(), effects.changes()


# =============================================================================================
# Verify a signed document (esign.yaml): any signed-in role
# =============================================================================================


@pytest.fixture
def c_completed(world, as_, c_to_treasurer):
    _c_sign(as_("treasurer"), world, "treasurer", c_to_treasurer)
    return c_to_treasurer


@pytest.mark.scenario("esign.verify")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k != "unenrolled"])
def test_c_every_signed_in_persona_verifies_a_signed_copy_and_nothing_is_stored(
    world, as_, c_completed, who
):
    from documents.models import Document

    _signed, data = _c_signed(c_completed)
    documents_before = len(_c_rows(Document))
    response = as_(who).post(
        reverse("signature_verify"),
        {"copy": SimpleUploadedFile("copy.pdf", data, content_type="application/pdf")},
    )
    page = response.content.decode()
    assert response.status_code == 200
    assert 'data-testid="verify-genuine"' in page and c_completed.ref in page
    assert len(_c_rows(Document)) == documents_before, "the copy is never stored"


@pytest.mark.scenario("esign.verify")
@pytest.mark.parametrize("who", [*P.BOARD, "manager", "sole_owner", "tenant", "committee_member"])
def test_c_looking_up_a_signing_id_shows_the_signers_to_the_board_only(
    world, as_, c_completed, who
):
    page = as_(who).get(reverse("signature_verify"), {"ref": c_completed.ref}).content.decode()
    shown = 'data-testid="verify-signers"' in page
    assert shown is (who in P.BOARD), who
    assert (_c_name(world, "treasurer") in page) is (who in P.BOARD)


@pytest.mark.scenario("esign.verify", persona="sole_owner")
def test_c_a_changed_copy_is_not_genuine(world, as_, c_completed):
    _signed, data = _c_signed(c_completed)
    page = (
        as_("sole_owner")
        .post(
            reverse("signature_verify"),
            {
                "copy": SimpleUploadedFile(
                    "copy.pdf", data + b"\n%extra", content_type="application/pdf"
                )
            },
        )
        .content.decode()
    )
    assert 'data-testid="verify-genuine"' not in page
    assert 'data-testid="verify-tampered"' in page and c_completed.ref in page


@pytest.mark.scenario("esign.verify")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_verify_sends_a_visitor_without_a_session_to_sign_in(
    world, client_factory, c_esign_on, who
):
    from audit.models import AuditEvent
    from documents.models import Document

    documents = len(_c_rows(Document))
    esign_audit = len(_c_rows(AuditEvent, action__startswith="esign."))
    _c_sent_away(world, client_factory, who, "get", reverse("signature_verify"))
    assert len(_c_rows(Document)) == documents  # (signing in writes its own audit rows)
    assert len(_c_rows(AuditEvent, action__startswith="esign.")) == esign_audit


# =============================================================================================
# The digital seal (esign.yaml): the certificate on Keys and connections, by security level
# =============================================================================================


def _c_make_seal(client):
    return client.post(
        reverse("keys_service", args=["esign_seal"]),
        {"check": "keys-confirmed", "action": "make", "confirm": "on"},
    )


def _c_seal_changes():
    from core.models import CredentialChange

    return _c_rows(CredentialChange, service="esign_seal")


@pytest.mark.scenario("esign.seal", persona="sysadmin")
@variants.cases("esign.seal", group=0)
def test_c_the_sysadmin_makes_the_seal_certificate_and_the_level_decides_what_follows(
    world, as_, effects, c_esign_on, variant
):
    from core import credentials

    c_level = variant["security_level"]
    effects.mark()
    response = _c_make_seal(as_("sysadmin"))
    assert response.status_code == 302
    [change] = _c_seal_changes()
    assert change.requested_by_id == world.user("sysadmin").pk and change.test_ok is True
    if c_level == "high":  # another board member approves within 48 hours
        assert (change.approvals_needed, change.wait_hours) == (1, 0)
        assert credentials.change_state(change).state == credentials.PENDING
    else:  # a 24-hour notice any board member may refuse
        assert (change.approvals_needed, change.wait_hours) == (0, 24)
        assert credentials.change_state(change).state == credentials.WAITING
    saved = effects.audit("system.credential_saved")
    assert saved and saved[-1].metadata["service"] == "esign_seal"
    assert "BEGIN" not in json.dumps([e.metadata for e in effects.audit()])
    page = as_("sysadmin").get(reverse("keys_service", args=["esign_seal"])).content.decode()
    assert "PRIVATE KEY" not in page


@pytest.mark.scenario("esign.seal", persona="treasurer")
@variants.cases("esign.seal", group=0, where={"security_level": ("high",)})
def test_c_at_high_another_board_member_approves_and_signed_pdfs_are_sealed(
    world, as_, effects, c_library_doc, variant
):
    from core import credentials
    from documents import esign_seal

    _c_make_seal(as_("sysadmin"))
    [change] = _c_seal_changes()
    effects.mark()
    response = as_("treasurer").post(
        reverse("keys_change", args=[change.pk]), {"check": "keys-confirmed", "decision": "approve"}
    )
    assert response.status_code == 302
    assert credentials.change_state(change).state == credentials.ACTIVE
    assert esign_seal.configured() is not None
    envelope = _c_send(world, "president", c_library_doc, ["secretary"])
    _c_sign(as_("secretary"), world, "secretary", envelope)
    signed, _data = _c_signed(envelope)
    assert signed.sealed is True
    assert effects.audit("esign.completed")[-1].metadata["sealed"] is True


@pytest.mark.scenario("esign.seal")
@variants.cases("esign.seal", group=0, where={"security_level": ("high",)})
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in (*P.BOARD, "unenrolled")])
def test_c_nobody_off_the_board_approves_the_seal_certificate(
    world, as_, effects, c_esign_on, variant, who
):
    from core import credentials
    from core.models import CredentialDecision
    from documents import esign_seal

    _c_make_seal(as_("sysadmin"))
    [change] = _c_seal_changes()
    effects.mark()
    response = as_(who).post(
        reverse("keys_change", args=[change.pk]), {"check": "keys-confirmed", "decision": "approve"}
    )
    assert response.status_code == 403, (who, response.status_code)
    assert credentials.change_state(change).state == credentials.PENDING
    assert _c_rows(CredentialDecision, change=change) == []
    assert esign_seal.configured() is None
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("esign.seal", persona="director")
@variants.cases("esign.seal", group=0, where={"security_level": ("medium", "low")})
def test_c_at_medium_and_low_a_board_member_refuses_the_certificate_in_its_notice(
    world, as_, effects, c_esign_on, variant
):
    from core import credentials
    from documents import esign_seal

    _c_make_seal(as_("sysadmin"))
    [change] = _c_seal_changes()
    effects.mark()
    as_("director").post(
        reverse("keys_change", args=[change.pk]), {"check": "keys-confirmed", "decision": "reject"}
    )
    assert credentials.change_state(change).state == credentials.REFUSED
    assert esign_seal.configured() is None
    [decided] = effects.audit("system.credential_decided")
    assert decided.actor_id == world.user("director").pk
    assert decided.metadata["decision"] == "reject"


@pytest.mark.scenario("esign.seal", persona="sysadmin")
@variants.cases("esign.seal", group=1)
def test_c_setup_mode_never_lets_the_sysadmin_complete_the_seal_certificate_alone(
    world, as_, effects, c_esign_on, variant
):
    """D112: in setup mode one board member completes a keys change alone; the
    sysadmin who makes the seal certificate holds no seat, so the level's rule
    applies in both states."""
    from core import credentials, security_level

    effects.mark()
    _c_make_seal(as_("sysadmin"))
    [change] = _c_seal_changes()
    if security_level.credential_needs_second():
        assert (change.approvals_needed, change.wait_hours) == (1, 0)
        assert credentials.change_state(change).state == credentials.PENDING
    else:
        assert (change.approvals_needed, change.wait_hours) == (0, 24)
        assert credentials.change_state(change).state == credentials.WAITING
    assert effects.audit("setup_mode.approved_alone") == []


@pytest.mark.scenario("esign.seal")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in ("sysadmin", "unenrolled")])
def test_c_nobody_but_the_sysadmin_makes_a_seal_certificate(world, as_, effects, c_esign_on, who):
    from documents import esign_seal

    client = as_(who)
    effects.mark()
    response = _c_make_seal(client)
    assert response.status_code == 403, (who, response.status_code)
    assert _c_seal_changes() == [] and esign_seal.configured() is None
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("esign.seal", persona="president")
def test_c_without_a_certificate_the_signatures_page_says_the_seal_is_off(world, as_, c_esign_on):
    from documents import esign_seal

    assert esign_seal.configured() is None
    page = as_("president").get(reverse("signatures")).content.decode()
    assert 'data-testid="seal-off"' in page or "seal is off" in page.lower()


# =============================================================================================
# Signing capacity (signing_capacity_142.yaml): e-signatures, written consents, plans
# =============================================================================================

C_OFFICE = {
    "president": "President",
    "treasurer": "Treasurer",
    "secretary": "Secretary",
    "director": "Director",
}


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_each_board_member_signs_as_their_office_or_as_director(world, as_, c_library_doc, who):
    from core.capacity import association_name
    from documents.models import EventKind

    expected = f"{C_OFFICE[who]}, {association_name()}"
    sender = "secretary" if who != "secretary" else "president"
    envelope = _c_send(world, sender, c_library_doc, [who])
    slot = _c_slot(envelope, world.user(who))
    page = as_(who).get(reverse("signature_sign", args=[slot.pk])).content.decode()
    assert f"You are signing as: <strong>{expected}</strong>" in page
    _c_sign(as_(who), world, who, envelope)
    [event] = _c_events(envelope, EventKind.SIGNED)
    assert event.signing_as == expected
    _signed, data = _c_signed(envelope)
    assert f"Signing as: {expected}" in _c_flat(" ".join(_c_texts(data)[2:]))


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", ["committee_chair", "committee_member"])
def test_c_a_committee_member_signs_as_a_member_of_the_committee_never_with_a_home(
    world, as_, c_committee_envelope, who
):
    from documents.models import EventKind

    committee = world.committees["landscaping"]
    _c_sign(as_(who), world, who, c_committee_envelope)
    [event] = _c_events(c_committee_envelope, EventKind.SIGNED)
    assert event.signing_as == f"Member, {committee.name}"
    assert "Persona Lane" not in event.signing_as


@pytest.mark.scenario("esign.signing_capacity", persona="treasurer")
def test_c_leaving_office_later_changes_nothing_recorded_on_a_signature(world, as_, c_library_doc):
    from django.utils import timezone

    from community import services as community
    from community.models import OfficeHolding
    from core.capacity import association_name
    from core.policy import SYSTEM
    from documents.models import EventKind

    envelope = _c_send(world, "president", c_library_doc, ["treasurer"])
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    [holding] = _c_rows(OfficeHolding, person=world["treasurer"].person, end_date__isnull=True)
    community.end_office(holding=holding, end_date=timezone.localdate(), actor=SYSTEM)
    [event] = _c_events(envelope, EventKind.SIGNED)
    assert event.signing_as == f"Treasurer, {association_name()}"


@pytest.fixture
def c_consent(world):
    """Set-up: an open written consent. Since 0.48.0 new consents start on the
    board agenda; this older consent record is still signed on its page."""
    from governance import elections

    return elections.propose_consent(
        title="Buy road salt (persona)", text="Buy 2 tons.", actor=world.user("president")
    )


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_signs_a_written_consent_as_their_office_on_its_page(
    world, as_, effects, c_consent, who
):
    from core.capacity import association_name
    from governance.models import ConsentSignature

    url = reverse("consent_detail", args=[c_consent.pk])
    effects.mark()
    response = as_(who).post(url, {"action": "approve"})
    assert response.status_code == 302 and response["Location"] == url
    [signature] = _c_rows(ConsentSignature, consent=c_consent)
    assert signature.person_id == world[who].person.pk
    expected = f"{C_OFFICE[who]}, {association_name()}"
    assert signature.signing_as == expected
    assert expected in as_("secretary").get(url).content.decode()


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", C_SIGNED_NOT_BOARD)
def test_c_a_login_off_the_board_gets_403_on_a_written_consent_and_signs_nothing(
    world, as_, effects, c_consent, who
):
    from governance.models import ConsentSignature

    url = reverse("consent_detail", args=[c_consent.pk])
    client = as_(who)
    effects.mark()
    assert client.get(url).status_code == 403
    assert client.post(url, {"action": "approve"}).status_code == 403
    assert _c_rows(ConsentSignature, consent=c_consent) == []
    c_consent.refresh_from_db()
    assert c_consent.state == "open"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_session_is_sent_away_from_a_written_consent(
    world, client_factory, c_consent, who
):
    from governance.models import ConsentSignature

    _c_sent_away(
        world, client_factory, who, "post", reverse("consent_detail", args=[c_consent.pk]),
        {"action": "approve"},
    )  # fmt: skip
    assert _c_rows(ConsentSignature, consent=c_consent) == []


@pytest.fixture
def c_plan(world):
    """Set-up: a payment plan for the arrears owner's open case, prepared by
    the manager and approved by the president (the payment-plan services the
    finance pages use)."""
    import datetime

    from django.utils import timezone

    from ledger import payment_plans
    from ledger.models import CollectionCase

    [case] = _c_rows(CollectionCase, lot=world["arrears_owner"].lot)
    _charges, total, _account = payment_plans.covered_charges(case)
    first = timezone.localdate() + datetime.timedelta(days=5)
    plan = payment_plans.prepare(case, installments=[(first, total)], actor=world.user("manager"))
    payment_plans.approve(plan, actor=world.user("president"))
    return plan


def _c_plan_events(plan, kind="acknowledged"):
    from ledger.models import PaymentPlanEvent

    return _c_rows(PaymentPlanEvent, plan=plan, kind=kind)


@pytest.mark.scenario("esign.signing_capacity", persona="arrears_owner")
def test_c_the_owner_agrees_to_their_payment_plan_as_owner_of_their_home(
    world, as_, effects, c_plan
):
    lot = world["arrears_owner"].lot
    effects.mark()
    response = as_("arrears_owner").post(reverse("payment_plan_acknowledge", args=[c_plan.pk]))
    assert response.status_code == 302 and response["Location"] == "/my-account/#payment-plan"
    [event] = _c_plan_events(c_plan)
    assert event.signing_kind == "owner"
    assert event.signing_as == f"Owner of {lot.label}"
    assert event.signing_address == lot.label
    page = as_("arrears_owner").get(reverse("my_account")).content.decode()
    assert f'as <span data-testid="signed-as">Owner of {lot.label}</span>' in page
    [audited] = effects.audit("payment_plan.acknowledged")
    assert audited.actor_id == world.user("arrears_owner").pk
    assert audited.metadata == {"plan_id": c_plan.pk, "lot_id": lot.pk}
    # The board's approval is not a signature: nothing stored for it.
    [approved] = _c_plan_events(c_plan, "approved")
    assert approved.signing_as == ""


# Who reads a plan on the finance side is told it is the owner's to agree (no record);
# everyone else does not see the plan at all (404).
C_FINANCE_READERS = (*P.BOARD, "manager", "auditor")


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize(
    "who", [k for k in C_SIGNED_NOT_BOARD if k != "arrears_owner"] + list(P.BOARD)
)
def test_c_nobody_but_an_owner_on_the_deed_agrees_to_the_plan(world, as_, effects, c_plan, who):
    effects.mark()
    response = as_(who).post(reverse("payment_plan_acknowledge", args=[c_plan.pk]))
    if who in C_FINANCE_READERS:
        assert response.status_code == 302 and response["Location"] == "/my-account/#payment-plan"
    else:
        assert response.status_code == 404
    assert _c_plan_events(c_plan) == []
    assert effects.audit("payment_plan.acknowledged") == []


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_session_is_sent_away_from_the_plan_agreement(
    world, client_factory, c_plan, who
):
    _c_sent_away(
        world, client_factory, who, "post", reverse("payment_plan_acknowledge", args=[c_plan.pk])
    )
    assert _c_plan_events(c_plan) == []


# =============================================================================================
# The Annual Board Letter's workflow (presidents_letter.yaml)
# =============================================================================================


def _c_fy() -> int:
    from governance import letter_facts

    return letter_facts.year_choices()[0]


def _c_letter_url(letter, action=None):
    if action:
        return reverse("presidents_letter_action", args=[letter.pk, action])
    return reverse("presidents_letter", args=[letter.pk])


@pytest.fixture
def c_letter(world):
    """Set-up: the letter for the last fiscal year, facts approved (the
    letter service the board pages use)."""
    from governance import presidents_letter as service

    letter = service.start(_c_fy(), actor=world.user("president"))
    service.approve_facts(letter, actor=world.user("president"))
    return letter


@pytest.fixture
def c_for_approval(world, c_letter):
    """Set-up: drafted from the facts (no AI) and sent to the board for approval."""
    from governance import presidents_letter as service

    service.draft(
        c_letter,
        tone="warm",
        length_words=600,
        notes="",
        use_ai=False,
        actor=world.user("president"),
    )
    service.send_for_approval(c_letter, actor=world.user("president"))
    c_letter.refresh_from_db()
    return c_letter


@pytest.fixture
def c_approved(world, c_for_approval):
    """Set-up: approved by the treasurer."""
    from governance import presidents_letter as service

    service.decide(c_for_approval, decision="approve", actor=world.user("treasurer"))
    c_for_approval.refresh_from_db()
    return c_for_approval


def _c_approvals(letter):
    from governance.models_letter import PresidentsLetterApproval

    return _c_rows(PresidentsLetterApproval, letter=letter)


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_starts_the_years_letter_from_its_facts_sheet(world, as_, effects, who):
    from governance.models_letter import LetterState, PresidentsLetter

    # (My items' "Write the Annual Board Letter" waits for a closed fiscal year; the
    # persona community's books are not closed: governance/tests covers that item.)
    fy = _c_fy()
    effects.mark()
    response = as_(who).post(reverse("presidents_letters"), {"fiscal_year": fy})
    [letter] = _c_rows(PresidentsLetter)
    assert response.status_code == 302 and response["Location"] == _c_letter_url(letter)
    assert (letter.fiscal_year, letter.state) == (fy, LetterState.FACTS)
    assert letter.title == f"Annual Board Letter: {fy} in review"
    assert letter.created_by_id == world.user(who).pk
    assert letter.facts["sections"] and letter.facts == letter.computed_facts
    [started] = effects.audit("letter.started")
    assert started.actor_id == world.user(who).pk and started.metadata["fiscal_year"] == fy


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director"])
def test_c_another_board_member_approves_the_letter_and_the_president_is_asked_to_sign(
    world, as_, effects, c_for_approval, who
):
    from core.my_items import items_for
    from governance.models_letter import LetterState

    effects.mark()
    response = as_(who).post(_c_letter_url(c_for_approval, "decide"), {"decision": "approve"})
    assert response.status_code == 302
    c_for_approval.refresh_from_db()
    assert c_for_approval.state == LetterState.APPROVED
    [approval] = _c_approvals(c_for_approval)
    assert (approval.decision, approval.decided_by_id) == ("approve", world.user(who).pk)
    [decided] = effects.audit("letter.decided")
    assert decided.actor_id == world.user(who).pk and decided.metadata["decision"] == "approve"
    fy = c_for_approval.fiscal_year
    assert f"Sign the Annual Board Letter for {fy}" in [
        i.title for i in items_for(world.user("president"))
    ]


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_c_the_president_who_sent_the_letter_cannot_approve_it(world, as_, effects, c_for_approval):
    from governance.models_letter import LetterState

    effects.mark()
    response = as_("president").post(
        _c_letter_url(c_for_approval, "decide"), {"decision": "approve"}
    )
    assert response.status_code == 200
    assert "Another board member" in response.content.decode()
    c_for_approval.refresh_from_db()
    assert c_for_approval.state == LetterState.BOARD_REVIEW
    assert _c_approvals(c_for_approval) == [] and effects.audit("letter.decided") == []


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director"])
def test_c_only_the_signer_opens_the_sign_page(world, as_, c_approved, who):
    from governance.models_letter import LetterState

    url = reverse("presidents_letter_sign", args=[c_approved.pk])
    assert as_(who).get(url).status_code == 404
    assert as_(who).post(url).status_code == 404
    c_approved.refresh_from_db()
    assert c_approved.state == LetterState.APPROVED


@pytest.fixture
def c_published(world, as_, effects, c_approved):
    """The president signs on the sign page; the letter's email job (the
    worker's, deferred after commit) is run here as the worker would."""
    from governance import presidents_letter as service
    from governance import tasks
    from governance.models_letter import PublishedLetter

    effects.mark()
    with mock.patch.object(
        tasks.email_presidents_letter,
        "defer",
        side_effect=lambda published_id: service.send_emails(published_id),
    ):
        response = as_("president").post(reverse("presidents_letter_sign", args=[c_approved.pk]))
        effects.flush()
    assert response.status_code == 302 and response["Location"] == _c_letter_url(c_approved)
    [published] = _c_rows(PublishedLetter, letter=c_approved)
    return published


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_c_the_president_signs_and_the_letter_is_published_as_a_pdf_for_owners(
    world, effects, c_approved, c_published
):
    from documents.models import Visibility
    from governance import presidents_letter as service
    from governance.models_letter import LetterState

    c_approved.refresh_from_db()
    assert c_approved.state == LetterState.PUBLISHED
    assert service.verify(c_published)
    assert c_published.signature.startswith(_c_name(world, "president") + ", President")
    doc = c_published.document
    assert doc.visibility == Visibility.OWNERS and doc.folder.name == "Annual letters"
    from core.scoping import system_access

    with system_access("persona letter pdf"):
        data = b"".join(c_published.version.file.open("rb").chunks())
    assert data.startswith(b"%PDF")
    assert hashlib.sha256(data).hexdigest() == c_published.pdf_sha256
    text = _c_flat(" ".join(_c_texts(data)))
    assert c_published.title in text and _c_name(world, "president") in text
    [published] = effects.audit("letter.published")
    assert published.actor_id == world.user("president").pk
    assert published.metadata["published_id"] == c_published.pk


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_c_owners_on_email_get_one_multipart_email_and_paper_owners_get_a_letter(
    world, effects, c_published
):
    from governance import presidents_letter as service

    recipients = {a for m in effects.emails for a in m.to}
    expected = {world[k].email for k in P.EMAIL_OWNERS}
    assert recipients == expected
    for key in P.EMAIL_OWNERS:
        [message] = effects.emailed(key)
        assert message.subject.endswith(c_published.title)
        assert c_published.signature in message.body
        html, mime = message.alternatives[0]
        assert mime == "text/html" and "<script" not in html
    for key in P.PAPER_OWNERS:
        assert effects.letters_for(key), f"{key} has no paper letter"
        assert not effects.emailed(key)
    for key in ("tenant", "authorized", "former_owner", "manager", "sysadmin"):
        assert not effects.emailed(key) and not effects.letters_for(key)
    assert c_published.paper_letters == len(
        {lot.pk for k in P.PAPER_OWNERS for lot in world[k].lots}
    )
    # Sent once: the job run again sends nothing.
    effects.mark()
    assert service.send_emails(c_published.pk)["skipped"] is True
    assert effects.emails == []


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", ["sole_owner", "joint_b", "paper_owner", "buyer", "phone_only"])
def test_c_an_owner_sees_the_published_letter_on_their_dashboard_and_downloads_it(
    world, as_, c_published, who
):
    client = as_(who)
    page = client.get(reverse("home")).content.decode()
    assert page.count('data-testid="dash-letter"') == 1
    response = client.get(reverse("document_download", args=[c_published.document_id]))
    assert response.status_code == 200
    data = b"".join(response.streaming_content) if response.streaming else response.content
    assert hashlib.sha256(data).hexdigest() == c_published.pdf_sha256


@pytest.mark.scenario("board.annual_letter_flow", persona="secretary")
def test_c_editing_the_approved_text_needs_a_new_approval(world, as_, effects, c_approved):
    from governance import presidents_letter as service
    from governance.models_letter import LetterState

    effects.mark()
    response = as_("secretary").post(
        _c_letter_url(c_approved, "save"),
        {"title": c_approved.title, "body": c_approved.body + "\n\nP.S. Thank you."},
    )
    assert response.status_code == 302
    c_approved.refresh_from_db()
    assert c_approved.state == LetterState.DRAFTING
    assert service.current_approval(c_approved) is None
    assert c_approved.body.endswith("P.S. Thank you.")
    assert len(_c_approvals(c_approved)) == 1, "the earlier approval stays on record"
    assert effects.audit("letter.text_saved")[0].actor_id == world.user("secretary").pk


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_c_a_published_letter_cannot_be_changed(world, as_, effects, c_approved, c_published):
    from core.append_only import AppendOnlyError
    from governance.models_letter import LetterState, PublishedLetter

    effects.mark()
    with pytest.raises(AppendOnlyError):
        PublishedLetter.objects.filter(pk=c_published.pk).update(title="Changed")
    response = as_("president").post(
        _c_letter_url(c_approved, "save"), {"title": "Changed", "body": "Changed"}
    )
    assert response.status_code == 200 and "published" in response.content.decode()
    [again] = _c_rows(PublishedLetter, pk=c_published.pk)
    assert again.title == c_published.title
    c_approved.refresh_from_db()
    assert c_approved.state == LetterState.PUBLISHED and c_approved.title != "Changed"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("board.annual_letter_flow", persona="treasurer")
def test_c_a_fact_naming_an_owner_is_refused_and_the_facts_stay_as_they_were(world, as_, effects):

    from governance import presidents_letter as service

    letter = service.start(_c_fy(), actor=world.user("president"))  # set-up: in its facts step
    before = json.dumps(letter.facts, sort_keys=True)
    effects.mark()
    response = as_("treasurer").post(
        _c_letter_url(letter, "facts"), {"v-homes": f"thanks {_c_name(world, 'sole_owner')}"}
    )
    assert response.status_code == 200
    assert "a person&#x27;s name" in response.content.decode() or "a person's name" in (
        response.content.decode()
    )
    letter.refresh_from_db()
    assert json.dumps(letter.facts, sort_keys=True) == before
    assert effects.audit("letter.facts_edited") == []


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", C_SIGNED_NOT_BOARD)
def test_c_a_login_off_the_board_gets_403_on_every_letter_page_and_starts_nothing(
    world, as_, effects, c_for_approval, who
):
    from governance.models_letter import LetterState, PresidentsLetter

    client = as_(who)
    effects.mark()
    for method, url, data in (
        ("get", reverse("presidents_letters"), {}),
        ("post", reverse("presidents_letters"), {"fiscal_year": _c_fy() - 1}),
        ("get", _c_letter_url(c_for_approval), {}),
        ("post", _c_letter_url(c_for_approval, "decide"), {"decision": "approve"}),
        ("get", reverse("presidents_letter_sign", args=[c_for_approval.pk]), {}),
        ("get", reverse("presidents_letter_pdf", args=[c_for_approval.pk]), {}),
    ):
        assert getattr(client, method)(url, data).status_code == 403, (who, url)
    assert [x.pk for x in _c_rows(PresidentsLetter)] == [c_for_approval.pk]
    c_for_approval.refresh_from_db()
    assert c_for_approval.state == LetterState.BOARD_REVIEW
    assert _c_approvals(c_for_approval) == [] and effects.audit("letter.decided") == []


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_session_is_sent_away_from_the_letter(world, client_factory, who):
    from governance.models_letter import PresidentsLetter

    _c_sent_away(
        world, client_factory, who, "post", reverse("presidents_letters"), {"fiscal_year": _c_fy()}
    )
    assert _c_rows(PresidentsLetter) == []


# --- Variant: the Gemini key for the draft ---------------------------------------------------
# The Gemini key is a server credential, not a rule, feature or other variants.py setting:
# it is set here with a local parametrize (core.ai.api_key and settings faked; no network).


class _CFakeGemini:
    """Answers generateContent like Gemini (no network); records what was sent."""

    def __init__(self, text):
        self.text, self.sent = text, []

    def __call__(self, req, timeout=None):
        self.sent.append(json.loads(req.data))
        body = json.dumps({"candidates": [{"content": {"parts": [{"text": self.text}]}}]})
        return _CResponse(body.encode())


class _CResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_C_AI_TEXT = (
    "## The year in review\nA calm year.\n\n## Our finances\nWe spent $9,999.00 on paving.\n\n"
    "## Looking ahead\nMore of the same.\n\n## Thank you\nThanks!"
)


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
@pytest.mark.parametrize("key", ["absent", "present"])
def test_c_the_draft_is_written_from_the_facts_without_the_key_and_by_gemini_on_the_worker_with_it(
    world, as_, effects, settings, background_worker, c_letter, key
):
    settings.GEMINI_API_KEY = "test-key-not-real" if key == "present" else ""  # nosec B105
    fake = _CFakeGemini(_C_AI_TEXT)
    effects.mark()
    with (
        mock.patch("core.ai.urllib.request.urlopen", fake),
        mock.patch("core.ai.api_key", return_value=settings.GEMINI_API_KEY or None),
        background_worker(),
    ):
        response = as_("president").post(
            _c_letter_url(c_letter, "draft"),
            {"tone": "warm", "length_words": "600", "notes": "", "use_ai": "1", "run_key": "c1"},
        )
    assert response.status_code == 302
    c_letter.refresh_from_db()
    [drafted] = effects.audit("letter.drafted")
    assert drafted.actor_id == world.user("president").pk
    if key == "absent":
        assert fake.sent == [] and c_letter.draft_source == "template"
        assert drafted.metadata["source"] == "template"
    else:
        assert len(fake.sent) == 1 and c_letter.draft_source == "ai"
        sent = json.dumps(fake.sent[0])
        for k in P.OWNERS:
            assert world[k].person.display_name not in sent
        assert drafted.metadata["unverified"] == 1  # $9,999.00 is not in the facts
        page = as_("president").get(_c_letter_url(c_letter)).content.decode()
        assert '<mark class="unverified"' in page


# --- Variants: the pre-launch mail hold and the owner's own notice choice ------------------


@pytest.fixture
def c_signers_in(world, as_):
    """The president signs in before a variant moves the server to production."""
    as_("president")


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
@variants.cases("board.annual_letter_flow", group=0)
def test_c_while_the_mail_hold_is_on_only_board_owners_get_the_letter_by_email(
    world, effects, c_signers_in, c_approved, variant, c_published
):
    from comms.models import HeldMessage

    held = variant["mail_hold"] == "held"
    got = {k for k in P.EMAIL_OWNERS if effects.emailed(k)}
    expected = set(P.BOARD) if held else set(P.EMAIL_OWNERS)
    assert got == expected, (str(variant), sorted(got ^ expected))
    held_rows = _c_rows(HeldMessage)
    assert len(held_rows) == (len([k for k in P.EMAIL_OWNERS if k not in P.BOARD]) if held else 0)


@pytest.mark.scenario("board.annual_letter_flow", persona="sole_owner")
@variants.cases("board.annual_letter_flow", group=1, target="sole_owner")
def test_c_the_owners_own_choice_decides_email_or_a_paper_letter(
    world, effects, c_approved, variant, c_published
):
    by_email = variant["delivery"] == "email"
    assert len(effects.emailed("sole_owner")) == (1 if by_email else 0), str(variant)
    assert bool(effects.letters_for("sole_owner")) is (not by_email), str(variant)


# =============================================================================================
# Governing documents in the setup wizard (governing_docs_048.yaml)
# =============================================================================================

_C_QUOTE = "A late fee of $25.00 is charged when an assessment is more than 15 days late"


def _c_declaration():
    from core import pdf

    paras = [
        ("heading", "Declaration of Covenants (FICTIONAL PERSONA)"),
        ("normal", "Article VI, Section 3. " + _C_QUOTE + "."),
    ]
    return SimpleUploadedFile("declaration.pdf", pdf.render(paras), content_type="application/pdf")


def _c_step(key="documents"):
    return reverse("setup_step", args=[key])


def _c_item(**kw):
    return {
        "key": "late_fee.cents",
        "value": "25.00",
        "document": "D1",
        "section": "Art. VI, Sec. 3",
        "page": 1,
        "quote": _C_QUOTE,
        "confidence": 92,
        **kw,
    }


@pytest.fixture
def c_declaration(world):
    """Set-up: the Declaration listed by the president (the wizard step's service)."""
    from community import docread

    return docread.upload("declaration", _c_declaration(), actor=world.user("president"))


def _c_run_reading(reading, items):
    """The worker's job (community.tasks.read_governing_documents), with
    Gemini's answer faked: nothing leaves the machine."""
    from community import docread

    with (
        mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
        mock.patch("core.ai.read_governing_documents", return_value=items),
    ):
        docread.run_reading(reading.pk)


@pytest.fixture
def c_proposal(world, c_declaration):
    """Set-up: a reading requested and run; one proposal for the late fee."""
    from community import docread
    from community.models import RuleProposal

    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        reading = docread.request_reading(actor=world.user("president"))
    _c_run_reading(reading, [_c_item()])
    [proposal] = _c_rows(RuleProposal, reading=reading)
    return proposal


def _c_rule(key="late_fee.cents"):
    from community.models import GoverningRule

    rows = _c_rows(GoverningRule, key=key)
    return rows[-1] if rows else None


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_lists_the_declaration_for_every_owner(world, as_, effects, who):
    from community import docread
    from documents.models import Category, Document, Visibility

    effects.mark()
    response = as_(who).post(
        _c_step(),
        {"docs_action": "upload", "kind": "declaration", "title": "", "file": _c_declaration()},
    )
    assert response.status_code == 302
    document = docread.sources().single["declaration"]
    assert (document.title, document.category) == ("Declaration", Category.GOVERNING)
    assert document.visibility == Visibility.OWNERS
    assert document.folder.name == "Governing documents"
    [added] = effects.audit("setup.governing_document_added")
    assert added.actor_id == world.user(who).pk and added.metadata == {"kind": "declaration"}
    from core.scoping import system_access

    with system_access("persona owner documents"):
        assert Document.objects.for_user(world.user("sole_owner")).filter(pk=document.pk).exists()


@pytest.mark.scenario("setup.governing_docs", persona="secretary")
def test_c_the_same_kind_listed_again_is_a_new_version_of_the_same_document(
    world, as_, c_declaration
):
    from community import docread
    from documents.models import Category, Document

    as_("secretary").post(
        _c_step(), {"docs_action": "upload", "kind": "declaration", "file": _c_declaration()}
    )
    document = docread.sources().single["declaration"]
    assert document.pk == c_declaration.pk and document.versions.count() == 2
    assert len(_c_rows(Document, category=Category.GOVERNING)) == 1
    assert "version 2" in as_("secretary").get(_c_step()).content.decode()


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", C_SIGNED_NOT_BOARD)
def test_c_a_login_off_the_board_gets_403_on_the_step_and_nothing_is_listed_read_or_decided(
    world, as_, effects, c_proposal, who
):
    from community.models import DocumentReading, GoverningSource, RuleProposalDecision

    client = as_(who)
    readings = len(_c_rows(DocumentReading))
    effects.mark()
    assert client.get(_c_step()).status_code == 403
    for url, data in (
        (_c_step(), {"docs_action": "upload", "kind": "bylaws", "file": _c_declaration()}),
        (_c_step(), {"docs_action": "read"}),
        (
            _c_step("late_fees"),
            {
                "proposal_action": f"confirm:{c_proposal.pk}",
                f"proposal-{c_proposal.pk}-value": "25.00",
            },
        ),
        (_c_step("late_fees"), {"proposal_action": f"reject:{c_proposal.pk}"}),
    ):
        with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
            assert client.post(url, data).status_code == 403, (who, data)
    assert _c_rows(GoverningSource, kind="bylaws") == []
    assert len(_c_rows(DocumentReading)) == readings
    assert _c_rows(RuleProposalDecision, proposal=c_proposal) == []
    assert _c_rule() is None
    assert [e for e in effects.audit() if e.action.startswith("setup.")] == []


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", C_SENT_AWAY)
def test_c_a_visitor_without_a_session_is_sent_away_from_the_documents_step(
    world, client_factory, who
):
    from community.models import GoverningSource

    _c_sent_away(
        world, client_factory, who, "post", _c_step(),
        {"docs_action": "upload", "kind": "declaration", "file": _c_declaration()},
    )  # fmt: skip
    assert _c_rows(GoverningSource) == []


@pytest.mark.scenario("setup.governing_docs", persona="president")
# The Gemini key is a server credential, not a variants.py setting: a local parametrize.
@pytest.mark.parametrize("key", ["absent", "present"])
def test_c_reading_needs_the_gemini_key_and_with_it_is_queued_for_the_worker(
    world, as_, effects, c_declaration, key
):
    from community.models import DocumentReading

    api_key = "TESTONLY-gemini" if key == "present" else None
    effects.mark()
    with (
        mock.patch("core.ai.api_key", return_value=api_key),
        mock.patch("community.tasks.read_governing_documents.defer") as defer,
    ):
        page = as_("president").get(_c_step()).content.decode()
        response = as_("president").post(_c_step(), {"docs_action": "read"})
        effects.flush()
    if key == "absent":
        assert 'data-testid="setup-documents-no-key"' in page
        assert "needs the Gemini key" in page
        assert _c_rows(DocumentReading) == [] and not defer.called
        assert effects.audit("setup.document_reading_requested") == []
    else:
        assert "Read the documents and propose settings" in page
        assert response.status_code == 302
        [reading] = _c_rows(DocumentReading)
        assert reading.state == DocumentReading.State.QUEUED
        assert reading.requested_by_id == world.user("president").pk
        defer.assert_called_once_with(reading_id=reading.pk)
        [requested] = effects.audit("setup.document_reading_requested")
        assert requested.metadata == {"documents": 1}
    assert "Google Gemini" in page


@pytest.mark.scenario("setup.governing_docs", persona="president")
def test_c_the_reading_keeps_only_known_rules_and_checks_each_quote_against_the_document(
    world, effects, c_declaration
):
    from community import docread
    from community.models import DocumentReading, RuleProposal

    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        reading = docread.request_reading(actor=world.user("president"))
    effects.mark()
    _c_run_reading(
        reading,
        [
            _c_item(),
            _c_item(key="no.such.rule"),
            _c_item(key="arc.decision_days", value="45", quote="Not in the document at all"),
        ],
    )
    reading.refresh_from_db()
    assert reading.state == DocumentReading.State.DONE
    proposals = {p.key: p for p in _c_rows(RuleProposal, reading=reading)}
    assert "no.such.rule" not in proposals and reading.dropped >= 1
    late = proposals["late_fee.cents"]
    assert (late.value, late.quote_check) == ("2500", RuleProposal.QuoteCheck.FOUND)
    if "arc.decision_days" in proposals:
        assert proposals["arc.decision_days"].quote_check == RuleProposal.QuoteCheck.NOT_FOUND
    [done] = effects.audit("setup.document_reading_done")
    assert done.metadata["outcome"] == "done"
    assert _C_QUOTE not in json.dumps(done.metadata)


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", P.BOARD)
def test_c_a_board_member_confirms_the_proposal_and_the_rule_is_saved_with_its_citation(
    world, as_, effects, c_proposal, who
):
    from community import docread
    from community.models import RuleProposalDecision

    page = as_(who).get(_c_step("late_fees")).content.decode()
    assert 'data-proposal-key="late_fee.cents"' in page and "From the governing documents" in page
    effects.mark()
    response = as_(who).post(
        _c_step("late_fees"),
        {
            "proposal_action": f"confirm:{c_proposal.pk}",
            f"proposal-{c_proposal.pk}-value": "25.00",
            f"proposal-{c_proposal.pk}-citation": c_proposal.citation,
        },
    )
    assert response.status_code == 302 and response["Location"].endswith("#rule-late_fee.cents")
    rule = _c_rule()
    assert (rule.value, rule.citation) == ("2500", c_proposal.citation)
    assert rule.updated_by_id == world.user(who).pk
    [decision] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    assert (decision.action, decision.by_id) == ("confirmed", world.user(who).pk)
    [confirmed] = effects.audit("setup.rule_proposal_confirmed")
    assert confirmed.actor_id == world.user(who).pk
    assert confirmed.metadata["key"] == "late_fee.cents" and confirmed.metadata["edited"] is False
    assert _C_QUOTE not in json.dumps([e.metadata for e in effects.audit()])
    with pytest.raises(docread.DocReadError, match="already"):
        docread.confirm(c_proposal, actor=world.user("president"))  # once only (service)


@pytest.mark.scenario("setup.governing_docs", persona="director")
def test_c_a_board_member_edits_the_value_then_confirms_and_the_edit_is_recorded(
    world, as_, effects, c_proposal
):
    from community.models import RuleProposalDecision

    effects.mark()
    as_("director").post(
        _c_step("late_fees"),
        {
            "proposal_action": f"confirm:{c_proposal.pk}",
            f"proposal-{c_proposal.pk}-value": "30.00",
            f"proposal-{c_proposal.pk}-citation": "Declaration §6.3 as amended",
        },
    )
    rule = _c_rule()
    assert (rule.value, rule.citation) == ("3000", "Declaration §6.3 as amended")
    [decision] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    assert (decision.action, decision.value) == ("edited", "3000")
    assert effects.audit("setup.rule_proposal_confirmed")[0].metadata["edited"] is True


@pytest.mark.scenario("setup.governing_docs", persona="treasurer")
def test_c_a_bad_value_shows_the_error_beside_the_proposal_and_saves_nothing(
    world, as_, effects, c_proposal
):
    from community.models import RuleProposalDecision

    effects.mark()
    response = as_("treasurer").post(
        _c_step("late_fees"),
        {
            "proposal_action": f"confirm:{c_proposal.pk}",
            f"proposal-{c_proposal.pk}-value": "twelve",
        },
    )
    assert response.status_code == 200
    assert "Enter the amount in dollars" in response.content.decode()
    assert _c_rule() is None
    assert _c_rows(RuleProposalDecision, proposal=c_proposal) == []
    assert effects.audit("setup.rule_proposal_confirmed") == []


@pytest.mark.scenario("setup.governing_docs", persona="treasurer")
def test_c_a_board_member_rejects_the_proposal_and_no_rule_changes(world, as_, effects, c_proposal):
    from community.models import RuleProposalDecision

    effects.mark()
    as_("treasurer").post(_c_step("late_fees"), {"proposal_action": f"reject:{c_proposal.pk}"})
    [decision] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    assert (decision.action, decision.by_id) == ("rejected", world.user("treasurer").pk)
    assert _c_rule() is None
    [rejected] = effects.audit("setup.rule_proposal_rejected")
    assert rejected.metadata == {"key": "late_fee.cents"}


@pytest.fixture
def c_dual_rule(world):
    """Set-up: the board's two-approval threshold for invoices at $2,000 (the
    community settings service), before any setup-mode variant applies."""
    from community import services

    services.set_rule(
        key="invoice.dual_approval_cents",
        value="200000",
        citation="Board resolution (persona)",
        actor=world.user("president"),
    )


@pytest.mark.scenario("setup.governing_docs", persona="president")
@variants.cases("setup.governing_docs")
def test_c_a_proposal_that_loosens_a_control_is_saved_alone_only_in_setup_mode(
    world, as_, effects, c_dual_rule, c_declaration, variant
):
    from community import docread
    from community.models import RuleProposal, RuleProposalDecision

    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        reading = docread.request_reading(actor=world.user("president"))  # set-up
    _c_run_reading(
        reading, [_c_item(key="invoice.dual_approval_cents", value="9000.00", confidence=95)]
    )
    [proposal] = _c_rows(RuleProposal, reading=reading)
    effects.mark()
    response = as_("president").post(
        _c_step("books"),
        {
            "proposal_action": f"confirm:{proposal.pk}",
            f"proposal-{proposal.pk}-value": "9000.00",
            f"proposal-{proposal.pk}-citation": proposal.citation,
        },
    )
    decisions = _c_rows(RuleProposalDecision, proposal=proposal)
    if variant["setup_mode"] == "on":  # D112: the president's fresh check stands in
        assert response.status_code == 302
        assert _c_rule("invoice.dual_approval_cents").value == "900000"
        assert [d.action for d in decisions] == ["confirmed"]
        assert effects.audit("setup_mode.approved_alone")
    else:  # a loosening waits for a second board member in Community settings
        assert response.status_code == 200
        assert "loosens a control" in response.content.decode()
        assert _c_rule("invoice.dual_approval_cents").value == "200000"
        assert decisions == []
        assert effects.audit("setup.rule_proposal_confirmed") == []


@pytest.mark.scenario("setup.governing_docs", persona="president")
def test_c_proposals_and_decisions_cannot_be_changed_or_deleted(world, as_, effects, c_proposal):
    from community.models import RuleProposal, RuleProposalDecision
    from core.append_only import AppendOnlyError

    as_("president").post(_c_step("late_fees"), {"proposal_action": f"reject:{c_proposal.pk}"})
    [decision] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    effects.mark()
    with pytest.raises(AppendOnlyError):
        RuleProposal.objects.filter(pk=c_proposal.pk).update(value="1")
    with pytest.raises(AppendOnlyError):
        RuleProposalDecision.objects.filter(pk=decision.pk).update(action="confirmed")
    with pytest.raises(AppendOnlyError):
        decision.delete()
    [again] = _c_rows(RuleProposalDecision, proposal=c_proposal)
    assert again.action == "rejected"
    [proposal] = _c_rows(RuleProposal, pk=c_proposal.pk)
    assert proposal.value == c_proposal.value
    assert effects.nothing_changed(), effects.changes()
