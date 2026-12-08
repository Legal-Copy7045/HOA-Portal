"""Area scenarios (B084, governance part C): electronic signatures (D121), the
capacity each signature was given in (D142: e-signatures, written consents,
payment-plan agreements), the President's letter (D128) and the governing
documents read into the setup wizard (D103), walked as every persona they
matter to: who may act succeeds with the records, emails, PDFs and audit rows
asserted; everyone else is refused; nobody signs for someone else."""

import hashlib
import io
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db


def _c_refused(response) -> bool:
    return response.status_code in (403, 404)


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


# --- Electronic signatures (esign.yaml) ------------------------------------------------------


@pytest.fixture
def c_esign(world):
    from core import features
    from core.policy import SYSTEM

    features.set_feature("esign", True, actor=SYSTEM)


@pytest.fixture
def c_library_doc(world, c_esign):
    from documents import services as documents

    return documents.create_document(
        title="Code of conduct (persona)",
        category="policies",
        visibility="board",
        file=_c_pdf(),
        actor=world.user("president"),
    )


def _c_send(world, sender, signers, doc, **kw):
    from documents import esign

    return esign.send(
        actor=world.user(sender),
        title=kw.pop("title", "Code of conduct 2027 (persona)"),
        kind=kw.pop("kind", "conduct"),
        lines=kw.pop("lines", None) or [("person", world[k].person.pk) for k in signers],
        document=doc,
        **kw,
    )


def _c_slot(envelope, user):
    from core.scoping import system_access
    from documents.models import SignerSlot

    with system_access("persona slot"):
        return SignerSlot.objects.get(envelope=envelope, user=user, replaced_by__isnull=True)


def _c_sign(client, world, key, envelope):
    slot = _c_slot(envelope, world.user(key))
    return client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": _c_name(world, key),
            "fingerprint": envelope.original_sha256,
        },
    )


def _c_signed_bytes(envelope) -> bytes:
    from core.scoping import system_access
    from documents.models import SignedDocument

    with system_access("persona signed"):
        signed = SignedDocument.objects.get(envelope=envelope)
        with signed.version.file.open("rb") as fh:
            return fh.read()


def _c_events(envelope, kind):
    from core.scoping import system_access
    from documents.models import SignatureEvent

    with system_access("persona events"):
        return list(SignatureEvent.objects.filter(envelope=envelope, kind=kind))


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_sends_and_the_signers_sign_into_a_certified_pdf(
    world, as_, effects, c_library_doc, who
):
    from documents import esign, esign_pdf
    from documents.models import EventKind

    signers = [k for k in P.BOARD if k != who][:2]
    envelope = _c_send(world, who, signers, c_library_doc)
    assert effects.audit("esign.sent")[-1].actor_id == world.user(who).pk
    for key in signers:
        told = effects.emailed(key)
        assert told and told[-1].subject.startswith("[Board] "), key
        slot = _c_slot(envelope, world.user(key))
        assert reverse("signature_sign", args=[slot.pk]) in told[-1].body
    assert not effects.emailed(who)
    for key in reversed(signers):  # any order
        assert _c_sign(as_(key), world, key, envelope).status_code == 302
    assert esign.state(envelope).status == esign.COMPLETED
    signed = _c_events(envelope, EventKind.SIGNED)
    assert {e.typed_name for e in signed} == {_c_name(world, k) for k in signers}
    assert {e.method for e in signed} == {"authenticator"}  # the sign-in's fresh app code
    data = _c_signed_bytes(envelope)
    texts = _c_texts(data)
    for n, text in enumerate(texts, start=1):
        assert esign_pdf.footer_text(envelope.ref, n, len(texts), envelope.original_sha256) in text
    certificate = _c_flat(" ".join(texts[2:]))
    assert "Certificate of completion" in certificate and envelope.original_sha256 in certificate
    for key in signers:
        assert _c_flat(_c_name(world, key)) in certificate
    assert effects.audit("esign.completed")


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize(
    "who",
    [
        "manager",
        "auditor",
        "sysadmin",
        "arc_reviewer",
        "committee_chair",
        "sole_owner",
        "tenant",
        "former_owner",
    ],
)
def test_nobody_but_the_board_sends_or_opens_the_signature_pages(world, as_, c_library_doc, who):
    from documents import esign

    with pytest.raises((PermissionDenied, esign.EsignError)):
        _c_send(world, who, ["treasurer"], c_library_doc)
    envelope = _c_send(world, "president", ["treasurer"], c_library_doc)
    client = as_(who)
    for url in (
        reverse("signatures"),
        reverse("signature_new"),
        reverse("signature_detail", args=[envelope.pk]),
        reverse("signature_original", args=[envelope.pk]),
    ):
        assert _c_refused(client.get(url)), f"{who}: {url}"
    response = client.post(
        reverse("signature_action", args=[envelope.pk]), {"action": "cancel", "reason": "x"}
    )
    assert _c_refused(response)
    assert esign.state(envelope).status == esign.OPEN


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", ["president", "secretary", "director", "manager", "sole_owner"])
def test_nobody_signs_for_someone_else_the_sender_included(world, as_, c_library_doc, who):
    from documents import esign
    from documents.models import EventKind

    envelope = _c_send(world, "president", ["treasurer"], c_library_doc)
    slot = _c_slot(envelope, world.user("treasurer"))
    client = as_(who)
    assert client.get(reverse("signature_sign", args=[slot.pk])).status_code == 404
    response = client.post(
        reverse("signature_sign", args=[slot.pk]),
        {
            "action": "sign",
            "consent": "on",
            "typed_name": _c_name(world, "treasurer"),
            "fingerprint": envelope.original_sha256,
        },
    )
    assert response.status_code == 404
    with pytest.raises(PermissionDenied):
        esign.sign(
            slot,
            actor=world.user(who),
            typed_name=_c_name(world, "treasurer"),
            consent=True,
            factor="totp",
            fingerprint=envelope.original_sha256,
        )
    assert _c_events(envelope, EventKind.SIGNED) == []


@pytest.mark.scenario("esign.envelope", persona="treasurer")
def test_the_signer_must_type_their_name_consent_and_match_the_fingerprint(world, c_library_doc):
    from documents import esign

    envelope = _c_send(world, "president", ["treasurer"], c_library_doc)
    slot = _c_slot(envelope, world.user("treasurer"))
    good = {
        "actor": world.user("treasurer"),
        "typed_name": _c_name(world, "treasurer"),
        "consent": True,
        "factor": "totp",
        "fingerprint": envelope.original_sha256,
    }
    with pytest.raises(esign.EsignError, match="full name"):
        esign.sign(slot, **{**good, "typed_name": _c_name(world, "president")})
    with pytest.raises(esign.EsignError):
        esign.sign(slot, **{**good, "consent": False})
    with pytest.raises(esign.EsignError, match="changed"):
        esign.sign(slot, **{**good, "fingerprint": "0" * 64})
    esign.sign(slot, **good)
    with pytest.raises(esign.EsignError):
        esign.sign(slot, **good)  # once only


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", ["committee_chair", "committee_member"])
def test_committee_members_sign_only_their_own_slot(world, as_, c_library_doc, who):
    from documents import esign
    from documents.models import EventKind

    committee = world.committees["landscaping"]
    envelope = _c_send(
        world,
        "president",
        [],
        c_library_doc,
        title="Committee charter (persona)",
        kind="policy",
        lines=[("committee", committee.pk)],
    )
    other = "committee_member" if who == "committee_chair" else "committee_chair"
    assert _c_refused(as_(who).get(reverse("signature_detail", args=[envelope.pk])))
    assert (
        as_("other_committee")
        .get(reverse("signature_sign", args=[_c_slot(envelope, world.user(who)).pk]))
        .status_code
        == 404
    )
    assert _c_sign(as_(who), world, who, envelope).status_code == 302
    event = _c_events(envelope, EventKind.SIGNED)[-1]
    assert event.signing_as == f"Member, {committee.name}"
    assert esign.state(envelope).status == esign.OPEN  # the other member has not signed
    assert _c_sign(as_(other), world, other, envelope).status_code == 302
    assert esign.state(envelope).status == esign.COMPLETED


@pytest.mark.scenario("esign.envelope", persona="secretary")
def test_a_decline_tells_the_sender_and_a_replacement_signs_prior_signatures_stay(
    world, as_, effects, c_library_doc
):
    from core.append_only import AppendOnlyError
    from core.my_items import items_for
    from documents import esign
    from documents.models import EventKind, SignatureEvent

    envelope = _c_send(world, "president", ["treasurer", "secretary"], c_library_doc)
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    effects.mark()
    slot = _c_slot(envelope, world.user("secretary"))
    esign.decline(slot, actor=world.user("secretary"), reason="I was not at that meeting")
    assert esign.state(envelope).status == esign.DECLINED
    assert effects.emailed("president"), "the sender was not told of the decline"
    assert any(i.title.startswith("Declined:") for i in items_for(world.user("president")))
    with pytest.raises(PermissionDenied):
        esign.replace_signer(
            slot, actor=world.user("sole_owner"), person=world["director"].person, reason="x"
        )
    esign.replace_signer(
        slot, actor=world.user("president"), person=world["director"].person, reason="Persona"
    )
    _c_sign(as_("director"), world, "director", envelope)
    assert esign.state(envelope).status == esign.COMPLETED
    text = " ".join(_c_texts(_c_signed_bytes(envelope)))
    assert "declined: I was not at that meeting" in text and "was replaced by" in text
    # Signature records are append-only.
    event = _c_events(envelope, EventKind.SIGNED)[0]
    with pytest.raises(AppendOnlyError):
        SignatureEvent.objects.filter(pk=event.pk).update(typed_name="Changed")
    with pytest.raises(AppendOnlyError):
        event.delete()


@pytest.mark.scenario("esign.envelope", persona="president")
def test_cancel_and_remind_by_the_board(world, as_, effects, c_library_doc):
    from documents import esign
    from documents.models import EventKind

    envelope = _c_send(world, "president", ["treasurer"], c_library_doc)
    effects.mark()
    assert esign.remind(envelope, actor=world.user("secretary")) == 1
    assert effects.emailed("treasurer")
    with pytest.raises(esign.EsignError, match="hour"):
        esign.remind(envelope, actor=world.user("president"))
    with pytest.raises(esign.EsignError):
        esign.cancel(envelope, actor=world.user("president"), reason="")
    esign.cancel(envelope, actor=world.user("president"), reason="Wrong document")
    assert esign.state(envelope).status == esign.CANCELLED
    assert any("canceled" in m.subject for m in effects.emailed("treasurer"))
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    assert _c_events(envelope, EventKind.SIGNED) == []


@pytest.mark.scenario("esign.envelope")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "manager", "auditor", "treasurer"])
def test_every_signed_in_role_verifies_a_copy_only_signers_see_names(
    world, as_, c_library_doc, who
):
    envelope = _c_send(world, "president", ["treasurer"], c_library_doc)
    _c_sign(as_("treasurer"), world, "treasurer", envelope)
    data = _c_signed_bytes(envelope)
    client = as_(who)
    page = client.post(
        reverse("signature_verify"),
        {"copy": SimpleUploadedFile("copy.pdf", data, content_type="application/pdf")},
    ).content.decode()
    assert 'data-testid="verify-genuine"' in page and envelope.ref in page
    page = client.get(reverse("signature_verify"), {"ref": envelope.ref}).content.decode()
    if who in P.BOARD:
        assert 'data-testid="verify-signers"' in page
    else:
        assert "verify-signers" not in page


@pytest.mark.scenario("esign.envelope", persona="president")
def test_the_feature_switch_hides_every_signature_page(world, as_, c_esign):
    from core import features
    from core.policy import SYSTEM

    features.set_feature("esign", False, actor=SYSTEM)
    client = as_("president")
    assert client.get(reverse("signatures")).status_code == 404
    assert client.get(reverse("signature_verify")).status_code == 404


# --- Signing capacity (signing_capacity_142.yaml): e-signatures, consents, plans -------------


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize(
    ("who", "label"),
    [
        ("president", "President"),
        ("treasurer", "Treasurer"),
        ("secretary", "Secretary"),
        ("director", "Director"),
    ],
)
def test_each_board_member_signs_as_their_office_or_director(world, as_, c_library_doc, who, label):
    from core.capacity import association_name
    from documents.models import EventKind

    expected = f"{label}, {association_name()}"
    sender = "secretary" if who != "secretary" else "president"
    envelope = _c_send(world, sender, [who], c_library_doc)
    slot = _c_slot(envelope, world.user(who))
    page = as_(who).get(reverse("signature_sign", args=[slot.pk])).content.decode()
    assert f"You are signing as: <strong>{expected}</strong>" in page
    _c_sign(as_(who), world, who, envelope)
    event = _c_events(envelope, EventKind.SIGNED)[0]
    assert event.signing_as == expected
    certificate = _c_flat(" ".join(_c_texts(_c_signed_bytes(envelope))[2:]))
    assert f"Signing as: {expected}" in certificate


@pytest.mark.scenario("esign.signing_capacity", persona="president")
def test_written_consent_signatures_keep_each_office(world, as_):
    from core.capacity import association_name
    from core.scoping import system_access
    from governance import elections
    from governance.models import ConsentSignature

    assoc = association_name()
    consent = elections.propose_consent(
        title="Buy road salt (persona)", text="Buy 2 tons.", actor=world.user("president")
    )
    for key in ("president", "director"):
        elections.sign_consent(consent, approve=True, actor=world.user(key))
    with system_access("persona consent"):
        rows = {s.person_id: s for s in ConsentSignature.objects.filter(consent=consent)}
    assert rows[world["president"].person.pk].signing_as == f"President, {assoc}"
    assert rows[world["director"].person.pk].signing_as == f"Director, {assoc}"
    page = as_("secretary").get(reverse("consent_detail", args=[consent.pk])).content.decode()
    assert f"President, {assoc}" in page and f"Director, {assoc}" in page
    for outsider in ("sole_owner", "manager"):
        with pytest.raises(PermissionDenied):
            elections.sign_consent(consent, approve=True, actor=world.user(outsider))
    assert _c_refused(as_("sole_owner").get(reverse("consent_detail", args=[consent.pk])))


@pytest.fixture
def c_plan(world):
    import datetime

    from django.utils import timezone

    from core.scoping import system_access
    from ledger import payment_plans
    from ledger.models import CollectionCase

    with system_access("persona case"):
        case = CollectionCase.objects.filter(lot=world["arrears_owner"].lot).latest("pk")
    _charges, total, _account = payment_plans.covered_charges(case)
    first = timezone.localdate() + datetime.timedelta(days=5)
    plan = payment_plans.prepare(case, installments=[(first, total)], actor=world.user("manager"))
    payment_plans.approve(plan, actor=world.user("president"))
    return plan


@pytest.mark.scenario("esign.signing_capacity", persona="arrears_owner")
def test_an_owner_agrees_to_a_payment_plan_as_owner_of_their_home(world, as_, effects, c_plan):
    from core.scoping import system_access
    from ledger import payment_plans

    lot = world["arrears_owner"].lot
    client = as_("arrears_owner")
    assert client.post(reverse("payment_plan_acknowledge", args=[c_plan.pk])).status_code in (
        200,
        302,
    )
    event = payment_plans.overview(c_plan)["acknowledged"]
    with system_access("persona lot"):
        label = lot.label
    assert event.signing_kind == "owner" and event.signing_as == f"Owner of {label}"
    page = client.get(reverse("my_account")).content.decode()
    assert f'as <span data-testid="signed-as">Owner of {label}</span>' in page
    audit = effects.audit("payment_plan.acknowledged")
    assert audit and label not in str(audit[-1].metadata)


@pytest.mark.scenario("esign.signing_capacity")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "manager", "treasurer"])
def test_nobody_else_agrees_to_an_owners_payment_plan(world, c_plan, who):
    from ledger import payment_plans

    with pytest.raises((payment_plans.PaymentPlanError, PermissionDenied)):
        payment_plans.acknowledge(c_plan, actor=world.user(who))
    assert payment_plans.overview(c_plan)["acknowledged"] is None


# --- Annual Board Letter, was President's letter (presidents_letter.yaml): the workflow ----------------------------------------------


def _c_fy():
    from governance import letter_facts

    return letter_facts.year_choices()[0]


def _c_approved_letter(world, approver="treasurer"):
    from governance import presidents_letter as service
    from governance.models_letter import LetterState

    letter = service.start(_c_fy(), actor=world.user("president"))
    service.approve_facts(letter, actor=world.user("president"))
    service.draft(
        letter, tone="warm", length_words=600, notes="", use_ai=False, actor=world.user("president")
    )
    service.send_for_approval(letter, actor=world.user("president"))
    with pytest.raises(service.LetterError, match="Another board member"):
        service.decide(letter, decision="approve", actor=world.user("president"))
    service.decide(letter, decision="approve", actor=world.user(approver))
    letter.refresh_from_db()
    assert letter.state == LetterState.APPROVED
    return letter


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director"])
def test_another_board_member_approves_the_presidents_letter(world, who):
    from core.my_items import items_for

    letter = _c_approved_letter(world, approver=who)
    titles = [i.title for i in items_for(world.user("president"))]
    assert any(t.startswith("Sign") and str(letter.fiscal_year) in t for t in titles), titles


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_the_president_signs_and_the_letter_reaches_every_owner(world, as_, effects):
    from comms.models import Mailing
    from core.scoping import system_access
    from documents.models import Document, Visibility
    from governance import presidents_letter as service
    from governance.models_letter import LetterState, PublishedLetter

    letter = _c_approved_letter(world)
    url = reverse("presidents_letter_sign", args=[letter.pk])
    assert as_("treasurer").get(url).status_code == 404  # only the signer signs
    assert as_("president").post(url).status_code == 302
    letter.refresh_from_db()
    assert letter.state == LetterState.PUBLISHED
    with system_access("persona letter"):
        published = PublishedLetter.objects.get(letter=letter)
        doc = published.document
        data = b"".join(published.version.file.open("rb").chunks())
        mailing = Mailing.objects.get(pk=published.mailing_id)
    assert service.verify(published)
    assert doc.visibility == Visibility.OWNERS and doc.folder.name == "Annual letters"
    assert data.startswith(b"%PDF") and hashlib.sha256(data).hexdigest() == published.pdf_sha256
    assert "President" in " ".join(_c_texts(data))
    assert "on behalf of the Board" in published.signature
    assert _c_name(world, "president") in published.signature
    # Paper for the owners on paper notices; their letters name them.
    assert mailing.subject == published.title and mailing.letters_count >= 1
    assert effects.letters_for("paper_owner")
    assert not effects.letters_for("sole_owner")
    # Email once to owners who take notices by email: multipart, the signature in it.
    effects.mark()
    result = service.send_emails(published.pk)
    assert result["emailed"] >= 1
    told = effects.emailed("sole_owner")
    assert len(told) == 1 and published.signature in told[0].body
    html, mime = told[0].alternatives[0]
    assert mime == "text/html" and "<script" not in html
    assert not effects.emailed("paper_owner") and not effects.emailed("manager")
    assert service.send_emails(published.pk)["skipped"] is True
    # Owners see it on their dashboard and in Documents.
    page = as_("sole_owner").get(reverse("home")).content.decode()
    assert 'data-testid="dash-letter"' in page
    with system_access("persona doc"):
        assert Document.objects.for_user(world.user("sole_owner")).filter(pk=doc.pk).exists()


@pytest.mark.scenario("board.annual_letter_flow", persona="secretary")
def test_a_published_letter_is_append_only_and_changes_after_approval_need_a_new_one(world, as_):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from governance import presidents_letter as service
    from governance.models_letter import LetterState, PublishedLetter

    letter = _c_approved_letter(world)
    service.save_text(
        letter, title=letter.title, body=letter.body + "\n\nP.S.", actor=world.user("secretary")
    )
    letter.refresh_from_db()
    assert letter.state == LetterState.DRAFTING and service.current_approval(letter) is None
    service.send_for_approval(letter, actor=world.user("president"))
    service.decide(letter, decision="approve", actor=world.user("secretary"))
    as_("president").post(reverse("presidents_letter_sign", args=[letter.pk]))
    with system_access("persona letter"):
        published = PublishedLetter.objects.get(letter=letter)
    with pytest.raises(AppendOnlyError):
        PublishedLetter.objects.filter(pk=published.pk).update(title="x")
    letter.refresh_from_db()
    assert letter.state == LetterState.PUBLISHED
    with pytest.raises(service.LetterError, match="published"):
        service.save_text(letter, title="x", body="y", actor=world.user("president"))


@pytest.mark.scenario("board.annual_letter_flow")
@pytest.mark.parametrize(
    "who", ["manager", "auditor", "sysadmin", "arc_reviewer", "sole_owner", "tenant"]
)
def test_nobody_but_the_board_opens_or_writes_the_presidents_letter(world, as_, who):
    from governance import presidents_letter as service

    letter = service.start(_c_fy(), actor=world.user("president"))
    with pytest.raises(PermissionDenied):
        service.start(_c_fy(), actor=world.user(who))
    with pytest.raises(PermissionDenied):
        service.decide(letter, decision="approve", actor=world.user(who))
    client = as_(who)
    for method, url in (
        ("get", reverse("presidents_letters")),
        ("get", reverse("presidents_letter", args=[letter.pk])),
        ("post", reverse("presidents_letter_action", args=[letter.pk, "draft"])),
        ("get", reverse("presidents_letter_sign", args=[letter.pk])),
        ("get", reverse("presidents_letter_pdf", args=[letter.pk])),
    ):
        assert _c_refused(getattr(client, method)(url)), f"{who}: {url}"


@pytest.mark.scenario("board.annual_letter_flow", persona="president")
def test_facts_naming_an_owner_are_refused_and_audit_carries_no_names(world, effects):
    import json

    from governance import presidents_letter as service

    letter = service.start(_c_fy(), actor=world.user("president"))
    with pytest.raises(service.LetterError, match="a person's name"):
        service.save_facts(
            letter,
            values={"homes": f"thanks {_c_name(world, 'sole_owner')}"},
            actor=world.user("president"),
        )
    with pytest.raises(service.LetterError, match="an email address"):
        service.save_facts(
            letter, values={"homes": "ask x@example.com"}, actor=world.user("president")
        )
    blob = json.dumps([e.metadata for e in effects.audit() if e.action.startswith("letter.")])
    assert "@" not in blob and "Persona Lane" not in blob


# --- Governing documents in the setup wizard (governing_docs_048.yaml) ------------------------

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


def _c_read(world, items):
    from community import docread

    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        reading = docread.request_reading(actor=world.user("president"))
        with mock.patch("core.ai.read_governing_documents", return_value=items):
            docread.run_reading(reading.pk)
    reading.refresh_from_db()
    return reading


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


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_lists_the_declaration_for_owners(world, as_, effects, who):
    from community import docread
    from core.scoping import system_access
    from documents.models import Category, Document, Visibility

    response = as_(who).post(
        _c_step(),
        {"docs_action": "upload", "kind": "declaration", "title": "", "file": _c_declaration()},
    )
    assert response.status_code == 302
    document = docread.sources().single["declaration"]
    assert document.category == Category.GOVERNING
    assert document.visibility == Visibility.OWNERS
    assert document.folder.name == "Governing documents"
    event = effects.audit("setup.governing_document_added")[-1]
    assert event.actor_id == world.user(who).pk and event.metadata == {"kind": "declaration"}
    with system_access("persona docs"):
        assert Document.objects.for_user(world.user("sole_owner")).filter(pk=document.pk).exists()
    page = as_(who).get(_c_step()).content.decode()
    assert "Google Gemini" in page


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize(
    "who", ["manager", "auditor", "sysadmin", "arc_reviewer", "sole_owner", "committee_chair"]
)
def test_nobody_but_the_board_lists_reads_or_decides_governing_documents(world, as_, who):
    from community import docread
    from community.models import GoverningSource, RuleProposal, RuleProposalDecision
    from core.scoping import system_access

    docread.upload("declaration", _c_declaration(), actor=world.user("president"))
    reading = _c_read(world, [_c_item()])
    with system_access("persona proposals"):
        proposal = RuleProposal.objects.get(reading=reading)
    client = as_(who)
    assert client.get(_c_step()).status_code == 403
    response = client.post(
        _c_step(),
        {"docs_action": "upload", "kind": "bylaws", "file": _c_declaration()},
    )
    assert response.status_code == 403
    assert client.post(_c_step(), {"docs_action": "read"}).status_code == 403
    response = client.post(_c_step("late_fees"), {"proposal_action": f"confirm:{proposal.pk}"})
    assert response.status_code == 403
    for call in (
        lambda: docread.upload("bylaws", _c_declaration(), actor=world.user(who)),
        lambda: docread.confirm(proposal, actor=world.user(who)),
        lambda: docread.reject(proposal, actor=world.user(who)),
        lambda: docread.request_reading(actor=world.user(who)),
    ):
        with pytest.raises(PermissionDenied):
            call()
    with system_access("persona sources"):
        assert not GoverningSource.objects.filter(kind="bylaws").exists()
        assert not RuleProposalDecision.objects.filter(proposal=proposal).exists()


@pytest.mark.scenario("setup.governing_docs")
@pytest.mark.parametrize("who", ["secretary", "director"])
def test_a_board_member_confirms_a_proposal_with_its_citation(world, as_, effects, who):
    import json

    from community import docread
    from community.models import GoverningRule, RuleProposal, RuleProposalDecision
    from core.scoping import system_access

    docread.upload("declaration", _c_declaration(), actor=world.user("president"))
    reading = _c_read(world, [_c_item(), _c_item(key="no.such.rule")])
    with system_access("persona proposals"):
        proposals = list(RuleProposal.objects.filter(reading=reading))
    assert [p.key for p in proposals] == ["late_fee.cents"]  # unknown keys dropped
    p = proposals[0]
    page = as_(who).get(_c_step("late_fees")).content.decode()
    assert 'data-proposal-key="late_fee.cents"' in page and "From the governing documents" in page
    response = as_(who).post(
        _c_step("late_fees"),
        {
            "proposal_action": f"confirm:{p.pk}",
            f"proposal-{p.pk}-value": "25.00",
            f"proposal-{p.pk}-citation": p.citation,
        },
    )
    assert response.status_code == 302
    with system_access("persona rule"):
        rule = GoverningRule.objects.get(key="late_fee.cents")
        decision = RuleProposalDecision.objects.get(proposal=p)
    assert (rule.value, rule.citation) == ("2500", p.citation)
    assert decision.action == "confirmed" and decision.by_id == world.user(who).pk
    events = effects.audit("setup.rule_proposal_confirmed")
    assert events and events[-1].actor_id == world.user(who).pk
    assert _C_QUOTE not in json.dumps([e.metadata for e in effects.audit()])
    with pytest.raises(docread.DocReadError, match="already"):
        docread.confirm(p, actor=world.user("president"))


@pytest.mark.scenario("setup.governing_docs", persona="treasurer")
def test_a_rejected_proposal_changes_nothing_and_decisions_are_append_only(world, as_, effects):
    from community import docread
    from community.models import GoverningRule, RuleProposal, RuleProposalDecision
    from core.append_only import AppendOnlyError
    from core.scoping import system_access

    docread.upload("declaration", _c_declaration(), actor=world.user("president"))
    reading = _c_read(world, [_c_item(value="40.00", quote="Not in the document at all")])
    with system_access("persona proposals"):
        p = RuleProposal.objects.get(reading=reading)
        before = GoverningRule.objects.filter(key="late_fee.cents").values_list("value", flat=True)
        before = list(before)
    as_("treasurer").post(_c_step("late_fees"), {"proposal_action": f"reject:{p.pk}"})
    with system_access("persona decision"):
        decision = RuleProposalDecision.objects.get(proposal=p)
        after = list(
            GoverningRule.objects.filter(key="late_fee.cents").values_list("value", flat=True)
        )
    assert decision.action == "rejected" and after == before
    assert effects.audit("setup.rule_proposal_rejected")[-1].metadata == {"key": "late_fee.cents"}
    with pytest.raises(AppendOnlyError):
        RuleProposal.objects.filter(pk=p.pk).update(value="1")
    with pytest.raises(AppendOnlyError):
        decision.delete()
