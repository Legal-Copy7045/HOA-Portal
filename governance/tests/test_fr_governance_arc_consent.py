"""Full review 2026-12-28, governance G3: an ARC request referred to the board is decided
by whichever way the board decides (written consent, a meeting's votes typed in afterward,
the live meeting), exactly once, with the letter and email of any ARC decision.
Fictional data only."""

import pytest
from django.core import mail

from arc import approval_notice, notify
from arc import services as arc
from arc.models import ArcRequest, ArcState, Decision, DecisionVote
from arc.tests.test_two_votes_send_back import in_review, near_deadline
from community.models import RoleAssignment
from core.scoping import system_access
from core.tests.pdftext import page_total, pdf_text
from governance import agenda
from governance.models import AgendaItem, AgendaState, BoardDecision, BoardDecisionResult
from governance.tests import test_live_meeting_090 as live

pytestmark = pytest.mark.django_db


def _referred():
    aw = live._arc_world()
    with system_access("t"):
        for who in (aw["r2"], aw["r3"], aw["neighbor_reviewer"]):
            RoleAssignment.objects.filter(person__user=who).delete()
    req = near_deadline(in_review(aw))
    arc.refer_if_short(req, arc.VoteStage.REVIEW)  # one reviewer left: the board decides
    item = AgendaItem.objects.unscoped("t").get(source_key="arc_referral", source_id=req.pk)
    return aw, req, item, [aw["b1"], aw["b2"], aw["b3"]]


def _req(req):
    return ArcRequest.objects.unscoped("t").get(pk=req.pk)


def _decisions(req):
    with system_access("t"):
        return list(Decision.objects.filter(request=req))


def test_g3_an_arc_referral_adopted_by_written_consent_decides_the_request(
    django_capture_on_commit_callbacks,
):
    _aw, req, item, board = _referred()
    assert agenda.consent_offered(item)  # the Board agenda offers "without a meeting"
    assert ArcState.APPROVED in {k for k, _ in agenda.outcome_asked(item)}
    decision = agenda.send(
        item,
        path="consent",
        motion_text=f"Resolved, that the board approves ARC request #{req.pk}.",
        record_outcome=ArcState.APPROVED,
        actor=board[0],
    )
    assert decision.record_outcome == ArcState.APPROVED
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        for u in board:
            agenda.sign(decision, approve=True, actor=u)
    item.refresh_from_db()
    result = BoardDecisionResult.objects.get(decision=decision)
    assert result.outcome == "adopted" and result.approvals == 3
    # The board's decision is the request's decision: decided, recorded, the owner told.
    req = _req(req)
    assert req.state == ArcState.APPROVED
    assert item.state == AgendaState.RECORDED
    assert item.outcome_note == f"ARC decision recorded on request #{req.pk}"
    (made,) = _decisions(req)
    assert made.outcome == ArcState.APPROVED
    assert made.at_board_meeting.startswith("Written consent of the board, ")
    assert made.at_board_meeting.endswith(result.executive_number)
    # Told as for any approval: the official approval notice to the home's owners (by
    # email to those who chose it, else the letter once by paper mail, D-ARC-ACK).
    assert approval_notice.notice_for(made) is not None
    # The letter fits one page and says how the board decided, never who approved.
    data = arc.decision_letter(req, made)
    assert page_total(data) == 1
    text = " ".join(pdf_text(data).split())
    assert "Board decision: Written consent of the board" in text and "Decided by" not in text
    for u in board:
        assert agenda._person(u).display_name not in text
    # Exactly once: nothing is left to apply, and nothing is voted twice.
    with pytest.raises(agenda.AgendaError):
        agenda.apply_again(item, actor=board[1])
    with system_access("t"):
        assert DecisionVote.objects.filter(request=req).count() == 3
    assert len(_decisions(req)) == 1


def test_g3_a_written_consent_on_an_arc_referral_asks_what_is_decided():
    _aw, _r, item, board = _referred()
    with pytest.raises(agenda.AgendaError, match="Choose what the board decides"):
        agenda.send(item, path="consent", motion_text="Resolved, to approve.", actor=board[0])
    with pytest.raises(agenda.AgendaError, match="Choose what the board decides"):
        agenda.send(
            item,
            path="consent",
            motion_text="Resolved, to approve.",
            record_outcome="deemed_approved",
            actor=board[0],
        )
    item.refresh_from_db()
    assert item.state == AgendaState.PROPOSED and not BoardDecision.objects.filter(item=item)


def test_g3_a_denial_by_written_consent_is_a_denial_and_an_objection_decides_nothing():
    _aw, req, item, board = _referred()
    words = f"Resolved, that the board denies ARC request #{req.pk}: the fence is too tall."
    decision = agenda.send(
        item, path="consent", motion_text=words, record_outcome=ArcState.DENIED, actor=board[0]
    )
    agenda.sign(decision, approve=True, actor=board[0])
    agenda.sign(decision, approve=False, actor=board[1])  # unanimous rule: it fails
    assert _req(req).state == ArcState.IN_REVIEW and not _decisions(req)
    item.refresh_from_db()
    assert item.state != AgendaState.RECORDED  # back with the board, never a silent decision
    with system_access("t"):
        assert not DecisionVote.objects.filter(request=req).exists()


def _typed(item, board, outcome, choices=None):
    m = live._meeting(board[0])
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(meeting=m, state="sent")
    item.refresh_from_db()
    votes = {agenda._person(u).pk: "approve" for u in board}
    votes.update(choices or {})
    return agenda.record_meeting_votes(
        item,
        votes=votes,
        motion_text=f"Resolved, that the board decides ARC request #{item.source_id}.",
        record_outcome=outcome,
        actor=board[0],
    )


def test_g3_the_same_when_the_meetings_votes_are_typed_in_afterward(
    django_capture_on_commit_callbacks,
):
    aw, req, item, board = _referred()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        item = _typed(item, board, ArcState.DENIED)
    assert item.state == AgendaState.RECORDED
    req = _req(req)
    assert req.state == ArcState.DENIED
    (made,) = _decisions(req)
    assert made.outcome == ArcState.DENIED and made.at_board_meeting.startswith("Board meeting ")
    assert notify.send_decision_email(made.pk) == 1
    assert aw["owner"].email in mail.outbox[-1].to


def test_g3_typed_votes_on_an_arc_referral_ask_what_is_decided():
    _aw, req, item, board = _referred()
    with pytest.raises(agenda.AgendaError, match="Choose what the board decides"):
        _typed(item, board, "")
    assert _req(req).state == ArcState.IN_REVIEW
    assert not BoardDecision.objects.filter(item=item).exists()


def test_g3_a_motion_that_fails_at_the_meeting_leaves_the_request_with_the_board():
    _aw, req, item, board = _referred()
    lost = {agenda._person(u).pk: "object" for u in board[1:]}
    item = _typed(item, board, ArcState.APPROVED, lost)
    assert item.state == AgendaState.FAILED
    assert _req(req).state == ArcState.IN_REVIEW and not _decisions(req)


def test_g3_an_item_adopted_before_the_fix_is_applied_with_the_outcome_chosen_then():
    """A consent adopted with no outcome (before 0.222.0) is no longer stuck: Apply again
    takes the outcome the board decided."""
    _aw, req, item, board = _referred()
    decision = agenda._send_consent(item, "Resolved, to approve the request.", {}, board[0], None)
    for u in board:
        agenda.sign(decision, approve=True, actor=u)
    item.refresh_from_db()
    assert item.state == AgendaState.ADOPTED and "Not yet applied" in item.outcome_note
    assert agenda.outcome_missing(item)
    agenda.apply_again(item, actor=board[1])  # still asks
    item.refresh_from_db()
    assert item.state == AgendaState.ADOPTED
    with pytest.raises(agenda.AgendaError):
        agenda.apply_again(item, record_outcome="no_such", actor=board[1])
    agenda.apply_again(item, record_outcome=ArcState.APPROVED, actor=board[1])
    item.refresh_from_db()
    assert item.state == AgendaState.RECORDED and _req(req).state == ArcState.APPROVED


def test_g3_the_item_page_asks_and_shows_the_outcome():
    _aw, req, item, board = _referred()
    client = live._client(board[1])
    page = client.get(f"/board/agenda/{item.pk}/")
    assert page.status_code == 200
    assert b'data-testid="send-outcome"' in page.content
    agenda.send(
        item,
        path="consent",
        motion_text=f"Resolved, that the board approves ARC request #{req.pk}.",
        record_outcome=ArcState.APPROVED,
        actor=board[0],
    )
    page = client.get(f"/board/agenda/{item.pk}/")
    assert b"If approved, the request is decided: Approved." in page.content
