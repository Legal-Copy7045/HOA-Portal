"""The PDF record of a board decision (D-VOTE-RECORD, owner 2026-12-22): made
on its first download and kept, offices as held on the day of each vote,
typed signatures only for written-consent approvals, no objection notes,
checked on Verify (an executive-session decision's never publicly)."""

from __future__ import annotations

import datetime
import hashlib

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Office, OfficeHolding
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from documents import esign
from documents import public_verify as pv
from documents.models import Document
from governance import agenda, vote_record
from governance.models import BoardDecisionRecord, BoardDecisionResult, BoardVote
from governance.tests.test_board_agenda import _budget, _item_for, _meeting, _started, _votes

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "agenda.reply")


@pytest.fixture
def board():
    lots = [LotFactory(street_address=f"{n} Hillcrest Way") for n in (1, 2, 3)]
    return [make_member(board=True, lots=[lot]) for lot in lots]


def _consent(board, *, private=False, title="Adopt a lawn care policy", objector=None):
    item = agenda.add_item(
        title=title,
        kind="policy" if not private else "other",
        needs_decision=True,
        private=private,
        private_topic="collections" if private else "",
        actor=board[0],
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    # The objector last: an objection closes a unanimous consent at once.
    for user in sorted(board, key=lambda u: u is objector):
        agenda.sign(decision, approve=user is not objector, fresh=True, actor=user)
    item.refresh_from_db()
    return item, decision


def _download(client, user, item):
    client.force_login(user)
    return client.post(reverse("agenda_vote_record", args=[item.pk]))


def _bytes(response) -> bytes:
    return b"".join(response.streaming_content)


def test_first_download_makes_and_keeps_the_record(client, board):
    item, _decision = _consent(board)
    assert not BoardDecisionRecord.objects.exists()  # nothing made when the vote closed
    first = _bytes(_download(client, board[1], item))
    record = BoardDecisionRecord.objects.get()
    assert record.sha256 == hashlib.sha256(first).hexdigest()
    assert vote_record.REF_RE.match(record.ref)
    second = _bytes(_download(client, board[2], item))
    assert second == first and BoardDecisionRecord.objects.count() == 1
    actions = list(AuditEvent.objects.values_list("action", flat=True))
    assert actions.count("agenda.vote_record_made") == 1
    assert actions.count("agenda.vote_record_opened") == 2
    for e in AuditEvent.objects.filter(action__startswith="agenda.vote_record"):
        assert "lawn" not in str(e.metadata).lower()
    # Filed in the board's own folder, board visibility.
    doc = Document.objects.unscoped("t").get(pk=record.document_id)
    assert doc.folder.name == vote_record.FOLDER and doc.visibility == "board"


def test_the_pdf_states_the_motion_votes_and_typed_signatures(client, board):
    item, _decision = _consent(board)
    text = pdf_text(_bytes(_download(client, board[0], item)))
    record = BoardDecisionRecord.objects.get()
    assert "Record of board action" in text
    assert f"Resolution {item.resolution.number}" in text
    assert "written consent" in text
    for user in board:
        name = agenda._person(user).display_name
        assert f"/s/ {name}" in text
    assert record.ref in text and "/verify/" in text
    assert "Signed in the portal (written consent) after a fresh passkey" in text


def test_objection_notes_never_print(client, board):
    item = agenda.add_item(
        title="Adopt a fence policy", kind="policy", needs_decision=True, actor=board[0]
    )
    from community import services as community_services
    from core.policy import SYSTEM

    community_services.set_rule(
        key="board.action_without_meeting", value="majority", citation="Bylaws §3.9", actor=SYSTEM
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    agenda.sign(decision, approve=False, fresh=True, actor=board[2], note="Zebra reason")
    agenda.sign(decision, approve=True, fresh=True, actor=board[0])
    agenda.sign(decision, approve=True, fresh=True, actor=board[1])
    assert BoardDecisionResult.objects.get(decision=decision).outcome == "adopted"
    text = pdf_text(_bytes(_download(client, board[0], item)))
    assert "Zebra" not in text
    assert "Objected" in text
    assert "Answered in the portal (written consent)" in text
    objector = agenda._person(board[2]).display_name
    assert f"/s/ {objector}" not in text  # an objection is not a signature


def test_a_decision_not_adopted_has_no_record(client, board):
    item, decision = _consent(board, objector=board[1])
    assert decision.result.outcome != "adopted"
    assert _download(client, board[0], item).status_code == 404
    assert not BoardDecisionRecord.objects.exists()


def test_owners_and_the_auditor_cannot_download(client, board):
    item, _ = _consent(board)
    owner = make_member(lots=[LotFactory(street_address="7 Lakeview Lane")])
    auditor = make_member(roles=["auditor"])
    for user in (owner, auditor):
        assert _download(client, user, item).status_code == 404
    assert not BoardDecisionRecord.objects.exists()


def test_the_manager_downloads(client, board):
    item, _ = _consent(board)
    manager = make_member(roles=["manager"])
    response = _download(client, manager, item)
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"


def test_offices_are_those_held_on_the_day_of_the_vote(client, board):
    person = agenda._person(board[0])
    with system_access("t"):
        holding = OfficeHolding.objects.create(
            person=person,
            office=Office.PRESIDENT,
            start_date=timezone.localdate() - datetime.timedelta(days=30),
        )
    item, _ = _consent(board)
    later = timezone.now() + datetime.timedelta(days=10)
    with time_machine.travel(later, tick=False), system_access("t"):
        OfficeHolding.objects.filter(pk=holding.pk).update(end_date=timezone.localdate())
        text = pdf_text(_bytes(_download(client, board[1], item)))
    assert f"{person.display_name}, President" in text


def test_names_are_those_of_the_day_of_the_vote(client, board):
    from community.models import PersonNameChange

    item, _ = _consent(board)
    person = agenda._person(board[2])
    old = person.display_name
    with system_access("t"):
        PersonNameChange.objects.create(
            person=person,
            old_display_name=old,
            new_display_name="Casey Renamed",
            reason="Marriage",
            how="self",
        )
        type(person).objects.filter(pk=person.pk).update(display_name="Casey Renamed")
    text = pdf_text(_bytes(_download(client, board[0], item)))
    assert f"/s/ {old}" in text and "Casey Renamed" not in text


def test_no_verify_address_while_the_page_is_closed(client, board):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="esign", defaults={"enabled": False})
    item, _ = _consent(board)
    assert "/verify/" not in pdf_text(_bytes(_download(client, board[0], item)))


def test_a_private_record_names_no_closed_page(client, board):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="esign", defaults={"enabled": False})
    f = vote_record.facts(BoardDecisionResult.objects.get(decision=_consent(board)[1]))
    f.private = True
    assert "Verify" not in pdf_text(vote_record.render(f, "R-ABCDEFGHJK"))
    FeatureSetting.objects.update_or_create(key="esign", defaults={"enabled": True})
    assert "Verify a signed document" in pdf_text(vote_record.render(f, "R-ABCDEFGHJK"))


def test_a_vote_disputed_after_the_record_was_made_is_not_named_publicly(client, board):
    from governance.models import PhoneVoteAnswer

    item, decision, vote = _phone_decision(board)
    data = _bytes(_download(client, board[0], item))
    page = reverse("agenda_item", args=[item.pk])
    assert "vote-record-disputed" not in client.get(page).content.decode()
    with system_access("t"):
        PhoneVoteAnswer.objects.create(
            vote=vote,
            meeting=decision.meeting,
            person=vote.person,
            confirmed=False,
            note="Zebra",
            answered_by=board[1],
        )
    outcome = pv.check_file(data).outcome
    assert "questioned after this record was made" in outcome
    assert "disputed" not in outcome and vote.person.display_name not in outcome
    # The board sees it beside the kept file, and in full signed in.
    assert "vote-record-disputed" in client.get(page).content.decode()
    assert "disputed the vote" in vote_record.facts(decision.result).disputes


def test_an_answer_and_the_record_wait_for_each_other(client, board, monkeypatch):
    """#470: an answer timed before the record but saved after its disputes were read was
    in neither the PDF nor the page's note. Both take the result's lock, the answer before
    its time is set."""
    from core import locks
    from governance import live_meeting
    from governance.models import BoardDecisionResult, PhoneVoteAnswer

    item, decision, vote = _phone_decision(board)
    result = BoardDecisionResult.objects.get(decision=decision)
    taken = []
    real = locks.lock

    def lock(model, *keys, **kwargs):
        answers = PhoneVoteAnswer.objects.unscoped("t").filter(vote=vote).count()
        taken.append((getattr(model, "__name__", ""), keys, answers))
        return real(model, *keys, **kwargs)

    monkeypatch.setattr(live_meeting.locks, "lock", lock)
    monkeypatch.setattr(vote_record, "lock", lock)
    voter = next(u for u in board if agenda._person(u) == vote.person)
    live_meeting.answer_phone_vote(vote.pk, confirmed=True, actor=voter)
    assert ("BoardDecisionResult", (result.pk,), 0) in taken
    taken.clear()
    _download(client, board[0], item)
    assert ("BoardDecisionResult", (result.pk,), 1) in taken


def test_the_record_is_append_only(client, board):
    item, _ = _consent(board)
    _download(client, board[0], item)
    record = BoardDecisionRecord.objects.get()
    with pytest.raises(AppendOnlyError):
        record.save()
    with pytest.raises(AppendOnlyError):
        BoardDecisionRecord.objects.all().delete()


def test_public_verify_confirms_a_record_by_file_and_code(client, board):
    item, _ = _consent(board)
    data = _bytes(_download(client, board[0], item))
    record = BoardDecisionRecord.objects.get()
    by_file = pv.check_file(data)
    assert by_file.genuine and by_file.kind == "record"
    assert item.resolution.number in by_file.title
    names = {name for name, _office, _vote in by_file.votes}
    assert agenda._person(board[0]).display_name in names
    by_code = pv.check_code(record.ref.lower())
    assert by_code.genuine and by_code.by == "code"
    assert not pv.check_file(data + b"\n").genuine
    assert not pv.check_code("R-2345678923").genuine
    client.logout()
    page = client.post(reverse("public_verify"), {"code": record.ref})
    assert page.status_code == 200 and b"verify-record-genuine" in page.content


def test_an_executive_session_record_is_never_confirmed_publicly(client, board):
    item, _ = _consent(board, private=True, title="Zebra collections matter")
    data = _bytes(_download(client, board[0], item))
    record = BoardDecisionRecord.objects.get()
    text = pdf_text(data)
    assert "CONFIDENTIAL - BOARD ONLY" in text and "EX-" in text
    assert "/verify/" not in text
    assert not pv.check_file(data).genuine
    assert not pv.check_code(record.ref).genuine
    # Signed in: the board sees it; the auditor never (not in the library either).
    assert esign.verify_copy(data, actor=board[1]).outcome == "record"
    auditor = make_member(roles=["auditor"])
    assert esign.verify_copy(data, actor=auditor).outcome != "record"
    assert not Document.objects.for_user(auditor).filter(pk=record.document_id).exists()
    assert Document.objects.for_user(board[1]).filter(pk=record.document_id).exists()


def test_signed_in_verify_names_a_public_record(board):
    owner = make_member(lots=[LotFactory(street_address="9 Lakeview Lane")])
    item, _ = _consent(board)
    result = BoardDecisionResult.objects.get(decision=agenda.latest_decision(item))
    record = vote_record.get_or_make(result, actor=board[0])
    with record.version.file.open("rb") as f:
        data = f.read()
    found = esign.verify_copy(data, actor=owner)
    assert found.outcome == "record" and found.record == record


def test_meeting_votes_say_how_they_were_recorded(client, board):
    meeting = governance_meeting(board[0])
    item = agenda.add_item(
        title="Paint the entrance sign", meeting=meeting, needs_decision=True, actor=board[0]
    )
    eligible, _ = agenda.voters(item)
    agenda.record_meeting_votes(item, votes={p.pk: "approve" for p in eligible}, actor=board[0])
    text = pdf_text(_bytes(_download(client, board[1], item)))
    recorder = agenda._person(board[0]).display_name
    assert "Decided at the board meeting of" in text
    assert f"Voted at the meeting; entered in the portal by {recorder}" in text
    assert "/s/" not in text  # meeting votes are votes, not signatures
    assert BoardVote.objects.unscoped("t").filter(decision__item=item, how="recorded").exists()


def test_a_guided_meeting_vote_shows_when_it_was_cast(client, board):
    """The BoardVote is written when the chair closes the vote; the record
    gives the time of the member's own last ballot, and none for an absentee."""
    from governance.models import BoardDecision, LiveBallot

    item = agenda.add_item(title="Buy mulch", needs_decision=True, actor=board[0])
    people = [agenda._person(u) for u in board]
    now = timezone.now()
    cast = now - datetime.timedelta(hours=2)
    with system_access("t"):
        decision = BoardDecision.objects.create(
            item=item,
            path="meeting",
            text="Buy mulch.",
            rule="meeting",
            meeting=governance_meeting(board[0]),
            eligible=[p.pk for p in people],
            sent_by=board[0],
        )
        for person, how in ((people[0], "own"), (people[1], "recorded")):
            LiveBallot.objects.create(
                decision=decision,
                person=person,
                choice="approve",
                how=how,
                recorded_by=board[0],
                cast_at=cast,
            )
            BoardVote.objects.create(
                decision=decision,
                person=person,
                choice="approve",
                how=how,
                recorded_by=board[0],
                recorded_at=now,
            )
        BoardVote.objects.create(
            decision=decision,
            person=people[2],
            choice="absent",
            how="recorded",
            recorded_by=board[0],
        )
        result = BoardDecisionResult.objects.create(
            decision=decision, outcome="adopted", approvals=2, absent=1, how="meeting"
        )
    own, phone, absent = vote_record.facts(result).votes
    assert vote_record.facts(result).decided_on == timezone.localdate(result.decided_at)
    assert (own.at, own.how) == (cast, "Voted on their own device at the meeting")
    assert (phone.at, phone.how) == (cast, "By phone, recorded by the chair")
    assert (absent.vote, absent.at, absent.how) == ("Absent", None, "")


def _phone_decision(board, *, text="Buy mulch."):
    from governance.models import BoardDecision, LiveBallot

    item = agenda.add_item(title="Buy mulch", needs_decision=True, actor=board[0])
    person = agenda._person(board[1])
    meeting = governance_meeting(board[0])
    with system_access("t"):
        decision = BoardDecision.objects.create(
            item=item,
            path="meeting",
            text=text,
            rule="meeting",
            meeting=meeting,
            eligible=[person.pk],
            sent_by=board[0],
        )
        common = {"decision": decision, "person": person, "choice": "approve"}
        common |= {"how": "recorded", "recorded_by": board[0]}
        LiveBallot.objects.create(**common)
        vote = BoardVote.objects.create(**common)
        BoardDecisionResult.objects.create(
            decision=decision, outcome="adopted", approvals=1, how="meeting"
        )
    return item, decision, vote


def test_a_disputed_phone_vote_waits_and_is_then_stated(client, board):
    from governance.models import PhoneVoteAnswer, PhoneVoteDisputeResolution

    item, decision, vote = _phone_decision(board)
    with system_access("t"):
        answer = PhoneVoteAnswer.objects.create(
            vote=vote,
            meeting=decision.meeting,
            person=vote.person,
            confirmed=False,
            note="Zebra",
            answered_by=board[1],
        )
    assert _download(client, board[0], item).status_code == 302
    assert not BoardDecisionRecord.objects.exists()
    PhoneVoteDisputeResolution.objects.create(
        answer=answer, outcome="minutes", note="Zebra", resolved_by=board[2]
    )
    data = _bytes(_download(client, board[0], item))
    text = pdf_text(data)
    assert "disputed the vote recorded for them by phone" in text and "Zebra" not in text
    assert "disputed the vote" in pv.check_file(data).outcome


def test_a_question_sent_to_owners_is_never_adopted(client, board):
    from governance.live_chair import OWNER_VOTE_PREFIX

    item, _decision, _vote = _phone_decision(board, text=OWNER_VOTE_PREFIX + "Buy mulch.")
    data = _bytes(_download(client, board[0], item))
    assert "Sent to an owner vote" in pdf_text(data) and "Adopted" not in pdf_text(data)
    answer = pv.check_file(data)
    assert "Sent to an owner vote" in answer.outcome and "Adopted" not in answer.outcome


def test_votes_entered_days_later_keep_the_meetings_date_and_offices(client, board):
    person = agenda._person(board[0])
    meeting = governance_meeting(board[0])
    item = agenda.add_item(
        title="Repair the fence", meeting=meeting, needs_decision=True, actor=board[0]
    )
    day = timezone.localdate(meeting.starts_at)
    with time_machine.travel(timezone.now() + datetime.timedelta(days=12), tick=False):
        with system_access("t"):
            OfficeHolding.objects.create(
                person=person, office=Office.PRESIDENT, start_date=timezone.localdate()
            )
        eligible, _ = agenda.voters(item)
        agenda.record_meeting_votes(item, votes={p.pk: "approve" for p in eligible}, actor=board[0])
        result = BoardDecisionResult.objects.get(decision=agenda.latest_decision(item))
        f = vote_record.facts(result)
    assert f.decided_on == day
    entered = vote_record._day_words(timezone.localdate(result.decided_at))
    assert f"entered in the portal on {entered}" in f.how_words
    assert {v.office for v in f.votes} == {"Director"}


def test_votes_entered_for_a_meeting_held_later_are_of_the_day_it_was_held(client, board):
    from governance.models import LiveMeeting, Meeting

    meeting = governance_meeting(board[0])
    item = agenda.add_item(
        title="Repair the fence", meeting=meeting, needs_decision=True, actor=board[0]
    )
    held = meeting.starts_at
    Meeting.objects.filter(pk=meeting.pk).update(starts_at=held - datetime.timedelta(days=14))
    LiveMeeting.objects.create(
        meeting=meeting, started_at=held, started_by=board[0], chair=board[0]
    )
    eligible, _ = agenda.voters(item)
    agenda.record_meeting_votes(item, votes={p.pk: "approve" for p in eligible}, actor=board[0])
    result = BoardDecisionResult.objects.get(decision=agenda.latest_decision(item))
    assert vote_record.facts(result).decided_on == timezone.localdate(held)


def test_a_record_is_never_offered_as_minutes(client, board):
    from governance import packets

    item, _ = _consent(board)
    _download(client, board[0], item)
    record = BoardDecisionRecord.objects.get()
    assert not packets.minutes_choices(board[0]).filter(pk=record.document_id).exists()


def test_a_file_waiting_for_the_scanner_explains_itself(client, board, monkeypatch):
    from documents import services as documents

    item, _ = _consent(board)
    monkeypatch.setattr(documents, "downloadable", lambda version: False)
    response = _download(client, board[0], item)
    assert response.status_code == 302
    page = client.get(response["Location"]).content.decode()
    assert "until it passes a malware scan" in page


def test_a_folder_owners_can_read_is_refused_with_the_reason(client, board):
    from core.policy import SYSTEM
    from documents import services as documents

    documents.create_folder(name=vote_record.FOLDER, visibility="owners", actor=SYSTEM)
    item, _ = _consent(board)
    assert _download(client, board[0], item).status_code == 302
    assert not BoardDecisionRecord.objects.exists()


def governance_meeting(by):
    from governance import services as governance
    from governance.models import Meeting

    meeting = governance.create_meeting(
        title="Board meeting",
        kind="board",
        location="Hillcrest pavilion",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=by,
    )
    Meeting.objects.filter(pk=meeting.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=5)
    )
    meeting.refresh_from_db()
    return meeting


@pytest.mark.parametrize(
    ("silent", "outcome"), [("novote", "adopted"), ("object", "failed"), ("abstain", "failed")]
)
def test_present_without_voting_counts_for_the_quorum_only(client, board, silent, outcome):
    """#510: the rule printed is a majority of those present and voting."""
    _budget(board[0])
    meeting = _meeting(board[0])
    item = _item_for("budget")
    agenda.send(item, path="meeting", actor=board[0])
    _started(meeting)
    item.refresh_from_db()
    votes = _votes(item)
    others = dict.fromkeys(list(votes)[1:], silent)
    agenda.record_meeting_votes(item, votes=votes | others, actor=board[1])
    result = BoardDecisionResult.objects.get(decision__item=item)
    client.force_login(board[1])
    assert result.outcome == outcome
    assert "present and voting" in result.decision.rule_citation
    # Whoever was present without voting is named by number wherever the count stands (#503).
    told = agenda.closed_email(result.decision, item, result.outcome, "meeting")["outcome"]
    page = client.get(reverse("agenda_item", args=[item.pk])).content.decode()
    row = AuditEvent.objects.filter(action="agenda.votes_recorded").latest("pk")
    number = len(others) if silent == "novote" else 0
    assert row.metadata["not_voting"] == number
    assert (f"{number} present without voting" in told) is bool(number)
    assert (f"{number} present, did not vote" in page) is bool(number)
