"""The monthly assessment per home, effective-dated (D149).

Imported by ledger/models.py so Django registers these models in the ledger
app. Both tables are append-only (model, trigger, runtime role): a scheduled
amount is an ``AssessmentRate`` effective from the first of a month, from a
budget adoption, a budget restatement or a change on Community settings,
each with its citation; cancelling one before it starts is an
``AssessmentRateCancel`` row, never an edit. ``ledger.dues.amount_for`` reads
the amount in effect for a month.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class RateSource(models.TextChoices):
    CARRIED = "carried", "The amount in effect before scheduling"
    RULE = "rule", "Community settings"
    BUDGET = "budget", "Budget adoption"
    RESTATED = "restated", "Budget restatement"


class AssessmentRate(AppendOnlyModel):
    """The monthly {term} per home from ``effective_month`` (the 1st) on,
    until a later one takes over. Of two rows for the same month the later
    one counts."""

    amount_cents = models.PositiveIntegerField()
    effective_month = models.DateField()
    source = models.CharField(max_length=10, choices=RateSource.choices)
    budget = models.ForeignKey(
        "ledger.Budget", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    citation = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["effective_month", "created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(effective_month__day=1), name="assessment_rate_first_of_month"
            ),
        ]

    def __str__(self) -> str:
        return f"assessment rate #{self.pk}"


class AssessmentRateHold(AppendOnlyModel):
    """Owner 2026-12-15 (D-PROPOSE-AMOUNT): a change typed on Community
    settings before the amount needed a board resolution, scheduled for a
    month still to come, is held: it applies only once the board confirms it
    with a resolution (``dues.confirm_held``: the held row is cancelled and
    the same amount scheduled with the resolution) or it is cancelled. Rows
    come only from migration ledger 0077."""

    rate = models.OneToOneField(AssessmentRate, on_delete=models.PROTECT, related_name="hold")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"assessment rate hold #{self.pk}"


class AssessmentRateCancel(AppendOnlyModel):
    """The board cancelled a scheduled amount before its month started."""

    rate = models.OneToOneField(
        AssessmentRate, on_delete=models.PROTECT, related_name="cancellation"
    )
    reason = models.CharField(max_length=300)
    # Owner 2026-12-15: the amount changes only by a board resolution.
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resolution_ref = models.CharField(max_length=120, blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"assessment rate cancellation #{self.pk}"
