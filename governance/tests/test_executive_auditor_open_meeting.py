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
    # The public minutes and the board packet of an open meeting stay.
    assert w["pub"].document_id not in ids
    assert w["packet"].document_id not in ids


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


def test_the_board_packet_zip_drops_private_attachments_for_the_auditor(client, w):
    client.force_login(w["auditor"])
    url = reverse("meeting_packet_zip", args=[w["meeting"].pk, w["packet"].pk])
    response = client.get(url)
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
    names = archive.namelist()
    assert not any("history" in n for n in names), names
    assert any("memo" in n for n in names) and any("summary" in n for n in names), names
    notice = archive.read("NOT-INCLUDED.txt").decode()
    assert "no longer available to you" in notice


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
