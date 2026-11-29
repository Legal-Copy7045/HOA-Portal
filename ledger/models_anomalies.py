"""Financial anomaly checks (D106) and the on-demand audit export (D105).

Imported by ledger/models.py so Django registers these models in the ledger
app. All append-only (model, trigger, runtime role): a finding is never
edited; a board member's dismissal or task is a new ``AnomalyDecision``.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel


class AnomalyRun(AppendOnlyModel):
    """One run of the checks: counts only."""

    ran_at = models.DateTimeField(default=timezone.now)
    ran_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    found = models.PositiveIntegerField(default=0)
    by_rule = models.JSONField(default=dict)

    class Meta:
        ordering = ["-ran_at", "-id"]

    def __str__(self) -> str:
        return f"anomaly run #{self.pk}"


class AnomalyFinding(ScopedAppendOnlyModel):
    """What one rule found, with the figures that made it fire. ``key`` keeps
    the daily run from recording the same thing twice. The people whose
    action it is about (``subject_user``, ``other_user``) never dismiss it
    (own matters, D65); a finding about a home is that home's owners'
    matter too."""

    scope_lot_path = "lot"
    conflict_user_fields = ("subject_user", "other_user")
    conflict_noun = "finding"

    run = models.ForeignKey(AnomalyRun, on_delete=models.PROTECT, related_name="findings")
    rule = models.CharField(max_length=32)
    key = models.CharField(max_length=160, unique=True)
    severity = models.CharField(max_length=8, default="warning")  # warning, danger
    title = models.CharField(max_length=200)
    explanation = models.TextField()
    amount_cents = models.BigIntegerField(null=True, blank=True)
    target_type = models.CharField(max_length=60, blank=True)
    target_id = models.CharField(max_length=40, blank=True)
    lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    subject_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    other_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    found_on = models.DateField(default=timezone.localdate)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"anomaly finding #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()  # board, manager and auditor work only


class AnomalyOutcome(models.TextChoices):
    DISMISSED = "dismissed", "Dismissed with a reason"
    TASK = "task", "Task opened"


class AnomalyDecision(AppendOnlyModel):
    finding = models.OneToOneField(
        AnomalyFinding, on_delete=models.PROTECT, related_name="decision"
    )
    outcome = models.CharField(max_length=10, choices=AnomalyOutcome.choices)
    reason = models.TextField()
    task = models.ForeignKey(
        "operations.BoardTask", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"anomaly decision #{self.pk}"


def _export_key(instance, filename: str) -> str:
    return filename


class AuditExport(AppendOnlyModel):
    """A requested audit export (D105): the period and who asked. The worker
    builds it and records an ``AuditExportResult``."""

    starts_on = models.DateField()
    ends_on = models.DateField()
    label = models.CharField(max_length=60)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-requested_at", "-id"]

    def __str__(self) -> str:
        return f"audit export #{self.pk}"


class AuditExportResult(AppendOnlyModel):
    export = models.OneToOneField(AuditExport, on_delete=models.PROTECT, related_name="result")
    ok = models.BooleanField()
    error = models.CharField(max_length=200, blank=True)
    file = models.FileField(upload_to=_export_key, max_length=200, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    manifest = models.JSONField(default=dict)
    signature = models.CharField(max_length=64, blank=True)
    file_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)
    built_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"audit export result #{self.pk}"
