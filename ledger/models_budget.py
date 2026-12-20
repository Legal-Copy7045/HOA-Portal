"""Budget versions and the reserve minimum (D115).

Imported by ledger/models.py so Django registers these models in the ledger
app. Every row is append-only (model, trigger, runtime role): an adopted
budget's figures are a ``BudgetVersion`` (version 1 at adoption, later ones
restated by board resolution); the reserve minimum the board adopts is a
``ReserveMinimum``; each year end's reserve above the minimum is a
``ReserveExcess`` the board turns into a surplus-style credit proposal that
goes through the normal disbursement approvals.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class VersionKind(models.TextChoices):
    ADOPTED = "adopted", "Adopted"
    RESTATED = "restated", "Restated by board resolution"


class BudgetVersion(AppendOnlyModel):
    """The figures of an adopted budget as adopted or restated: each line
    (kind, name, category, income source, role, the twelve months)."""

    budget = models.ForeignKey("ledger.Budget", on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=8, choices=VersionKind.choices)
    lines = models.JSONField(default=list)
    income_cents = models.BigIntegerField()
    expense_cents = models.BigIntegerField()
    reserve_cents = models.BigIntegerField(default=0)
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resolution_ref = models.CharField(max_length=120, blank=True)
    effective_on = models.DateField()
    reason = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["budget", "number"]
        constraints = [
            models.UniqueConstraint(fields=["budget", "number"], name="budget_version_number"),
        ]

    def __str__(self) -> str:
        return f"budget version #{self.pk}"


class ReserveMinimum(AppendOnlyModel):
    """The reserve balance the board decided to hold (D115); the latest row
    is in force. Zero ends the minimum. From 0.109.0 (owner 2026-12-14,
    D-NOVEMBER) the amount is the year's reserve target: the November sweep
    fills the reserve up to it and never pays anything out of it. The same
    resolution sets the operating minimum kept back in the operating account
    before any owner credit (blank: the board's operating cash floor rule)."""

    amount_cents = models.BigIntegerField()
    operating_minimum_cents = models.BigIntegerField(null=True, blank=True)
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resolution_ref = models.CharField(max_length=120, blank=True)
    effective_on = models.DateField()
    adopted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    adopted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-adopted_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gte=0), name="reserve_minimum_not_negative"
            ),
        ]

    def __str__(self) -> str:
        return f"reserve minimum #{self.pk}"


class ReserveExcess(AppendOnlyModel):
    """One fiscal year end (D115): the reserve balance then, the minimum in
    force and the amount above it, found by the daily task. The board turns
    it into a credit proposal (``ReserveExcessProposal``)."""

    fiscal_year = models.PositiveSmallIntegerField(unique=True)
    year_end = models.DateField()
    balance_cents = models.BigIntegerField()
    minimum_cents = models.BigIntegerField()
    excess_cents = models.BigIntegerField()
    minimum = models.ForeignKey(ReserveMinimum, on_delete=models.PROTECT, related_name="+")
    source = models.CharField(max_length=12)  # "books" or "typed"
    found_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-fiscal_year"]

    def __str__(self) -> str:
        return f"reserve excess FY{self.fiscal_year}"


class ReserveExcessProposal(AppendOnlyModel):
    """The disbursement batch proposed for a year's excess: the credits post
    only when the batch is approved like any surplus distribution."""

    excess = models.OneToOneField(ReserveExcess, on_delete=models.PROTECT, related_name="proposal")
    batch = models.OneToOneField(
        "ledger.DisbursementBatch", on_delete=models.PROTECT, related_name="+"
    )
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"reserve excess proposal #{self.pk}"
