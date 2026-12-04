"""Security review of the guided meeting (0.71.0 part C, D-LIVE): own
matters (core/conflicts.py, D65) hold for every step the chair takes on an
open vote, including withdrawing it."""

from __future__ import annotations

import pytest

from audit.models import AuditEvent
from governance import live_meeting
from governance.models import BoardDecisionResult
from governance.tests.test_guided_meeting_071 import (
    _decision,
    _item,
    _post,
    _start_with,
    _take_up,
)
from governance.tests.test_guided_meeting_071 import w as _guided_world

pytestmark = pytest.mark.django_db

# The guided meeting tests' world: three board members, the manager, the
# auditor and an owner.
w = pytest.fixture(_guided_world.__wrapped__, name="w")


def test_a_member_cannot_withdraw_the_vote_on_their_own_matter(w):
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[1], lot=w["lots"][0])  # the first member's own home
    _post(c[1], m, "take_chair")
    _take_up(m, c[1], item)
    _post(c[1], m, "open_vote")
    decision = _decision(m)
    assert decision is not None
    # The member whose matter it is takes the chair back and tries to stop the vote.
    _post(c[0], m, "take_chair")
    assert live_meeting.live_of(m).chair_id == b[0].pk
    _post(c[0], m, "withdraw_vote")
    assert _decision(m) is not None
    assert not BoardDecisionResult.objects.filter(decision=decision).exists()
    assert not AuditEvent.objects.filter(action="meeting.vote_withdrawn").exists()
    with pytest.raises(live_meeting.agenda.AgendaError):
        live_meeting.withdraw_vote(m, actor=b[0])
    # Another member in the chair may still withdraw it.
    _post(c[2], m, "take_chair")
    _post(c[2], m, "withdraw_vote")
    assert BoardDecisionResult.objects.get(decision=decision).outcome == "withdrawn"


@pytest.mark.parametrize("action", ["amend", "open_vote", "close_vote", "withdraw_vote"])
def test_own_matter_refusals_at_the_live_meeting_stay_in_the_audit(w, action):
    """core.conflicts.refuse audits before raising; the step's transaction
    must not roll that record back."""
    b = w["board"]
    m, c = _start_with(w)
    item = _item(m, b[1], lot=w["lots"][0])  # the first member's own home
    _post(c[1], m, "take_chair")
    _take_up(m, c[1], item)
    if action in ("close_vote", "withdraw_vote"):
        _post(c[1], m, "open_vote")
        assert _decision(m) is not None
    _post(c[0], m, "take_chair")
    _post(c[0], m, action, motion="Moved: something else.")
    events = AuditEvent.objects.filter(action="policy.own_matter_refused", actor=b[0])
    assert events.filter(metadata__action={"amend": "live_amend"}.get(action, f"live_{action}"))
