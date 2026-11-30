"""Reversing an owner's charge takes two people (owner's decision 2026-11-30,
D146): the manager proposes, a board member other than the proposer
approves (never on their own home); the manager reverses alone only their
own entry the same day; board members reverse as before; setup mode lets a
board member complete their own proposal alone; owners never see a
proposal; audit carries ids only."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa, setup_mode
from core.models import SoloApproval
from core.policy import SYSTEM
from ledger import charge_reversals
from ledger import services as ledger
from ledger.charge_reversals import ReversalError
from ledger.models import ChargeReversalRequest, EntryKind, LedgerEntry

pytestmark = pytest.mark.django_db

REASON = "Charged twice for October (test)"


def fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


@pytest.fixture
def w():
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Beta Way")
    board_home = LotFactory(street_address="3 Gamma Way")
    return SimpleNamespace(
        lot_a=lot_a,
        lot_b=lot_b,
        board_home=board_home,
        owner_a=make_member(lots=[lot_a]),
        owner_b=make_member(lots=[lot_b]),
        board=make_member(board=True, lots=[board_home]),
        board2=make_member(board=True),
        manager=make_member(roles=[Role.MANAGER]),
    )


def _charge(lot, *, actor=SYSTEM, kind=EntryKind.OTHER_CHARGE, cents=4500, yesterday=False):
    """An owner charge; ``yesterday`` posts it with yesterday's posting time."""
    if not yesterday:
        return ledger.post_charge(
            lot=lot, kind=kind, amount_cents=cents, description="Gate remote (test)", actor=actor
        )
    when = timezone.now() - datetime.timedelta(days=1)
    return LedgerEntry.objects.create(
        lot=lot,
        posted_on=timezone.localdate(when),
        kind=kind,
        amount_cents=cents,
        description="Monthly charge (test)",
        posted_by=None if actor is SYSTEM else actor,
        created_at=when,
    )


def _reversed(entry) -> bool:
    return LedgerEntry.objects.unscoped("t").filter(reverses=entry).exists()


def test_the_manager_cannot_reverse_an_owner_charge_alone(w):
    for kind in (EntryKind.ASSESSMENT, EntryKind.LATE_FEE, EntryKind.OTHER_CHARGE):
        entry = _charge(w.lot_a, kind=kind, yesterday=True)
        with pytest.raises(ledger.LedgerError, match="propose the reversal"):
            ledger.reverse_entry(entry, reason=REASON, actor=w.manager)
        assert not _reversed(entry)
    # A charge another person posted today is not the manager's own either.
    other = _charge(w.lot_a, actor=w.board2, kind=EntryKind.RESALE_FEE)
    with pytest.raises(ledger.LedgerError, match="propose the reversal"):
        ledger.reverse_entry(other, reason=REASON, actor=w.manager)
    # Interest and collection costs: the board's, as before (PermissionDenied).
    interest = _charge(w.lot_a, kind=EntryKind.INTEREST, yesterday=True)
    with pytest.raises(PermissionDenied):
        ledger.reverse_entry(interest, reason=REASON, actor=w.manager)


def test_the_manager_reverses_alone_their_own_entry_the_same_day(w):
    entry = _charge(w.lot_a, actor=w.manager, kind=EntryKind.RESALE_FEE)
    reversal = ledger.reverse_entry(entry, reason="Typed on the wrong home", actor=w.manager)
    assert reversal.amount_cents == -entry.amount_cents
    event = AuditEvent.objects.get(action="ledger.entry_reversed", target_id=str(reversal.pk))
    assert event.metadata["how"] == "own_same_day" and event.metadata["reverses"] == entry.pk
    # Their own entry from yesterday: a proposal.
    old = _charge(w.lot_a, actor=w.manager, yesterday=True)
    with pytest.raises(ledger.LedgerError, match="propose"):
        ledger.reverse_entry(old, reason=REASON, actor=w.manager)


def test_a_monthly_run_the_manager_posted_is_never_reversed_alone(w):
    """BUG-001 (0.54.0): the same-day exception covers a charge the manager
    typed one at a time, never an entry of a bulk run they started."""
    from community import services as community

    community.set_rule(
        key="dues.monthly_cents", value="15000", citation="Declaration 8.1 (test)", actor=w.board
    )
    today = timezone.localdate()
    assert ledger.post_monthly_assessments(year=today.year, month=today.month, actor=w.manager)
    entry = LedgerEntry.objects.unscoped("t").get(lot=w.lot_a, kind=EntryKind.ASSESSMENT)
    assert entry.posted_by_id == w.manager.pk
    assert not ledger.own_same_day(w.manager, entry)
    assert not ledger.reverses_alone(w.manager, entry)
    with pytest.raises(ledger.LedgerError, match="propose the reversal"):
        ledger.reverse_entry(entry, reason=REASON, actor=w.manager)
    assert not _reversed(entry)
    # Special assessment installments and a month's late fees: never either.
    for kind, period in ((EntryKind.SPECIAL_ASSESSMENT, ""), (EntryKind.LATE_FEE, "2026-11")):
        batch = LedgerEntry.objects.create(
            lot=w.lot_b,
            posted_on=today,
            kind=kind,
            amount_cents=2500,
            period=period,
            description="Run (test)",
            posted_by=w.manager,
        )
        assert not ledger.reverses_alone(w.manager, batch)


def test_payments_and_credits_are_unchanged_and_returned_payments_by_the_system(w):
    payment = ledger.record_payment(
        lot=w.lot_a,
        amount_cents=4500,
        received_on=timezone.localdate(),
        reference="1001",
        actor=w.board,
    )
    assert ledger.reverses_alone(w.manager, payment)
    ledger.reverse_entry(payment, reason="Check returned", actor=w.manager)
    charge = _charge(w.lot_a, yesterday=True)
    assert ledger.reverses_alone(SYSTEM, charge)


def test_board_members_reverse_alone_as_before_but_never_their_own_home(w):
    entry = _charge(w.lot_a, yesterday=True)
    reversal = ledger.reverse_entry(entry, reason=REASON, actor=w.board)
    event = AuditEvent.objects.get(action="ledger.entry_reversed", target_id=str(reversal.pk))
    assert event.metadata["how"] == "board"
    own = _charge(w.board_home, yesterday=True)
    with pytest.raises(ledger.LedgerError, match="own home"):
        ledger.reverse_entry(own, reason=REASON, actor=w.board)


def test_the_manager_proposes_and_a_board_member_approves(w):
    entry = _charge(w.lot_a, kind=EntryKind.ASSESSMENT, yesterday=True)
    req = charge_reversals.propose(entry, reason=REASON, actor=w.manager)
    assert charge_reversals.status(req) == "waiting" and not _reversed(entry)
    with pytest.raises(ReversalError, match="already waiting"):
        charge_reversals.propose(entry, reason=REASON, actor=w.manager)
    # The manager never decides.
    with pytest.raises(PermissionDenied):
        charge_reversals.approve(req, actor=w.manager)
    decision = charge_reversals.approve(req, actor=w.board2)
    assert decision.outcome == "approved" and decision.reversal.reverses_id == entry.pk
    assert decision.reversal.posted_by_id == w.board2.pk
    with pytest.raises(ReversalError, match="already"):
        charge_reversals.approve(req, actor=w.board)


def test_the_proposer_cannot_approve(w):
    entry = _charge(w.lot_a, yesterday=True)
    req = charge_reversals.propose(entry, reason=REASON, actor=w.board)
    with pytest.raises(ReversalError, match="different board member"):
        charge_reversals.approve(req, actor=w.board)
    with pytest.raises(ReversalError, match="different board member"):
        charge_reversals.approve(req, actor=w.board, request=fresh(w.board))  # not setup mode
    assert not charge_reversals.board_items(w.board)
    assert charge_reversals.board_items(w.board2)
    charge_reversals.approve(req, actor=w.board2)
    assert _reversed(entry)


def test_a_board_member_never_approves_on_their_own_home(w):
    entry = _charge(w.board_home, yesterday=True)
    req = charge_reversals.propose(entry, reason=REASON, actor=w.manager)
    with pytest.raises(ReversalError, match="own home"):
        charge_reversals.approve(req, actor=w.board)
    with pytest.raises(ReversalError, match="own home"):
        charge_reversals.refuse(req, note="not ours", actor=w.board)
    assert not charge_reversals.board_items(w.board)
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    # A board member never proposes on their own home either.
    other = _charge(w.board_home, kind=EntryKind.LATE_FEE, yesterday=True)
    with pytest.raises(ReversalError, match="own home"):
        charge_reversals.propose(other, reason=REASON, actor=w.board)
    charge_reversals.approve(req, actor=w.board2)
    assert _reversed(entry)


def test_in_setup_mode_a_board_member_completes_their_own_proposal_alone(w):
    setup_mode.start(reason="fresh install")
    entry = _charge(w.lot_a, yesterday=True)
    req = charge_reversals.propose(entry, reason=REASON, actor=w.board)
    with pytest.raises(ReversalError, match="different board member"):
        charge_reversals.approve(req, actor=w.board)  # no fresh second factor
    decision = charge_reversals.approve(req, actor=w.board, request=fresh(w.board))
    assert decision.alone and _reversed(entry)
    assert SoloApproval.objects.filter(target_id=str(req.pk)).exists()
    # Setup mode never lets the manager decide, nor a board member on their own home.
    mine = charge_reversals.propose(
        _charge(w.board_home, yesterday=True), reason=REASON, actor=w.manager
    )
    with pytest.raises(PermissionDenied):
        charge_reversals.approve(mine, actor=w.manager, request=fresh(w.manager))
    with pytest.raises(ReversalError, match="own home"):
        charge_reversals.approve(mine, actor=w.board, request=fresh(w.board))


def test_refused_and_withdrawn_are_kept_and_post_nothing(w):
    entry = _charge(w.lot_a, yesterday=True)
    req = charge_reversals.propose(entry, reason=REASON, actor=w.manager)
    with pytest.raises(ReversalError, match="why"):
        charge_reversals.refuse(req, note="", actor=w.board2)
    charge_reversals.refuse(req, note="The charge is right", actor=w.board2)
    assert charge_reversals.status(req) == "refused" and not _reversed(entry)
    again = charge_reversals.propose(entry, reason=REASON, actor=w.manager)
    charge_reversals.refuse(again, note="", actor=w.manager)
    assert charge_reversals.status(again) == "withdrawn" and not _reversed(entry)
    assert ChargeReversalRequest.objects.unscoped("t").filter(entry=entry).count() == 2


def test_proposals_are_append_only(w):
    from core.append_only import AppendOnlyError

    req = charge_reversals.propose(_charge(w.lot_a, yesterday=True), reason=REASON, actor=w.manager)
    with pytest.raises(AppendOnlyError):
        req.delete()
    req.reason = "changed"
    with pytest.raises(AppendOnlyError):
        req.save()


def test_only_owner_charges_are_proposed_and_reasons_required(w):
    entry = _charge(w.lot_a, yesterday=True)
    with pytest.raises(ReversalError, match="reason"):
        charge_reversals.propose(entry, reason=" ", actor=w.manager)
    payment = ledger.record_payment(
        lot=w.lot_a,
        amount_cents=100,
        received_on=timezone.localdate(),
        reference="7",
        actor=w.board,
    )
    with pytest.raises(ReversalError, match="Only an owner's charge"):
        charge_reversals.propose(payment, reason=REASON, actor=w.manager)
    for who in (w.owner_a, w.owner_b):
        with pytest.raises(PermissionDenied):
            charge_reversals.propose(entry, reason=REASON, actor=who)


def test_audit_carries_ids_only(w):
    entry = _charge(w.lot_a, yesterday=True)
    req = charge_reversals.propose(entry, reason=REASON, actor=w.manager)
    charge_reversals.approve(req, actor=w.board2)
    events = AuditEvent.objects.filter(
        action__in=["ledger.reversal_proposed", "ledger.reversal_decided"]
    )
    assert events.count() == 2
    for event in events:
        text = str(event.metadata)
        assert "Charged twice" not in text and "Alpha" not in text
        assert set(event.metadata) <= {
            "reversal_request_id",
            "entry_id",
            "lot_id",
            "outcome",
            "how",
            "reversal_id",
        }
    approved = AuditEvent.objects.get(action="ledger.entry_reversed")
    assert approved.metadata["how"] == "approved"
    assert approved.metadata["reversal_request_id"] == req.pk


def test_owners_never_see_a_proposal(client, w):
    entry = _charge(w.lot_a, yesterday=True)
    req = charge_reversals.propose(entry, reason=REASON, actor=w.manager)
    for owner in (w.owner_a, w.owner_b):
        assert not ChargeReversalRequest.objects.for_user(owner).exists()
        assert not charge_reversals.board_items(owner)
        client.force_login(owner)
        assert REASON not in client.get(reverse("my_account")).content.decode()
        assert client.get(reverse("lot_ledger", args=[w.lot_a.pk])).status_code in (403, 404)
        response = client.post(
            reverse("lot_ledger_action", args=[w.lot_a.pk, "approvereversal"]),
            {"proposal": req.pk},
        )
        assert response.status_code in (403, 404)
    assert charge_reversals.status(req) == "waiting"


def test_the_pages_propose_and_approve(client, w):
    entry = _charge(w.lot_a, kind=EntryKind.ASSESSMENT, yesterday=True)
    page = reverse("lot_ledger", args=[w.lot_a.pk])
    client.force_login(w.manager)
    html = client.get(page).content.decode()
    assert "Propose reversal" in html
    client.post(
        reverse("lot_ledger_action", args=[w.lot_a.pk, "reverse"]),
        {"entry": entry.pk, "reason": REASON},
    )
    assert not _reversed(entry)
    client.post(
        reverse("lot_ledger_action", args=[w.lot_a.pk, "proposereversal"]),
        {"entry": entry.pk, "reason": REASON},
    )
    req = ChargeReversalRequest.objects.unscoped("t").get(entry=entry)
    html = client.get(page).content.decode()
    assert "Reversal proposed" in html and 'data-testid="approve-reversal"' not in html
    client.force_login(w.board2)
    html = client.get(page).content.decode()
    assert 'data-testid="approve-reversal"' in html
    from core.my_items import items_for

    assert any(i.decision == ("charge_reversal", req.pk) for i in items_for(w.board2))
    client.post(
        reverse("lot_ledger_action", args=[w.lot_a.pk, "approvereversal"]), {"proposal": req.pk}
    )
    assert _reversed(entry) and charge_reversals.status(req) == "approved"


def test_the_batch_decision_records_through_the_service(w):
    from core import batch_decisions
    from ledger import batch_approvals  # noqa: F401  (registers)

    req = charge_reversals.propose(_charge(w.lot_a, yesterday=True), reason=REASON, actor=w.manager)
    handler = batch_decisions.HANDLERS["charge_reversal"]
    with pytest.raises(PermissionDenied):
        handler(req.pk, batch_decisions.APPROVE, "", w.manager, None)
    handler(req.pk, batch_decisions.APPROVE, "", w.board2, None)
    assert charge_reversals.status(req) == "approved"


def test_a_direct_reversal_closes_the_waiting_proposal(w):
    """BUG-007 (0.54.0): a board member reversing the entry directly closes a
    proposal still waiting to reverse it, in the same transaction."""
    entry = _charge(w.lot_a, kind=EntryKind.LATE_FEE, yesterday=True)
    req = charge_reversals.propose(entry, reason=REASON, actor=w.manager)
    assert charge_reversals.board_items(w.board2)
    reversal = ledger.reverse_entry(entry, reason="Waived at the meeting", actor=w.board)
    req.refresh_from_db()
    assert charge_reversals.status(req) == "direct"
    assert req.decision.decided_by_id == w.board.pk and req.decision.reversal_id is None
    assert not charge_reversals.board_items(w.board2)
    assert not charge_reversals.waiting_for_lot(w.board2, w.lot_a.pk)
    event = AuditEvent.objects.get(action="ledger.reversal_decided", target_id=str(req.pk))
    assert event.metadata["how"] == "direct" and event.metadata["reversal_id"] == reversal.pk
    with pytest.raises(ReversalError, match="already decided"):
        charge_reversals.approve(req, actor=w.board2)
    # Reversed once only.
    assert LedgerEntry.objects.unscoped("t").filter(reverses=entry).count() == 1
