"""Owner account adjustments that need a board member's approval (owner's
decisions, 2026-11-30, D146; ``ledger/charge_reversals.py``).

A ``ChargeReversalRequest`` is a proposal either to reverse one charge on an
owner's account (``kind=reversal``: dues and special assessments, late fees,
other charges, resale fees, interest, collection costs, recorded refunds),
or to credit an owner's account (``kind=credit``, the amount and its
reason: the manager's credits, D146 addendum B), with its reason. Its
``ChargeReversalDecision`` (at most one) is the board's approval (with the
entry it posted: the reversal or the credit), a refusal, the proposer's
withdrawal, or, for a reversal, its closing when a board member reversed
the entry directly. Both are append-only (model, database trigger,
runtime-role grants). Owners never see a proposal: only what the approval
posts, on the account.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel


class ReversalOutcome(models.TextChoices):
    APPROVED = "approved", "Approved"
    REFUSED = "refused", "Refused"
    WITHDRAWN = "withdrawn", "Withdrawn"
    # Closed because the entry was reversed directly while the proposal
    # waited (a board member's own reversal; 0.54.0 BUG-007).
    DIRECT = "direct", "Reversed directly"


class AdjustmentKind(models.TextChoices):
    REVERSAL = "reversal", "Reverse a charge"
    CREDIT = "credit", "Credit the account"


class ChargeReversalRequest(ScopedAppendOnlyModel):
    """The manager (or a board member) proposes reversing an owner charge;
    a board member other than the proposer approves, never on their own
    home (core.conflicts: the lot, the entry's ownership account and the
    proposer)."""

    scope_lot_path = "lot"
    conflict_user_fields = ("proposed_by",)
    conflict_noun = "account"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Board work: an owner never sees a proposal about their account
        # (the approved reversal is on the account like any entry).
        return queryset.none()

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(
        max_length=10, choices=AdjustmentKind.choices, default=AdjustmentKind.REVERSAL
    )
    # The charge to reverse (a reversal); none for a credit.
    entry = models.ForeignKey(
        "ledger.LedgerEntry",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="reversal_requests",
    )
    # The credit's amount, positive cents (a credit); none for a reversal.
    amount_cents = models.BigIntegerField(null=True, blank=True)
    # A reversal's reason; a credit's reason, which is also its description
    # on the owner's account once approved.
    reason = models.CharField(max_length=300)
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-proposed_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(kind="reversal", entry__isnull=False, amount_cents__isnull=True)
                    | models.Q(kind="credit", entry__isnull=True, amount_cents__gt=0)
                ),
                name="charge_reversal_request_kind_fields",
            ),
        ]

    def __str__(self) -> str:
        return f"account adjustment request #{self.pk}"

    @property
    def is_credit(self) -> bool:
        return self.kind == AdjustmentKind.CREDIT


class ChargeReversalDecision(AppendOnlyModel):
    request = models.OneToOneField(
        ChargeReversalRequest, on_delete=models.PROTECT, related_name="decision"
    )
    outcome = models.CharField(max_length=10, choices=ReversalOutcome.choices)
    note = models.CharField(max_length=500, blank=True)
    # Approved alone in initial setup mode (D112): a board member's own proposal.
    alone = models.BooleanField(default=False)
    # The entry the approval posted: the reversal, or the credit.
    reversal = models.OneToOneField(
        "ledger.LedgerEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(outcome="approved", reversal__isnull=False)
                    | (~models.Q(outcome="approved") & models.Q(reversal__isnull=True))
                ),
                name="charge_reversal_decision_entry_when_approved",
            ),
        ]

    def __str__(self) -> str:
        return f"charge reversal decision #{self.pk}"
