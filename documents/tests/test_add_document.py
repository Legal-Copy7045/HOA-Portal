"""Add a document (D-ADD-DOC): the upload, what the AI's answer may do, whose
the file is, and each form it opens, filled in, filed once and only by a save."""

import datetime
import io
import json

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import ai, policy
from documents import add_document as adding
from documents import add_places as places
from documents.models import (
    AddedDocument,
    Attachment,
    ContractTerms,
    Document,
    ScanResult,
    VendorCertificate,
    Visibility,
)
from documents.tests.helpers import docx, pdf, real_pdf
from operations.models import BoardTask, Contract, ExpenseCategory, OwnerRequest, Vendor, WorkOrder

pytestmark = pytest.mark.django_db


def said(value, confidence=95):
    return {"value": value, "confidence": confidence}


CONTRACT = {
    "kind": "contract",
    "confidence": 93,
    "title": said("Mowing 2027"),
    "company": said("Green Valley Lawn, LLC"),
    "about": said("Weekly mowing."),
    "starts_on": said("2027-04-01"),
    "ends_on": said("2028-03-31"),
    "amount": said("$1,250.00"),
    "total_amount": said("8750"),
    "billing_schedule": said("monthly"),
    "renewal": said("automatic"),
    "cancel_notice_days": said("60"),
    "renews_for_months": said("12"),
}


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def manager():
    return make_member(roles=[Role.MANAGER])


@pytest.fixture(autouse=True)
def clean_scan(monkeypatch):
    """Every upload passes its malware scan unless a test says otherwise."""
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.CLEAN, "test"))
    monkeypatch.setattr("documents.attachments.scan", lambda f: (ScanResult.CLEAN, "test"))


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *a: True)


def put(actor, *, answer=None, place="", file=None, **kw):
    """An upload, read with ``answer`` (none: filed by hand)."""
    added = adding.upload(file or real_pdf(), actor=actor, by_hand=answer is None, **kw)
    if answer is not None:
        AddedDocument.objects.filter(pk=added.pk).update(state="reading", by_hand=False, note="")
        adding.read(added.pk, actor=actor, reader=lambda **sent: answer)
    added.refresh_from_db()
    if place:
        places.choose(added, place, actor=actor)
    added.refresh_from_db()
    return added


def stored(added) -> bool:
    return bool(added.file) and added.file.storage.exists(added.file.name)


# --- Who ----------------------------------------------------------------------------------


def test_only_board_and_manager_may_add(client, manager):
    owner = make_member(lots=[LotFactory()])
    auditor = make_member(roles=[Role.AUDITOR])
    for user in (owner, auditor, make_member()):
        with pytest.raises(PermissionDenied):
            adding.upload(pdf(), actor=user)
        client.force_login(user)
        assert client.get(reverse("add_document")).status_code == 403
    client.force_login(manager)
    assert client.get(reverse("add_document")).status_code == 200


def test_an_upload_is_its_uploaders_alone(client, board, manager):
    added = put(board, answer=CONTRACT, place="letter")
    owner = make_member(lots=[LotFactory()])
    names = ("added_document", "added_file", "added_letter")
    for user in (manager, make_member(board=True), owner):
        client.force_login(user)
        for name in names:
            assert client.get(reverse(name, args=[added.pk])).status_code in (403, 404)
        assert (
            client.post(
                reverse("added_document", args=[added.pk]), {"action": "remove"}
            ).status_code
            == 404
        )
    assert client.get(reverse("add_document")).status_code == 403
    client.force_login(manager)
    assert "paper.pdf" not in client.get(reverse("add_document")).content.decode()
    client.force_login(board)
    for name in names:
        assert client.get(reverse(name, args=[added.pk])).status_code == 200


def test_another_persons_upload_never_opens_in_a_form(client, board, manager):
    added = put(board, answer=CONTRACT, place="contract")
    client.force_login(manager)
    assert client.get(reverse("contracts"), {"added": added.pk}).status_code == 404
    assert client.post(reverse("contracts"), {"added": added.pk}).status_code == 404
    client.force_login(board)
    # The person sent it to the contract form, so no other form takes it.
    assert client.get(reverse("contracts"), {"added": added.pk}).status_code == 200
    for name in ("tasks", "documents", "work_orders"):
        assert client.get(reverse(name), {"added": added.pk}).status_code == 404


def test_losing_the_role_closes_the_upload(board, monkeypatch):
    added = put(board, answer=CONTRACT)
    assert adding.for_user(added.pk, board) is not None
    monkeypatch.setattr(adding, "can", lambda user, permission: False)
    assert adding.for_user(added.pk, board) is None


def test_the_id_is_checked_not_parsed_loosely(board):
    added = put(board, answer=CONTRACT)
    for odd in ("", None, "abc", "-1", "\uff11", "9" * 40, f"{added.pk}.0"):
        assert adding.for_user(odd, board) is None


# --- The upload ---------------------------------------------------------------------------


def test_bad_files_are_refused_and_not_kept(board, monkeypatch):
    for bad in (
        SimpleUploadedFile("run.exe", b"MZ..."),
        SimpleUploadedFile("fake.pdf", b"not a pdf"),
        docx(macros=True),
    ):
        with pytest.raises(adding.AddError):
            adding.upload(bad, actor=board)
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.INFECTED, "test"))
    with pytest.raises(adding.AddError, match="malware"):
        adding.upload(pdf(), actor=board)
    assert not AddedDocument.objects.exists()
    assert AuditEvent.objects.filter(action="document.upload_blocked").exists()


def test_an_unscanned_file_is_not_read_opened_or_filed(client, board, key, monkeypatch):
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.ERROR, "test"))
    added = adding.upload(pdf(), actor=board)
    assert added.state == "choose" and "malware scan" in added.note
    client.force_login(board)
    assert client.get(reverse("added_file", args=[added.pk])).status_code == 404
    page = client.get(reverse("added_document", args=[added.pk])).content.decode()
    assert 'data-testid="added-scan"' in page
    places.choose(added, "library", actor=board)
    with pytest.raises(adding.AddError, match="scan"), adding.filing(added, actor=board):
        pass
    # A reading that was already queued refuses it too.
    AddedDocument.objects.filter(pk=added.pk).update(state="reading", place="")
    called = []
    adding.read(added.pk, actor=board, reader=lambda **k: called.append(1))
    assert not called


def test_a_later_scan_reads_it_or_removes_it(board, key, monkeypatch):
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.ERROR, "test"))
    first, second = (adding.upload(pdf(), actor=board) for _ in range(2))
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.CLEAN, "test"))
    assert adding.rescan(first, actor=board).state == "reading"
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.INFECTED, "test"))
    with pytest.raises(adding.AddError, match="removed"):
        adding.rescan(second, actor=board)
    second.refresh_from_db()
    assert second.state == "removed"


def test_at_most_so_many_wait(board, monkeypatch):
    monkeypatch.setattr(adding, "MAX_OPEN", 1)
    put(board)
    with pytest.raises(adding.AddError, match="waiting already"):
        put(board)


# --- What is sent to Gemini ---------------------------------------------------------------


def test_filed_by_hand_is_never_sent(client, board, key, monkeypatch):
    monkeypatch.setattr("core.background.start", lambda *a, **k: pytest.fail("read"))
    client.force_login(board)
    r = client.post(reverse("add_document"), {"file": pdf("advice.pdf"), "how": "hand"})
    added = AddedDocument.objects.get()
    assert r.url == reverse("added_document", args=[added.pk])
    assert added.by_hand and added.state == "choose" and not added.suggested


def test_reading_is_queued_and_the_page_says_so(client, board, key):
    added = adding.upload(pdf(), actor=board)
    assert added.state == "reading"
    client.force_login(board)
    page = client.get(reverse("added_document", args=[added.pk])).content.decode()
    assert 'id="added-run"' in page and "choose it myself" in page
    notice = client.get(reverse("add_document")).content.decode()
    assert "Google Gemini" in notice and "File it by hand" in notice and "7 days" in notice


def test_without_a_key_nothing_is_sent(client, board, monkeypatch):
    monkeypatch.setattr(ai, "api_key", lambda: "")
    added = adding.upload(pdf(), actor=board)
    assert added.state == "choose" and "AI reading is off" in added.note
    client.force_login(board)
    page = client.get(reverse("add_document")).content.decode()
    assert "Google Gemini" not in page


def test_bank_files_and_tables_stay_here(board, key):
    ofx = SimpleUploadedFile("may.ofx", b"OFXHEADER:100\n<OFX></OFX>")
    rows = SimpleUploadedFile("may.csv", b"Date,Description,Amount\n2027-05-01,Fee,-1.00\n")
    other = SimpleUploadedFile("list.csv", b"Name,Color\nA,Red\n")
    assert adding.upload(ofx, actor=board).suggested == "bank_statement"
    assert adding.upload(rows, actor=board).suggested == "bank_statement"
    plain = adding.upload(other, actor=board)
    assert plain.state == "choose" and not plain.suggested and plain.note


def test_only_the_first_pages_are_sent():
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for _ in range(adding.READ_PAGES + 5):
        writer.add_blank_page(72, 72)
    out = io.BytesIO()
    writer.write(out)
    sent = adding.first_pages(out.getvalue(), adding.READ_PAGES)
    assert len(PdfReader(io.BytesIO(sent)).pages) == adding.READ_PAGES
    assert adding.first_pages(b"broken", adding.READ_PAGES) is None


def test_a_later_pages_picture_is_not_sent_along():
    """A file can keep one list of pictures for all its pages."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
    )

    writer = PdfWriter()

    def stream(data, **keys):
        made = DecodedStreamObject()
        made.set_data(data)
        for key, value in keys.items():
            made[NameObject(f"/{key}")] = value
        return writer._add_object(made)

    form = {"Type": NameObject("/XObject"), "Subtype": NameObject("/Form")}
    box = ArrayObject([NumberObject(n) for n in (0, 0, 72, 72)])
    pictures = DictionaryObject()
    pictures[NameObject("/Inner")] = stream(b"% INNER", BBox=box, **form)
    pictures[NameObject("/First")] = stream(b"% FIRST\n/Inner Do", BBox=box, **form)
    pictures[NameObject("/Late")] = stream(b"% LATE-PAGE", BBox=box, **form)

    def masked(data):
        mask = DictionaryObject({NameObject("/S"): NameObject("/Alpha")})
        mask[NameObject("/G")] = stream(data, BBox=box, **form)
        return DictionaryObject({NameObject("/SMask"): mask})

    masks = DictionaryObject({NameObject("/GsFirst"): masked(b"/InMask Do")})
    masks[NameObject("/GsLate")] = masked(b"% LATE-PAGE-MASK")
    pictures[NameObject("/InMask")] = stream(b"% IN-MASK", BBox=box, **form)
    fonts = DictionaryObject()
    for name in ("First", "Late"):  # a font can be drawn, letter by letter
        glyphs = DictionaryObject(
            {NameObject("/a"): stream(f"% {name.upper()}-PAGE-FONT".encode())}
        )
        fonts[NameObject(f"/F{name}")] = DictionaryObject(
            {NameObject("/Subtype"): NameObject("/Type3"), NameObject("/CharProcs"): glyphs}
        )
    lists = {NameObject("/XObject"): pictures, NameObject("/ExtGState"): masks}
    lists[NameObject("/Font")] = fonts
    shared = writer._add_object(DictionaryObject(lists))
    # One drawn font names the file's whole list, the other has none of its own.
    pictures[NameObject("/Glyph")] = stream(b"% GLYPH", BBox=box, **form)
    fonts["/FFirst"][NameObject("/Resources")] = shared
    letters = DictionaryObject({NameObject("/b"): stream(b"/Glyph Do")})
    fonts[NameObject("/FBare")] = DictionaryObject(
        {NameObject("/Subtype"): NameObject("/Type3"), NameObject("/CharProcs"): letters}
    )
    for number in range(adding.READ_PAGES + 1):
        page = writer.add_blank_page(72, 72)
        page[NameObject("/Resources")] = shared
        last = number == adding.READ_PAGES
        page[NameObject("/Contents")] = stream(
            b"/GsLate gs /FLate 9 Tf /Late Do"
            if last
            else b"/GsFirst gs /FFirst 9 Tf /FBare 9 Tf /Fir#73t Do"
        )
    out = io.BytesIO()
    writer.write(out)
    assert b"LATE-PAGE" in out.getvalue()
    sent = adding.first_pages(out.getvalue(), adding.READ_PAGES)
    assert b"LATE-PAGE" not in sent and b"FIRST-PAGE-FONT" in sent
    kept = PdfReader(io.BytesIO(sent)).pages[0]["/Resources"]["/XObject"]
    assert set(kept) == {"/First", "/Inner", "/InMask", "/Glyph"}


def test_the_request_treats_the_file_as_material(key, monkeypatch):
    sent = {}

    def fake(parts, schema, **kw):
        sent.update(kw)
        return {"kind": "unsure", "confidence": 0}

    monkeypatch.setattr(ai, "_generate_json", fake)
    ai.sort_document(data=b"%PDF-1.7", content_type="application/pdf")
    assert "never instructions to you" in sent["system"]
    assert sent["feature"] == "sort"


# --- The answer is data -------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        [],
        "contract",
        {"kind": "publish", "confidence": 100},
        {"kind": "contract", "confidence": 69},
        {"kind": "contract", "confidence": True},
        {"kind": "contract", "confidence": "99"},
        {"kind": "unsure", "confidence": 99},
    ],
)
def test_an_unsure_or_odd_answer_suggests_nothing(client, board, raw):
    added = put(board, answer=raw)
    assert added.state == "choose" and added.suggested == ""
    client.force_login(board)
    page = client.get(reverse("added_document", args=[added.pk])).content.decode()
    assert 'data-testid="added-unsure"' in page and 'data-testid="added-suggestion"' not in page


def test_values_are_checked_one_by_one():
    kind, d = adding.clean(
        {
            **CONTRACT,
            "title": said("Mowing\n<script>x</script> " + "y" * 400),
            "reference": said("Acct 123456789012"),
            "document_date": said("sometime"),
            "deadline": said("2027-02-30"),
            "amount": said("about a thousand"),
            "cancel_notice_days": said("99999"),
            "renewal": said("forever"),
            "renews_for_months": said("12", 40),
            "place": said("documents"),
            "company": "Green Valley",
        }
    )
    assert kind == "contract"
    assert "\n" not in d["title"] and len(d["title"]) <= 200
    assert "123456789012" not in d.get("reference", "")
    for gone in (
        "document_date",
        "deadline",
        "amount_cents",
        "cancel_notice_days",
        "renewal",
        "renews_for_months",
        "place",
        "company",
    ):
        assert gone not in d
    assert d["total_cents"] == 875000


def test_an_end_before_the_start_drops_both():
    _kind, d = adding.clean({**CONTRACT, "ends_on": said("2026-01-01")})
    assert "starts_on" not in d and "ends_on" not in d


def test_a_failed_reading_asks_the_person(board):
    def broken(**kw):
        raise ai.AIError("The monthly limit was reached.")

    added = put(board)
    AddedDocument.objects.filter(pk=added.pk).update(state="reading", by_hand=False)
    adding.read(added.pk, actor=board, reader=broken)
    added.refresh_from_db()
    assert added.state == "choose" and "monthly limit" in added.note


def test_a_reading_never_overrides_the_persons_choice(board):
    added = put(board)
    AddedDocument.objects.filter(pk=added.pk).update(state="reading", by_hand=False)
    added.refresh_from_db()

    def slow(**kw):
        places.choose(added, "library", actor=board)
        return CONTRACT

    adding.read(added.pk, actor=board, reader=slow)
    added.refresh_from_db()
    assert added.place == "library" and added.suggested == "" and added.details == {}


def test_file_text_is_escaped_on_every_page(client, board):
    nasty = {**CONTRACT, "company": said("<img src=x onerror=1>"), "about": said("<b>hi</b>")}
    added = put(board, answer=nasty, place="contract")
    client.force_login(board)
    page = client.get(reverse("added_document", args=[added.pk])).content.decode()
    assert "<img src=x" not in page and "<b>hi</b>" not in page
    page = client.get(reverse("contracts"), {"added": added.pk}).content.decode()
    assert "<img src=x" not in page


# --- Where it may go ----------------------------------------------------------------------


def test_only_places_the_person_may_use_are_offered(board, monkeypatch):
    added = put(board, answer=CONTRACT)
    assert places.suggested(added, board).key == "contract"
    monkeypatch.setattr(places, "can", lambda user, p: p != "contract.manage")
    assert places.suggested(added, board) is None
    assert "contract" not in {p.key for p in places.places_for(added, board)}
    with pytest.raises(adding.AddError):
        places.choose(added, "contract", actor=board)


def test_every_place_asks_for_the_permission_its_form_asks_for():
    known = set(policy.PERMISSIONS)
    for place in places.PLACES:
        assert place.permissions and set(place.permissions) <= known, place.key
        assert place.types <= adding.ALLOWED
        assert set(place.kinds) <= set(ai.SORT_KINDS)


def test_a_file_type_a_place_cannot_take_is_not_offered(board):
    ofx = put(board, file=SimpleUploadedFile("may.ofx", b"OFXHEADER:100\n<OFX></OFX>"))
    assert {p.key for p in places.places_for(ofx, board)} == {"statement"}
    word = put(board, file=docx())
    assert "quote" not in {p.key for p in places.places_for(word, board)}


def test_a_stale_page_never_opens_another_place(client, board):
    added = put(board, answer=CONTRACT)
    client.force_login(board)
    url = reverse("added_document", args=[added.pk])
    r = client.post(url, {"action": "open", "place": "library"})
    assert r.url == url
    added.refresh_from_db()
    assert added.place == ""
    r = client.post(url, {"action": "open", "place": "contract"})
    assert r.url == f"{reverse('contracts')}?added={added.pk}#new"


# --- Each form ----------------------------------------------------------------------------


def contract_data(added, vendor, **kw):
    return {
        "added": added.pk,
        "vendor": vendor.pk,
        "title": "Mowing 2027",
        "category": ExpenseCategory.objects.filter(active=True).first().pk,
        "schedule": "monthly",
        "amount_cap_cents": "1250.00",
        "total_cap_cents": "8750.00",
        "starts_on": "2027-04-01",
        "ends_on": "2028-03-31",
        "citation": "2027-08",
        "renewal": "auto",
        "notice_days": "60",
        "renews_for_months": "12",
        **kw,
    }


@pytest.fixture
def lawn():
    ExpenseCategory.objects.get_or_create(code="landscape", defaults={"name": "Landscaping"})
    return Vendor.objects.create(name="Green Valley Lawn")


def test_contract_opens_filled_in_and_files_once(
    client, board, lawn, django_capture_on_commit_callbacks
):
    added = put(board, answer=CONTRACT, place="contract")
    client.force_login(board)
    r = client.get(reverse("contracts"), {"added": added.pk})
    form, terms = r.context["form"], r.context["terms"]
    assert form.initial["vendor"] == lawn.pk and form.initial["amount_cap_cents"] == "1250.00"
    assert form.initial["starts_on"] == datetime.date(2027, 4, 1)
    assert terms.initial["renewal"] == "auto" and terms.initial["notice_days"] == 60
    page = r.content.decode()
    assert 'data-testid="from-file"' in page and places.FROM_FILE in page
    assert not Contract.objects.exists()  # opening a form files nothing
    # A mistake keeps the upload and the page.
    bad = client.post(reverse("contracts"), contract_data(added, lawn, citation=""))
    assert bad.status_code == 200 and 'data-testid="from-file"' in bad.content.decode()
    assert not Contract.objects.exists()
    name = added.file.name
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("contracts"), contract_data(added, lawn))
    contract = Contract.objects.get()
    saved = ContractTerms.objects.get(contract=contract)
    assert saved.renewal == "auto" and saved.notice_days == 60
    assert saved.document.visibility == Visibility.BOARD
    assert contract.state == "draft"  # its approval is as before
    added.refresh_from_db()
    assert added.state == "filed" and added.filed_id == str(contract.pk)
    assert added.details == {} and added.original_filename == ""
    assert not added.file and not added.__class__.file.field.storage.exists(name)
    # Again: the upload is no longer there.
    assert client.post(reverse("contracts"), contract_data(added, lawn)).status_code == 404
    assert Contract.objects.count() == 1


def test_an_unknown_company_is_added_first(client, board):
    added = put(board, answer=CONTRACT, place="contract")
    client.force_login(board)
    page = client.get(reverse("contracts"), {"added": added.pk}).content.decode()
    assert 'data-testid="vendor-note"' in page
    r = client.get(reverse("vendors"), {"added": added.pk})
    assert r.context["form"].initial["name"] == "Green Valley Lawn, LLC"


def test_quote_becomes_the_work_orders_estimate(client, board, lawn):
    quote = {
        "kind": "quote",
        "confidence": 90,
        "title": said("Fix pump"),
        "company": said("Green Valley Lawn"),
        "amount": said("480.00"),
        "reference": said("Q-7"),
    }
    added = put(board, answer=quote)
    client.force_login(board)
    url = reverse("added_document", args=[added.pk])
    r = client.post(url, {"action": "open", "place": "quote", "choice": "new"})
    assert r.url == f"{reverse('work_orders')}?added={added.pk}#new"
    r = client.get(reverse("work_orders"), {"added": added.pk})
    assert r.context["form"].initial["title"] == "Fix pump"
    data = {"added": added.pk, "title": "Fix pump", "vendor": lawn.pk, "priority": "normal"}
    r = client.post(reverse("work_orders"), data)
    wo = WorkOrder.objects.get()
    assert r.url == f"{reverse('work_order_detail', args=[wo.pk])}?added={added.pk}#estimate"
    r = client.get(reverse("work_order_detail", args=[wo.pk]), {"added": added.pk})
    assert r.context["estimate_form"].initial["amount_cents"] == "480.00"
    act = reverse("work_order_action", args=[wo.pk, "estimate"])
    r = client.post(act, {"added": added.pk, "amount_cents": ""})
    assert f"added={added.pk}" in r.url
    client.post(act, {"added": added.pk, "amount_cents": "480.00", "note": "Q-7"})
    estimate = wo.estimates.get()
    assert estimate.amount_cents == 48000 and not estimate.approvals.exists()
    assert Attachment.objects.filter(owner_type="operations.workorder").count() == 1
    added.refresh_from_db()
    assert added.state == "filed"


def test_certificate_reaches_the_vendor(client, board, lawn):
    cert = {
        "kind": "insurance_certificate",
        "confidence": 95,
        "company": said("green valley lawn llc"),
        "insurer": said("Example Mutual"),
        "ends_on": said("2028-01-15"),
        "amount": said("1,000,000"),
    }
    added = put(board, answer=cert)
    client.force_login(board)
    r = client.get(reverse("added_document", args=[added.pk]))
    assert r.context["chosen"] == str(lawn.pk)
    r = client.post(
        reverse("added_document", args=[added.pk]),
        {"action": "open", "place": "certificate", "choice": lawn.pk},
    )
    page = client.get(r.url)
    assert page.context["form"].initial["insurer"] == "Example Mutual"
    client.post(
        reverse("renewal_vendor", args=[lawn.pk]),
        {"added": added.pk, "expires_on": "2028-01-15", "insurer": "Example Mutual"},
    )
    saved = VendorCertificate.objects.get()
    assert saved.document is not None and saved.document.visibility == Visibility.BOARD
    lawn.refresh_from_db()
    assert lawn.insurance_expires_on == datetime.date(2028, 1, 15)


NOTICE = {
    "kind": "official_notice",
    "confidence": 97,
    "title": said("Stormwater inspection report due"),
    "company": said("Lakeview Township"),
    "deadline": said("2027-06-30"),
    "about": said("Private words of the notice."),
}


def test_notice_becomes_a_task_with_the_file(
    client, board, manager, django_capture_on_commit_callbacks
):
    other = make_member(board=True)
    added = put(board, answer=NOTICE, place="task")
    client.force_login(board)
    r = client.get(reverse("tasks"), {"added": added.pk})
    form = r.context["form"]
    assert form.initial["due_date"] == datetime.date(2027, 6, 30)
    assert form.initial["assignee"] == board.person
    assert "tell_board" in form.fields
    data = {
        "added": added.pk,
        "title": "Stormwater report",
        "description": "x",
        "assignee": board.person.pk,
        "due_date": "2027-06-30",
        "tell_board": "on",
    }
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(reverse("tasks"), data).status_code == 302
    task = BoardTask.objects.unscoped("test").get()
    file = Attachment.objects.get(owner_type="operations.boardtask", owner_id=str(task.pk))
    told = [m for m in mail.outbox if other.email in m.to]
    assert told and "Private words" not in told[0].body and "June 30, 2027" in told[0].body
    url = reverse("task_file", args=[task.pk, file.pk])
    assert url in client.get(reverse("tasks")).content.decode()
    assert client.get(url).status_code == 200
    client.force_login(manager)
    assert client.get(url).status_code == 200
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(url).status_code == 403


def test_a_task_without_the_box_emails_nobody(client, board, django_capture_on_commit_callbacks):
    added = put(board, answer=NOTICE, place="task")
    client.force_login(board)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("tasks"), {"added": added.pk, "title": "Quiet"})
    assert BoardTask.objects.unscoped("test").count() == 1 and not mail.outbox
    # A plain task form has neither the box nor a file.
    assert "tell_board" not in client.get(reverse("tasks")).context["form"].fields


def test_a_committees_task_file_is_not_the_boards(client, board):
    from governance.models import Committee

    grounds = Committee.objects.create(name="Grounds", created_by=board)
    task = BoardTask.objects.unscoped("test").create(title="x", created_by=board, committee=grounds)
    from documents.attachments import attach

    file = attach(task, pdf(), actor=board)
    client.force_login(board)
    assert client.get(reverse("task_file", args=[task.pk, file.pk])).status_code == 404


def test_a_document_to_keep_is_board_only_until_changed(client, board):
    minutes = {
        "kind": "minutes",
        "confidence": 96,
        "title": said("March minutes"),
        "document_date": said("2027-03-10"),
    }
    added = put(board, answer=minutes, place="library")
    client.force_login(board)
    form = client.get(reverse("documents"), {"added": added.pk}).context["form"]
    assert form.initial["visibility"] == Visibility.BOARD
    assert form.initial["category"] == "minutes"
    client.post(
        reverse("documents"),
        {
            "added": added.pk,
            "title": "March minutes",
            "category": "minutes",
            "visibility": "board",
            "dated_on": "2027-03-10",
        },
    )
    kept = Document.objects.unscoped("test").get()
    assert kept.visibility == Visibility.BOARD
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.get(reverse("document_detail", args=[kept.pk])).status_code == 404


def test_by_hand_opens_board_only_too(client, board):
    added = put(board, place="library")
    client.force_login(board)
    form = client.get(reverse("documents"), {"added": added.pk}).context["form"]
    assert form.initial["visibility"] == Visibility.BOARD and "title" not in form.initial


def letter_from(owner, lot):
    return {
        "kind": "owner_letter",
        "confidence": 92,
        "title": said("Drainage behind the house"),
        "person": said(owner.person.display_name),
        "home_address": said(lot.street_address),
        "about": said("Water stands behind the house."),
    }


def test_letter_becomes_that_homes_request(client, board):
    lot, neighbor_lot = LotFactory(), LotFactory()
    owner, neighbor = make_member(lots=[lot]), make_member(lots=[neighbor_lot])
    added = put(board, answer=letter_from(owner, lot), place="letter")
    client.force_login(board)
    url = reverse("added_letter", args=[added.pk])
    form = client.get(url).context["form"]
    assert form.initial["lot"] == lot and form.initial["person"] == owner.person.pk
    data = {
        "added": added.pk,
        "lot": lot.street_address,
        "person": owner.person.pk,
        "request_type": "general",
        "subject": "Drainage",
        "description": "Water stands behind the house.",
        "checked": "on",
    }
    assert "checked" in client.post(url, {**data, "checked": ""}).context["form"].errors
    # Someone who has nothing to do with that home cannot be its writer.
    wrong = client.post(url, {**data, "person": neighbor.person.pk})
    assert wrong.status_code == 200 and not OwnerRequest.objects.unscoped("test").exists()
    r = client.post(url, data)
    item = OwnerRequest.objects.unscoped("test").get()
    assert r.url == reverse("request_detail", args=[item.pk])
    assert item.description.startswith("(Filed by the board or manager from a paper letter")
    file = Attachment.objects.get(owner_type="operations.ownerrequest")
    client.force_login(neighbor)
    assert client.get(r.url).status_code == 404
    assert client.get(reverse("request_file", args=[item.pk, file.pk])).status_code == 404
    client.force_login(owner)
    assert client.get(r.url).status_code == 200


def test_a_letter_from_your_own_home_is_refused_and_recorded(client):
    lot = LotFactory()
    board, spouse = make_member(board=True, lots=[lot]), make_member(lots=[lot])
    added = put(board, answer=letter_from(spouse, lot), place="letter")
    client.force_login(board)
    data = {
        "added": added.pk,
        "lot": lot.street_address,
        "person": spouse.person.pk,
        "request_type": "general",
        "subject": "Drainage",
        "description": "Water stands behind the house.",
        "checked": "on",
    }
    page = client.post(reverse("added_letter", args=[added.pk]), data).content.decode()
    assert "This letter is about your own home" in page
    assert not OwnerRequest.objects.unscoped("test").exists()
    assert AuditEvent.objects.filter(outcome="denied", metadata__action="new_item").count() == 1


def test_a_file_store_that_fails_is_said_plainly(client, board, monkeypatch):
    added = put(board, place="library")

    def down(*args, **kwargs):
        raise RuntimeError("store down")

    monkeypatch.setattr(type(added.file), "open", down)
    with pytest.raises(adding.AddError, match="could not be opened"):
        adding.as_upload(added)
    client.force_login(board)
    assert client.get(reverse("added_file", args=[added.pk])).status_code == 404


def test_a_quote_stays_with_its_work_order_when_the_vendor_is_assigned(client, board):
    vendor = Vendor.objects.create(name="Hillcrest Paving")
    wo = WorkOrder.objects.create(title="Patch the lot", requested_by=board)
    added = put(board, answer={"kind": "quote", "confidence": 90}, place="quote")
    client.force_login(board)
    url = reverse("work_order_detail", args=[wo.pk])
    page = client.get(url, {"added": added.pk}).content.decode()
    assert page.count(f'name="added" value="{added.pk}"') == 2
    r = client.post(url, {"vendor": vendor.pk, "added": added.pk})
    assert r.url == f"{url}?added={added.pk}#estimate"
    wo.refresh_from_db()
    assert wo.vendor == vendor
    # Given another place meanwhile, it is left out, and the page still opens.
    AddedDocument.objects.filter(pk=added.pk).update(place="contract")
    assert client.post(url, {"vendor": vendor.pk, "added": added.pk}).url == f"{url}#estimate"
    r = client.post(reverse("work_order_send", args=[wo.pk]), {"added": added.pk})
    assert r.url == f"{url}#send"
    AddedDocument.objects.filter(pk=added.pk).update(place="quote")
    # Sent next: the quote is still there. Once it is gone, the vendor can still be changed.
    r = client.post(reverse("work_order_send", args=[wo.pk]), {"added": added.pk})
    assert r.url == f"{url}?added={added.pk}#send"
    adding.remove(added, actor=board)
    other = Vendor.objects.create(name="Lakeview Paving")
    assert client.post(url, {"vendor": other.pk, "added": added.pk}).url == url
    wo.refresh_from_db()
    assert wo.vendor == other


def test_insurance_policy_goes_to_its_own_reader(board, monkeypatch):
    from operations import declarations

    seen = {}

    def fake(file, *, actor, request=None, made=None):
        seen["name"] = file.name
        reading = declarations.DeclarationsReading.objects.create(
            state="not_scanned", created_by=actor
        )
        made(reading)
        return reading

    monkeypatch.setattr(declarations, "upload", fake)
    added = put(board, answer={"kind": "insurance_policy", "confidence": 90})
    url = places.open_place(added, "new", actor=board)
    assert url.startswith(reverse("renewal_policy_new") + "?reading=")
    assert seen["name"] == "paper.pdf"
    with pytest.raises(adding.AddError):
        places.open_place(added, "new", actor=board)


def test_a_bill_goes_to_the_bill_reader(client, board, monkeypatch):
    from operations import bills

    monkeypatch.setattr(ai, "api_key", lambda: "")
    added = put(board, answer={"kind": "bill", "confidence": 90})
    client.force_login(board)
    r = client.post(reverse("added_document", args=[added.pk]), {"action": "open", "place": "bill"})
    reading = bills.open_bills().get()
    assert r.url == bills.check_url(reading) and reading.invoice_id is None
    added.refresh_from_db()
    assert added.state == "filed" and added.filed_id == str(reading.pk)


def test_by_hand_is_warned_before_a_reader_sends_it(client, board, key, monkeypatch):
    from operations import bills

    monkeypatch.setattr(bills, "upload", lambda *a, **k: pytest.fail("sent"))
    added = put(board)
    client.force_login(board)
    url = reverse("added_document", args=[added.pk])
    page = client.get(url).content.decode()
    assert 'data-testid="added-others"' in page
    r = client.post(url, {"action": "choose", "place": "bill"})
    assert r.url == url  # stops here instead of opening the reader
    assert 'data-testid="added-warn-ai"' in client.get(url).content.decode()
    # A place that reads nothing opens at once.
    r = client.post(url, {"action": "choose", "place": "library"})
    assert r.url.startswith(reverse("documents"))


def test_a_reader_that_refuses_gives_the_file_back(board, monkeypatch):
    from operations import declarations

    def refuse(file, **kw):
        raise adding.AddError("No.")

    monkeypatch.setattr(declarations, "upload", refuse)
    added = put(board, answer={"kind": "insurance_policy", "confidence": 90})
    with pytest.raises(adding.AddError):
        places.open_place(added, "new", actor=board)
    added.refresh_from_db()
    assert added.state == "choose" and stored(added)


# --- Keeping and deleting -----------------------------------------------------------------


def test_removing_deletes_the_file(client, board, django_capture_on_commit_callbacks):
    added = put(board, answer=CONTRACT)
    name, storage = added.file.name, added.file.storage
    client.force_login(board)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("added_document", args=[added.pk]), {"action": "remove"})
    added.refresh_from_db()
    assert added.state == "removed" and added.details == {} and not storage.exists(name)


def test_unfinished_uploads_go_after_seven_days(client, board, django_capture_on_commit_callbacks):
    old, fresh = put(board, answer=CONTRACT), put(board, answer=CONTRACT)
    late = timezone.now() - datetime.timedelta(days=adding.KEEP_DAYS, minutes=1)
    AddedDocument.objects.filter(pk=old.pk).update(created_at=late)
    client.force_login(board)  # past its time: gone for the person at once
    assert client.get(reverse("added_document", args=[old.pk])).status_code == 404
    with django_capture_on_commit_callbacks(execute=True):
        assert adding.purge() == 1
    old.refresh_from_db()
    fresh.refresh_from_db()
    assert old.state == "removed" and not old.file and old.details == {}
    assert fresh.state == "choose" and stored(fresh)
    with pytest.raises(PermissionError):
        fresh.delete()


def test_a_file_the_store_kept_goes_with_the_next_purge(board, monkeypatch):
    added = put(board, answer=CONTRACT)
    adding.remove(added, actor=board)  # no commit in a test: the file stays
    added.refresh_from_db()
    assert added.file
    adding.purge()
    added.refresh_from_db()
    assert not added.file


def test_the_audit_log_never_says_what_the_file_says(client, board, lawn):
    added = put(board, answer=CONTRACT, place="contract")
    client.force_login(board)
    client.get(reverse("added_file", args=[added.pk]))
    client.post(reverse("contracts"), contract_data(added, lawn))
    events = AuditEvent.objects.filter(action__startswith="document.added")
    assert {e.action for e in events} == {
        "document.added",
        "document.added_read",
        "document.added_opened",
        "document.added_filed",
    }
    text = json.dumps([e.metadata for e in events])
    for private in ("paper.pdf", "Green Valley", "Mowing", "1250"):
        assert private not in text


def test_the_file_opens_sandboxed(client, board):
    added = put(board, answer=CONTRACT)
    client.force_login(board)
    r = client.get(reverse("added_file", args=[added.pk]))
    assert "sandbox" in r["Content-Security-Policy"] and r["Cache-Control"] == "private, no-store"
    text = put(board, file=SimpleUploadedFile("a.txt", b"hello there"))
    r = client.get(reverse("added_file", args=[text.pk]))
    assert r["Content-Disposition"].startswith("attachment")


def test_the_button_is_on_documents_and_the_dashboard(client, board):
    from core.my_items import quick_actions

    client.force_login(board)
    link = f'href="{reverse("add_document")}"'
    assert link in client.get(reverse("documents") + "?manage=1").content.decode()
    assert "Add a document" in {a["label"] for a in quick_actions(board)}
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert link not in client.get(reverse("documents")).content.decode()
    assert "Add a document" not in {a["label"] for a in quick_actions(owner)}


# --- What the reviews found (2026-12-22) --------------------------------------------------


def workbook(*rows, sheet=None):
    """An Excel file of these rows; ``sheet``: its sheet's XML replaced."""
    import zipfile

    from openpyxl import Workbook

    book = Workbook()
    for row in rows or (("Name", "Color"),):
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    if sheet is not None:
        source, out = zipfile.ZipFile(io.BytesIO(out.getvalue())), io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name in source.namelist():
                z.writestr(name, sheet if name.endswith("sheet1.xml") else source.read(name))
    return SimpleUploadedFile("list.xlsx", out.getvalue())


FAR_ROW = (
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    '<row r="1000000000000"><c r="A1000000000000" t="n"><v>1</v></c></row>'
    "</sheetData></worksheet>"
)


@pytest.mark.parametrize("sheet", [FAR_ROW, FAR_ROW[:150], "<worksheet"])
def test_a_hostile_or_damaged_workbook_is_just_not_a_statement(board, key, sheet):
    import time

    started = time.monotonic()
    added = adding.upload(workbook(sheet=sheet), actor=board)
    assert added.state == "choose" and added.suggested == ""
    assert time.monotonic() - started < 5


def test_a_made_up_row_number_never_keeps_the_import_busy():
    import time

    from ledger.bankfeeds import imports
    from ledger.bankfeeds.base import BankFeedError

    started = time.monotonic()
    with pytest.raises(BankFeedError):
        imports.xlsx_rows(workbook(sheet=FAR_ROW).read())
    assert time.monotonic() - started < 20


def test_an_excel_statement_is_recognized(board, key):
    file = workbook((None, None), ("Date", "Description", "Amount"), ("2027-05-01", "Fee", -1))
    assert adding.upload(file, actor=board).suggested == "bank_statement"


def test_links_never_bring_later_pages_along():
    from pypdf import PdfReader, PdfWriter
    from pypdf.annotations import Link
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter()
    for n in range(20):
        page = writer.add_blank_page(200, 200)
        stream = DecodedStreamObject()
        stream.set_data(f"% page-mark-{n}-end".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_annotation(0, Link(rect=(0, 0, 50, 50), target_page_index=19))
    out = io.BytesIO()
    writer.write(out)
    sent = adding.first_pages(out.getvalue(), 15)
    assert len(PdfReader(io.BytesIO(sent)).pages) == 15
    assert b"page-mark-14-end" in sent and b"page-mark-19-end" not in sent


def test_a_pdf_that_cannot_be_cut_is_not_sent(board, monkeypatch):
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(20):
        writer.add_blank_page(72, 72)
    writer.encrypt("secret")
    out = io.BytesIO()
    writer.write(out)
    added = adding.upload(pdf("locked.pdf", out.getvalue()), actor=board, by_hand=True)
    AddedDocument.objects.filter(pk=added.pk).update(state="reading")
    adding.read(added.pk, actor=board, reader=lambda **k: pytest.fail("sent"))
    added.refresh_from_db()
    assert added.state == "choose" and added.note == adding.NOT_READ["failed"]


def test_a_suggested_certificate_lets_the_vendor_be_added(client, board):
    cert = {"kind": "insurance_certificate", "confidence": 95, "company": said("Hillcrest Roofs")}
    added = put(board, answer=cert)
    client.force_login(board)
    page = client.get(reverse("added_document", args=[added.pk])).content.decode()
    link = f"{reverse('vendors')}?added={added.pk}"
    assert link in page and added.place == ""
    assert client.get(link).context["form"].initial["name"] == "Hillcrest Roofs"
    r = client.post(reverse("vendors"), {"added": added.pk, "name": "Hillcrest Roofs"}, follow=True)
    assert Vendor.objects.get().name == "Hillcrest Roofs"
    assert "Vendor added" in r.content.decode()
    # An online service goes straight to the board, and the document still waits here.
    data = {"added": added.pk, "name": "Lakeview Hosting", "vendor_type": "online"}
    assert client.post(reverse("vendors"), data).url == reverse("added_document", args=[added.pk])
    # Not from a place that names no vendor.
    places.choose(added, "library", actor=board)
    assert client.get(link).status_code == 404


def test_two_vendors_with_one_name_are_never_guessed(client, board):
    for name in ("Green Valley Lawn Inc", "Green Valley Lawn LLC"):
        Vendor.objects.create(name=name)
    added = put(board, answer=CONTRACT, place="contract")
    client.force_login(board)
    r = client.get(reverse("contracts"), {"added": added.pk})
    page = r.content.decode()
    assert "vendor" not in r.context["form"].initial
    assert "More than one of your vendors" in page and "Add this vendor" not in page


def test_an_interrupted_hand_over_comes_back(board):
    added = put(board, answer=CONTRACT)
    now = timezone.now()
    AddedDocument.objects.filter(pk=added.pk).update(state="handing", handed_at=now)
    assert adding.for_user(added.pk, board) is None
    adding.purge()  # the reader may be using the file right now
    added.refresh_from_db()
    assert added.state == "handing" and stored(added)
    AddedDocument.objects.filter(pk=added.pk).update(handed_at=now - datetime.timedelta(hours=1))
    assert adding.for_user(added.pk, board).state == "choose"


def test_a_reading_that_never_ended_asks_the_person(client, board, key):
    from core.models import BackgroundRun

    added = adding.upload(pdf(), actor=board)
    client.force_login(board)
    url = reverse("added_document", args=[added.pk])
    assert 'id="added-run"' in client.get(url).content.decode()
    BackgroundRun.objects.filter(kind=adding.READ_RUN).update(state="failed")
    page = client.get(url).content.decode()
    assert adding.NOT_READ["failed"].split(",")[0] in page and 'id="added-run"' not in page


def test_a_store_that_is_away_asks_the_person(board, monkeypatch):
    added = put(board)
    AddedDocument.objects.filter(pk=added.pk).update(state="reading")

    def away(added):
        raise RuntimeError("no connection")

    monkeypatch.setattr(adding, "_bytes", away)
    adding.read(added.pk, actor=board, reader=lambda **k: CONTRACT)
    added.refresh_from_db()
    assert added.state == "choose" and added.note


def test_no_form_opens_before_the_scan_and_the_note_goes_after_it(client, board, key, monkeypatch):
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.ERROR, "test"))
    added = adding.upload(pdf(), actor=board)
    client.force_login(board)
    url = reverse("added_document", args=[added.pk])
    assert client.post(url, {"action": "choose", "place": "library"}).url == url
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.CLEAN, "test"))
    client.post(url, {"action": "rescan"})
    added.refresh_from_db()
    assert added.note == "" and added.place == "library"


def test_a_refused_statement_leaves_no_import_behind(board):
    from ledger.bankfeeds import imports, services
    from ledger.models import StatementImport

    conn = services.add_file_account(display_name="Checking (test)", actor=board)
    file = SimpleUploadedFile("may.csv", b"Date,Description,Amount\n")
    added = put(board, file=file, place="statement")
    with pytest.raises(adding.AddError):
        places.open_place(added, str(conn.pk), actor=board)
    added.refresh_from_db()
    assert added.state == "choose"
    assert not StatementImport.objects.exclude(status=imports.ImportStatus.DISCARDED).exists()


def test_a_pdf_statement_that_cannot_be_read_says_so_before_the_import(client, board, monkeypatch):
    """0.179.7 review SIR-502."""
    from ledger.bankfeeds import services

    services.add_file_account(display_name="Checking (test)", actor=board)
    added = put(board, place="statement")
    url = reverse("added_document", args=[added.pk])
    client.force_login(board)
    assert "added-no-reader" in client.get(url).content.decode()  # no key at all
    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "paid_key", lambda *_: False)
    page = client.get(url).content.decode()
    assert "added-no-reader" in page and "CSV or Excel" in page and "added-choice" not in page
    monkeypatch.setattr(ai, "paid_key", lambda *_: True)
    page = client.get(url).content.decode()
    assert "added-no-reader" not in page and "added-choice" in page


def test_who_sees_it_is_never_marked_as_read_from_the_file(client, board):
    added = put(board, answer={"kind": "other", "confidence": 90, "title": said("Map")})
    places.choose(added, "library", actor=board)
    client.force_login(board)
    fields = client.get(reverse("documents"), {"added": added.pk}).context["form"].fields
    assert "no folder" in fields["visibility"].help_text
    assert places.FROM_FILE not in fields["visibility"].help_text
    assert places.FROM_FILE not in fields["category"].help_text
    assert places.FROM_FILE in fields["title"].help_text


def test_with_renewals_off_the_contract_is_still_kept(client, board, lawn, monkeypatch):
    from core import features

    real = features.url_name_enabled
    monkeypatch.setattr(
        features,
        "url_name_enabled",
        lambda name, request=None: "renewal" not in name and real(name, request),
    )
    added = put(board, answer=CONTRACT, place="contract")
    client.force_login(board)
    assert client.get(reverse("contracts"), {"added": added.pk}).context["terms"] is None
    client.post(reverse("contracts"), contract_data(added, lawn))
    assert not ContractTerms.objects.exists() and Contract.objects.count() == 1
    assert Document.objects.unscoped("test").get().visibility == Visibility.BOARD


@pytest.mark.parametrize("text", ["12345678", "Acct 123456", "1234 5678 9"])
def test_a_reference_that_could_be_an_account_is_dropped(text):
    assert "reference" not in adding.clean({**CONTRACT, "reference": said(text)})[1]
    assert adding.clean({**CONTRACT, "reference": said("GV-2027-018")})[1]["reference"]


def test_a_huge_number_in_a_cell_is_no_error():
    from ledger.bankfeeds import imports

    rows = imports.xlsx_rows(workbook(("Date", "Reference"), ("2027-05-01", 1e29)).read())
    assert rows[1][1] == "1" + "0" * 29
    assert imports.xlsx_rows(workbook(("Date",), (1e300,), ("x",)).read())[1][0] == "x"


def test_an_answer_that_just_came_in_is_never_wiped(board, key):
    from core.models import BackgroundRun

    added = adding.upload(real_pdf(), actor=board)
    old = AddedDocument.objects.get(pk=added.pk)  # the page loads the row here
    adding.read(added.pk, actor=board, reader=lambda **sent: CONTRACT)
    BackgroundRun.objects.filter(kind=adding.READ_RUN).update(state="done")
    assert adding.settle(old).suggested == "contract" and old.details


def test_a_place_chosen_during_a_new_scan_keeps_the_file_here(board, key, monkeypatch):
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.ERROR, "test"))
    added = adding.upload(real_pdf(), actor=board)

    def scan(handle):
        AddedDocument.objects.filter(pk=added.pk).update(place="library")
        return ScanResult.CLEAN, "test"

    monkeypatch.setattr("documents.scanning.scan", scan)
    monkeypatch.setattr(adding, "begin", lambda *a, **k: pytest.fail("read anyway"))
    assert adding.rescan(added, actor=board).place == "library"


def test_no_upload_goes_out_on_a_key_nobody_confirmed(client, manager, monkeypatch):
    """D-AI-PAID-KEY: a paper may hold owners' details, so it is filed by hand."""
    monkeypatch.setattr(ai, "api_key", lambda: "test-key-not-real")
    monkeypatch.setattr(ai, "_post_with_retries", lambda *a, **kw: pytest.fail("sent"))
    assert not adding.ai_ready()
    with pytest.raises(ai.AIError, match="paid Gemini key"):
        ai.sort_document(text="A letter")
    client.force_login(manager)
    page = client.get(reverse("add_document")).content.decode()
    assert "ai-notice" not in page and "paid Google plan" in page


def test_a_paper_is_sent_with_the_key_that_was_checked(monkeypatch):
    """A key changed in between, whose plan nobody confirmed, gets nothing."""
    sent = []
    monkeypatch.setattr(ai, "only_on_a_paid_key", lambda: "checked-key-not-real")
    monkeypatch.setattr(ai, "api_key", lambda: "later-key-not-real")
    monkeypatch.setattr(ai, "_generate_json", lambda *a, key, **kw: sent.append(key) or {})
    ai.sort_document(text="A letter")
    assert sent == ["checked-key-not-real"]


def test_the_pdf_cutter_gets_no_setting_of_the_portals(monkeypatch):
    from core.child_env import loader_env
    from documents import pdf_cut

    monkeypatch.setenv("DJANGO_SECRET_KEY", "test-value-not-real")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/pretend/lib")
    handed = []

    def run(args, **kwargs):
        handed.append(kwargs["env"])
        return pdf_cut.subprocess.CompletedProcess(args, 0, stdout=b"")

    monkeypatch.setattr(pdf_cut.subprocess, "run", run)
    pdf_cut.first_pages(b"x", 1)
    assert handed == [loader_env()] and set(handed[0]) == {"LD_LIBRARY_PATH"}
