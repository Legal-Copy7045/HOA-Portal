"""Documents that arrive by email (D-EMAIL-DOC): what the independent review
of 2026-12-24 found. Hostile files, floods, words an AI answer may show, an
email filed too early and senders who are not the owner. Fictional data only."""
# ruff: noqa: F811 (the Inbox pages' own fixtures are imported)

from __future__ import annotations

import datetime
import io
import re
import subprocess  # nosec B404 - one fixed command, no shell
import sys
import tracemalloc
import zipfile

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import inbox, inbox_documents, inbox_parse, inbox_ui
from comms.models import (
    InboundAttachment,
    InboundAttachmentScan,
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxAuth,
    InboxHold,
    InboxState,
    InboxTopicAddress,
)
from comms.tests.test_inbox_documents import (
    ARC,
    BILL,
    VENDOR_EMAIL,
    Reader,
    ai_on,  # noqa: F401
    arc_mail,
    attach,
    bill_mail,
    bills_topic,  # noqa: F401
    enter,
    fence,  # noqa: F401
    keys,
    named,
    opened_bill,
    rows,
    said,
    vendor,  # noqa: F401
)
from comms.tests.test_inbox_ui import DOMAIN, _person, inbox_on, mail, world  # noqa: F401
from community import docread, privacy_policy
from core import ai, ai_usage
from core.scoping import system_access
from documents import add_document as adding
from documents import add_places
from documents.models import AddedDocument, ScanResult
from documents.services import DocumentError
from documents.tests.helpers import real_pdf
from governance.tests.test_amendment_paper import amendment_world, pw  # noqa: F401
from governance.tests.test_catch_up_part37 import seats  # noqa: F401
from governance.tests.test_catch_up_part38 import _attached
from governance.tests.test_vote_record import board  # noqa: F401
from operations import bills, services
from operations.demo_files import text_pdf
from operations.models import BillReading, DeclarationsReading, Invoice
from operations.tests.test_bills import answer, bill_pdf

pytestmark = pytest.mark.django_db

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def word(body: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")
    return out.getvalue()


# --- Hostile files, floods ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "<w:p>" * 2_000 + "<w:r><w:t>" + "x" * 200_000 + "</w:t></w:r>" + "</w:p>" * 2_000,
        "<w:p/>" * 1_000_000,
    ],
    ids=["nested", "many"],
)
def test_a_small_word_file_never_fills_the_memory(body):
    data = word(body)
    tracemalloc.start()
    try:
        pages = docread.extract_pages(data, DOCX)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 60_000_000
    assert pages is None or len(pages[0]) < 210_000


def test_a_word_file_is_read_a_line_for_each_paragraph():
    body = (
        "<w:p><w:r><w:t>Section 1.</w:t></w:r><w:r><w:t> Fences &amp; walls</w:t></w:r></w:p>"
        "<w:p/><w:p><w:r><w:t>Six feet.</w:t></w:r></w:p>"
    )
    text = "Section 1. Fences & walls\n\nSix feet."
    assert docread.extract_pages(word(body), DOCX) == [text]


def test_one_sender_never_uses_up_the_days_reading(world, bills_topic, vendor, monkeypatch):
    monkeypatch.setattr(inbox_documents, "SENDER_LIMIT", 2)
    monkeypatch.setattr(inbox_documents, "DOMAIN_LIMIT", 3)
    for i in range(4):  # nobody checked these: one limit for all of them
        bill_mail(bills_topic, sender=f"a{i}@any{i}.example", auth=InboxAuth.NOT_CHECKED)
    for i in range(5):
        bill_mail(bills_topic, sender=f"b{i}@flood.example")
    good, _ = bill_mail(bills_topic, sender=VENDOR_EMAIL)
    board = [bill_mail(bills_topic, sender=world["board"].email)[0] for _ in range(4)]
    for _ in range(4):
        inbox_documents.read_new(reader=Reader(BILL))
    assert len(rows(good)) == 1 and all(len(rows(e)) == 1 for e in board)
    with system_access("test"):
        read = InboundEmail.objects.filter(readings__isnull=False)
        assert read.filter(auth=InboxAuth.NOT_CHECKED).count() == 2
        assert read.filter(sender_address__endswith="@flood.example").count() == 3


def test_mail_from_outside_leaves_half_of_the_months_allowance(world, bills_topic, monkeypatch):
    email, _ = bill_mail(bills_topic)
    monkeypatch.setattr(ai_usage, "percent", lambda now=None: 50)
    assert inbox_documents.read_new(reader=Reader(BILL)) == {"state": "off"}
    assert inbox_documents.ready() and not rows(email)  # a person may still press the button
    monkeypatch.setattr(ai_usage, "percent", lambda now=None: 49)
    inbox_documents.read_new(reader=Reader(BILL))
    assert len(rows(email)) == 1


# --- What an AI answer may show ------------------------------------------------------------------


@pytest.mark.parametrize("bait", ["pay at pay-hoa.example", "https://x.example/a", "a@b.example"])
def test_an_answer_never_puts_an_address_on_the_page(bait):
    _kind, details = adding.clean({**BILL, "about": said(f"Checked by the treasurer, {bait}")})
    assert "about" not in details and details["title"] == "June mowing"


def test_the_ais_sentence_is_shown_as_the_ais(client, world, bills_topic):
    email, _ = bill_mail(bills_topic)
    unsure = {"kind": "unsure", "confidence": 10, "about": said("Checked by the treasurer")}
    inbox_documents.read_new(reader=Reader(unsure))
    client.force_login(world["board"])
    page = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    line = "What the AI made of its words, not checked by anyone: &ldquo;Checked by the treasurer"
    assert line in page


def test_a_bill_typed_in_an_email_keeps_its_lines(world, bills_topic):
    text = "Mowing  $100\nEdging $50\n\nTotal $150"
    email = mail(topic=bills_topic, hold="topic", text=text)
    pages = docread.extract_pages(inbox_documents.words_as_pdf(email), "application/pdf")
    lines = [" ".join(x.split()) for x in pages[0].split("\n")]
    assert {"Mowing $100", "Edging $50", "Total $150"} <= set(lines)


def left(email) -> bool:
    with system_access("test"):
        return inbox_documents._left(email)


# --- Never filed too early ------------------------------------------------------------------------


def test_the_owners_words_keep_the_email_waiting(world, fence):
    owner = named(world["person_a"], "Pat Owner")
    email = arc_mail(world, sender="pat@owners.example", people=[owner])
    att = attach(email, name="drawing.pdf")
    other = {"kind": "other", "confidence": 90}
    inbox_documents.read_new(reader=Reader(other, ARC))
    assert left(email)
    inbox_documents.use(email, str(att.pk), actor=world["board"])
    added = AddedDocument.objects.get()
    AddedDocument.objects.filter(pk=added.pk).update(state="filed", filed_type="x.y", filed_id="1")
    assert left(email)  # the request itself is still in its words
    inbox_documents.read_email(email, reader=Reader(ARC, ARC))
    assert not left(email)  # the file was the request, and is filed


def test_a_file_the_portal_was_unsure_of_keeps_the_email_waiting(
    world, bills_topic, vendor, monkeypatch
):
    monkeypatch.setattr(ai, "read_bill", lambda data, content_type: answer())
    email, first = bill_mail(bills_topic, file=bill_pdf())
    attach(email, name="second.pdf")
    inbox_documents.read_new(reader=Reader(BILL, {"kind": "unsure", "confidence": 10}))
    inbox_documents.use(email, str(first.pk), actor=world["board"])
    enter(BillReading.objects.get(), vendor)
    assert inbox.current_state(email) == InboxState.INBOX


def test_a_bill_set_aside_can_be_filed_as_something_else(world, bills_topic, monkeypatch):
    email, _ = bill_mail(bills_topic, file=bill_pdf())
    reading = opened_bill(email, world["board"], monkeypatch)
    bills.set_aside(reading, actor=world["board"])
    [row] = inbox_documents.rows_for(email, world["manager"])
    assert row.usable and not row.done and not row.started
    assert inbox.current_state(email) == InboxState.INBOX
    inbox_documents.use(email, row.key, actor=world["manager"])
    assert BillReading.objects.count() == 2


def test_a_policy_opened_by_one_never_holds_up_another(world, bills_topic, monkeypatch):
    policy = {"kind": "insurance_policy", "confidence": 95}
    assert add_places.place_of("insurance_policy").key == "policy"
    email, att = bill_mail(bills_topic)
    inbox_documents.read_email(email, reader=Reader(policy))
    monkeypatch.setattr("operations.declarations.ai_ready", lambda: False, raising=False)
    for who in ("board", "manager"):
        inbox_documents.use(email, str(att.pk), actor=world[who])
        added = AddedDocument.objects.latest("pk")
        add_places.open_place(added, "new", actor=world[who])
        assert inbox.current_state(email) == InboxState.INBOX
        [row] = inbox_documents.rows_for(email, world[who])
        assert row.started and "reading=" in row.go_on
    assert DeclarationsReading.objects.count() == 2
    [row] = inbox_documents.rows_for(email, world["board2"])
    assert row.opened_by and row.usable and not row.go_on


def test_the_button_pressed_is_the_form_that_opens(world, bills_topic):
    email, att = bill_mail(bills_topic)
    key = str(att.pk)
    inbox_documents.use(email, key, actor=world["board"], place="")
    added = AddedDocument.objects.get()
    assert added.by_hand and not added.suggested
    contract = {"kind": "contract", "confidence": 95, "title": said("Mowing")}
    inbox_documents.read_email(email, reader=Reader(contract))
    with pytest.raises(inbox_documents.DocumentsError, match="had changed"):
        inbox_documents.use(email, key, actor=world["board"], place="")
    url = inbox_documents.use(email, key, actor=world["board"], place="contract")
    added.refresh_from_db()
    assert AddedDocument.objects.count() == 1 and f"added={added.pk}" in url
    assert added.place == "contract" and added.details["title"] == "Mowing"


def test_a_file_being_opened_is_said_so(world, bills_topic):
    email, att = bill_mail(bills_topic)
    inbox_documents.use(email, str(att.pk), actor=world["board"])
    AddedDocument.objects.update(state="handing", handed_at=timezone.now())
    [row] = inbox_documents.rows_for(email, world["board2"])
    assert row.busy and not row.done and not row.usable
    with pytest.raises(inbox_documents.DocumentsError, match="being opened now"):
        inbox_documents.use(email, str(att.pk), actor=world["board"])
    assert AddedDocument.objects.count() == 1
    AddedDocument.objects.update(handed_at=timezone.now() - datetime.timedelta(days=1))
    assert inbox_documents.rows_for(email, world["board2"])[0].usable  # cut off: given back


def test_nothing_is_filed_from_a_deleted_email(
    world, bills_topic, django_capture_on_commit_callbacks
):
    email = mail(hold=InboxHold.OTHER, sender="stranger@else.example")
    att = attach(email)
    inbox_documents.use(email, str(att.pk), actor=world["board"])
    added = AddedDocument.objects.get()
    inbox.delete_junk(email, world["board2"])
    with (
        pytest.raises(adding.AddError, match="was deleted"),
        adding.filing(added, actor=world["board"]),
    ):
        pass
    adding.email_deleted(email.pk, actor=world["board2"])
    added.refresh_from_db()
    assert added.state == "removed"


# --- Readings that fail ---------------------------------------------------------------------------


def test_a_failed_reading_never_hides_a_good_one(client, world, bills_topic):
    email, _ = bill_mail(bills_topic)
    inbox_documents.read_email(email, reader=Reader(BILL))
    inbox_documents.read_email(email, reader=Reader(ai.AIError("The service is busy.")))
    [row] = inbox_documents.rows_for(email, world["board"])
    assert row.read and row.place.key == "bill" and "busy" in row.failed


def test_the_button_is_back_after_a_run_that_failed(client, world, bills_topic):
    from core.models import BackgroundRun

    email, _ = bill_mail(bills_topic)
    run, _new = inbox_documents.start_reading(email, actor=world["board"])
    client.force_login(world["board"])
    url = reverse("inbox_email", args=[email.pk])
    assert 'data-testid="documents-read"' not in client.get(url).content.decode()
    BackgroundRun.objects.filter(pk=run.pk).update(state="failed", finished_at=timezone.now())
    assert 'data-testid="documents-read"' in client.get(url).content.decode()


def test_an_email_without_words_offers_no_form_for_them(world, bills_topic):
    email = mail(topic=bills_topic, hold="topic", text="")
    attach(email, name="list.xlsx", content_type="application/vnd.ms-excel")
    inbox_documents.read_email(email, reader=Reader(BILL))
    by_key = {r.key: r for r in inbox_documents.rows_for(email, world["board"])}
    assert not by_key["text"].usable
    with pytest.raises(Http404):
        inbox_documents.use(email, "text", actor=world["board"])


# --- Who sent it, and whom it is for ---------------------------------------------------------


@pytest.mark.parametrize("read", [None, {**ARC, "home_address": said("99 Nowhere Lane")}])
def test_a_request_the_board_sent_on_is_never_in_the_senders_name(world, fence, read):
    from community.models import Ownership

    sender = _person(world["board"])
    with system_access("test"):
        Ownership.objects.create(
            lot=world["lot_b"],
            person=sender,
            ownership_type="sole",
            start_date=datetime.date(2020, 1, 1),
        )
    email = arc_mail(world, sender=world["board"].email, people=[sender])
    if read:
        inbox_documents.read_new(reader=Reader(read))
    values = inbox_ui.new_item_prefill(email, "arc", world["board2"])
    assert values["person"] is None and values["lot"] is None


def test_a_former_board_members_address_is_not_the_vendors(world, bills_topic, vendor, monkeypatch):
    board = world["board2"]
    email, _ = bill_mail(bills_topic, file=bill_pdf(), sender=board.email)
    reading = opened_bill(email, world["board"], monkeypatch)
    assert reading.email_sent_on
    enter(reading, vendor)
    Invoice.objects.update(state="approved")
    monkeypatch.setattr(inbox_documents, "_staff_sender", lambda email: None)  # they left
    email, _ = bill_mail(bills_topic, file=bill_pdf("Later"), sender=board.email)
    assert "email_sender" in keys(opened_bill(email, world["board"], monkeypatch), vendor)


def test_a_refused_paper_request_for_ones_own_home_is_in_the_audit(client, world, fence):
    own = _person(world["manager"])
    from community.models import Ownership

    with system_access("test"):
        Ownership.objects.create(
            lot=world["lot_b"],
            person=own,
            ownership_type="sole",
            start_date=datetime.date(2020, 1, 1),
        )
    added = adding.upload(real_pdf(), actor=world["manager"], by_hand=True)
    add_places.choose(added, "arc", actor=world["manager"])
    client.force_login(world["manager"])
    before = AuditEvent.objects.count()
    page = client.post(
        reverse("added_arc", args=[added.pk]),
        {
            "added": added.pk,
            "lot": world["lot_b"].label,
            "person": own.pk,
            "title": "Fence",
            "description": "A fence.",
            "checked": "on",
        },
    ).content.decode()
    assert "This paper is about your own home" in page
    assert AuditEvent.objects.count() > before


def test_an_arc_reviewer_is_not_offered_an_ordinary_request(client, world, fence):
    owner = named(world["person_a"], "Pat Owner")
    email = arc_mail(world, sender="pat@owners.example", people=[owner])
    inbox_documents.read_new(reader=Reader({"kind": "owner_letter", "confidence": 95}))
    url = reverse("inbox_email", args=[email.pk])
    client.force_login(world["arc"])
    page = client.get(url).content.decode()
    assert "document-make" not in page and "makes this a request" in page
    client.force_login(world["board"])
    assert "document-make" in client.get(url).content.decode()


# --- Smaller ones ----------------------------------------------------------------------------


def test_the_privacy_policy_never_names_the_bill_address(world, bills_topic, monkeypatch):
    monkeypatch.setattr("comms.inbox_reader.active", lambda: True)
    InboxTopicAddress.objects.filter(pk=world["arc_topic"].pk).update(read_since=timezone.now())
    text = privacy_policy._emails_read()
    assert "arc@" in text and "invoices@" not in text and "vendors send bills to" in text


def test_a_word_request_has_a_place(world):
    assert {"docx", "txt"} <= add_places.BY_KEY["arc"].types


def test_a_forward_inside_a_quoted_reply_is_not_a_forward():
    text = (
        "Yes please, go ahead.\n\nFrom: Casey\nSent: Monday\nTo: Pat\nSubject: Fwd: Fence\n\n"
        "---------- Forwarded message ---------\nFrom: Morgan\nThe plan."
    )
    assert inbox_parse.forwarded_text(text, "RE: Fwd: Fence") == ""
    assert "The plan." in inbox_parse.forwarded_text(text, "FW: Fence")


def test_one_word_finds_the_boards_plural_type(world):
    from arc.models import ArcProjectType

    ArcProjectType.objects.all().delete()
    ArcProjectType.objects.create(name="Fences and walls")
    ArcProjectType.objects.create(name="Decks")
    assert add_places.match_project_type("Fence") == "Fences and walls"
    assert add_places.match_project_type("Wall") == "Fences and walls"
    assert add_places.match_project_type("Pool") == ""


def test_the_history_links_to_what_was_made():
    from types import SimpleNamespace

    def record(label, **fields):
        return SimpleNamespace(_meta=SimpleNamespace(label_lower=label), pk=5, **fields)

    cases = {
        ("work_order", 7): record("operations.workorderestimate", work_order_id=7, vendor_id=2),
        ("vendor", 9): record("documents.vendorcertificate", vendor_id=9),
        ("document", 4): record("operations.declarationsreading", document_id=4),
        ("bank_import", 5): record("ledger.statementimport"),
        ("contract", 5): record("operations.contract", vendor_id=3),
    }
    for (kind, pk), made in cases.items():
        assert inbox_documents._item(made) == (kind, pk)
        assert inbox_ui.item_url(kind, pk)


def test_an_email_is_closed_with_its_paper_to_the_member_whose_matter_it_is(seats, client):
    """The library closes a paper of one's own private agenda item (#606), so the email
    it was filed from is closed too: its page, its files and the Inbox's lists."""
    item, paper = _attached(seats)
    email = mail(subject="Fictional case letter")
    file = attach(email, real_pdf("letter.pdf"))
    other = mail(subject="Fictional question")
    with system_access("t"):
        InboxAction.objects.create(
            email=email,
            kind=InboxActionKind.FILE_UNDER,
            actor=seats[0],
            state=InboxState.FILED,
            subject_kind="document",
            subject_id=paper.pk,
        )

    def seen(user) -> set[int]:
        return set(inbox_ui.visible_emails(user).values_list("pk", flat=True))

    assert seen(seats[0]) == {email.pk, other.pk} and seen(seats[2]) == {other.pk}
    pages = [
        reverse("inbox_email", args=[email.pk]),
        reverse("inbox_attachment", args=[email.pk, file.pk]),
    ]
    for user, status in ((seats[0], 200), (seats[2], 404)):
        client.force_login(user)
        assert [client.get(p).status_code for p in pages] == [status, status]
    with system_access("t"):
        item.documents.remove(paper)
    assert email.pk in seen(seats[2])


def test_the_same_file_in_any_email_is_closed_to_that_member(seats, world):
    """A contract or a certificate makes a library document too, and the paper may have
    come twice: every email with the file is closed, and a copy opened before."""
    item, paper = _attached(seats)
    email = mail(subject="Fictional contract")
    file = attach(email, real_pdf("contract.pdf"))
    other = mail(subject="Fictional question")
    copy = AddedDocument(created_by=seats[2], email_id=email.pk, email_file_id=file.pk)
    copy.state, copy.ext, copy.size = AddedDocument.State.CHOOSE, "pdf", 10
    copy.save()
    sha = paper.current_version.sha256

    def seen(user) -> set[int]:
        return set(inbox_ui.visible_emails(user).values_list("pk", flat=True))

    assert email.pk in seen(seats[2]) and adding.for_user(copy.pk, seats[2]) == copy
    with system_access("t"):
        again = mail(subject="Fictional contract, sent again")
        same = InboundAttachment(
            email=again, original_filename="contract.pdf", content_type="application/pdf"
        )
        same.size, same.sha256, same.scan_result = 10, sha, ScanResult.CLEAN
        same.save()
        late = AddedDocument(created_by=seats[2], email_id=again.pk, email_file_id=same.pk)
        late.state, late.ext, late.size = AddedDocument.State.CHOOSE, "pdf", 10
        late.save()
    assert seen(seats[2]) == {email.pk, other.pk} and again.pk in seen(seats[0])
    assert adding.for_user(late.pk, seats[2]) is None
    with system_access("t"):
        item.documents.remove(paper)
    assert adding.for_user(late.pk, seats[2]) == late


# --- The review of 0.181.0 -----------------------------------------------------------------------


@pytest.mark.parametrize("refused", [ai.AIError("Refused.", 400), ai.AIError("Busy.", 503)])
def test_a_file_the_service_refuses_is_never_sent_for_free_again(
    world,
    bills_topic,
    refused,
):
    email, _ = bill_mail(bills_topic)
    attach(email, real_pdf("second.pdf"))
    read = Reader(BILL, refused)
    for minutes in (0, 10, 20):
        now = timezone.now() + datetime.timedelta(minutes=minutes)
        inbox_documents.read_new(now=now, reader=read)
    assert len(read.sent) == 2  # what was read is kept and counted
    assert [bool(r.note) for r in rows(email)] == [False, True]


def test_a_refused_file_counts_and_a_bad_answer_is_not_asked_again(world, bills_topic, monkeypatch):
    monkeypatch.setattr(inbox_documents, "SENDER_LIMIT", 2)
    for i in range(4):
        bill_mail(bills_topic, sender=f"c{i}@any.example", auth=InboxAuth.NOT_CHECKED)
    read = Reader(ai.AIError("The reading service returned something unexpected."))
    for minutes in (0, 10, 20):
        now = timezone.now() + datetime.timedelta(minutes=minutes)
        inbox_documents.read_new(now=now, reader=read)
    assert len(read.sent) == 2


@pytest.mark.parametrize("fileable", [True, False])
def test_a_ballot_with_a_late_scan_is_never_read(pw, inbox_on, monkeypatch, fileable):
    from governance.models_amendment_paper import AmendmentPaperScan

    topic = InboxTopicAddress.objects.create(
        local_part="late", kind="bills", read_since=timezone.now() - datetime.timedelta(days=1)
    )
    monkeypatch.setattr(inbox_documents, "_share_left", lambda: True)
    monkeypatch.setattr(inbox_documents, "SETTLE", datetime.timedelta(0))
    ref = pw["ref"].text if fileable else re.sub(r"-[A-Z0-9]{8}$", "-ABCDEFGH", pw["ref"].text)
    email = mail(topic=topic, hold=InboxHold.TOPIC, subject=f"Ballot {ref}")
    file = attach(email, scan=ScanResult.ERROR)
    InboundAttachmentScan.objects.create(attachment=file, result=ScanResult.CLEAN, scanner="t")
    read = Reader(BILL)
    for _ in range(2):
        inbox_documents.read_new(reader=read)
    with system_access("t"):
        assert AmendmentPaperScan.objects.filter(email_id=email.pk).exists() is fileable
    assert not read.sent and ["signed ballot" in r.note for r in rows(email)] == [True] * (
        not fileable
    )


@pytest.mark.parametrize("status", [403, 404])
def test_a_refused_key_or_model_leaves_new_mail_for_the_next_run(world, bills_topic, status):
    email, _ = bill_mail(bills_topic)
    inbox_documents.read_new(reader=Reader(ai.AIError("Refused.", status)))
    assert not rows(email)
    soon = timezone.now() + datetime.timedelta(minutes=10)
    inbox_documents.read_new(now=soon, reader=Reader(BILL))
    assert [r.kind for r in rows(email)] == ["bill"]


def test_an_email_the_service_fails_on_never_holds_up_the_next(
    world,
    bills_topic,
    monkeypatch,
):
    monkeypatch.setattr(inbox_documents, "MAX_EMAILS", 1)
    bad, _ = bill_mail(bills_topic)
    good, _ = bill_mail(bills_topic)
    inbox_documents.read_new(reader=Reader(ai.AIError("Busy.", 503)))
    inbox_documents.read_new(reader=Reader(BILL))
    assert rows(good) and not rows(bad)


def test_new_mail_waits_for_the_look_for_a_signed_ballot(
    world,
    bills_topic,
    monkeypatch,
):
    monkeypatch.setattr(inbox_documents, "SETTLE", datetime.timedelta(minutes=1))
    email, _ = bill_mail(bills_topic)
    inbox_documents.read_new(reader=Reader(BILL))
    assert not rows(email)
    later = timezone.now() + datetime.timedelta(minutes=2)
    inbox_documents.read_new(now=later, reader=Reader(BILL))
    assert rows(email)


def test_minutes_not_saved_keep_the_email_waiting(world, bills_topic):
    email, _ = bill_mail(bills_topic)
    inbox_documents.read_email(email, reader=Reader({"kind": "minutes", "confidence": 95}))
    assert left(email)


def test_a_file_blocked_when_it_is_opened_stays_on_record(
    world,
    bills_topic,
    monkeypatch,
):
    from documents.models import ScanResult

    email, att = bill_mail(bills_topic)
    monkeypatch.setattr("documents.scanning.scan", lambda f: (ScanResult.INFECTED, "test"))
    with pytest.raises(adding.AddError, match="malware"):
        inbox_documents.use(email, str(att.pk), actor=world["board"])
    assert AuditEvent.objects.filter(action="document.upload_blocked").count() == 1


def test_an_emailed_policy_is_saved_once_and_with_any_file(
    client,
    world,
    bills_topic,
    monkeypatch,
):
    from documents.models import InsurancePolicy

    monkeypatch.setattr("operations.declarations.ai_ready", lambda: False)
    email, att = bill_mail(bills_topic)
    policy = {"kind": "insurance_policy", "confidence": 95}
    inbox_documents.read_email(email, reader=Reader(policy))
    readings = {}
    for who in ("board", "manager"):
        inbox_documents.use(email, str(att.pk), actor=world[who])
        add_places.open_place(AddedDocument.objects.latest("pk"), "new", actor=world[who])
        readings[who] = DeclarationsReading.objects.latest("pk")
    codes = []
    for who in ("board", "manager"):
        client.force_login(world[who])
        form = {
            "reading": readings[who].pk,
            "kind": "property",
            "carrier": "Fictional Mutual",
            "coverage_cents": "750,000",
            "starts_on": "2026-07-01",
            "ends_on": "2027-07-01",
            "file": real_pdf("whole-policy.pdf"),  # not the page that was read
        }
        response = client.post(reverse("renewal_policy_new"), form)
        codes.append(response.status_code)
    assert codes == [302, 200] and "already filed this" in response.content.decode()
    assert InsurancePolicy.objects.count() == 1
    assert inbox.current_state(email) == InboxState.FILED
    [row] = inbox_documents.rows_for(email, world["board"])
    assert row.done and not row.started


# --- The review of the version rebuilt on main ---------------------------------------------------


def test_a_file_the_scanner_blocks_at_its_form_is_a_message(
    client, world, bills_topic, monkeypatch
):
    def blocked(*args, **kw):
        raise DocumentError("Fictional: flagged by the malware scanner.")

    email, att = bill_mail(bills_topic)
    inbox_documents.read_email(email, reader=Reader(BILL))
    monkeypatch.setattr(add_places, "open_place", blocked)
    client.force_login(world["board"])
    page = client.post(reverse("inbox_use", args=[email.pk]), {"document": att.pk}, follow=True)
    assert page.status_code == 200 and "flagged by the malware scanner" in page.content.decode()


def test_a_letter_the_board_sent_on_is_never_their_own(world):
    from community.models import Ownership

    board = world["board"]
    sender = _person(board)
    with system_access("test"):
        Ownership.objects.create(
            lot=world["lot_a"],
            person=sender,
            ownership_type="sole",
            start_date=datetime.date(2020, 1, 1),
        )
    email = mail(sender=board.email, people=[sender], text="A letter from a neighbor.")
    values = inbox_ui.new_item_prefill(email, "request", board)
    assert values["person"] is None and values["lot"] is None


def test_the_auditor_reads_no_email_with_a_private_items_paper(seats, world):
    _item, paper = _attached(seats)
    email = mail(subject="Fictional case letter")
    with system_access("t"):
        same = InboundAttachment(
            email=email, original_filename="letter.pdf", content_type="application/pdf"
        )
        same.size, same.sha256 = 10, paper.current_version.sha256
        same.scan_result = ScanResult.CLEAN
        same.save()
    other = mail(subject="Fictional question")
    seen = set(inbox_ui.visible_emails(world["auditor"]).values_list("pk", flat=True))
    assert email.pk not in seen and other.pk in seen


def test_a_postgrid_bill_by_email_keeps_its_warnings(world, bills_topic, monkeypatch):
    from comms import papermail_views

    email, _ = bill_mail(bills_topic, sender="stranger@else.example")
    reading = opened_bill(email, world["board"], monkeypatch)
    services.save_vendor(actor=world["board"], name="PostGrid")
    assert "email_sender" in papermail_views._postgrid_warnings(reading)
    shown = papermail_views._postgrid_context(reading, bills.bill_of(reading))["bill_cautions"]
    assert any("stranger@else.example" in words for words in shown)


# --- The outside review --------------------------------------------------------------------------


def test_the_worker_knows_the_name_of_the_reading_in_the_audit_log():
    """A process that loads only the worker's modules can record a reading."""
    code = (
        "import django; django.setup(); import comms.tasks, comms.inbox_documents; "
        "from audit import actions; assert 'inbox.document_read' in actions.ACTIONS"
    )
    done = subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr[-500:]


def test_a_bill_whose_file_is_ones_own_private_paper_is_closed(seats):
    _item, paper = _attached(seats)
    data = paper.current_version.file.read()
    with system_access("t"):
        reading = bills.upload(SimpleUploadedFile("bill.pdf", data), actor=seats[0])
    assert bills.attachment(reading).sha256 == paper.current_version.sha256
    assert bills.for_user(reading.pk, seats[0]) == reading
    assert bills.for_user(reading.pk, seats[2]) is None


@pytest.mark.parametrize("name", ["ballot.pdf", "ballot.txt"])
def test_a_ballot_known_only_by_its_printed_words_is_never_read(pw, inbox_on, monkeypatch, name):
    topic = InboxTopicAddress.objects.create(
        local_part="late", kind="bills", read_since=timezone.now() - datetime.timedelta(days=1)
    )
    monkeypatch.setattr(inbox_documents, "_share_left", lambda: True)
    monkeypatch.setattr(inbox_documents, "SETTLE", datetime.timedelta(0))
    words = f"My vote is yes. {pw['ref'].text}"
    pdf = name.endswith("pdf")
    file = text_pdf(name, [words]) if pdf else SimpleUploadedFile(name, words.encode())
    email = mail(topic=topic, hold=InboxHold.TOPIC, subject="My vote")
    attach(email, file, content_type="application/pdf" if pdf else "text/plain")
    read = Reader(BILL)
    inbox_documents.read_new(reader=read)
    # Nor when a person presses Read it again.
    inbox_documents.read_email(email, actor=pw["board"], reader=read)
    assert not read.sent and ["signed ballot" in r.note for r in rows(email)] == [True] * 2


def test_a_reading_asked_for_stops_when_the_person_lost_the_right(world, bills_topic):
    email, _att = bill_mail(bills_topic)
    read = Reader(BILL)
    with pytest.raises(PermissionDenied):
        inbox_documents.read_email(email, actor=world["auditor"], reader=read)
    assert not read.sent
