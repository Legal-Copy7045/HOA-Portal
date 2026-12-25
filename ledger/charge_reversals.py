"""Reversing an owner's charge, or the manager's credit, takes two people
(owner's decisions, 2026-11-30, D146 and its addendum B).

An owner charge is any entry that adds to what the owner owes
(``ledger.models.CHARGE_KINDS``: monthly and special assessments, late fees,
other charges, resale certificate fees, interest, collection costs, and a
recorded refund). Taking one back forgives money owed to the association,
so:

* **The board** reverses alone, as before (``ledger.reverse_charge``; never on
  their own home, D65). The security level's always-two floors do not list
  charge reversals (``core/security_level.py``); one on a board member's own
  home is refused by the own-matter rule and another board member handles it.
* **The manager** proposes (``propose``, ``ledger.propose_reversal``) with the
  reason. A board member other than the proposer approves (``approve``):
  never on their own home (the lot, the entry's ownership account); the
  reversal is then posted by the approver. Refused proposals keep their
  reason; the proposer may withdraw. In initial setup mode (D112) a board
  member's own proposal can be approved by that board member alone with a
  fresh second factor, recorded as approved alone; the manager never decides.
* **Exception**: the manager reverses alone, the same day, an entry the
  manager posted that day (their own typing mistake), audited with
  ``how=own_same_day`` (``ledger.services.reverses_alone``).
* Returned bank payments reversed by the system (``payments/sync.py``) are
  not charges and are unchanged.
* **Credits** (owner decision 2026-11-30, D146 addendum B): a credit on an
  owner's account forgives money just as a reversal does, so the manager's
  credit is a proposal too (``propose_credit``: the amount, the account and
  the reason), approved the same way; the approver posts the credit
  (``ledger.services.post_credit``). Board members post credits alone as
  before (``ledger.credit_owner``); payments, prepayments and the system's
  credits (statement credits from a disbursement, a surplus share) are
  unchanged.
* Reversing a charge directly while a proposal to reverse it waits closes
  that proposal in the same transaction (outcome "reversed directly",
  ``close_for_direct_reversal``).

Rows are append-only (``ledger/models_reversals.py``); owners never see a
proposal. Audit events carry ids only.
"""

from __future__ import annotations

from django.db import transaction
from django.urls import reverse as url

from audit.services import record_event
from core import conflicts
from core.locks import lock
from core.money import format_cents
from core.policy import can, require
from core.scoping import system_access
from ledger.models import CHARGE_KINDS, LedgerEntry
from ledger.models_reversals import (
    AdjustmentKind,
    ChargeReversalDecision,
    ChargeReversalRequest,
    ReversalOutcome,
)
from ledger.services import LedgerError

PROPOSE = "ledger.propose_reversal"
APPROVE = "ledger.reverse_charge"
PROPOSE_CREDIT = "ledger.propose_credit"
APPROVE_CREDIT = "ledger.credit_owner"

RULE = "ledger.charge_reversal"  # its approval rule (D181, core.approval_rules)


class ReversalError(LedgerError):
    """A refusal with a message safe to show."""


def _refuse_own(actor, obj, action, request):
    conflicts.refuse(actor, obj, area="ledger", action=action, request=request, error=ReversalError)


def is_owner_charge(entry: LedgerEntry) -> bool:
    return entry.kind in CHARGE_KINDS


def _has_decision(req) -> bool:
    try:
        req.decision  # noqa: B018
    except ChargeReversalDecision.DoesNotExist:
        return False
    return True


def status(req: ChargeReversalRequest) -> str:
    return req.decision.outcome if _has_decision(req) else "waiting"


def _waiting_for(entry: LedgerEntry):
    with system_access("charge reversal: waiting proposal"):
        return ChargeReversalRequest.objects.filter(entry=entry, decision__isnull=True).first()


# --- Proposing ----------------------------------------------------------------------------------


def propose(entry: LedgerEntry, *, reason: str, actor, request=None) -> ChargeReversalRequest:
    """Ask the board to reverse ``entry`` (an owner charge), with the reason."""
    require(actor, PROPOSE)
    require(actor, "ledger.manage")
    reason = " ".join((reason or "").split())[:300]
    if not is_owner_charge(entry):
        raise ReversalError("Only an owner's charge is proposed for reversal; reverse it directly.")
    # Own matters (D65): the home and the ownership account the entry is on.
    _refuse_own(actor, entry, "reversal_propose", request)
    if len(reason) < 3:
        raise ReversalError("Give the reason for the reversal.")
    from ledger import disbursements

    try:
        disbursements.refuse_check_reversal(entry)
    except LedgerError as exc:  # the board could never approve it
        raise ReversalError(str(exc)) from exc
    with transaction.atomic():
        # Append-only: the entry's advisory lock, never a row lock (core.locks).
        lock(LedgerEntry, entry.pk)
        with system_access("charge reversal: entry state"):
            if LedgerEntry.objects.filter(reverses_id=entry.pk).exists():
                raise ReversalError("This entry has already been reversed.")
        if _waiting_for(entry) is not None:
            raise ReversalError("A reversal of this entry is already waiting for the board.")
        req = ChargeReversalRequest.objects.create(
            lot_id=entry.lot_id,
            account_id=entry.account_id,
            entry=entry,
            reason=reason,
            proposed_by=actor,
        )
        record_event(
            "ledger.reversal_proposed",
            actor=actor,
            request=request,
            target=req,
            metadata={"reversal_request_id": req.pk, "entry_id": entry.pk, "lot_id": entry.lot_id},
        )
    return req


def propose_credit(
    *, lot, amount_cents: int, reason: str, account_id=None, actor, request=None
) -> ChargeReversalRequest:
    """Ask the board to credit ``lot``'s account (today's owners', or the
    chosen account of the home) ``amount_cents``, with the reason, which is
    also the credit's description on the account once approved."""
    from django.utils import timezone

    from community.models import Account
    from ledger import accounts

    require(actor, PROPOSE_CREDIT)
    require(actor, "ledger.manage")
    _refuse_own(actor, lot, "credit_propose", request)
    reason = " ".join((reason or "").split())[:200]
    try:
        amount_cents = int(amount_cents or 0)
    except (TypeError, ValueError):
        amount_cents = 0
    if amount_cents <= 0:
        raise ReversalError("A credit needs a positive amount.")
    if len(reason) < 3:
        raise ReversalError("Give the reason for the credit.")
    with system_access("credit proposal: the account"):
        try:
            account_id = accounts.check_account(lot.pk, account_id) or accounts.account_on(
                lot.pk, timezone.localdate()
            )
        except LedgerError as exc:
            raise ReversalError(str(exc)) from exc
        account = Account.objects.filter(pk=account_id).first() if account_id else None
    if account is not None:
        _refuse_own(actor, account, "credit_propose", request)
    with transaction.atomic():
        req = ChargeReversalRequest.objects.create(
            kind=AdjustmentKind.CREDIT,
            lot_id=lot.pk,
            account_id=account_id,
            amount_cents=amount_cents,
            reason=reason,
            proposed_by=actor,
        )
        record_event(
            "ledger.reversal_proposed",
            actor=actor,
            request=request,
            target=req,
            metadata={
                "reversal_request_id": req.pk,
                "lot_id": lot.pk,
                "kind": AdjustmentKind.CREDIT,
                "amount_cents": amount_cents,
            },
        )
    return req


# --- Deciding -----------------------------------------------------------------------------------


def _entry(req) -> LedgerEntry:
    with system_access("charge reversal: the entry"):
        return LedgerEntry.objects.get(pk=req.entry_id)


def _approve_permission(req) -> str:
    return APPROVE_CREDIT if req.is_credit else APPROVE


def _refuse_own_matter(actor, req, action, request):
    """Own matters: the home and the ownership account the proposal is
    about (the proposer is checked by the callers)."""
    if not req.is_credit:
        _refuse_own(actor, _entry(req), action, request)
        return
    from community.models import Account

    _refuse_own(actor, req.lot, action, request)
    if req.account_id:
        with system_access("own matter: credit account"):
            account = Account.objects.get(pk=req.account_id)
        _refuse_own(actor, account, action, request)


def _own_matter(user, req) -> bool:
    if not req.is_credit:
        return conflicts.own_matter(user, req.entry)
    from community.models import Account

    if conflicts.own_matter(user, req.lot):
        return True
    if req.account_id:
        with system_access("own matter: credit account"):
            account = Account.objects.get(pk=req.account_id)
        return conflicts.own_matter(user, account)
    return False


def _refuse_decided(req) -> None:
    if ChargeReversalDecision.objects.filter(request_id=req.pk).exists():
        raise ReversalError("This proposal is already decided.")


def _decide(req, outcome, *, note, actor, request, how="", reversal=None, alone=False):
    _refuse_decided(req)
    decision = ChargeReversalDecision.objects.create(
        request=req,
        outcome=outcome,
        note=(note or "").strip()[:500],
        alone=bool(alone),
        reversal=reversal,
        decided_by=actor,
    )
    record_event(
        "ledger.reversal_decided",
        actor=actor,
        request=request,
        target=req,
        metadata={
            "reversal_request_id": req.pk,
            **({"entry_id": req.entry_id} if req.entry_id else {"kind": req.kind}),
            "lot_id": req.lot_id,
            "outcome": outcome,
            **({"how": how} if how else {}),
            **({"reversal_id": reversal.pk} if reversal is not None else {}),
        },
    )
    return decision


def approve(
    req: ChargeReversalRequest, *, note: str = "", actor, request=None
) -> ChargeReversalDecision:
    """A board member other than the proposer posts the reversal (or the
    credit); never on their own home. In setup mode a board member's own
    proposal alone."""
    from core import approval_rules
    from ledger import services as ledger_services

    permission = _approve_permission(req)
    # The board permissions' fallback (D170) judges on the matter and how
    # long it waited (Aikido #61): a narrowed office that is recused or idle
    # never strands the proposal.
    require(actor, permission, matter=_matter(req), since=req.proposed_at, request=request)
    _refuse_decided(req)  # before any check that couldn't help (#556)
    # Own matters: the home and the account the proposal is about (the
    # proposer field is checked just below, so it is left out here).
    _refuse_own_matter(actor, req, "reversal_approve", request)
    alone = ""
    if req.proposed_by_id == actor.pk:
        what = "credit" if req.is_credit else "reversal"
        alone = approval_rules.finish_alone(
            RULE,
            actor,
            request,
            words=f"You proposed this {what}; a different board member approves it (two people).",
            error=ReversalError,
            started_at=req.proposed_at,
        )
    with transaction.atomic():
        lock(ChargeReversalRequest, req.pk)
        _refuse_decided(req)
        if alone:
            approval_rules.record_alone(RULE, actor, request, permission, req, basis=alone)
        try:
            if req.is_credit:
                from django.utils import timezone

                from ledger import accounts

                with system_access("credit proposal: the home"):
                    lot = req.lot
                    owner_now = accounts.account_on(lot.pk, timezone.localdate())
                if req.account_id is None and owner_now is not None:
                    # Proposed while nobody owned the home (CodeRabbit
                    # sweep): never posted to whoever owns it now.
                    raise ReversalError(
                        "This credit was proposed while the home had no owner on record; "
                        "it now has one. Decline it and propose it again for their account."
                    )
                reversal = ledger_services.post_credit(
                    lot=lot,
                    amount_cents=req.amount_cents,
                    description=req.reason,
                    account_id=req.account_id,
                    actor=actor,
                    request=request,
                    credit_request=req,
                )
            else:
                reversal = ledger_services.reverse_entry(
                    _entry(req),
                    reason=req.reason,
                    actor=actor,
                    request=request,
                    reversal_request=req,
                )
        except ledger_services.LedgerError as exc:
            raise ReversalError(str(exc)) from exc
        return _decide(
            req,
            ReversalOutcome.APPROVED,
            note=note,
            actor=actor,
            request=request,
            how="alone" if alone else "second",
            reversal=reversal,
            alone=alone,
        )


def refuse(req: ChargeReversalRequest, *, note: str, actor, request=None):
    """A board member refuses with a reason; the proposer withdraws."""
    note = (note or "").strip()[:500]
    if req.proposed_by_id == getattr(actor, "pk", None):
        require(actor, PROPOSE_CREDIT if req.is_credit else PROPOSE)
        outcome = ReversalOutcome.WITHDRAWN
    else:
        require(
            actor,
            _approve_permission(req),
            matter=_matter(req),
            since=req.proposed_at,
            request=request,
        )
        if len(note) < 3:
            raise ReversalError(
                f"Say why the {'credit' if req.is_credit else 'reversal'} is refused."
            )
        _refuse_decided(req)  # before any check that couldn't help (#556)
        _refuse_own_matter(actor, req, "reversal_refuse", request)
        outcome = ReversalOutcome.REFUSED
    with transaction.atomic():
        lock(ChargeReversalRequest, req.pk)
        return _decide(req, outcome, note=note, actor=actor, request=request)


def close_for_direct_reversal(entry: LedgerEntry, reversal: LedgerEntry, *, actor, request=None):
    """Close a proposal still waiting to reverse ``entry`` once it has been
    reversed directly (a board member's reversal, or the manager's own entry
    the same day), in the caller's transaction: recorded "reversed
    directly" with the reversal's id in the audit, so it never lingers in
    My items or fails on approval (0.54.0 BUG-007)."""
    req = _waiting_for(entry)
    if req is None:
        return None
    lock(ChargeReversalRequest, req.pk)
    decision = ChargeReversalDecision.objects.create(
        request=req,
        outcome=ReversalOutcome.DIRECT,
        note=f"Reversed directly (entry #{reversal.pk}).",
        decided_by=actor,
    )
    record_event(
        "ledger.reversal_decided",
        actor=actor,
        request=request,
        target=req,
        metadata={
            "reversal_request_id": req.pk,
            "entry_id": req.entry_id,
            "lot_id": req.lot_id,
            "outcome": ReversalOutcome.DIRECT,
            "how": "direct",
            "reversal_id": reversal.pk,
        },
    )
    return decision


# --- Reading ------------------------------------------------------------------------------------


def waiting_for_lot(user, lot_id: int) -> list[ChargeReversalRequest]:
    """Proposals waiting on this home (staff pages; owners see none)."""
    return list(
        ChargeReversalRequest.objects.for_user(user)
        .filter(lot_id=lot_id, decision__isnull=True)
        .select_related("entry", "proposed_by")
        .order_by("proposed_at", "id")
    )


def recent_for_lot(user, lot_id: int, limit: int = 10) -> list[ChargeReversalRequest]:
    return list(
        ChargeReversalRequest.objects.for_user(user)
        .filter(lot_id=lot_id, decision__isnull=False)
        .select_related("entry", "decision")
        .order_by("-proposed_at", "-id")[:limit]
    )


def pending() -> list[ChargeReversalRequest]:
    with system_access("charge reversals waiting"):
        return list(
            ChargeReversalRequest.objects.filter(decision__isnull=True)
            .select_related("lot", "entry")
            .order_by("proposed_at", "id")
        )


def _matter(req):
    """The record the board permissions' fallback judges recusal on: the
    charge, or for a credit the home."""
    return req.lot if req.is_credit else _entry(req)


def may_approve(user, req: ChargeReversalRequest) -> bool:
    """For the account's page and My items: the button is shown (the proposer
    too, where the approval rule lets them finish it alone; the sole board member on
    their own home's, whose press asks for the check, #556)."""
    from core import approval_rules, sole_board

    return (
        can(user, _approve_permission(req), matter=_matter(req), since=req.proposed_at)
        and approval_rules.decide_offered(
            RULE, user, req.proposed_by_id, started_at=req.proposed_at
        )
        and (not _own_matter(user, req) or sole_board.applies(user))
    )


def board_items(user) -> list:
    """My items: proposals this board member may decide."""
    from core.my_items import Item

    if not can(user, APPROVE):
        return []
    out = []
    for req in pending():
        # Never the one who proposed it: they finish it on the account's page.
        if req.proposed_by_id == user.pk or not may_approve(user, req):
            continue
        link = url("lot_ledger", args=[req.lot_id]) + "#reversal-requests"
        if req.is_credit:
            title = f"Approve a {format_cents(req.amount_cents)} credit on {req.lot.label}"
            detail = (
                "A credit on an owner's account, proposed by the manager or another board "
                "member; a board member decides."
            )
        else:
            title = (
                f"Approve reversing a {format_cents(req.entry.amount_cents)} charge on "
                f"{req.lot.label}"
            )
            detail = (
                f"{req.entry.get_kind_display()} of {req.entry.posted_on:%B %-d, %Y}: proposed "
                "by the manager or another board member; a board member decides."
            )
        out.append(
            Item(
                "Finance overview",
                title,
                detail,
                link,
                "warning",
                decision=("charge_reversal", req.pk),
                action_label="Review",
                action_url=link,
            )
        )
    return out
