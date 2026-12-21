"""The manager's credit on an owner's account is a proposal a board member
approves (owner decision 2026-11-30, D146 addendum B; 0.54.0 BUG-003): a
credit forgives money owed just as a reversal does. Board members post
credits alone as before; payments, prepayments and the system's credits are
unchanged; the approver is never the proposer nor on their own home; setup
mode lets a board member complete their own proposal alone; owners never
see a proposal; audit carries ids only."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from core import setup_mode
from core.models import SoloApproval
from core.policy import SYSTEM
from ledger import charge_reversals
from ledger import services as ledger
from ledger.charge_reversals import ReversalError
from ledger.models import ChargeReversalRequest, EntryKind, LedgerEntry
from ledger.tests import test_charge_reversals as base

pytestmark = pytest.mark.django_db

w = base.w
fresh = base.fresh

WHY = "Missed trash pickup (test)"


def _credits(lot):
    return list(LedgerEntry.objects.unscoped("t").filter(lot=lot, kind=EntryKind.CREDIT))


def test_the_manager_cannot_credit_an_owner_account_alone(w):
    with pytest.raises(ledger.LedgerError, match="propose the credit"):
        ledger.post_credit(lot=w.lot_a, amount_cents=4000, description=WHY, actor=w.manager)
    assert not _credits(w.lot_a)
    # A board member posts alone as before; the system too.
    entry = ledger.post_credit(lot=w.lot_a, amount_cents=4000, description=WHY, actor=w.board2)
    event = AuditEvent.objects.get(action="ledger.credit_posted", target_id=str(entry.pk))
    assert event.metadata["how"] == "board"
    ledger.post_credit(lot=w.lot_a, amount_cents=100, description="System (test)", actor=SYSTEM)
    # Payments and prepayments: unchanged for the manager.
    ledger.record_payment(
        lot=w.lot_a,
        amount_cents=90000,
        received_on=timezone.localdate(),
        reference="2201",
        actor=w.manager,
    )


def test_the_manager_proposes_and_another_board_member_approves(w):
    req = charge_reversals.propose_credit(
        lot=w.lot_a, amount_cents=4000, reason=WHY, actor=w.manager
    )
    assert req.is_credit and charge_reversals.status(req) == "waiting" and not _credits(w.lot_a)
    with pytest.raises(PermissionDenied):
        charge_reversals.approve(req, actor=w.manager)
    (item,) = charge_reversals.board_items(w.board2)
    assert item.title.startswith("Approve a $40.00 credit on") and "Alpha" in item.title
    decision = charge_reversals.approve(req, actor=w.board2)
    (credit,) = _credits(w.lot_a)
    assert decision.reversal_id == credit.pk and credit.amount_cents == -4000
    assert credit.posted_by_id == w.board2.pk and credit.description == WHY
    assert charge_reversals.status(req) == "approved"
    with pytest.raises(ReversalError, match="already decided"):
        charge_reversals.approve(req, actor=w.board)
    event = AuditEvent.objects.get(action="ledger.credit_posted", target_id=str(credit.pk))
    assert event.metadata["how"] == "approved" and event.metadata["reversal_request_id"] == req.pk


def test_never_the_proposer_never_on_their_own_home(w):
    mine = charge_reversals.propose_credit(lot=w.lot_a, amount_cents=500, reason=WHY, actor=w.board)
    with pytest.raises(ReversalError, match="different board member"):
        charge_reversals.approve(mine, actor=w.board)
    assert not charge_reversals.board_items(w.board)
    # The manager's credit on a board member's home: that member never decides it.
    theirs = charge_reversals.propose_credit(
        lot=w.board_home, amount_cents=500, reason=WHY, actor=w.manager
    )
    with pytest.raises(ReversalError, match="own home"):
        charge_reversals.approve(theirs, actor=w.board)
    with pytest.raises(ReversalError, match="own home"):
        charge_reversals.refuse(theirs, note="not ours", actor=w.board)
    assert not any("3 Gamma Way" in i.title for i in charge_reversals.board_items(w.board))
    # A board member never proposes on their own home either.
    with pytest.raises(ReversalError, match="own home"):
        charge_reversals.propose_credit(
            lot=w.board_home, amount_cents=500, reason=WHY, actor=w.board
        )
    charge_reversals.approve(theirs, actor=w.board2)
    assert _credits(w.board_home)


def test_refused_and_withdrawn_are_kept_and_post_nothing(w):
    req = charge_reversals.propose_credit(
        lot=w.lot_a, amount_cents=4000, reason=WHY, actor=w.manager
    )
    with pytest.raises(ReversalError, match="why the credit"):
        charge_reversals.refuse(req, note="", actor=w.board2)
    charge_reversals.refuse(req, note="The fee stands", actor=w.board2)
    again = charge_reversals.propose_credit(
        lot=w.lot_a, amount_cents=4000, reason=WHY, actor=w.manager
    )
    charge_reversals.refuse(again, note="", actor=w.manager)
    assert charge_reversals.status(req) == "refused"
    assert charge_reversals.status(again) == "withdrawn"
    assert not _credits(w.lot_a)


def test_in_setup_mode_a_board_member_completes_their_own_proposal_alone(w):
    setup_mode.start(reason="fresh install")
    req = charge_reversals.propose_credit(lot=w.lot_a, amount_cents=700, reason=WHY, actor=w.board)
    decision = charge_reversals.approve(req, actor=w.board, request=fresh(w.board))
    assert decision.alone and _credits(w.lot_a)
    assert SoloApproval.objects.filter(target_id=str(req.pk)).exists()
    mine = charge_reversals.propose_credit(
        lot=w.lot_b, amount_cents=700, reason=WHY, actor=w.manager
    )
    with pytest.raises(PermissionDenied):
        charge_reversals.approve(mine, actor=w.manager, request=fresh(w.manager))


def test_proposals_check_amount_reason_and_account(w):
    from community.models import Account

    with pytest.raises(ReversalError, match="positive amount"):
        charge_reversals.propose_credit(lot=w.lot_a, amount_cents=0, reason=WHY, actor=w.manager)
    with pytest.raises(ReversalError, match="reason"):
        charge_reversals.propose_credit(lot=w.lot_a, amount_cents=10, reason=" ", actor=w.manager)
    other = Account.objects.unscoped("t").filter(lot=w.lot_b).first()
    with pytest.raises(ReversalError, match="this home's accounts"):
        charge_reversals.propose_credit(
            lot=w.lot_a, amount_cents=10, reason=WHY, account_id=other.pk, actor=w.manager
        )
    for who in (w.owner_a, w.owner_b):
        with pytest.raises(PermissionDenied):
            charge_reversals.propose_credit(lot=w.lot_a, amount_cents=10, reason=WHY, actor=who)


def test_audit_carries_ids_only(w):
    req = charge_reversals.propose_credit(
        lot=w.lot_a, amount_cents=4000, reason=WHY, actor=w.manager
    )
    charge_reversals.approve(req, actor=w.board2)
    for event in AuditEvent.objects.filter(
        action__in=["ledger.reversal_proposed", "ledger.reversal_decided", "ledger.credit_posted"]
    ):
        assert "trash" not in str(event.metadata) and "Alpha" not in str(event.metadata)


def test_the_pages_propose_and_approve_and_owners_never_see_a_proposal(client, w):
    page = reverse("lot_ledger", args=[w.lot_a.pk])
    client.force_login(w.manager)
    html = client.get(page).content.decode()
    assert "Propose a credit" in html and "Post a credit" not in html
    client.post(
        reverse("lot_ledger_action", args=[w.lot_a.pk, "credit"]),
        {"amount_cents": "40.00", "description": WHY},
    )
    assert not _credits(w.lot_a)
    req = ChargeReversalRequest.objects.unscoped("t").get(lot=w.lot_a, kind="credit")
    for owner in (w.owner_a, w.owner_b):
        assert not ChargeReversalRequest.objects.for_user(owner).exists()
        assert not charge_reversals.board_items(owner)
        client.force_login(owner)
        assert WHY not in client.get(reverse("my_account")).content.decode()
        response = client.post(
            reverse("lot_ledger_action", args=[w.lot_a.pk, "approvereversal"]),
            {"proposal": req.pk},
        )
        assert response.status_code in (403, 404)
    client.force_login(w.board2)
    html = client.get(page).content.decode()
    assert "Post a credit" in html and 'data-testid="approve-reversal"' in html
    from core.my_items import items_for

    assert any(i.decision == ("charge_reversal", req.pk) for i in items_for(w.board2))
    client.post(
        reverse("lot_ledger_action", args=[w.lot_a.pk, "approvereversal"]), {"proposal": req.pk}
    )
    assert charge_reversals.status(req) == "approved" and len(_credits(w.lot_a)) == 1
    # A board member's own credit posts at once.
    client.post(
        reverse("lot_ledger_action", args=[w.lot_a.pk, "credit"]),
        {"amount_cents": "1.00", "description": "Goodwill"},
    )
    assert len(_credits(w.lot_a)) == 2


def test_a_credit_proposed_for_an_empty_home_never_lands_on_a_later_owner(w):
    """CodeRabbit sweep (ledger-money-1): proposed while nobody owned the
    home, approved after someone did: refused, not posted to them."""
    from community import services as community
    from community.tests.factories import LotFactory, PersonFactory, days_ago

    empty = LotFactory(street_address="9 Empty Way")
    req = charge_reversals.propose_credit(lot=empty, amount_cents=700, reason=WHY, actor=w.manager)
    assert req.account_id is None
    community.record_ownership(
        person=PersonFactory(), lot=empty, start_date=days_ago(0), actor=SYSTEM
    )
    with pytest.raises(ReversalError, match="no owner on record"):
        charge_reversals.approve(req, actor=w.board2)
    assert not _credits(empty)
