"""Catch-up part 41: packets, filed minutes, certified copies and vote records that said
too much, too little or the wrong day (#615, #622, #590, #595). Fictional data only."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import make_member
from core import policy
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from documents.models import Document, Visibility
from governance import agenda, live_minutes, minutes_withheld, packets, tasks, vote_record
from governance import certified_minutes as copies
from governance.models import (
    AgendaItem,
    BoardDecisionRecord,
    BoardDecisionResult,
    CertifiedMinutes,
    LiveMinutes,
    MeetingPacket,
)
from governance.models_live import MinutesWithheld
from governance.tests.test_catch_up_part37 import _whole_executive
from governance.tests.test_catch_up_part37 import seats as seats
from governance.tests.test_catch_up_part38 import _attached
from governance.tests.test_certified_minutes import _answers, _client, _page, _uploaded
from governance.tests.test_certified_minutes import officers as officers
from governance.tests.test_live_meeting_090 import _meeting
from governance.tests.test_live_meeting_090 import w as w
from governance.tests.test_vote_record import board as board
from governance.tests.test_vote_record import governance_meeting
from governance.vote_types import named_types

pytestmark = pytest.mark.django_db


# --- Packets ----------------------------------------------------------------------------------


def _public_item(seats):
    meeting = _meeting(seats[0])
    with system_access("t"):
        item = AgendaItem.objects.create(
            title="Fictional topic", created_by=seats[0], meeting=meeting, state="proposed"
        )
        packets.build_packet(meeting, variant="board", actor=seats[0])
    return meeting, item


def test_an_item_made_private_rebuilds_the_packet_with_nobody_recused(seats):
    """SIR-901: the auditor's copy kept the item's words until somebody built it again."""
    meeting, item = _public_item(seats)
    builds = MeetingPacket.objects.filter(meeting=meeting, variant="board")
    with system_access("t"):
        assert not packets.rebuild_for_new_recusals(meeting.pk)
        AgendaItem.objects.filter(pk=item.pk).update(private=True)
        assert packets.rebuild_for_new_recusals(meeting.pk, made_private=True)
        assert builds.count() == 2
        assert MeetingPacket.objects.filter(meeting=meeting, variant="auditor").exists()


def test_an_item_made_private_leaves_the_owners_packet_too(seats, monkeypatch):
    """SIR-4787, SIR-4788: also one published by hand, and also when only its build failed."""
    meeting, item = _public_item(seats)
    owners = MeetingPacket.objects.filter(meeting=meeting, variant="owner")
    real, asked = packets.build_packet, []

    def away(*args, **kwargs):
        if kwargs["variant"] == "owner":
            raise OSError("the file store is away")
        return real(*args, **kwargs)

    monkeypatch.setattr(packets, "_try_again", lambda pk, _since: asked.append(pk))
    with system_access("t"):
        packets.build_packet(meeting, variant="owner", actor=seats[0])
        since = timezone.now()
        AgendaItem.objects.filter(pk=item.pk).update(private=True)
        monkeypatch.setattr(packets, "build_packet", away)
        assert not packets.rebuild_for_new_recusals(meeting.pk, made_private=True)
        assert asked == [meeting.pk] and owners.count() == 1
        monkeypatch.setattr(packets, "build_packet", real)
        assert packets.rebuild_for_new_recusals(meeting.pk, made_private=True, since=since)
    assert owners.count() == 2


def test_the_owners_packet_does_not_wait_for_the_boards(seats, monkeypatch):
    """0.194.0 review: a board packet that can't be built keeps nothing open to owners."""
    meeting, item = _public_item(seats)
    owners = MeetingPacket.objects.filter(meeting=meeting, variant="owner")
    real, asked = packets.build_packet, []

    def away(*args, **kwargs):
        if kwargs["variant"] == "board":
            raise OSError("its folder can't be used")
        return real(*args, **kwargs)

    monkeypatch.setattr(packets, "_try_again", lambda pk, _since: asked.append(pk))
    with system_access("t"):
        packets.build_packet(meeting, variant="owner", actor=seats[0])
        AgendaItem.objects.filter(pk=item.pk).update(private=True)
        monkeypatch.setattr(packets, "build_packet", away)
        assert not packets.rebuild_for_new_recusals(meeting.pk, made_private=True)
    assert owners.count() == 2 and asked == [meeting.pk]


def test_an_item_taken_off_first_then_made_private_leaves_the_owners_packet(
    seats, django_capture_on_commit_callbacks
):
    """#771 point 1: only the meeting whose packet shows it is built again (SIR-003)."""
    meeting, item = _public_item(seats)
    other, _kept = _public_item(seats)

    def change(private):
        with django_capture_on_commit_callbacks(execute=True):
            agenda.update_item(
                AgendaItem.objects.unscoped("t").get(pk=item.pk),
                title=item.title,
                description="",
                motion_text="",
                needs_decision=False,
                private=private,
                private_topic="legal" if private else "",
                actor=seats[0],
            )

    def owners(m):
        return MeetingPacket.objects.filter(meeting=m, variant="owner").order_by("-pk")

    with system_access("t"):
        for m in (meeting, other):
            packets.build_packet(m, variant="owner", actor=seats[0])
        assert item.pk in owners(meeting)[0].agenda_items
        agenda.remove_from_meeting(item, actor=seats[0])
    change(private=False)  # still public: nothing is published again by itself
    with system_access("t"):
        assert owners(meeting).count() == 1
    change(private=True)
    with system_access("t"):
        assert owners(meeting).count() == 2 and item.pk not in owners(meeting)[0].agenda_items
        assert owners(other).count() == 1
    change(private=True)  # nothing shows it any more
    with system_access("t"):
        assert owners(meeting).count() == 2


def test_a_packet_drawn_before_an_item_was_made_private_is_never_saved(seats, monkeypatch):
    """CodeRabbit, 0.194.0: it would replace the one made without the item."""
    meeting, item = _public_item(seats)
    real = packets.render_packet

    def meanwhile(*args, **kwargs):
        AgendaItem.objects.filter(pk=item.pk).update(private=True)
        return real(*args, **kwargs)

    owners = MeetingPacket.objects.filter(meeting=meeting, variant="owner")
    monkeypatch.setattr(packets, "render_packet", meanwhile)
    with system_access("t"):
        with pytest.raises(packets.PacketError, match="made private while"):
            packets.build_packet(meeting, variant="owner", actor=seats[0])
        assert not owners.exists()
        packets.build_packet(meeting, variant="owner", actor=seats[0])
    assert owners.count() == 1


def test_a_change_while_the_file_is_stored_refuses_the_packet_too(seats, monkeypatch):
    """CodeRabbit, 0.194.0: a later try would have taken it for one built since."""
    meeting, item = _public_item(seats)
    real = packets._save

    def meanwhile(*args, **kwargs):
        saved = real(*args, **kwargs)
        AgendaItem.objects.filter(pk=item.pk).update(private=True)
        return saved

    monkeypatch.setattr(packets, "_save", meanwhile)
    with system_access("t"), pytest.raises(packets.PacketError, match="made private while"):
        packets.build_packet(meeting, variant="owner", actor=seats[0])
    assert not MeetingPacket.objects.filter(meeting=meeting, variant="owner").exists()


def test_an_owners_packet_saved_just_after_the_change_is_built_again(seats):
    """CodeRabbit, 0.194.0: when it was saved doesn't say when it was drawn."""
    meeting, item = _public_item(seats)
    owners = MeetingPacket.objects.filter(meeting=meeting, variant="owner")
    with system_access("t"):
        with time_machine.travel(timezone.now() + datetime.timedelta(minutes=1)):
            packets.build_packet(meeting, variant="owner", actor=seats[0])
        AgendaItem.objects.filter(pk=item.pk).update(private=True)
        assert packets.rebuild_for_new_recusals(meeting.pk, made_private=True)
    assert owners.count() == 2


def test_the_owners_packet_keeps_its_own_papers_beside_the_boards(seats):
    """CodeRabbit, 0.194.0: published with the board's too, it took the board's choice."""
    meeting, item = _public_item(seats)
    owners = MeetingPacket.objects.filter(meeting=meeting, variant="owner")
    with system_access("t"):
        paper = agenda._file_pdf(
            live_minutes._pdf("Fictional handout", "For the owners."),
            title="Fictional handout",
            filename="handout.pdf",
            folder=agenda._folder("Fictional handouts", Visibility.OWNERS),
            earlier=None,
            actor=seats[0],
            request=None,
        )
        packets.build_packet(meeting, variant="board", owner_copy=True, actor=seats[0])
        packets.build_packet(meeting, variant="owner", attachment_ids=[paper.pk], actor=seats[0])
        before = owners.count()
        AgendaItem.objects.filter(pk=item.pk).update(private=True)
        assert packets.rebuild_for_new_recusals(meeting.pk, made_private=True)
        latest = owners.order_by("-pk").first()
        papers = [r.document_id for r in latest.items.all() if r.role == "attachment"]
    assert owners.count() == before + 1 and papers == [paper.pk]


def test_a_rebuild_that_fails_after_that_is_tried_again(seats, monkeypatch):
    """SIR-902."""
    meeting, item = _public_item(seats)
    asked = []

    class Later:
        def defer(self, **kwargs):
            asked.append(kwargs)

    monkeypatch.setattr(tasks.rebuild_private_packet, "configure", lambda **k: Later())
    real = packets.build_packet

    def away(*args, **kwargs):
        raise OSError("the file store is away")

    monkeypatch.setattr(packets, "build_packet", away)
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(private=True)
        assert not packets.rebuild_for_new_recusals(meeting.pk, made_private=True)
        assert [a["meeting_id"] for a in asked] == [meeting.pk]
        with pytest.raises(OSError):  # its task counts the try
            tasks.rebuild_private_packet(**asked[0])
        assert len(asked) == 1
        monkeypatch.setattr(packets, "build_packet", real)
        assert tasks.rebuild_private_packet(**asked[0])
        assert not tasks.rebuild_private_packet(**asked[0])  # built since


def test_an_older_build_of_a_members_or_the_auditors_copy_is_never_handed_out(seats):
    """#615 point 9: it keeps what was in it before something was withheld."""
    item, _paper = _attached(seats)
    meeting = _meeting(seats[0])
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(meeting=meeting)
        for _n in range(2):
            packets.build_packet(meeting, variant="board", actor=seats[0])
    own = list(
        MeetingPacket.objects.filter(meeting=meeting, variant="recused", member=seats[2]).order_by(
            "pk"
        )
    )
    old, new = own
    assert packets.packet_for(seats[2], meeting, old.pk) is None
    assert packets.packet_for(seats[2], meeting, new.pk) == new
    c = _client(seats[2])
    for packet, status in ((old, 404), (new, 200)):
        url = reverse("document_version_download", args=[packet.document_id, packet.version.number])
        assert c.get(url).status_code == status
    page = c.get(reverse("document_detail", args=[new.document_id]))
    assert [v.pk for v in page.context["versions"]] == [new.version_id]
    # The board's own packet keeps its earlier builds.
    first = MeetingPacket.objects.filter(meeting=meeting, variant="board").order_by("pk").first()
    assert packets.packet_for(seats[0], meeting, first.pk) == first


def test_minutes_withheld_from_the_builder_are_named_by_their_meeting_only(seats):
    _item, paper = _attached(seats)
    held = _meeting(seats[0], ago=60 * 24 * 30)
    with system_access("t"):
        _item.documents.clear()
        Document.objects.filter(pk=paper.pk).update(category="minutes")
        type(held).objects.filter(pk=held.pk).update(minutes_document=paper)
        MinutesWithheld.objects.create(document=paper, member=seats[2])
        paper.refresh_from_db()
    label = packets.minutes_label(seats[2])(paper)
    assert paper.title not in label and label.startswith("Draft minutes of the ")
    assert label.endswith("withheld from you")
    assert paper.title in packets.minutes_label(seats[0])(paper)
    upcoming = _meeting(seats[0])
    page = _client(seats[2]).get(reverse("meeting_detail", args=[upcoming.pk])).content.decode()
    assert paper.title not in page


# --- Filed minutes ----------------------------------------------------------------------------


def test_minutes_filed_before_they_were_withheld_close_at_night(seats):
    """SIR-801: also for a manager whose own private item they cover."""
    item, paper = _attached(seats)
    meeting = _meeting(seats[0], kind="executive")
    manager = make_member(roles=[policy.MANAGER], lots=[seats[2].test_lot])
    with system_access("t"):
        AgendaItem.objects.filter(pk=item.pk).update(meeting=meeting)
        item.documents.clear()
        type(meeting).objects.filter(pk=meeting.pk).update(minutes_document=paper)
    closed = MinutesWithheld.objects.filter(document=paper)
    assert not closed.exists()
    for _n in range(2):  # once each
        minutes_withheld.withhold_filed()
    assert set(closed.values_list("member_id", flat=True)) == {seats[2].pk, manager.pk}


def test_the_last_correction_from_before_authors_were_kept_keeps_its_author(w, monkeypatch):
    from governance import live_minutes
    from governance.models import LiveMeeting
    from governance.tests.test_live_meeting_090 import _post

    m, c, b = _whole_executive(w)
    monkeypatch.setattr(live_minutes, "kept_from", lambda _meeting, _user: True)
    LiveMeeting.objects.filter(meeting=m).update(chair=b[1])
    _post(c[1], m, "end_review")
    live_minutes.edit(m, text="The vote was two to one.", private=None, actor=b[1])
    LiveMinutes.objects.filter(meeting=m).update(correction_by=[])  # an older release's row
    LiveMeeting.objects.filter(meeting=m).update(chair=b[2])
    live_minutes.edit(m, text="It was three to none.", private=None, actor=b[2])
    assert LiveMinutes.objects.get(meeting=m).correction_by == [b[1].pk, b[2].pk]


# --- Certified copies -------------------------------------------------------------------------


def _line(said):
    return [
        {"person_id": n, "name": name, "office": "Director", "present": here, "joined": ""}
        for n, (name, here) in enumerate(said.items(), 1)
    ]


@pytest.mark.parametrize(
    "words",
    [
        "Everyone in person except Pat Lee (by phone)",
        "Everyone in the room, except Pat Lee (joined by phone, 7:01 PM).",
        "All online except Pat Lee (in person)",
        "Everyone in person except Pat Lee (not in person, but by phone)",
        "Everyone in person except Pat Lee (by phone, missed the first item)",
    ],
)
def test_someone_who_joined_another_way_was_there(words):
    """#590 point 15."""
    line = f"Present (board): {words}"
    assert copies._check_text(line, _line({"Pat Lee": True, "Sam Roe": True})) == (line, {})
    with pytest.raises(copies.CopyError):
        copies._check_text(line, _line({"Pat Lee": False, "Sam Roe": True}))


@pytest.mark.parametrize(
    "words",
    [
        "Everyone in person except Pat Lee",
        "Everyone in person except Pat Lee (sick)",
        "Everyone in person except Pat Lee (could not join by phone)",
        "Everyone in person except Pat Lee (excused by phone)",
        "Everyone except Pat Lee (by phone)",
    ],
)
def test_someone_left_out_without_another_way_was_not(words):
    line = f"Present (board): {words}"
    assert copies._check_text(line, _line({"Pat Lee": False, "Sam Roe": True})) == (line, {})
    with pytest.raises(copies.CopyError):
        copies._check_text(line, _line({"Pat Lee": True, "Sam Roe": True}))


def test_an_officer_without_a_seat_never_counts_toward_the_quorum(officers, settings):
    from community.models import Office, OfficeHolding

    settings.OFFICERS_REQUIRE_BOARD_SEAT = False
    m = _uploaded(officers)
    outsider = make_member()
    person = agenda._person(outsider)
    with system_access("t"):
        OfficeHolding.objects.create(
            person=person,
            office=Office.TREASURER,
            start_date=timezone.localdate(m.starts_at) - datetime.timedelta(days=30),
        )
    rows = {r.person_id: r for r in copies.rows_for(m)}
    assert not rows[person.pk].seat and all(r.seat for pk, r in rows.items() if pk != person.pk)
    seated = [pk for pk in rows if pk != person.pk]
    there = {pk: ("present", rows[pk].suggested or "Director") for pk in rows}
    said = copies.confirmed(m, there)
    assert [a["person_id"] for a in said if not a.get("seat", True)] == [person.pk]
    data = copies.render(
        m,
        copies.approval_of(m),
        said,
        ref="M-2222222222",
        signer="Morgan Lee",
        office="Secretary",
        fresh=False,
        at=timezone.now(),
    )
    text = " ".join(pdf_text(data).split())
    assert f"{len(seated)} of {len(seated)} serving board members" in text
    alone = {pk: ("absent", there[pk][1]) for pk in seated} | {person.pk: there[person.pk]}
    with pytest.raises(copies.CopyError, match="At least one board member"):
        copies.confirmed(m, alone)


def test_the_first_copy_stays_replaced_while_a_second_correction_waits(officers, monkeypatch):
    from documents import public_verify as pv

    m = _uploaded(officers)
    c = _client(officers["board"][1])
    c.post(_page(m), _answers(officers, m))
    first = CertifiedMinutes.objects.get()
    c.post(_page(m), _answers(officers, m, absent=[officers["board"][2]], replaces=first.pk))
    second = CertifiedMinutes.objects.order_by("-pk").first()
    c.post(_page(m), _answers(officers, m, replaces=second.pk))
    third = CertifiedMinutes.objects.order_by("-pk").first()
    assert third.pk > second.pk > first.pk
    monkeypatch.setattr(copies, "ready", lambda copy: copy.pk != third.pk)
    assert "Replaced since by a corrected copy" in pv.check_code(first.ref).outcome
    assert "is not ready yet" in pv.check_code(second.ref).outcome


# --- Vote records, the archive's search and vote types ----------------------------------------


def _entered(board, held_after=None):
    from governance.models import LiveMeeting

    meeting = governance_meeting(board[0])
    item = agenda.add_item(
        title="Repair the fence", meeting=meeting, needs_decision=True, actor=board[0]
    )
    if held_after is not None:
        LiveMeeting.objects.create(
            meeting=meeting,
            started_at=meeting.starts_at + held_after,
            started_by=board[0],
            chair=board[0],
        )
    with time_machine.travel(timezone.now() + datetime.timedelta(days=12), tick=False):
        eligible, _ = agenda.voters(item)
        agenda.record_meeting_votes(item, votes={p.pk: "approve" for p in eligible}, actor=board[0])
        result = BoardDecisionResult.objects.get(decision=agenda.latest_decision(item))
    return meeting, result


def test_a_vote_record_gives_the_day_the_meeting_was_held(board):
    """SIR-508."""
    meeting, result = _entered(board, held_after=datetime.timedelta(days=3))
    held = timezone.localdate(meeting.starts_at + datetime.timedelta(days=3))
    f = vote_record.facts(result)
    assert f.decided_on == held and vote_record._day_words(held) in f.how_words
    with time_machine.travel(timezone.now() + datetime.timedelta(days=12), tick=False):
        record = vote_record.get_or_make(result, actor=board[1])
    assert timezone.localdate(record.meeting_at) == held
    assert vote_record.facts(result).decided_on == held


def test_a_record_made_before_that_day_was_kept_still_states_what_it_prints(board):
    meeting, result = _entered(board, held_after=datetime.timedelta(days=3))
    with time_machine.travel(timezone.now() + datetime.timedelta(days=12), tick=False):
        record = vote_record.get_or_make(result, actor=board[1])
    from unittest import mock

    older = BoardDecisionRecord.objects.get(pk=record.pk)
    older.meeting_at = None
    with mock.patch.object(vote_record, "record_for", return_value=older):
        assert vote_record.facts(result).decided_on == timezone.localdate(meeting.starts_at)


def test_minutes_approved_by_a_live_vote_keep_the_day_it_was_taken(board):
    """SIR-501: approved before 0.194, at a meeting held later than planned."""
    from types import SimpleNamespace

    from governance.models import LiveBallot

    meeting, result = _entered(board, held_after=datetime.timedelta(days=3))
    words = live_minutes._at_meeting_words(result.decision, planned=True)
    approval = SimpleNamespace(note=words)
    planned = timezone.localdate(meeting.starts_at)
    with system_access("t"):
        assert copies._decided_on(result.decision, approval) == planned
        LiveBallot.objects.create(
            decision=result.decision,
            person=agenda._person(board[0]),
            choice="approve",
            how="own",
            recorded_by=board[0],
        )
        assert copies._decided_on(result.decision, approval) == timezone.localdate(
            result.decided_at
        )


def test_matters_of_ones_own_take_no_place_on_the_search_list(seats, monkeypatch):
    monkeypatch.setattr(agenda, "ARCHIVE_HITS", 2)
    with system_access("t"):
        readable = AgendaItem.objects.create(
            title="Fence repair", description="zebra", created_by=seats[0]
        )
        for n in range(3):
            AgendaItem.objects.create(
                title=f"Fictional matter {n}",
                description="zebra",
                private=True,
                subject_lot=seats[2].test_lot,
                created_by=seats[0],
            )
    assert [i.pk for i in agenda.archive(seats[2], q="zebra")["board_hits"]] == [readable.pk]
    assert len(agenda.archive(seats[0], q="zebra")["board_hits"]) == 2


def test_the_minutes_say_that_an_earlier_meeting_is_not_marked_held(board):
    """SIR-951."""
    earlier = _meeting(board[0], title="Fictional earlier meeting", ago=60 * 24 * 9)
    later = _meeting(board[0], title="Fictional later meeting", ago=5)
    assert agenda.unmarked_before(later) == earlier
    assert agenda.unmarked_before(earlier) is None
    type(earlier).objects.filter(pk=earlier.pk).update(status="held")
    assert agenda.unmarked_before(later) is None


@pytest.mark.parametrize("private", [False, True])
def test_the_note_about_that_meeting_shows_once_also_for_a_private_consent(
    board, monkeypatch, private
):
    """0.194.0 review."""
    from django.template.loader import render_to_string

    _meeting(board[0], title="Fictional earlier meeting", ago=60 * 24 * 9)
    later = _meeting(board[0], title="Fictional later meeting", ago=5)
    with system_access("t"):
        consent = AgendaItem.objects.create(
            title="Fictional consent", created_by=board[0], private=private
        )
        AgendaItem.objects.create(
            title="Fictional private topic", created_by=board[0], meeting=later, private=True
        )
    monkeypatch.setattr(agenda, "actions_without_meeting", lambda _meeting: [consent])
    draft = agenda.minutes_draft(later, viewer=board[0])
    page = render_to_string("governance/meeting/_minutes_draft.html", {"draft": draft, "m": later})
    assert page.count('data-testid="unmarked-before"') == 1


@pytest.mark.parametrize(
    ("title", "typed"),
    [
        ("Capital improvement: each phase is under the limit, the total is not under it", False),
        ("Capital improvement: each phase is under the limit, the total not under the limit", True),
        ("Capital improvement: no phase is over the limit, the total not under the cap", True),
        ("Capital improvement, under the spending limit", False),
        (
            "Capital improvement under the spending limit "
            "(projects not under the limit need an owner vote)",
            False,
        ),
    ],
)
def test_a_total_said_to_be_not_under_the_limit_names_the_vote(title, typed):
    assert ("capital_improvement" in named_types(title)) is typed


def test_the_approved_file_put_back_never_covers_a_correction_uploaded_meanwhile(officers):
    """#615 point 7: the newest version is read again under the document's lock."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from documents import services as documents

    m = _uploaded(officers)
    document = Document.objects.unscoped("t").get(pk=m.minutes_document_id)
    stale = document.current_version_id
    documents.add_version(
        Document.objects.unscoped("t").get(pk=document.pk),
        file=SimpleUploadedFile("fix.txt", b"Fictional correction", "text/plain"),
        actor=officers["board"][0],
    )
    with system_access("t"):
        from django.db import transaction

        with transaction.atomic():
            assert agenda._held_document(document).current_version_id != stale
