"""The board's standing approvals: each automation's switch and limits (D-AUTOMATIONS)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class StandingApproval(AppendOnlyModel):
    """One board member's proposal for the portal to take a step by itself, within
    limits; in force once another approved it. A change is a new one."""

    conflict_user_fields = ("proposed_by",)

    kind = models.CharField(max_length=30)  # a key of operations.standing.SPECS
    # Set where the automation is per vendor: each vendor has its own.
    vendor = models.ForeignKey(
        "operations.Vendor", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    category = models.ForeignKey(
        "operations.ExpenseCategory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # Whole numbers by Limit.key, as the board approved them. What counts now is
    # ``standing.State.limits``: a tolerance may be set below this maximum.
    limits = models.JSONField(default=dict, blank=True)
    # Empty: on from the start (D-SIMPLER, ``operations.standing_start``).
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-pk"]

    def __str__(self) -> str:
        return f"Standing approval #{self.pk} ({self.kind})"


class StandingStepKind(models.TextChoices):
    APPROVED = "approved", "Approved"
    DECLINED = "declined", "Declined"
    ENDED = "ended", "Ended"
    CITED = "cited", "Board resolution added"
    SET = "set", "Tolerance set"


class StandingHow(models.TextChoices):
    SECOND = "second", "Approved by a second board member"
    ALONE = "alone", "Set by one board member alone"
    LOWERED = "lowered", "Limits lowered"
    REPLACED = "replaced", "Replaced by a newer one"
    START = "start", "On from the start"


class StandingApprovalStep(AppendOnlyModel):
    """What the board did with a standing approval, in order."""

    approval = models.ForeignKey(StandingApproval, on_delete=models.PROTECT, related_name="steps")
    step = models.CharField(max_length=8, choices=StandingStepKind.choices)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)
    how = models.CharField(max_length=10, choices=StandingHow.choices, blank=True)
    note = models.CharField(max_length=300, blank=True)  # the resolution, with "cited"
    values = models.JSONField(default=dict, blank=True)  # the tolerances, with "set"

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["approval"],
                condition=models.Q(step__in=["approved", "declined"]),
                name="standing_decided_once",
            ),
            models.UniqueConstraint(
                fields=["approval"], condition=models.Q(step="ended"), name="standing_ended_once"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.step} standing approval #{self.approval_id}"


class ExpenseLineChange(AppendOnlyModel):
    """An approver put a vendor's invoice or a member's expense claim on another
    expense line (D-EXPENSE-LINE, ``operations.expense_lines``)."""

    invoice = models.ForeignKey(
        "operations.Invoice",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="line_changes",
    )
    claim = models.ForeignKey(
        "operations.ReimbursementClaim",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="line_changes",
    )
    was = models.ForeignKey(
        "operations.ExpenseCategory", on_delete=models.PROTECT, related_name="+"
    )
    now = models.ForeignKey(
        "operations.ExpenseCategory", on_delete=models.PROTECT, related_name="+"
    )
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(invoice__isnull=False, claim__isnull=True)
                | models.Q(invoice__isnull=True, claim__isnull=False),
                name="expense_line_change_of_one",
            )
        ]

    def __str__(self) -> str:
        return f"Expense line change #{self.pk}"


class RoutineBillApproval(AppendOnlyModel):
    """The board's standing approval that approved an invoice, so no board member
    had to (D-ROUTINE-BILLS, ``operations.routine_bills``)."""

    invoice = models.OneToOneField(
        "operations.Invoice", on_delete=models.PROTECT, related_name="routine_approval"
    )
    approval = models.ForeignKey(StandingApproval, on_delete=models.PROTECT, related_name="uses")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-pk"]

    def __str__(self) -> str:
        return f"Invoice #{self.invoice_id} under standing approval #{self.approval_id}"


class StandingAct(AppendOnlyModel):
    """What an automation did once: the thing by ``key`` (its kind and number), so it
    is never done again after a person undid it, and is listed on the page."""

    approval = models.ForeignKey(StandingApproval, on_delete=models.PROTECT, related_name="acts")
    kind = models.CharField(max_length=30)  # the approval's: unique with the key
    key = models.CharField(max_length=60)
    detail = models.JSONField(default=dict, blank=True)  # numbers only, never a name
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["kind", "key"], name="standing_act_once"),
        ]

    def __str__(self) -> str:
        return f"{self.kind}: {self.key}"
