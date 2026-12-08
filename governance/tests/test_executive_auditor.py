"""The auditor never sees an executive session (owner 2026-12-08).

``meeting.view_executive`` (board, manager) opens an executive session's
meeting pages, minutes and packets; the auditor keeps board documents
(``document.view_board``) for the books, statements and ordinary board
records, and the board shares a specific document if an audit needs it.
Out of scope is 404."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import policy
from documents import services as documents
from documents.models import Document
from documents.tests.helpers import pdf
from governance import services as gov
from governance.models import Meeting

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(client):
    board = make_member(board=True)
    w = {
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory()]),
    }
    starts = timezone.now() + datetime.timedelta(days=10)
    w["executive"] = gov.create_meeting(
        title="Executive session (test)",
        kind="executive",
        starts_at=starts,
        location="Clubhouse",
        actor=board,
    )
    w["open"] = gov.create_meeting(
        title="Board meeting (test)",
        kind="board",
        starts_at=starts,
        location="Clubhouse",
        actor=board,
    )
    client.force_login(board)
    client.post(
        reverse("meeting_action", args=[w["executive"].pk, "minutes"]),
        {"how": "upload", "file": pdf(), "title": "Executive minutes (test)"},
    )
    w["executive"].refresh_from_db()
    w["exec_minutes"] = Document.objects.unscoped("t").get(pk=w["executive"].minutes_document_id)
    w["board_doc"] = documents.create_document(
        title="Reserve study (test)",
        category="other",
        visibility="board",
        file=pdf("reserve.pdf"),
        actor=board,
    )
    client.logout()
    return w


EXEC_PAGES = ("meeting_detail", "meeting_agenda", "meeting_live", "meeting_ics")


def test_only_the_board_and_the_manager_hold_meeting_view_executive(w):
    assert policy.can(w["board"], "meeting.view_executive")
    assert policy.can(w["manager"], "meeting.view_executive")
    assert not policy.can(w["auditor"], "meeting.view_executive")
    assert not policy.can(w["owner"], "meeting.view_executive")
    # The auditor keeps board documents for everything else.
    assert policy.can(w["auditor"], "document.view_board")


@pytest.mark.parametrize("name", EXEC_PAGES)
def test_the_auditor_gets_404_on_every_executive_session_page(client, w, name):
    client.force_login(w["auditor"])
    assert client.get(reverse(name, args=[w["executive"].pk])).status_code == 404


def test_the_packet_builder_refuses_the_auditor_before_looking_at_any_meeting(client, w):
    """Building packets is the board's and manager's (403 on every meeting), so an
    executive session's packet page says nothing either way; its packets are left
    out of the auditor's library with its minutes."""
    client.force_login(w["auditor"])
    for meeting in (w["executive"], w["open"]):
        assert client.get(reverse("meeting_packet", args=[meeting.pk])).status_code == 403


def test_the_auditor_still_opens_an_open_board_meeting(client, w):
    client.force_login(w["auditor"])
    page = client.get(reverse("meeting_detail", args=[w["open"].pk]))
    assert page.status_code == 200 and b"Board meeting (test)" in page.content


@pytest.mark.parametrize("who", ["board", "manager"])
def test_the_board_and_manager_still_open_the_executive_session(client, w, who):
    client.force_login(w[who])
    page = client.get(reverse("meeting_detail", args=[w["executive"].pk]))
    assert page.status_code == 200 and b"Executive session (test)" in page.content
    assert Document.objects.for_user(w[who]).filter(pk=w["exec_minutes"].pk).exists()


def test_the_meeting_list_leaves_executive_sessions_out_for_the_auditor(client, w):
    assert list(Meeting.objects.for_user(w["auditor"]).values_list("pk", flat=True)) == [
        w["open"].pk
    ]
    client.force_login(w["auditor"])
    page = client.get(reverse("meetings")).content.decode()
    assert "Executive session (test)" not in page


def test_the_auditor_cannot_open_an_executive_sessions_minutes(client, w):
    visible = Document.objects.for_user(w["auditor"])
    assert not visible.filter(pk=w["exec_minutes"].pk).exists()
    assert visible.filter(pk=w["board_doc"].pk).exists()  # ordinary board records stay
    client.force_login(w["auditor"])
    for name in ("document_detail", "document_download"):
        assert client.get(reverse(name, args=[w["exec_minutes"].pk])).status_code == 404, name
    assert client.get(reverse("document_detail", args=[w["board_doc"].pk])).status_code == 200
    assert "Executive minutes (test)" not in client.get(reverse("documents")).content.decode()


def test_owners_never_see_the_executive_session_or_its_minutes(client, w):
    client.force_login(w["owner"])
    assert client.get(reverse("meeting_detail", args=[w["executive"].pk])).status_code == 404
    assert client.get(reverse("document_detail", args=[w["exec_minutes"].pk])).status_code == 404


def test_an_executive_sessions_board_packet_is_left_out_for_the_auditor(client, w):
    from governance import packets

    packet = packets.build_packet(w["executive"], variant="board", actor=w["board"])
    assert not Document.objects.for_user(w["auditor"]).filter(pk=packet.document_id).exists()
    assert Document.objects.for_user(w["manager"]).filter(pk=packet.document_id).exists()
    client.force_login(w["auditor"])
    zip_url = reverse("meeting_packet_zip", args=[w["executive"].pk, packet.pk])
    assert client.get(zip_url).status_code == 404
    assert client.get(reverse("document_download", args=[packet.document_id])).status_code == 404
