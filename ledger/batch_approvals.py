"""Ledger approvals in "Decisions waiting for you" (0.48.0, core/batch_decisions.py).

Disbursements and payment plans: each choice goes through the area's own
approve or decline service, which applies every rule a single decision has
(own matters, the proposer or preparer never approving, the approvals the
amount and the security level need, setup mode). The one fresh second-factor
confirmation for the whole list is checked by ``batch_decisions.record_all``.
"""

from __future__ import annotations

from core import batch_decisions
from core.scoping import system_access


def _disbursement(target_id, choice, note, actor, request) -> None:
    from ledger import disbursements
    from ledger.models import DisbursementBatch

    with system_access("batch decision: disbursement"):
        batch = DisbursementBatch.objects.filter(pk=target_id).first()
    if batch is None:
        raise disbursements.DisbursementError("This disbursement no longer exists.")
    if choice == batch_decisions.APPROVE:
        disbursements.approve(batch, note=note, actor=actor, request=request)
    else:
        disbursements.decline(batch, note=note, actor=actor, request=request)


def _payment_plan(target_id, choice, note, actor, request) -> None:
    from ledger import payment_plans
    from ledger.models_finance_gaps import PaymentPlan

    with system_access("batch decision: payment plan"):
        plan = PaymentPlan.objects.filter(pk=target_id).first()
    if plan is None:
        raise payment_plans.PaymentPlanError("This payment plan no longer exists.")
    if choice == batch_decisions.APPROVE:
        payment_plans.approve(plan, note=note, actor=actor, request=request)
    else:
        payment_plans.decline(plan, note=note, actor=actor, request=request)


def _charge_reversal(target_id, choice, note, actor, request) -> None:
    from ledger import charge_reversals
    from ledger.models import ChargeReversalRequest

    with system_access("batch decision: charge reversal"):
        req = ChargeReversalRequest.objects.filter(pk=target_id).first()
    if req is None:
        raise charge_reversals.ReversalError("This proposal no longer exists.")
    if choice == batch_decisions.APPROVE:
        charge_reversals.approve(req, note=note, actor=actor, request=request)
    else:
        charge_reversals.refuse(req, note=note, actor=actor, request=request)


batch_decisions.register(
    "disbursement", _disbursement, label="Disbursements", object_word="Decline"
)
batch_decisions.register(
    "payment_plan", _payment_plan, label="Payment plans", object_word="Decline"
)
batch_decisions.register(
    "charge_reversal",
    _charge_reversal,
    label="Owner charge reversals and credits",
    object_word="Refuse",
)
