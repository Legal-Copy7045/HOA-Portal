"""Aikido #7, #14, #36, #39 (0.118): nobody edits, withdraws or takes off a
meeting an agenda item about their own matter (D65); a member who becomes a
party while a written consent is open cannot sign it; an edit or a send that
lost a race with a written consent's send is refused under the item's lock.
Fictional data."""

from __future__ import annotations

import pytest

from audit.models import AuditEvent
from community import services as community
from community.models import Lot
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from governance import agenda
from governance.models import AgendaItem, BoardVote
from governance.tests.test_board_agenda import _final_notice_case, _item_for, _meeting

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
