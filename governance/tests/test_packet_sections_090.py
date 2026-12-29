"""The board packet's per-item sections, the owner packet with it, the
minutes of the previous meeting, the "packet ready" notice and the suggested
agenda (0.90.0, D197). Fictional data only."""

from __future__ import annotations

import datetime
import re
from datetime import timedelta

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from documents import services as documents
from documents.tests.helpers import pdf as pdf_upload
from governance import agenda, agenda_suggest, packet_notice, packet_sections, packets
from governance import services as gov
from governance.models import AgendaItem, MeetingPacket, PacketVariant

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

SECRET_TITLE = "Fictional dispute with the pool contractor"  # nosec B105 - a private agenda title, not a password


def _pdf(packet) -> str:
    with packet.version.file.open("rb") as f:
        return " ".join(pdf_text(f.read()).split())


@pytest.fixture
def world(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    board = make_member(board=True)
    second_lot = LotFactory(street_address="3 Board Lane")
    second = make_member(board=True, lots=[second_lot])
    owner_lot = LotFactory(street_address="9 Owner Way")
    owner = make_member(lots=[owner_lot])
    other_owner = make_member(lots=[LotFactory(street_address="11 Other Way")])
    previous = gov.create_meeting(
        title="May board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() - timedelta(days=30),
        actor=board,
    )
    gov.set_meeting_status(previous, "held", actor=board)
    minutes = documents.create_document(
        title="May minutes (draft)",
        category="minutes",
        visibility="owners",
        file=pdf_upload("may.pdf"),
        actor=board,
    )
    gov.attach_minutes(previous, minutes, actor=board)
    meeting = gov.create_meeting(
        title="June board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + timedelta(days=7),
        actor=board,
    )
    return {
        "board": board,
        "second": second,
        "second_lot": second_lot,
        "owner": owner,
        "owner_lot": owner_lot,
        "other_owner": other_owner,
        "previous": previous,
        "minutes": minutes,
        "meeting": meeting,
    }


def mock_clean_scan(packet):
    """The packet PDF itself passes the download rule in these tests."""
    from unittest import mock

    return mock.patch("documents.services.downloadable", return_value=True)


def _item(w, title, **kw):
    return agenda.add_item(title=title, meeting=w["meeting"], actor=w["board"], **kw)


def _budget(w):
    from ledger import services as ledger
    from operations.models import ExpenseCategory

    cat = ExpenseCategory.objects.create(code="5210", name="Landscaping (test)")
    last = ledger.create_budget(fiscal_year=2026, actor=w["board"])
    ledger.add_line(
        last,
        kind="expense",
        name="Landscaping",
        annual_cents=1_000_000,
        category=cat,
        actor=w["board"],
    )
    budget = ledger.create_budget(fiscal_year=2027, actor=w["board"])
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=1_200_000,
        income_source="assessments",
        actor=w["board"],
    )
    ledger.add_line(
        budget,
        kind="expense",
        name="Landscaping",
        annual_cents=1_200_000,
        category=cat,
        actor=w["board"],
    )
    from ledger.tests.budget_helpers import propose_collecting

    propose_collecting(budget, 1_200_000, actor=w["board"])
    from ledger import budget_versions

    budget_versions.ensure_balanced(budget, actor=w["board"])
    return budget


# --- The PDF: contents, minutes, sections ------------------------------------------------


def test_board_packet_sections(world):
    w = world
    budget = _budget(w)
    agenda.sync_sources()
    item = AgendaItem.objects.unscoped("test").get(source_key="budget", source_id=budget.pk)
    agenda.send_many_to_meeting([item.pk], w["meeting"], actor=w["board"])
    _item(
        w,
        "Pond fountain repair",
        description="Fictional quote of $900.",
        needs_decision=True,
        motion_text="Resolved, that the board repairs the fountain.",
    )
    _item(w, SECRET_TITLE, private=True, private_topic="legal")
    packet = packets.build_packet(
        w["meeting"], variant="board", minutes_id=w["minutes"].pk, actor=w["board"]
    )
    text = _pdf(packet)
    # Contents with page numbers, then the parts in the mockup's order.
    assert "Contents" in text and "1. Agenda" in text
    assert "Minutes of the previous meeting (May 16), for approval" in text
    assert "Tonight's minutes are written during the meeting and published after it." in text
    assert "Financial summary and statements" in text
    import re

    # (The governance calendar may put a topic first: numbers follow the agenda.)
    assert re.search(r"Item \d+: Adopt the FY2027 budget", text)
    # The budget's own details: by line, change from last year, assessment
    # effect and the draft owner notice.
    for words in (
        "Proposed budget by line",
        "Income: Assessments",
        "Expense: Landscaping",
        "FY2026",
        "Assessment effect",
        "Draft owner notice",
        "Subject: Proposed budget for",
    ):
        assert words in text, words
    # A manual item: its description and motion, then "open in the portal".
    assert re.search(r"Item \d+: Pond fountain repair", text)
    assert "Resolved, that the board repairs" in text
    assert packet_sections.OPEN_IN_PORTAL in text
    # The executive session: a separate, sealed section in the board packet.
    assert re.search(r"Executive session \(sealed\): Item E?\d+", text) and SECRET_TITLE in text
    assert "CONFIDENTIAL" in text
    # Page numbers: "Page x of n" footers and each contents line ends in one.
    assert "Page 1 of" in text


def test_contents_page_numbers_point_at_each_part(world):
    import io
    import re

    from pypdf import PdfReader

    _item(world, "Pond fountain repair")
    packet = packets.build_packet(world["meeting"], variant="board", actor=world["board"])
    with packet.version.file.open("rb") as f:
        reader = PdfReader(io.BytesIO(f.read()))
    pages = [" ".join(pdf_text(p.get_contents().get_data()).split()) for p in reader.pages]
    contents = pages[0]
    # Call to order (and any minutes item) come first: Pond is item 2 or 3.
    pond = re.search(r"(\d+)\. (Item \d+: Pond fountain repair)", contents)
    assert pond, contents
    for n, label in ((1, "Agenda"), (int(pond.group(1)), pond.group(2))):
        found = re.search(rf"{n}\. {re.escape(label)}\s+(\d+)", contents)
        assert found, (label, contents)
        page = int(found.group(1))
        assert f"{n}. {label}" in pages[page - 1], (label, page)


def test_owner_packet_has_public_items_only_and_no_board_content(world):
    _item(world, "Pond fountain repair", description="Fictional quote.")
    _item(world, SECRET_TITLE, private=True, private_topic="legal")
    packets.build_packet(world["meeting"], variant="board", owner_copy=True, actor=world["board"])
    world["meeting"].refresh_from_db()
    assert world["meeting"].owner_packet_with_board
    owner_packet = MeetingPacket.objects.get(meeting=world["meeting"], variant="owner")
    text = _pdf(owner_packet)
    assert "Owner packet" in text and re.search(r"Item \d+: Pond fountain repair", text)
    assert SECRET_TITLE not in text and "sealed" not in text
    assert "Receivables aging" not in text and "Open items" not in text
    assert "for approval" not in text  # owners get approved minutes only
    # Owners open the owner packet, never the board packet (404).
    from django.test import Client

    c = Client()
    c.force_login(world["owner"])
    board_packet = MeetingPacket.objects.get(meeting=world["meeting"], variant="board")
    assert c.get(reverse("document_download", args=[board_packet.document_id])).status_code == 404
    page = c.get(reverse("meeting_detail", args=[world["meeting"].pk])).content.decode()
    assert SECRET_TITLE not in page


def test_auditor_copy_has_no_executive_section(world):
    _item(world, "Pond fountain repair")
    _item(world, SECRET_TITLE, private=True, private_topic="legal")
    packets.build_packet(world["meeting"], variant="board", actor=world["board"])
    copy = MeetingPacket.objects.get(meeting=world["meeting"], variant=PacketVariant.AUDITOR)
    text = _pdf(copy)
    assert re.search(r"Item \d+: Pond fountain repair", text)
    assert SECRET_TITLE not in text and "sealed" not in text


def test_an_own_matter_goes_to_the_board_and_the_recused_member_gets_a_copy(world, client):
    """Coordinator's decision (0.90.0): the board packet carries an own-matter
    item's details; the member recused from it (D65) gets their own copy
    without them, the library serves them that copy, and the full packet is
    404 for them. The audit names which member a copy was built for (id)."""
    doc = documents.create_document(
        title="Fictional survey of the fence line",
        category="other",
        visibility="board",
        file=pdf_upload("survey.pdf"),
        actor=world["board"],
    )
    _item(
        world,
        "Fictional fence question",
        subject_lot=world["second_lot"],
        description="Private details.",
        document_ids=[doc.pk],
    )
    _item(world, "Pond fountain repair", description="Fountain details.")
    full = packets.build_packet(world["meeting"], variant="board", actor=world["board"])
    assert "Private details." in _pdf(full) and "recused" not in _pdf(full)
    mine = MeetingPacket.objects.get(meeting=world["meeting"], variant="recused")
    assert mine.member == world["second"]
    text = _pdf(mine)
    assert "Private details." not in text and "You're recused from this item" in text
    assert "Fountain details." in text  # the rest of the packet is there
    assert doc.pk not in {i.document_id for i in mine.items.all()}
    event = AuditEvent.objects.filter(
        action="meeting.packet_built", metadata__variant="recused"
    ).get()
    assert event.metadata["member"] == world["second"].pk
    # The recused member: the full packet is 404, their copy is what they get.
    client.force_login(world["second"])
    assert client.get(reverse("document_download", args=[full.document_id])).status_code == 404
    assert (
        client.get(reverse("meeting_packet_zip", args=[world["meeting"].pk, full.pk])).status_code
        == 404
    )
    assert packets.visible_packets(world["second"], world["meeting"])["board"].pk == mine.pk
    # The other members: the full packet, never someone else's copy.
    assert packets.visible_packets(world["board"], world["meeting"])["board"].pk == full.pk
    client.force_login(world["board"])
    assert client.get(reverse("document_download", args=[full.document_id])).status_code == 200
    assert client.get(reverse("document_download", args=[mine.document_id])).status_code == 404


def test_item_documents_are_listed_and_bundled_unscanned_never(world):
    doc = documents.create_document(
        title="Fountain quote",
        category="financial",
        visibility="owners",
        file=pdf_upload("q.pdf"),
        actor=world["board"],
    )
    board_doc = documents.create_document(
        title="Counsel memo (fictional)",
        category="other",
        visibility="board",
        file=pdf_upload("m.pdf"),
        actor=world["board"],
    )
    _item(world, "Pond fountain repair", document_ids=[doc.pk, board_doc.pk])
    packets.build_packet(world["meeting"], variant="board", owner_copy=True, actor=world["board"])
    board = MeetingPacket.objects.get(meeting=world["meeting"], variant="board")
    roles = {i.document_id: i.role for i in board.items.all()}
    assert roles == {doc.pk: "item", board_doc.pk: "item"}
    assert "Documents for this item" in _pdf(board)
    owner = MeetingPacket.objects.get(meeting=world["meeting"], variant="owner")
    assert {i.document_id for i in owner.items.all()} == {doc.pk}  # owner-wide only
    assert "Counsel memo" not in _pdf(owner)


def test_minutes_default_to_the_last_unapproved_draft(world):
    assert packets.default_draft_minutes(world["board"], world["meeting"]) == world["minutes"]
    gov.approve_minutes(world["previous"], actor=world["board"])
    assert packets.default_draft_minutes(world["board"], world["meeting"]) is None
    from governance.packet_views import PacketForm

    form = PacketForm(user=world["board"], meeting=world["meeting"], variant="board")
    assert form.fields["minutes"].label == "Minutes of the previous meeting, for approval"
    assert "Tonight's minutes are written during the meeting" in form.fields["minutes"].help_text


def test_records_past_retention_section(world, monkeypatch):
    from community.rules import AFTER_DATE
    from documents import retention

    doc = documents.create_document(
        title="Old fictional invoice file",
        category="financial",
        visibility="board",
        file=pdf_upload("old.pdf"),
        actor=world["board"],
    )
    due = retention.DueVersion(
        version=doc.current_version,
        document=doc,
        basis=AFTER_DATE,
        years=7,
        kept_until=datetime.date(2026, 1, 1),
    )
    monkeypatch.setattr(retention, "due", lambda today=None: [due])
    agenda.add_item(
        title="Records past their retention period",
        meeting=world["meeting"],
        source=("records_retention", 2026),
        actor=world["board"],
    )
    text = _pdf(packets.build_packet(world["meeting"], variant="board", actor=world["board"]))
    assert "Old fictional invoice file" in text and "eligible since January 1, 2026" in text
    assert "Proposed action: Dispose of (proposed)" in text
    owner = packet_sections.Context(world["meeting"], world["owner"], "owner", timezone.localdate())
    item = AgendaItem.objects.unscoped("test").get(source_key="records_retention")
    _summary, paras = packet_sections.DETAILS["records_retention"](item, owner)
    assert "Old fictional invoice file" not in str(paras)  # owners: a count


def test_every_agenda_source_has_a_section():
    """Every approval source and governance-calendar topic, and the keys the
    agenda adds itself (owners' topics, ARC requests, records), has its own
    details or the common "open in the portal" line by design."""
    from governance import agenda_sources, govcal

    keys = set(agenda_sources.SOURCES) | {f"govcal:{k}" for k in govcal.TOPICS}
    keys |= {"topic_request", "arc_request", "arc_appeal", "records_retention"}
    for key in keys:
        item = AgendaItem(source_key=key, kind="other", title="x")
        assert packet_sections.details_for(item) is not None, key


# --- ARC request -------------------------------------------------------------------------


def test_arc_request_section_lists_scanned_files_only(world):
    from arc import services as arc
    from documents.attachments import _owner_key
    from documents.models import Attachment

    for key, value in (("arc.review_days", "45"), ("arc.approvals_required", "1")):
        community.set_rule(key=key, value=value, citation="Declaration 9.3", actor=SYSTEM)
    req = arc.create_request(
        lot=world["owner_lot"],
        title="Rear fence",
        description="Fictional 4 ft fence",
        actor=world["owner"],
    )
    owner_type, owner_id = _owner_key(req)
    for name, scan in (("plans.pdf", "clean"), ("photo.jpg", "unscanned")):
        Attachment.objects.create(
            owner_type=owner_type,
            owner_id=owner_id,
            original_filename=name,
            file=SimpleUploadedFile(name, b"x"),
            content_type="application/pdf",
            size=2048,
            sha256="0" * 64,
            scan_result=scan,
            uploaded_by=world["owner"],
        )
    item = agenda.add_item(
        title=f"ARC request #{req.pk}: Rear fence",
        subject_lot=world["owner_lot"],
        meeting=world["meeting"],
        source=("arc_request", req.pk),
        actor=world["board"],
    )
    assert item.private and item.source_key == "arc_request"
    text = _pdf(packets.build_packet(world["meeting"], variant="board", actor=world["board"]))
    assert "Executive session (sealed)" in text and "Fictional 4 ft fence" in text
    assert "plans.pdf" in text and "photo.jpg" not in text
    assert "1 file(s) not listed: waiting for a clean malware scan" in text
    for words in ("Committee recommendation", "Neighbor sign-offs", "Rule citations", "Deadline"):
        assert words in text


def test_arc_plans_are_bundled_in_the_zip_under_the_item(world, client):
    from arc import services as arc
    from documents.attachments import _owner_key
    from documents.models import Attachment

    req = arc.create_request(
        lot=world["owner_lot"], title="Shed", description="Fictional shed", actor=world["owner"]
    )
    owner_type, owner_id = _owner_key(req)
    for name, scan in (("plans.pdf", "clean"), ("photo.jpg", "unscanned")):
        Attachment.objects.create(
            owner_type=owner_type,
            owner_id=owner_id,
            original_filename=name,
            file=SimpleUploadedFile(name, b"%PDF-1.4 fictional"),
            content_type="application/pdf",
            size=18,
            sha256="0" * 64,
            scan_result=scan,
            uploaded_by=world["owner"],
        )
    agenda.add_item(
        title=f"ARC request #{req.pk}: Shed",
        subject_lot=world["owner_lot"],
        meeting=world["meeting"],
        source=("arc_request", req.pk),
        actor=world["board"],
    )
    packet = packets.build_packet(world["meeting"], variant="board", actor=world["board"])
    assert len(packet.item_files) == 1
    # The one left out joins once it is clean: the portal's own packet is built again (#741).
    assert packets.item_file_ids(world["meeting"]) == [packet.item_files[0]["attachment"]]
    late = Attachment.objects.create(
        owner_type=owner_type,
        owner_id=owner_id,
        original_filename="later.pdf",
        file=SimpleUploadedFile("later.pdf", b"%PDF-1.4 fictional"),
        content_type="application/pdf",
        size=18,
        sha256="0" * 64,
        scan_result="clean",
        uploaded_by=world["owner"],
    )
    assert late.pk in packets.item_file_ids(world["meeting"])
    from governance.tests.test_packets import _zip

    with mock_clean_scan(packet):
        client.force_login(world["board"])
        names = _zip(client, packet).namelist()
    assert any(n.startswith("item-") and n.endswith("plans.pdf") for n in names), names
    assert not any("photo" in n for n in names)


# --- The packet-ready notice --------------------------------------------------------------


def test_board_is_told_once_when_the_packet_is_ready(world):
    community.set_rule(
        key="meeting.packet_notice_days", value="10", citation="Bylaws 4.2", actor=SYSTEM
    )
    assert packet_notice.send_due() == 0  # no packet yet
    _item(world, SECRET_TITLE, private=True, private_topic="legal")
    packets.build_packet(world["meeting"], variant="board", actor=world["board"])
    mail.outbox.clear()
    with_board = packet_notice.send_due()
    assert with_board == 1
    assert packet_notice.send_due() == 0  # once per meeting
    world["meeting"].refresh_from_db()
    assert world["meeting"].packet_ready_notified_at is not None
    event = AuditEvent.objects.filter(action="meeting.packet_ready_sent").get()
    assert event.metadata["recipients"] == 2 and event.metadata["days"] == 10


def test_the_notice_waits_for_its_day_and_names_no_item(world, django_capture_on_commit_callbacks):
    community.set_rule(
        key="meeting.packet_notice_days", value="3", citation="Bylaws 4.2", actor=SYSTEM
    )
    _item(world, SECRET_TITLE, private=True, private_topic="legal")
    packets.build_packet(world["meeting"], variant="board", actor=world["board"])
    assert packet_notice.send_due() == 0  # the meeting is 7 days away
    later = timezone.now() + timedelta(days=5)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert packet_notice.send_due(later) == 1
    sent = [m for m in mail.outbox if "Board packet ready" in m.subject]
    to = {a for m in sent for a in m.to}
    assert world["board"].email in to and world["second"].email in to
    assert world["owner"].email not in to
    assert all(SECRET_TITLE not in m.subject + m.body for m in sent)
    community.set_rule(key="meeting.packet_notice_days", value="0", citation="", actor=SYSTEM)
    assert packet_notice.due_meetings(later) == []  # 0 switches it off


def test_the_rule_is_on_the_setup_wizard():
    from community import setup
    from community.rules import REGISTRY

    spec = REGISTRY["meeting.packet_notice_days"]
    assert spec.cited and spec.group in {g for s in setup.STEPS for g in s.groups}


# --- Suggested agenda ----------------------------------------------------------------------


def test_suggestions_and_adding_them(world):
    req = agenda.request_topic(
        lot=world["owner_lot"], title="Fictional speed bumps", actor=world["owner"]
    )
    with system_access("t"):
        old = AgendaItem.objects.create(
            kind="other", title="Fictional tree removal", meeting=world["previous"], position=1
        )
    found = {s.key: s for s in agenda_suggest.suggestions(world["meeting"], world["board"])}
    assert f"topic:{req.pk}" in found and f"tabled:{old.pk}" in found
    agenda_suggest.add(
        world["meeting"], [f"topic:{req.pk}", f"tabled:{old.pk}"], actor=world["board"]
    )
    titles = {i.title for i in agenda.meeting_items(world["meeting"])}
    assert {"Fictional speed bumps", "Fictional tree removal"} <= titles
    assert agenda_suggest.suggestions(world["meeting"], world["board"]) == [] or all(
        s.key not in (f"topic:{req.pk}", f"tabled:{old.pk}")
        for s in agenda_suggest.suggestions(world["meeting"], world["board"])
    )


def test_arc_request_near_its_deadline_is_suggested_but_not_to_its_owner(world):
    from arc import services as arc

    for key, value in (("arc.review_days", "10"), ("arc.approvals_required", "1")):
        community.set_rule(key=key, value=value, citation="Declaration 9.3", actor=SYSTEM)
    manager = make_member(roles=[Role.MANAGER])
    lot = world["second_lot"]
    own = arc.create_request(lot=lot, title="Own shed", description="x", actor=world["second"])
    other = arc.create_request(
        lot=world["owner_lot"], title="Fence", description="x", actor=world["owner"]
    )
    for req, by in ((own, world["second"]), (other, world["owner"])):
        arc.ARC.apply(req, "submit", actor=by)
        arc.ARC.apply(req, "accept", actor=manager)
    keys = {s.key for s in agenda_suggest.suggestions(world["meeting"], world["second"])}
    assert f"arc:{other.pk}" in keys and f"arc:{own.pk}" not in keys
    agenda_suggest.add(world["meeting"], [f"arc:{other.pk}"], actor=world["board"])
    item = AgendaItem.objects.unscoped("test").get(source_key="arc_request", source_id=other.pk)
    assert item.private and item.meeting_id == world["meeting"].pk


def test_only_the_board_adds_suggestions(world, client):
    req = agenda.request_topic(lot=world["owner_lot"], title="Fictional pool", actor=world["owner"])
    manager = make_member(roles=[Role.MANAGER])
    with pytest.raises(PermissionDenied):
        agenda_suggest.add(world["meeting"], [f"topic:{req.pk}"], actor=manager)
    for who in (world["owner"], world["other_owner"]):
        client.force_login(who)
        response = client.post(
            reverse("meeting_agenda", args=[world["meeting"].pk]),
            {"action": "add_suggested", "suggested": [f"topic:{req.pk}"]},
        )
        assert response.status_code in (403, 404)
    assert agenda_suggest.suggestions(world["meeting"], world["owner"]) == []
    client.force_login(world["board"])
    page = client.get(reverse("meeting_detail", args=[world["meeting"].pk]) + "?step=agenda")
    assert 'data-testid="suggested-agenda"' in page.content.decode()


def test_the_agenda_step_query_budget(world, client, django_assert_max_num_queries):
    for n in range(3):
        agenda.request_topic(
            lot=world["owner_lot"], title=f"Fictional topic {n}", actor=world["owner"]
        )
    client.force_login(world["board"])
    url = reverse("meeting_detail", args=[world["meeting"].pk]) + "?step=agenda"
    client.get(url)
    with django_assert_max_num_queries(260):
        assert client.get(url).status_code == 200


def test_packet_build_query_budget_does_not_grow_per_manual_item(world, django_assert_num_queries):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    _item(world, "Fictional item 1")
    with CaptureQueriesContext(connection) as one:
        packets.build_packet(world["meeting"], variant="board", actor=world["board"])
    for n in range(2, 6):
        _item(world, f"Fictional item {n}")
    with CaptureQueriesContext(connection) as five:
        packets.build_packet(world["meeting"], variant="board", actor=world["board"])
    # Each manual item costs a few reads (own matter, its documents), not more.
    assert len(five) - len(one) <= 4 * 12, (len(one), len(five))
