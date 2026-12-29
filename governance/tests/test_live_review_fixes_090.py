"""The 0.90.0 security review's fixes to the live meeting, its minutes, the
packet and QR check-in (C-1 to C-9, B-1 to B-7, E-3). Fictional data only."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from documents.models import Document, executive_session_document_ids
from governance import agenda, checkin, live_meeting, live_minutes, packets
from governance import services as governance
from governance.models import (
    ActionItem,
    LiveItemWork,
    LiveMinutes,
    Meeting,
    MeetingArrivalReversal,
    MeetingPacket,
    Vote,
)
from governance.tests.test_live_meeting_090 import (
    PRIVATE_NOTE,
    _client,
    _item,
    _meeting,
    _owner_rules,
    _post,
    _running,
)
from governance.tests.test_live_meeting_090 import w as w

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _memory_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }


def _text(document) -> str:
    with system_access("t"):
        document = Document.objects.select_related("current_version").get(pk=document.pk)
        with document.current_version.file.open("rb") as f:
            return " ".join(pdf_text(f.read()).split())


def _doc(pk):
    with system_access("t"):
        return Document.objects.get(pk=pk)


# --- C-1: a recused member's packet copy -------------------------------------------------------


def test_the_auditor_never_reads_a_recused_members_packet_copy(w):
    b = w["board"]
    m = _meeting(b[0], ago=-60 * 24 * 3)
    _item(m, b[0], title="Fictional fence question", lot=w["lots"][1])
    packets.build_packet(m, variant="board", actor=b[0])
    copy = MeetingPacket.objects.get(meeting=m, variant="recused", member=b[1])
    assert copy.document_id in executive_session_document_ids()
    auditor = _client(make_member(roles=[Role.AUDITOR]))
    for url in (
        reverse("document_detail", args=[copy.document_id]),
        reverse("document_download", args=[copy.document_id]),
        reverse("meeting_packet_zip", args=[m.pk, copy.pk]),
    ):
        assert auditor.get(url).status_code == 404, url
    assert copy.document_id not in {
        d.pk for d in Document.objects.for_user(make_member(roles=[Role.AUDITOR]))
    }
    # The member still reads their own copy; another member never does.
    assert Document.objects.for_user(b[1]).filter(pk=copy.document_id).exists()
    assert not Document.objects.for_user(b[2]).filter(pk=copy.document_id).exists()


# --- C-2, B-2: the draft filed for the next meeting ---------------------------------------------


def _executive_minutes(w):
    b = w["board"]
    m, c = _running(w)
    secret = _item(m, b[0], title="Collections for a named owner", private=True)
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "item", item=secret.pk)
    _post(c[0], m, "save_item", xhr=True, item=secret.pk, notes=PRIVATE_NOTE)
    _post(c[0], m, "phase", executive="0")
    _post(c[0], m, "end_review")
    return m, c


def test_the_next_meeting_draft_files_the_executive_part_on_its_own(w):
    b = w["board"]
    m, c = _executive_minutes(w)
    c[0].post(reverse("live_minutes", args=[m.pk]), {"action": "send", "mode": "next"})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert minutes.document_id and minutes.private_document_id
    assert PRIVATE_NOTE not in _text(_doc(minutes.document_id))
    assert PRIVATE_NOTE in _text(_doc(minutes.private_document_id))
    assert minutes.private_document_id in executive_session_document_ids()
    assert minutes.document_id not in executive_session_document_ids()
    auditor = make_member(roles=[Role.AUDITOR])
    owner = w["owner"]
    for who in (auditor, owner):
        assert not Document.objects.for_user(who).filter(pk=minutes.private_document_id).exists()
    assert Document.objects.for_user(b[1]).filter(pk=minutes.private_document_id).exists()
    # A packet using that draft carries the open part only, the auditor's too.
    nxt = governance.create_meeting(
        title="Next board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=b[0],
    )
    _item(nxt, b[0], title="Collections follow-up", private=True)
    packets.build_packet(nxt, variant="board", minutes_id=minutes.document_id, actor=b[0])
    for variant in ("board", "auditor"):
        packet = MeetingPacket.objects.get(meeting=nxt, variant=variant)
        ids = set(packet.items.values_list("document_id", flat=True))
        assert minutes.private_document_id not in ids
        if variant == "auditor":
            assert minutes.document_id in ids
    seen = packets.visible_packets(auditor, nxt)["board"]
    assert seen.variant == "auditor"
    assert minutes.private_document_id not in set(seen.items.values_list("document_id", flat=True))


def test_every_edit_refiles_the_next_meeting_draft(w):
    m, c = _executive_minutes(w)
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "next"})
    minutes = LiveMinutes.objects.get(meeting=m)
    first = _doc(minutes.document_id).current_version_id
    c[0].post(
        review,
        {"action": "edit", "text": minutes.text + "\nCorrected spelling.", "private": "Revised."},
    )
    minutes.refresh_from_db()
    document = _doc(minutes.document_id)
    assert document.current_version_id != first
    assert "Corrected spelling." in _text(document)
    assert "Revised." in _text(_doc(minutes.private_document_id))
    assert "Revised." not in _text(document)


# --- C-3: notes and action items during the executive session ------------------------------------


def test_executive_session_notes_and_action_items_stay_out_of_the_open_minutes(w):
    b = w["board"]
    m, c = _running(w)
    _post(c[0], m, "save_general", xhr=True, general="Two owners asked about snow.")
    _post(c[0], m, "phase", executive="1")
    _post(c[0], m, "save_general", xhr=True, general="Fictional legal strategy.")
    due = (timezone.localdate() + datetime.timedelta(days=7)).isoformat()
    _post(c[0], m, "action_add", text="Call the association's lawyer", assignee=b[1].pk, due_on=due)
    _post(c[0], m, "phase", executive="0")
    _post(c[0], m, "action_add", text="Order pool signs", assignee=b[1].pk, due_on=due)
    live_row = live_meeting.live_of(m)
    assert live_row.general_notes == "Two owners asked about snow."
    assert live_row.private_notes == "Fictional legal strategy."
    assert ActionItem.objects.get(text="Call the association's lawyer").private
    assert not ActionItem.objects.get(text="Order pool signs").private
    _post(c[0], m, "end_review")
    minutes = LiveMinutes.objects.get(meeting=m)
    assert "Fictional legal strategy." not in minutes.text
    assert "Call the association's lawyer" not in minutes.text
    assert "Order pool signs" in minutes.text and "Two owners asked about snow." in minutes.text
    assert "Fictional legal strategy." in minutes.private
    assert "Call the association's lawyer" in minutes.private


def test_an_executive_session_action_on_a_public_item_stays_board_only(w):
    """CodeRabbit sweep (governance): an action added during the executive
    session to an open item (a stale form) goes in the board-only part."""
    from governance import live_chair

    b = w["board"]
    m, c = _running(w)
    public = _item(m, b[0], title="Pool signs")
    _post(c[0], m, "phase", executive="1")
    live_chair.add_action(
        m,
        item_id=public.pk,
        text="Ask the lawyer about the fictional claim",
        assignee_id=b[1].pk,
        due_on=timezone.localdate() + datetime.timedelta(days=7),
        actor=b[0],
    )
    _post(c[0], m, "phase", executive="0")
    _post(c[0], m, "end_review")
    minutes = LiveMinutes.objects.get(meeting=m)
    assert "Pool signs" in minutes.text
    assert "Ask the lawyer about the fictional claim" not in minutes.text
    assert "Ask the lawyer about the fictional claim" in minutes.private


def test_live_minutes_cannot_be_published_around_the_boards_approval(w):
    """CodeRabbit sweep (governance): the agenda's Publish refuses a meeting
    whose live minutes are not yet approved and published."""
    b = w["board"]
    m, c = _running(w)
    _post(c[0], m, "end_review")
    assert LiveMinutes.objects.filter(meeting=m, published_at__isnull=True).exists()
    m.refresh_from_db()
    assert m.status == "held"
    with pytest.raises(agenda.AgendaError, match="taken live"):
        agenda.publish(m, actor=b[0])


def test_a_meetings_published_decision_is_its_own_not_a_later_one(w):
    """CodeRabbit sweep (governance): an item decided later at another
    meeting never shows that later decision in this meeting's record."""
    from governance.models import BoardDecision, BoardDecisionResult

    b = w["board"]
    first = _meeting(b[0], title="First meeting", ago=20)
    later = _meeting(b[0], title="Later meeting", ago=5)
    item = _item(first, b[0], title="Tabled fence motion")
    decision = BoardDecision.objects.create(
        item=item, path="meeting", text="Moved: fence.", rule="meeting", meeting=later,
        sent_by=b[0],
    )  # fmt: skip
    BoardDecisionResult.objects.create(decision=decision, outcome="adopted", how="meeting")
    assert agenda._decision_summary(item, with_names=False, meeting=first) is None
    assert agenda._decision_summary(item, with_names=False, meeting=later)["outcome"]


def test_the_chairs_not_present_wins_over_a_device_check_in(w):
    """CodeRabbit sweep (governance): a member checked in on a device and
    then marked "Not present" by the chair leaves the quorum count."""
    from governance import attendance_log

    b = w["board"]
    m, _c = _running(w)
    member = b[1].person.pk
    assert member in live_meeting.present_ids(m)
    assert member in {r["person_id"] for r in checkin.attendance(m)}
    attendance_log.mark_not_present(m, member, actor=b[0])
    assert member not in live_meeting.present_ids(m)
    # Nor in the draft minutes' attendance or "Who's here".
    row = next(r for r in live_meeting.attendance(m) if r["person_id"] == member)
    assert not row["present"]
    assert member not in {r["person_id"] for r in checkin.attendance(m)}


# --- B-4, B-6, B-7: the assembled text ------------------------------------------------------------


def test_executive_items_are_numbered_one_by_one(w):
    b = w["board"]
    m, c = _running(w)
    for title in ("First private matter", "Second private matter", "Third private matter"):
        _item(m, b[0], title=title, private=True)
    _post(c[0], m, "end_review")
    private = LiveMinutes.objects.get(meeting=m).private
    assert "1. First private matter" in private
    assert "2. Second private matter" in private
    assert "3. Third private matter" in private


def test_the_owners_minutes_line_names_the_previous_board_meeting_never_an_executive_session(w):
    b = w["board"]
    board = governance.create_meeting(
        title="Earlier board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=1),
        actor=b[0],
    )
    executive = governance.create_meeting(
        title="Executive session",
        kind="executive",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=1),
        actor=b[0],
    )
    Meeting.objects.filter(pk=board.pk).update(
        starts_at=timezone.now() - datetime.timedelta(days=40)
    )
    Meeting.objects.filter(pk=executive.pk).update(
        starts_at=timezone.now() - datetime.timedelta(days=10)
    )
    m, c = _running(w)
    assert agenda.previous_board_meeting(m).pk == executive.pk  # other uses: unchanged
    _post(c[0], m, "end_review")
    text = LiveMinutes.objects.get(meeting=m).text
    board.refresh_from_db()
    # D-ONE-AGENDA: the previous board meeting's minutes are item 2 now.
    from governance import minutes_item

    assert minutes_item.title(board) in text
    assert minutes_item.title(executive) != minutes_item.title(board)


def test_publishing_removes_only_the_titles_draft_mark():
    text = "Minutes of the board meeting, June 1, 2026 (draft)\n\nThe word (draft) stays here."
    assert live_minutes.undraft(text) == (
        "Minutes of the board meeting, June 1, 2026\n\nThe word (draft) stays here."
    )


# --- B-1: approve, publish, retry -----------------------------------------------------------------


def test_an_executive_sessions_approved_minutes_go_into_its_attached_document(w):
    """CodeRabbit sweep (governance): with minutes already attached, the
    approved text is their new version; no second, unlinked copy is filed
    (it would escape the executive-session exclusions)."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from documents import services as documents
    from documents.models import Category
    from governance.tests.test_live_bring_forward import _now_running

    b = w["board"]
    m, c = _now_running(w, kind="executive")
    _post(c[0], m, "end_review")
    m.refresh_from_db()
    earlier = documents.create_document(
        title="Executive minutes (uploaded)",
        category=Category.MINUTES,
        visibility="board",
        file=SimpleUploadedFile("m.pdf", b"%PDF-1.4 fictional", content_type="application/pdf"),
        actor=b[0],
    )
    governance.attach_minutes(m, earlier, actor=b[0])
    with system_access("t"):
        before = Document.objects.count()
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "now"})
    sha = LiveMinutes.objects.get(meeting=m).sha256
    for client in c[:3]:
        client.post(review, {"action": "approve", "sha": sha})
    minutes = LiveMinutes.objects.get(meeting=m)
    assert minutes.published_at and minutes.document_id == earlier.pk
    with system_access("t"):
        assert Document.objects.count() == before
        assert Document.objects.get(pk=earlier.pk).versions.count() == 2


def test_a_refused_publish_keeps_the_approval_shows_a_message_and_publish_now_retries(w):
    m, c = _running(w)
    _post(c[0], m, "end_review")
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "now"})
    sha = LiveMinutes.objects.get(meeting=m).sha256
    c[0].post(review, {"action": "approve", "sha": sha})
    with mock.patch.object(
        governance, "approve_minutes", side_effect=governance.GovernanceError("Fictional refusal")
    ):
        r = c[1].post(review, {"action": "approve", "sha": sha}, follow=True)
    assert r.status_code == 200 and "not yet published: Fictional refusal" in r.content.decode()
    minutes = LiveMinutes.objects.get(meeting=m)
    assert not minutes.published_at and len(live_minutes._approvers(minutes)) == 2
    page = c[0].get(review).content.decode()
    assert 'data-testid="minutes-publish-now"' in page
    assert 'data-testid="minutes-publish-now"' not in c[1].get(review).content.decode()
    # Only the chair retries; then it publishes.
    c[1].post(review, {"action": "publish"})
    assert not LiveMinutes.objects.get(meeting=m).published_at
    c[0].post(review, {"action": "publish"})
    assert LiveMinutes.objects.get(meeting=m).published_at


def test_settling_the_last_dispute_publishes_minutes_a_majority_approved(w):
    from governance.models import BoardVote, PhoneVoteAnswer

    b = w["board"]
    m, c = _running(w, present=2)
    item = _item(m, b[0])
    _post(c[0], m, "phone_present", person=b[2].person.pk)
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    _post(c[0], m, "cast", choice="approve", decision=decision.pk)
    _post(c[0], m, "phone_vote", person=b[2].person.pk, choice="approve", decision=decision.pk)
    _post(c[0], m, "close_vote")
    vote = BoardVote.objects.unscoped("test").get(decision=decision, person=b[2].person)
    c[2].post(reverse("phone_votes"), {"action": "dispute", "vote": vote.pk, "note": "No."})
    _post(c[0], m, "end_review")
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "now"})
    sha = LiveMinutes.objects.get(meeting=m).sha256
    c[0].post(review, {"action": "approve", "sha": sha})
    r = c[1].post(review, {"action": "approve", "sha": sha}, follow=True)
    assert r.status_code == 200 and "disputed" in r.content.decode()
    assert not LiveMinutes.objects.get(meeting=m).published_at
    answer = PhoneVoteAnswer.objects.unscoped("test").get(vote=vote)
    c[1].post(
        reverse("phone_votes"),
        {"action": "resolve", "answer": answer.pk, "outcome": "revote", "note": "Next meeting"},
    )
    # A "minutes corrected" outcome holds them for the correction instead
    # (Aikido #37, governance/tests/test_minutes_holds_0118.py).
    assert LiveMinutes.objects.get(meeting=m).published_at


# --- B-3: end and review --------------------------------------------------------------------------


def test_end_and_review_is_all_or_nothing_and_the_minutes_page_assembles(w):
    m, c = _running(w)
    with mock.patch.object(live_minutes, "assemble", side_effect=live_minutes.MinutesError("x")):
        _post(c[0], m, "end_review")
    assert live_meeting.live_of(m).ended_at is None  # rolled back
    # The legacy "end" ends and assembles too.
    r = _post(c[0], m, "end")
    assert r["Location"] == reverse("live_minutes", args=[m.pk])
    assert LiveMinutes.objects.filter(meeting=m).exists()


def test_a_meeting_ended_without_minutes_offers_assemble_minutes(w):
    m, c = _running(w)
    live_meeting.end(m, actor=w["board"][0])
    review = reverse("live_minutes", args=[m.pk])
    assert 'data-testid="minutes-assemble"' in c[0].get(review).content.decode()
    assert 'data-testid="minutes-assemble"' not in c[1].get(review).content.decode()
    c[1].post(review, {"action": "assemble"})
    assert not LiveMinutes.objects.filter(meeting=m).exists()
    c[0].post(review, {"action": "assemble"})
    assert LiveMinutes.objects.filter(meeting=m).exists()


# --- B-5: the owner vote opens with the close, or nothing closes ---------------------------------


def test_a_failed_owner_vote_start_leaves_the_vote_open_and_nothing_asked_without_a_vote(w):
    b = w["board"]
    _owner_rules()
    m, c = _running(w)
    item = _item(m, b[0], title="Allow sheds")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "owner_vote")
    decision = live_meeting.open_decision(m)
    for client in c:
        _post(client, m, "cast", choice="approve", decision=decision.pk)
    with mock.patch.object(
        governance, "create_vote", side_effect=governance.GovernanceError("Fictional failure")
    ):
        r = _post(c[0], m, "close_vote")
    assert r.status_code == 302
    assert live_meeting.open_decision(m) is not None  # the close was undone
    assert not Vote.objects.exists()
    work = LiveItemWork.objects.get(meeting=m, item=item)
    assert work.owner_vote_id is None
    # Closing again once it can open: the owner vote opens.
    _post(c[0], m, "close_vote")
    work.refresh_from_db()
    assert work.owner_vote_id is not None


# --- C-4: committee meetings belong to their committee ------------------------------------------


def test_another_committees_chair_cannot_claim_a_committee_meeting(w):
    from governance.models import CommitteeRole

    b = w["board"]
    landscape = governance.create_committee(name="Landscape", actor=b[0])
    pool = governance.create_committee(name="Pool", actor=b[0])
    governance.appoint_committee_member(
        landscape, person=w["owner"].person, role=CommitteeRole.CHAIR, actor=b[0]
    )
    governance.appoint_committee_member(
        pool, person=w["owner2"].person, role=CommitteeRole.CHAIR, actor=b[0]
    )
    m = governance.create_meeting(
        title="Landscape committee",
        kind="committee",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(minutes=10),
        committee=landscape,
        actor=b[0],
    )
    assert m.committee_id == landscape.pk
    with pytest.raises(checkin.CheckInError, match="this meeting's committee"):
        checkin.set_committee_code(m, pool.pk, on=True, actor=w["owner2"])
    assert not checkin.applies(m)
    checkin.set_committee_code(m, landscape.pk, on=True, actor=w["owner"])
    assert checkin.applies(m)
    with pytest.raises(governance.GovernanceError):
        governance.create_meeting(
            title="Board",
            kind="board",
            location="Clubhouse",
            starts_at=timezone.now() + datetime.timedelta(days=1),
            committee=landscape,
            actor=b[0],
        )


def test_the_meeting_form_asks_for_the_committee_of_a_committee_meeting(w):
    from governance.views import MeetingForm

    b = w["board"]
    landscape = governance.create_committee(name="Landscape", actor=b[0])
    base = {
        "title": "Landscape committee",
        "kind": "committee",
        "starts_at": "2026-12-20T18:00",
        "attend_mode": "online",
        "join_url": "https://video.example.com/j/1",
    }
    assert "committee" in MeetingForm(base).errors
    assert MeetingForm({**base, "committee": landscape.pk}).is_valid()
    assert "committee" in MeetingForm({**base, "kind": "board", "committee": landscape.pk}).errors


# --- C-5: the owner packet never details an ARC request ------------------------------------------


def test_the_arc_section_is_open_in_portal_for_an_owner_packet():
    from governance import packet_sections
    from governance.models import AgendaItem

    item = AgendaItem(source_key="arc_request", source_id=1, kind="other", title="x")
    ctx = packet_sections.Context(
        meeting=None, actor=None, audience=packet_sections.OWNER, as_of=datetime.date(2026, 6, 15)
    )
    with mock.patch.object(packet_sections, "_arc_request") as found:
        summary = packet_sections._arc(item, ctx)[0]
    found.assert_not_called()
    assert summary == packet_sections.OPEN_IN_PORTAL


# --- C-7: a malformed check-in code ---------------------------------------------------------------


@pytest.mark.parametrize("code", ["", "abc", "1.XYZ", "1/2.ab", "12.ab/../x", "1.ab cd"])
def test_im_here_with_a_malformed_code_is_a_bad_request(w, code):
    m = _meeting(w["board"][0])
    r = _client(w["owner"]).post(reverse("meeting_here", args=[m.pk, "1.ab"]), {"code": code})
    assert r.status_code == 400


# --- C-9: a recused copy and a recusal after the build --------------------------------------------


def test_a_recused_copy_leaves_out_action_items_of_the_members_own_matter(w):
    from documents.models import DocumentVersion

    b = w["board"]
    earlier = _meeting(b[0], ago=60 * 24 * 10)
    own = _item(earlier, b[0], title="Fictional fence question", lot=w["lots"][1])
    due = timezone.localdate() + datetime.timedelta(days=30)
    for text, item in (("Measure the fence line", own), ("Order pool signs", None)):
        ActionItem.objects.create(
            meeting=earlier, item=item, text=text, assignee=b[0], due_on=due, created_by=b[0]
        )
    m = _meeting(b[0], ago=-60 * 24 * 3)
    _item(m, b[0], title="Fictional fence follow-up", lot=w["lots"][1])
    packets.build_packet(m, variant="board", actor=b[0])
    full = MeetingPacket.objects.get(meeting=m, variant="board")
    mine = MeetingPacket.objects.get(meeting=m, variant="recused", member=b[1])

    def text(packet):
        version = DocumentVersion.objects.get(pk=packet.version_id)
        with version.file.open("rb") as f:
            return " ".join(pdf_text(f.read()).split())

    assert "Measure the fence line" in text(full) and "Order pool signs" in text(full)
    assert "Measure the fence line" not in text(mine) and "Order pool signs" in text(mine)


def test_a_recusal_after_the_build_rebuilds_the_packet(w, django_capture_on_commit_callbacks):
    b = w["board"]
    m = _meeting(b[0], ago=-60 * 24 * 3)
    _item(m, b[0], title="Pond fountain repair")
    full = packets.build_packet(m, variant="board", actor=b[0])
    assert not MeetingPacket.objects.filter(meeting=m, variant="recused").exists()
    assert Document.objects.for_user(b[1]).filter(pk=full.document_id).exists()
    with django_capture_on_commit_callbacks(execute=True):
        agenda.add_item(
            title="Fictional fence question",
            meeting=m,
            subject_lot=w["lots"][1],
            actor=b[0],
        )
    assert MeetingPacket.objects.filter(meeting=m, variant="recused", member=b[1]).exists()
    assert not Document.objects.for_user(b[1]).filter(pk=full.document_id).exists()
    assert packets.visible_packets(b[1], m)["board"].variant == "recused"


# --- E-3: "Not present" -----------------------------------------------------------------------


def test_the_chair_marks_a_check_in_not_present_and_quorum_ignores_it(w):
    from governance import elections

    b = w["board"]
    m = _meeting(b[0], kind="annual", title="Annual owners' meeting")
    before = elections.quorum_status(m)["represented"]
    arrival, _new = checkin.arrive(m, checkin.current_code(m), actor=w["owner"])
    assert elections.quorum_status(m)["represented"] == before + 1
    url = reverse("meeting_checkin_action", args=[m.pk, "not_present"])
    # Owners and a reason-less request are refused.
    _client(w["owner2"]).post(url, {"arrival": arrival.pk, "reason": "Not here"})
    _client(b[0]).post(url, {"arrival": arrival.pk, "reason": ""})
    assert not MeetingArrivalReversal.objects.exists()
    _client(b[0]).post(url, {"arrival": arrival.pk, "reason": "Checked in from home"})
    reversal = MeetingArrivalReversal.objects.get(arrival=arrival)
    assert elections.quorum_status(m)["represented"] == before
    assert w["owner"].person.pk not in checkin.arrived_person_ids(m)
    assert all(r["person_id"] != w["owner"].person.pk for r in checkin.arrivals(m))
    event = AuditEvent.objects.get(action="meeting.arrival_reversed")
    assert event.metadata == {
        "meeting_id": m.pk,
        "arrival_id": arrival.pk,
        "reversal_id": reversal.pk,
    }
    # Append-only; once per arrival.
    with pytest.raises(AppendOnlyError):
        reversal.save()
    with pytest.raises(AppendOnlyError):
        reversal.delete()
    with pytest.raises(checkin.CheckInError):
        checkin.not_present(m, arrival.pk, reason="Again", actor=b[0])
    # The code stays on the screen share (owner 2026-12-16: only there).
    page = _client(b[0]).get(reverse("meeting_checkin", args=[m.pk])).content.decode()
    assert 'data-testid="checkin-code-note"' in page
    page = _client(b[0]).get(reverse("meeting_present", args=[m.pk])).content.decode()
    assert 'aria-label="Check-in QR code"' in page


def test_not_present_is_not_an_elevation():
    """The chair's ordinary duty (like adding a walk-in): no second person,
    notice or wait, so it is not in the Approval rules registry."""
    from core import approval_rules

    keys = {str(k) for k in approval_rules.REGISTRY}
    assert not any("not_present" in k or "arrival" in k for k in keys)


def test_a_reversed_arrival_is_left_out_of_the_minutes(w):
    b = w["board"]
    m, c = _running(w)
    arrival, _new = checkin.arrive(m, checkin.current_code(m), actor=w["owner"])
    checkin.not_present(m, arrival.pk, reason="Checked in from home", actor=b[0])
    _post(c[0], m, "end_review")
    assert w["owner"].person.display_name not in LiveMinutes.objects.get(meeting=m).text


def test_a_member_marked_not_present_who_votes_is_present_again(w):
    """0.157.0 review: a counted vote always has its member in the quorum."""
    from governance import attendance_log

    b = w["board"]
    m, c = _running(w)
    item = _item(m, b[0], title="Pool signs")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    member = b[1].person.pk
    attendance_log.mark_not_present(m, member, actor=b[0])
    assert member not in live_meeting.present_ids(m)
    _post(c[1], m, "cast", choice="approve", decision=decision.pk)
    assert member in live_meeting.latest_ballots(decision)
    assert member in live_meeting.present_ids(m)


def test_not_present_is_refused_once_the_member_voted_in_the_open_vote(w):
    """0.157.0 review: the chair can't drop a voter from the quorum mid-vote."""
    b = w["board"]
    m, c = _running(w)
    arrival, _new = checkin.arrive(m, checkin.current_code(m), actor=b[1])
    item = _item(m, b[0], title="Pool signs")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    decision = live_meeting.open_decision(m)
    _post(c[1], m, "cast", choice="object", decision=decision.pk)
    with pytest.raises(checkin.CheckInError, match="has voted"):
        checkin.not_present(m, arrival.pk, reason="Not in the room", actor=b[0])
    assert not MeetingArrivalReversal.objects.exists()
    # Nor once it is closed: their vote is in the minutes (#446 SIR-560).
    _post(c[0], m, "close_vote")
    with pytest.raises(checkin.CheckInError, match="voted at this meeting"):
        checkin.not_present(m, arrival.pk, reason="Not in the room", actor=b[0])
    assert b[1].person.pk in live_meeting.present_ids(m)


def test_only_a_written_consent_adopted_by_the_meeting_shows_in_its_record(w):
    """0.157.0 review: a failed, open or later consent is not the meeting's."""
    from governance.models import BoardDecision, BoardDecisionResult

    b = w["board"]
    m = _meeting(b[0], ago=5)
    day = datetime.timedelta(days=1)

    def summary(outcome, at):
        item = _item(m, b[0], title="Pool signs")
        decision = BoardDecision.objects.create(
            item=item, path="consent", text="Moved: signs.", rule="consent", sent_by=b[0]
        )
        if outcome:
            BoardDecisionResult.objects.create(
                decision=decision, outcome=outcome, how="signature", decided_at=at
            )
        return agenda._decision_summary(item, with_names=False, meeting=m)

    assert summary("adopted", m.starts_at - day)["motion"] == "Moved: signs."
    assert summary("failed", m.starts_at - day) is None
    assert summary("adopted", m.starts_at + 2 * day) is None
    assert summary("", None) is None


def test_no_phone_vote_for_a_member_marked_not_present_until_marked_again(w):
    """0.157.0 review: the chair can't record a vote for someone they said is
    not there; marking them present by phone again allows it."""
    from governance import attendance_log

    b = w["board"]
    m, c = _running(w, present=2)
    person = b[2].person
    live_meeting.mark_present_by_phone(m, person, actor=b[0])
    item = _item(m, b[0], title="Pool signs")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    attendance_log.mark_not_present(m, person.pk, actor=b[0])
    with pytest.raises(live_meeting.LiveMeetingError, match="marked present by phone"):
        live_meeting.record_phone_vote(m, person, "approve", actor=b[0])
    assert person.pk not in live_meeting.present_ids(m)
    live_meeting.mark_present_by_phone(m, person, actor=b[0])
    live_meeting.record_phone_vote(m, person, "approve", actor=b[0])
    assert person.pk in live_meeting.present_ids(m)


def test_a_member_who_voted_in_a_closed_vote_is_not_marked_not_present(w):
    """#446 SIR-560: the minutes would list them absent beside their vote."""
    from governance.models import BoardDecision, BoardDecisionResult, LiveBallot

    b = w["board"]
    m, _c = _running(w)
    member = b[1].person.pk
    item = _item(m, b[0], title="A closed vote")
    decision = BoardDecision.objects.create(
        item=item, path="meeting", text="Moved.", rule="meeting", meeting=m, sent_by=b[0]
    )
    LiveBallot.objects.create(
        decision=decision, person_id=member, choice="for", how="own", recorded_by=b[1]
    )
    BoardDecisionResult.objects.create(decision=decision, outcome="adopted", how="meeting")
    with pytest.raises(live_meeting.LiveMeetingError, match="voted at this meeting"):
        live_meeting.refuse_not_present_after_voting(m, member)
    live_meeting.refuse_not_present_after_voting(m, b[2].person.pk)


def test_a_disputed_phone_vote_never_proves_the_member_was_there(w):
    """Stand-in SIR-5902: the chair marked the wrong member present by phone."""
    b = w["board"]
    m, c = _running(w, present=2)
    person = b[2].person
    live_meeting.mark_present_by_phone(m, person, actor=b[0])
    item = _item(m, b[0], title="A phone vote")
    _post(c[0], m, "item", item=item.pk)
    _post(c[0], m, "open_vote")
    live_meeting.record_phone_vote(m, person, "approve", actor=b[0])
    _post(c[0], m, "close_vote")
    with pytest.raises(live_meeting.LiveMeetingError, match="voted at this meeting"):
        live_meeting.refuse_not_present_after_voting(m, person.pk)
    (vote,) = live_meeting.phone_votes_to_answer(b[2])
    live_meeting.answer_phone_vote(vote.pk, confirmed=False, note="I was not there", actor=b[2])
    live_meeting.refuse_not_present_after_voting(m, person.pk)


def test_a_draft_sent_again_for_the_next_meeting_holds_the_edits_made_meanwhile(w):
    """#742 point 7: next meeting, then approve now, an edit, then next meeting again."""
    from governance import meeting_prep

    m, c = _executive_minutes(w)
    review = reverse("live_minutes", args=[m.pk])
    c[0].post(review, {"action": "send", "mode": "next"})
    c[0].post(review, {"action": "send", "mode": "now"})
    minutes = LiveMinutes.objects.get(meeting=m)
    changed = {"action": "edit", "text": minutes.text + "\nCorrected spelling.", "private": "New."}
    c[0].post(review, changed)
    later = Meeting.objects.create(
        title="Next",
        kind=m.kind,
        starts_at=m.starts_at + datetime.timedelta(days=30),
        created_by=w["board"][0],
    )
    # Out for "approve now": the filed draft is an older text, so no packet takes it.
    assert "Corrected" not in _text(_doc(minutes.document_id))
    assert meeting_prep._draft_minutes(later) is None
    assert packets.default_draft_minutes(w["board"][0], later) is None
    c[0].post(review, {"action": "send", "mode": "next"})
    assert "Corrected spelling." in _text(_doc(minutes.document_id))
    assert "New." in _text(_doc(LiveMinutes.objects.get(meeting=m).private_document_id))
    assert meeting_prep._draft_minutes(later).pk == minutes.document_id
    assert packets.default_draft_minutes(w["board"][0], later).pk == minutes.document_id
