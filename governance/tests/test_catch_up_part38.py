"""Catch-up 0.179.6 (#606): a board-only document on a private agenda item stays closed in
the library to the member whose own matter the item is. Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from core.scoping import system_access
from documents.models import Document, Visibility
from governance import agenda, live_minutes, packet_sections
from governance.models import AgendaItem
from governance.tests.test_catch_up_part37 import _private_own
from governance.tests.test_catch_up_part37 import seats as seats
from governance.tests.test_live_meeting_090 import _client
from governance.tests.test_vote_record import board as board

pytestmark = pytest.mark.django_db


def _attached(seats):
    item, _decision = _private_own(seats)
    paper = agenda._file_pdf(
        live_minutes._pdf("Fictional case letter", "Fictional details."),
        title="Fictional case letter",
        filename="letter.pdf",
        folder=agenda._folder(agenda.BOARD_FOLDER, Visibility.BOARD),
        earlier=None,
        actor=seats[0],
        request=None,
    )
    item.documents.add(paper)
    return item, paper


def _sees(user, paper) -> bool:
    return Document.objects.for_user(user).filter(pk=paper.pk).exists()


def test_a_paper_of_ones_own_private_item_is_closed_in_the_library(seats):
    _item, paper = _attached(seats)
    assert _sees(seats[0], paper) and not _sees(seats[2], paper)
    for name in ("document_detail", "document_download"):
        assert _client(seats[2]).get(reverse(name, args=[paper.pk])).status_code == 404
    assert _client(seats[0]).get(reverse("document_detail", args=[paper.pk])).status_code == 200
    page = _client(seats[2]).get(reverse("documents")).content.decode()
    assert paper.title not in page


def test_it_comes_back_with_a_public_item_or_when_the_matter_is_no_longer_theirs(seats):
    item, paper = _attached(seats)
    with system_access("t"):
        public = AgendaItem.objects.exclude(pk=item.pk).first() or AgendaItem.objects.create(
            title="Fictional public item", created_by=seats[0]
        )
        AgendaItem.objects.filter(pk=public.pk).update(private=False)
        public.documents.add(paper)
    assert _sees(seats[2], paper)
    with system_access("t"):
        public.documents.remove(paper)
    assert not _sees(seats[2], paper)
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=seats[0].test_lot)
    assert _sees(seats[2], paper) and not _sees(seats[0], paper)


def test_a_packet_made_by_that_member_still_holds_the_paper_for_the_others(seats):
    item, paper = _attached(seats)
    ctx = packet_sections.Context(
        meeting=None,
        actor=seats[2],
        audience=packet_sections.BOARD,
        as_of=timezone.localdate(),
    )
    assert packet_sections.item_documents(item, ctx) == [paper]


def test_it_stays_readable_with_another_private_item_they_read_and_only_board_papers_close(seats):
    """Stand-in SIR-4721, SIR-4722."""
    _item, paper = _attached(seats)
    with system_access("t"):
        other = AgendaItem.objects.create(
            title="Fictional contract", private=True, created_by=seats[0]
        )
        other.documents.add(paper)
    assert _sees(seats[2], paper)
    with system_access("t"):
        AgendaItem.objects.filter(pk=other.pk).update(state="withdrawn")
    assert not _sees(seats[2], paper)
    with system_access("t"):
        Document.objects.filter(pk=paper.pk).update(
            visibility=Visibility.LOT, lot=seats[2].test_lot
        )
    assert _sees(seats[2], paper)


def test_a_rebuild_keeps_what_is_withheld_from_its_builder_since(seats, monkeypatch):
    """Stand-in SIR-4720: the rebuild was refused, so the full packet stayed theirs."""
    from governance import packets
    from governance.models import MeetingPacket
    from governance.tests.test_live_meeting_090 import _meeting

    item, paper = _attached(seats)
    meeting = _meeting(seats[0])
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=None, meeting=meeting)
        packet = packets.build_packet(
            meeting, variant="board", attachment_ids=[paper.pk], actor=seats[2]
        )
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=seats[2].test_lot)
        assert not _sees(seats[2], paper)
        assert packets.rebuild_for_new_recusals(meeting.pk)
        assert MeetingPacket.objects.filter(
            meeting=meeting, variant="recused", member=seats[2]
        ).exists()
    assert not _sees(seats[2], packet.document)


@pytest.mark.parametrize("builder", [0, 2])
def test_a_packet_never_hands_a_member_a_paper_withheld_from_them(seats, builder):
    """0.179.6 review, SEC-001: executive minutes of their own matter, on another meeting's
    item that is not theirs, whoever builds the packet."""
    from governance import packets
    from governance.models import MeetingPacket
    from governance.models_live import MinutesWithheld
    from governance.tests.test_live_meeting_090 import _meeting

    item, paper = _attached(seats)
    meeting = _meeting(seats[0])
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=None, meeting=meeting)
        MinutesWithheld.objects.create(document=paper, member=seats[2])
        packet = packets.build_packet(meeting, variant="board", actor=seats[builder])
        assert paper.pk in set(packet.items.values_list("document_id", flat=True))
        [copy] = MeetingPacket.objects.filter(meeting=meeting, variant="recused")
        assert copy.member == seats[2]
        assert paper.pk not in set(copy.items.values_list("document_id", flat=True))
        assert not packets.rebuild_for_new_recusals(meeting.pk)
    assert _sees(seats[2], copy.document) and not _sees(seats[2], packet.document)
    assert _sees(seats[0], packet.document)


def test_the_retention_item_names_no_record_withheld_from_a_reader(seats, monkeypatch):
    """0.179.6 review, SEC-002."""
    import datetime

    from community.rules import AFTER_DATE
    from documents import retention

    _item, paper = _attached(seats)
    due = retention.DueVersion(
        version=paper.current_version,
        document=paper,
        basis=AFTER_DATE,
        years=7,
        kept_until=datetime.date(2026, 1, 1),
    )
    monkeypatch.setattr(retention, "due", lambda today=None: [due])
    for actor in (seats[0], seats[2]):
        ctx = packet_sections.Context(None, actor, packet_sections.BOARD, timezone.localdate())
        _summary, paras = packet_sections.DETAILS["records_retention"](None, ctx)
        assert paper.title not in str(paras) and "own matter" in str(paras)


def test_a_copy_that_lists_a_paper_withheld_since_is_made_again(seats):
    """0.179.6 second look, SIR-651 and SIR-653: also the draft minutes for approval."""
    from governance import packets
    from governance.models import MeetingPacket
    from governance.models_live import MinutesWithheld
    from governance.tests.test_live_meeting_090 import _meeting

    item, paper = _attached(seats)
    meeting = _meeting(seats[0])
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(meeting=meeting)
        Document.objects.filter(pk=paper.pk).update(category="minutes")
        item.documents.clear()
        packets.build_packet(meeting, variant="board", minutes_id=paper.pk, actor=seats[0])
        copies = MeetingPacket.objects.filter(meeting=meeting, variant="recused", member=seats[2])
        assert paper.pk in set(copies.values_list("items__document_id", flat=True))
        assert not packets.rebuild_for_new_recusals(meeting.pk)
        MinutesWithheld.objects.create(document=paper, member=seats[2])
        assert packets.rebuild_for_new_recusals(meeting.pk)
        newest = copies.order_by("-pk").first()
        assert paper.pk not in set(newest.items.values_list("document_id", flat=True))
        assert not packets.rebuild_for_new_recusals(meeting.pk)


def test_the_manager_reads_the_board_packet_too(seats):
    """0.179.6 second look, SIR-602."""
    from community.tests.factories import make_member
    from core import policy

    manager = make_member(roles=[policy.MANAGER])
    assert {manager, seats[0], seats[2]} <= packet_sections.readers()
    assert seats[0] in packet_sections.readers(seats[0])


def test_the_managers_own_private_item_is_withheld_from_their_packet(seats):
    """0.179.6 rebuilt review, SIR-701, SIR-705: words, vote record, minutes."""
    from community.tests.factories import make_member
    from core import policy
    from governance import minutes_withheld
    from governance.models import MeetingPacket
    from governance.models_live import MinutesWithheld
    from governance.tests.test_live_meeting_090 import _meeting

    item, _decision = _private_own(seats)
    meeting = _meeting(seats[0])
    manager = make_member(roles=[policy.MANAGER], lots=[seats[2].test_lot])
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(
            meeting=meeting, description="Fictional words about the home"
        )
        from governance import packets

        packets.build_packet(meeting, variant="board", actor=seats[0])
        own = packet_sections.recused_members(meeting)
        assert own[manager] == {item.pk} and seats[0] not in own
        assert MeetingPacket.objects.filter(
            meeting=meeting, variant="recused", member=manager
        ).exists()
        assert not packets.rebuild_for_new_recusals(meeting.pk)
        assert packets.rebuild_for_new_recusals(meeting.pk, made_private=True)
        _other, paper = _attached(seats)
        minutes_withheld.withhold_from_recused(meeting, paper)
        assert MinutesWithheld.objects.filter(document=paper, member=manager).exists()
        # A public item stays in the manager's copy, as on its page.
        AgendaItem.objects.filter(pk=item.pk).update(private=False)
        assert manager not in packet_sections.recused_members(meeting)


def test_a_paper_added_to_an_item_makes_the_packet_again(
    seats, django_capture_on_commit_callbacks, monkeypatch
):
    """0.179.6 rebuilt review, SIR-704."""
    from governance import packets
    from governance.tests.test_live_meeting_090 import _meeting

    with system_access("t"):
        item = AgendaItem.objects.create(
            title="Fictional topic",
            created_by=seats[0],
            meeting=_meeting(seats[0]),
            state="proposed",
        )
    asked = []
    monkeypatch.setattr(
        packets,
        "rebuild_for_new_recusals",
        lambda pk, made_private: asked.append((pk, made_private)),
    )
    for private in (False, True):  # made private: a copy someone has can still hold it
        with django_capture_on_commit_callbacks(execute=True):
            agenda.update_item(
                item,
                title=item.title,
                description="",
                motion_text="",
                needs_decision=False,
                private=private,
                private_topic="legal",
                actor=seats[0],
            )
    assert asked == [(item.meeting_id, False), (item.meeting_id, True)]


def test_a_builder_kept_from_the_draft_minutes_still_offers_them_to_the_board(seats):
    """0.179.6 second look, SIR-851: their own copy alone leaves the draft out."""
    from governance import packets
    from governance.models import MeetingPacket
    from governance.models_live import MinutesWithheld
    from governance.tests.test_live_meeting_090 import _meeting

    _item, paper = _attached(seats)
    meeting = _meeting(seats[0])
    with system_access("t"):
        _item.documents.clear()
        Document.objects.filter(pk=paper.pk).update(category="minutes")
        MinutesWithheld.objects.create(document=paper, member=seats[2])
        assert paper in packets.minutes_choices(seats[2])
        packet = packets.build_packet(meeting, variant="board", minutes_id=paper.pk, actor=seats[2])
        assert paper.pk in set(packet.items.values_list("document_id", flat=True))
        copy = MeetingPacket.objects.get(meeting=meeting, variant="recused", member=seats[2])
        assert paper.pk not in set(copy.items.values_list("document_id", flat=True))
