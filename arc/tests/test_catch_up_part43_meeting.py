"""Catch-up part 43, an ARC appeal decided at a live board meeting without a citation (#684)."""

import pytest

from arc import services as arc
from arc.models import ArcRequest, ArcState
from community.models import GoverningRule
from core.scoping import system_access
from governance.models import AgendaItem, AgendaState
from governance.tests import test_live_meeting_090 as live

pytestmark = pytest.mark.django_db


def _run(cited, outcome):
    aw = live._arc_world()
    from arc.tests.test_two_votes_send_back import in_review

    if not cited:
        with system_access("t"):
            GoverningRule.objects.filter(key="arc.review_days").update(citation="")
    from community.models import Role
    from community.tests.factories import make_member

    # Two of the three directors also sit on the committee and denied it: one is left.
    c1 = make_member(board=True, roles=[Role.ARC_REVIEWER])
    c2 = make_member(board=True, roles=[Role.ARC_REVIEWER])
    from community import services as community
    from community.models import BoardSeat
    from core.policy import SYSTEM

    with system_access("t"):
        seats = list(BoardSeat.objects.filter(person__user__in=[aw["b2"], aw["b3"]]))
    for seat in seats:
        community.end_board_seat(seat, reason="resigned", actor=SYSTEM)
    req = in_review(aw)
    for who in (c1, c2):
        arc.decide(
            req,
            outcome=ArcState.DENIED,
            reasons="Too tall",
            citation="Declaration §6.1",
            actor=who,
        )
    req.refresh_from_db()
    arc.ARC.apply(req, "appeal", actor=aw["owner"], note="Lowered it")
    item = AgendaItem.objects.unscoped("t").get(source_key="arc_referral", source_id=req.pk)
    m = live._meeting(aw["b1"])
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(meeting=m, state="sent")
    clients = [live._client(u) for u in (aw["b1"], c1, c2)]
    live._post(clients[0], m, "start")
    for c in clients:
        live._post(c, m, "check_in")
    live._post(clients[0], m, "phase", executive="1")
    live._post(clients[0], m, "item", item=item.pk)
    live._post(clients[0], m, "save_item", xhr=True, item=item.pk, record_outcome=outcome)
    live._vote_through(m, clients, item)
    item.refresh_from_db()
    req = ArcRequest.objects.unscoped("t").get(pk=req.pk)
    return item, req


def test_the_meetings_vote_on_an_appeal_is_recorded_when_the_rule_is_cited():
    item, req = _run(True, ArcState.APPROVED)
    assert (item.state, req.state) == (AgendaState.RECORDED, ArcState.APPEAL_DECIDED)


@pytest.mark.parametrize("outcome", [ArcState.APPROVED, ArcState.DENIED])
def test_the_meetings_vote_on_an_appeal_is_recorded_without_a_review_rule(outcome):
    item, req = _run(False, outcome)
    assert (item.state, req.state) == (AgendaState.RECORDED, ArcState.APPEAL_DECIDED)
