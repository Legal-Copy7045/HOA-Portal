"""0.85.0 review M1: the auditor never reads executive-session content filed
for an OPEN board meeting.

Publishing a regular board meeting with a private item files a separate
"Executive session minutes" PDF in the board folder, and documents attached
only to private agenda items ride along in the board packet. Both belong to
the executive session: ``meeting.view_executive`` (board, manager) reads
them; the auditor (``document.view_board`` only) gets 404 or nothing in the
library, search, downloads and the packet's .zip."""

from __future__ import annotations

import datetime
import io
import zipfile

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from documents import services as documents
from documents.models import Document, executive_session_document_ids
from documents.tests.helpers import pdf
from governance import agenda, packets
from governance import services as gov
from governance.models import Meeting

pytestmark = pytest.mark.django_db

PRIVATE_TITLE = "Quokka collections matter"
PRIVATE_ATTACHMENT = "Quokka payment history"
SHARED_ATTACHMENT = "Quokka shared memo"
PUBLIC_ATTACHMENT = "Pavement bid summary"
EXEC_TITLE = "Executive session minutes: Regular board meeting"


def _votes(item):
    eligible, _excluded = agenda.voters(item)
    return {p.pk: "approve" for p in eligible}


@pytest.fixture
def w(django_capture_on_commit_callbacks):
    board = [make_member(board=True, lots=[LotFactory()]) for _ in range(3)]
    w = {
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory()]),
    }
    meeting = gov.create_meeting(
        title="Regular board meeting (test)",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=board[0],
    )
    w["meeting"] = meeting

    def doc(title, visibility="board"):
        return documents.create_document(
            title=title,
            category="other",
            visibility=visibility,
            file=pdf(f"{title.split()[-1].lower()}.pdf"),
            actor=board[0],
        )

    w["private_doc"] = doc(PRIVATE_ATTACHMENT)
    w["shared_doc"] = doc(SHARED_ATTACHMENT)
    w["public_doc"] = doc(PUBLIC_ATTACHMENT)
    w["owners_doc"] = doc("Quokka owners notice", visibility="owners")
    public = agenda.add_item(
        title="Repave the entrance",
        meeting=meeting,
        needs_decision=True,
        document_ids=[w["public_doc"].pk, w["shared_doc"].pk],
        actor=board[0],
    )
    private = agenda.add_item(
        title=PRIVATE_TITLE,
        meeting=meeting,
        needs_decision=True,
        private=True,
        private_topic="collections",
        document_ids=[w["private_doc"].pk, w["shared_doc"].pk, w["owners_doc"].pk],
        actor=board[0],
    )
    # The board packet (built before the meeting) bundles every item's attachments.
    w["packet"] = packets.build_packet(
        meeting,
        variant="board",
        actor=board[0],
        attachment_ids=[w["private_doc"].pk, w["shared_doc"].pk, w["public_doc"].pk],
    )
    Meeting.objects.filter(pk=meeting.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=5)
    )
    meeting.refresh_from_db()
    agenda.record_meeting_votes(public, votes=_votes(public), actor=board[0])
    agenda.record_meeting_votes(private, votes=_votes(private), actor=board[0])
    gov.set_meeting_status(meeting, "held", actor=board[0])
    meeting.refresh_from_db()
    with django_capture_on_commit_callbacks(execute=True):
        w["pub"] = agenda.publish(meeting, actor=board[0])
    assert w["pub"].private_document_id is not None
    w["exec_minutes"] = Document.objects.unscoped("t").get(pk=w["pub"].private_document_id)
    return w


def test_the_executive_session_documents_of_an_open_meeting_are_listed(w):
    ids = set(executive_session_document_ids())
    assert w["exec_minutes"].pk in ids
    assert w["private_doc"].pk in ids
    # Also on a public item, or readable by every owner: not executive-session only.
    assert w["shared_doc"].pk not in ids
    assert w["public_doc"].pk not in ids
    assert w["owners_doc"].pk not in ids
    # The public minutes stay; the full board packet (it lists the private item)
    # is replaced by its copy without the executive session.
    assert w["pub"].document_id not in ids
    assert w["packet"].document_id in ids


def test_the_auditor_gets_404_on_the_executive_session_minutes_and_private_attachments(client, w):
    visible = Document.objects.for_user(w["auditor"])
    client.force_login(w["auditor"])
    for doc in (w["exec_minutes"], w["private_doc"]):
        assert not visible.filter(pk=doc.pk).exists()
        for name in ("document_detail", "document_download"):
            assert client.get(reverse(name, args=[doc.pk])).status_code == 404, name
    # Ordinary board records and the public minutes stay readable.
    for doc in (w["shared_doc"], w["public_doc"]):
        assert client.get(reverse("document_detail", args=[doc.pk])).status_code == 200
    assert visible.filter(pk=w["pub"].document_id).exists()


def test_the_auditor_finds_nothing_in_the_library_or_search(client, w):
    client.force_login(w["auditor"])
    library = client.get(reverse("documents") + "?q=Quokka").content.decode()
    found = client.get(reverse("search") + "?q=Quokka").content.decode()
    for page in (library, found):
        assert EXEC_TITLE not in page
        assert PRIVATE_ATTACHMENT not in page
    assert SHARED_ATTACHMENT in library
    folder = w["exec_minutes"].folder_id
    board_folder = client.get(reverse("documents") + f"?folder={folder}").content.decode()
    assert EXEC_TITLE not in board_folder and PRIVATE_ATTACHMENT not in board_folder


def _auditor_copy(w):
    from governance.models import MeetingPacket

    return MeetingPacket.objects.get(meeting=w["meeting"], variant="auditor")


def _pdf_text(packet) -> str:
    with packet.version.file.open("rb") as f:
        return f.read().decode("latin-1")


def test_the_auditor_gets_the_board_packet_without_the_executive_session(client, w):
    """The board packet lists the private item and its attachment; the auditor
    gets the same packet without either (owner 2026-12-08: executive-session
    content is hidden from the auditor)."""
    copy = _auditor_copy(w)
    text = _pdf_text(copy)
    assert PRIVATE_TITLE not in text and PRIVATE_ATTACHMENT not in text
    assert "Repave the entrance" in text
    assert SHARED_ATTACHMENT in text and PUBLIC_ATTACHMENT in text
    assert "Executive session: confidential matters" in text
    assert "CONFIDENTIAL" in text  # still the board's packet otherwise
    full = _pdf_text(w["packet"])
    assert PRIVATE_TITLE in full and PRIVATE_ATTACHMENT in full
    assert {i.document_id for i in copy.items.all()} == {
        w["shared_doc"].pk,
        w["public_doc"].pk,
    }
    assert AuditEvent.objects.filter(
        action="meeting.packet_built", metadata__variant="auditor"
    ).exists()


def test_the_auditor_reaches_only_the_copy(client, w):
    from governance.packets import visible_packets

    copy = _auditor_copy(w)
    shown = visible_packets(w["auditor"], w["meeting"])
    assert shown["board"].pk == copy.pk
    client.force_login(w["auditor"])
    for name in ("document_detail", "document_download"):
        assert client.get(reverse(name, args=[w["packet"].document_id])).status_code == 404
    full_zip = reverse("meeting_packet_zip", args=[w["meeting"].pk, w["packet"].pk])
    assert client.get(full_zip).status_code == 404
    page = client.get(reverse("meeting_detail", args=[w["meeting"].pk])).content.decode()
    assert reverse("document_download", args=[copy.document_id]) in page
    assert reverse("document_download", args=[w["packet"].document_id]) not in page
    assert PRIVATE_TITLE not in page
    folder = client.get(
        reverse("documents") + f"?folder={w['packet'].document.folder_id}"
    ).content.decode()
    assert "Board packet (without the executive session)" in folder


def test_the_auditors_packet_zip_leaves_out_private_attachments(client, w):
    copy = _auditor_copy(w)
    client.force_login(w["auditor"])
    url = reverse("meeting_packet_zip", args=[w["meeting"].pk, copy.pk])
    response = client.get(url)
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
    names = archive.namelist()
    assert not any("history" in n for n in names), names
    assert any("memo" in n for n in names) and any("summary" in n for n in names), names


@pytest.mark.parametrize("who", ["board", "manager"])
def test_the_board_and_manager_get_the_full_packet_and_never_the_copy(client, w, who):
    from governance.packets import visible_packets

    user = w["board"][1] if who == "board" else w["manager"]
    copy = _auditor_copy(w)
    assert visible_packets(user, w["meeting"])["board"].pk == w["packet"].pk
    client.force_login(user)
    assert client.get(reverse("document_detail", args=[copy.document_id])).status_code == 404
    page = client.get(reverse("meeting_detail", args=[w["meeting"].pk])).content.decode()
    assert reverse("document_download", args=[w["packet"].document_id]) in page


def test_a_board_packet_with_nothing_private_gets_no_copy(w):
    from governance.models import MeetingPacket
    from governance.packets import visible_packets

    other = gov.create_meeting(
        title="Quiet board meeting (test)",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=w["board"][0],
    )
    packet = packets.build_packet(
        other, variant="board", actor=w["board"][0], attachment_ids=[w["public_doc"].pk]
    )
    assert not MeetingPacket.objects.filter(meeting=other, variant="auditor").exists()
    assert visible_packets(w["auditor"], other)["board"].pk == packet.pk


def test_the_builder_never_offers_the_copy_and_refuses_it(w):
    with pytest.raises(packets.PacketError):
        packets.build_packet(w["meeting"], variant="auditor", actor=w["board"][0])


@pytest.mark.parametrize("who", ["board", "manager"])
def test_the_board_and_the_manager_still_read_it(client, w, who):
    user = w["board"][1] if who == "board" else w["manager"]
    visible = Document.objects.for_user(user)
    for doc in (w["exec_minutes"], w["private_doc"]):
        assert visible.filter(pk=doc.pk).exists()
    client.force_login(user)
    page = client.get(reverse("document_detail", args=[w["exec_minutes"].pk]))
    assert page.status_code == 200
    folder = w["exec_minutes"].folder_id
    listing = client.get(reverse("documents") + f"?folder={folder}").content.decode()
    assert EXEC_TITLE in listing
    assert client.get(reverse("document_download", args=[w["private_doc"].pk])).status_code == 200
    url = reverse("meeting_packet_zip", args=[w["meeting"].pk, w["packet"].pk])
    response = client.get(url)
    names = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content))).namelist()
    assert any("history" in n for n in names), names


def test_owners_never_see_them(client, w):
    client.force_login(w["owner"])
    for doc in (w["exec_minutes"], w["private_doc"]):
        assert client.get(reverse("document_detail", args=[doc.pk])).status_code == 404


def test_the_auditors_refused_download_is_not_recorded_as_a_download(client, w):
    from audit.models import AuditEvent

    client.force_login(w["auditor"])
    before = AuditEvent.objects.filter(action="document.downloaded", actor=w["auditor"]).count()
    client.get(reverse("document_download", args=[w["exec_minutes"].pk]))
    after = AuditEvent.objects.filter(action="document.downloaded", actor=w["auditor"]).count()
    assert after == before
