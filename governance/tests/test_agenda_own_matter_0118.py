"""Aikido #7, #14, #36, #39 (0.118): nobody edits, withdraws or takes off a
meeting an agenda item about their own matter (D65); a member who becomes a
party while a written consent is open cannot sign it; an edit or a send that
lost a race with a written consent's send is refused under the item's lock.
Fictional data."""

from __future__ import annotations

from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied

from audit.models import AuditEvent
from community import services as community
from community.models import Lot
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from governance import agenda
from governance.models import AgendaItem, BoardVote
from governance.tests.test_board_agenda import (
    _final_notice_case,
    _item_for,
    _meeting,
    _started,
    _votes,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "agenda.reply")


@pytest.fixture
def board():
    lots = [LotFactory(street_address=f"{n} Beta Way") for n in (1, 2, 3)]
    return [make_member(board=True, lots=[lot]) for lot in lots]


def _refusals():
    return AuditEvent.objects.filter(action="policy.own_matter_refused").count()


def _edit(item, actor):
    return agenda.update_item(
        item,
        title=item.title,
        description="Changed",
        motion_text="Changed motion",
        needs_decision=True,
        private=item.private,
        private_topic=item.private_topic,
        private_reason=item.private_reason,
        actor=actor,
    )


def _own_item(board):
    lot = Lot.objects.unscoped("t").get(street_address="3 Beta Way")
    _final_notice_case(lot, board[0])
    return _item_for("collection_referral")


def test_own_matter_item_cannot_be_edited_withdrawn_or_taken_off(board):
    item = _own_item(board)
    before = _refusals()
    with pytest.raises(agenda.AgendaError, match="own"):
        _edit(item, board[2])
    with pytest.raises(agenda.AgendaError, match="own"):
        agenda.withdraw_item(item, actor=board[2])
    meeting = _meeting(board[0])
    agenda.send(item, path="meeting", meeting=meeting, actor=board[0])
    item.refresh_from_db()
    with pytest.raises(agenda.AgendaError, match="own"):
        agenda.remove_from_meeting(item, actor=board[2])
    assert _refusals() == before + 3
    item.refresh_from_db()
    assert item.meeting_id == meeting.pk and item.state != "withdrawn"
    # Another member still can.
    agenda.remove_from_meeting(item, actor=board[0])
    _edit(item, board[0])
    agenda.withdraw_item(item, actor=board[0])


def test_a_member_who_becomes_a_party_during_the_consent_cannot_sign(board):
    lot = LotFactory(street_address="9 Gamma Court")
    owner = make_member(lots=[lot])
    assert owner
    _final_notice_case(lot, board[0])
    item = _item_for("collection_referral")
    decision = agenda.send(item, path="consent", actor=board[0])
    me = agenda._person(board[1])
    assert me.pk in decision.eligible
    # Board member 2 joins the home as a co-owner while the consent is open.
    community.record_ownership(person=me, lot=lot, start_date=days_ago(1), actor=SYSTEM)
    before = _refusals()
    with pytest.raises(agenda.AgendaError, match="own matter"):
        agenda.sign(decision, approve=True, fresh=True, actor=board[1])
    assert _refusals() == before + 1
    assert not BoardVote.objects.unscoped("test").filter(decision=decision, person=me).exists()


def test_a_stale_edit_or_send_after_a_consent_was_sent_is_refused(board):
    item = agenda.add_item(
        title="Adopt a tree policy", kind="policy", needs_decision=True, actor=board[0]
    )
    stale = AgendaItem.objects.unscoped("t").get(pk=item.pk)
    agenda.send(item, path="consent", actor=board[0])
    # The stale copy still reads "proposed": the checks under the lock refuse.
    assert stale.state == "proposed"
    with pytest.raises(agenda.AgendaError):
        agenda.send(stale, path="meeting", meeting=_meeting(board[0]), actor=board[1])
    with pytest.raises(agenda.AgendaError, match="can no longer be changed"):
        _edit(stale, board[1])


def _stuck_consent(board):
    """A written consent on a home's matter where board member 2 then joins the home."""
    lot = LotFactory(street_address="9 Gamma Court")
    make_member(lots=[lot])
    _final_notice_case(lot, board[0])
    item = _item_for("collection_referral")
    decision = agenda.send(item, path="consent", actor=board[0])
    me = agenda._person(board[1])
    community.record_ownership(person=me, lot=lot, start_date=days_ago(1), actor=SYSTEM)
    return item, decision, me


def test_a_consent_a_new_party_can_no_longer_sign_can_be_taken_to_a_meeting(board):
    """0.118.0 review BUG-006 (catch-up #304): the board closes a written consent that can
    no longer pass and the item goes to the next board meeting with the reason."""
    item, decision, me = _stuck_consent(board)
    assert [p.pk for p in agenda.unreachable_signers(decision)] == [me.pk]
    assert agenda.consent_unreachable(decision)
    # The new party cannot close it (their own matter now), another member can.
    with pytest.raises(agenda.AgendaError, match="own"):
        agenda.consent_to_meeting(item, actor=board[1])
    agenda.consent_to_meeting(item, actor=board[0])
    item.refresh_from_db()
    assert agenda._open_consent(item) is None
    assert item.state == "lapsed"
    assert "can no longer sign" in item.outcome_note
    assert AuditEvent.objects.filter(action="agenda.decided", metadata__how="unreachable").exists()
    with pytest.raises(agenda.AgendaError, match="closed"):
        agenda.consent_to_meeting(item, actor=board[0])


def test_a_consent_every_signer_can_still_sign_cannot_be_closed_this_way(board):
    item = agenda.add_item(
        title="Adopt a tree policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    assert agenda.unreachable_signers(decision) == []
    assert not agenda.consent_unreachable(decision)
    with pytest.raises(agenda.AgendaError, match="can still come"):
        agenda.consent_to_meeting(item, actor=board[0])
    # A signer who has signed is never a missing signature.
    agenda.sign(decision, approve=True, fresh=True, actor=board[1])
    assert agenda.unreachable_signers(decision) == []


def test_the_item_page_offers_closing_a_stuck_consent(board, client):
    item, _decision, _me = _stuck_consent(board)
    client.force_login(board[0])
    page = client.get(f"/board/agenda/{item.pk}/").content.decode()
    assert 'data-testid="consent-stuck"' in page and 'value="consent_to_meeting"' in page
    response = client.post(f"/board/agenda/{item.pk}/", {"action": "consent_to_meeting"})
    assert response.status_code == 302
    item.refresh_from_db()
    assert item.state == "lapsed"


@pytest.mark.parametrize("majority", [False, True], ids=["unanimous", "majority"])
def test_a_signer_who_left_the_board_is_a_signature_that_cannot_come(board, majority):
    from community import services as cs
    from community.models import BoardSeat, SeatEndReason

    if majority:
        community.set_rule(
            key="board.action_without_meeting", value="majority", citation="Bylaws", actor=SYSTEM
        )
    item = agenda.add_item(
        title="Adopt a tree policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    gone = agenda._person(board[2])
    seat = BoardSeat.objects.unscoped("t").active().get(person=gone)
    cs.end_board_seat(seat, reason=SeatEndReason.RESIGNED, actor=SYSTEM)
    # A unanimous one needs the directors in office, so it no longer asks them (#680).
    # Under a majority rule the list stays as it was sent: that signature can't come.
    assert [p.pk for p in agenda.unreachable_signers(decision)] == ([gone.pk] if majority else [])
    assert (gone.pk in agenda.asked(decision)) == majority


def test_under_the_majority_rule_a_consent_is_stuck_only_when_a_majority_cannot_come(board):
    community.set_rule(
        key="board.action_without_meeting", value="majority", citation="Bylaws §4.9", actor=SYSTEM
    )
    item, decision, me = _stuck_consent(board)
    assert decision.rule == agenda.MAJORITY and len(decision.eligible) == 3
    # One of three cannot sign: two can still make a majority.
    assert [p.pk for p in agenda.unreachable_signers(decision)] == [me.pk]
    assert not agenda.consent_unreachable(decision)
    with pytest.raises(agenda.AgendaError, match="can still come"):
        agenda.consent_to_meeting(item, actor=board[0])
    # One objects: the two left can no longer reach a majority of three.
    agenda.sign(decision, approve=False, fresh=True, actor=board[2])
    assert agenda._open_consent(item) is not None  # 1 objection of 3 does not fail it
    assert agenda.consent_unreachable(decision)
    agenda.consent_to_meeting(item, actor=board[0])
    item.refresh_from_db()
    assert item.state == "lapsed"


def test_the_manager_and_owners_cannot_close_a_consent(board, client):
    from community.models import Role

    item, _decision, _me = _stuck_consent(board)
    manager = make_member(roles=[Role.MANAGER])
    with pytest.raises(PermissionDenied):
        agenda.consent_to_meeting(item, actor=manager)
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    response = client.post(f"/board/agenda/{item.pk}/", {"action": "consent_to_meeting"})
    assert response.status_code in (403, 404)
    assert agenda._open_consent(item) is not None


# --- CodeRabbit governance F005 and F007: decided while a step waited for the item's lock ---------


def _policy_item(board):
    return agenda.add_item(
        title="Adopt a tree policy",
        kind="policy",
        needs_decision=True,
        motion_text="Resolved: the tree policy.",
        actor=board[0],
    )


def test_an_item_adopted_meanwhile_is_not_withdrawn_taken_off_or_brought_forward(board):
    item = _policy_item(board)
    meeting = _started(_meeting(board[0]))
    agenda.send(item, path="meeting", meeting=meeting, actor=board[0])
    stale = AgendaItem.objects.unscoped("t").get(pk=item.pk)
    agenda.record_meeting_votes(stale, votes=_votes(stale), actor=board[0])
    old = AgendaItem.objects.unscoped("t").get(pk=item.pk)
    assert old.state in ("adopted", "recorded")
    old.state = "sent"  # as each page read it before the vote was recorded
    with pytest.raises(agenda.AgendaError, match="already closed"):
        agenda.withdraw_item(old, actor=board[0])
    with pytest.raises(agenda.AgendaError, match="not waiting"):
        agenda.remove_from_meeting(old, actor=board[0])
    other = _started(_meeting(board[0]))
    old.meeting = _meeting(board[0], days=9)
    with pytest.raises(agenda.AgendaError, match="has been decided"):
        agenda.bring_forward(old, other, actor=board[0])
    assert AgendaItem.objects.unscoped("t").get(pk=item.pk).state in ("adopted", "recorded")


def test_the_same_votes_sent_twice_make_one_decision(board):
    item = _policy_item(board)
    agenda.send(item, path="meeting", meeting=_started(_meeting(board[0])), actor=board[0])
    first, second = (AgendaItem.objects.unscoped("t").get(pk=item.pk) for _ in range(2))
    agenda.record_meeting_votes(first, votes=_votes(first, "object"), actor=board[0])
    assert first.state == "failed" and second.state == "sent"
    with pytest.raises(agenda.AgendaError, match="already been decided"):
        agenda.record_meeting_votes(second, votes=_votes(second), actor=board[1])
    assert item.decisions.count() == 1


def test_an_item_is_not_withdrawn_while_its_live_vote_is_open(board):
    """0.168.0 SIR-503: closing the vote then adopted the withdrawn item."""
    from governance import live_meeting
    from governance.models import TopicRequestState

    item = _policy_item(board)
    meeting = _started(_meeting(board[0]))
    agenda.send(item, path="meeting", meeting=meeting, actor=board[0])
    item.refresh_from_db()
    open_vote = mock.Mock(item_id=item.pk)
    with (
        mock.patch.object(live_meeting, "open_decision", return_value=open_vote),
        pytest.raises(agenda.AgendaError, match="open at the live meeting"),
    ):
        agenda.withdraw_item(item, actor=board[0])
    with (  # an owner's topic closes the same way
        mock.patch.object(live_meeting, "open_decision", return_value=open_vote),
        pytest.raises(agenda.AgendaError, match="open at the live meeting"),
    ):
        agenda._lock_topic(mock.Mock(agenda_item=item, state=TopicRequestState.CONSIDERING))
    assert agenda.withdraw_item(item, actor=board[0]).state == "withdrawn"
