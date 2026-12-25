"""How each outside service is paid, and its top-ups on the bank statement (D-SERVICE-TOPUPS)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class PaidHow(models.TextChoices):
    PREPAID = "prepaid", "Topped up in advance"
    AFTER = "after", "Billed afterward"
    NOT_OURS = "not_ours", "Not on the association's account yet"


class ServiceBilling(models.Model):
    """The board's answer for one outside service; every change is audited."""

    service = models.CharField(max_length=20, unique=True)
    how = models.CharField(max_length=8, choices=PaidHow.choices)
    # Billed afterward: the first month whose bill the association pays.
    first_month = models.DateField(null=True, blank=True)
    set_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    set_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"{self.service}: {self.how}"

    def delete(self, *args, **kwargs):
        raise PermissionError("How a service is paid is changed, never removed.")


class ServiceTopUpRule(AppendOnlyModel):
    """Which bank lines are a service's top-ups, the expense line they go to and
    their limits. A change is a new rule, approved like the first."""

    conflict_user_fields = ("proposed_by",)

    service = models.CharField(max_length=20)
    contains = models.CharField(max_length=80)  # words of the bank's description
    category = models.ForeignKey(
        "operations.ExpenseCategory", on_delete=models.PROTECT, related_name="+"
    )
    limit_cents = models.PositiveBigIntegerField()
    month_limit_cents = models.PositiveBigIntegerField()
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    limit_cents__gt=0, month_limit_cents__gte=models.F("limit_cents")
                ),
                name="service_topup_limits",
            )
        ]

    def __str__(self) -> str:
        return f"{self.service} top-up rule #{self.pk}"


class TopUpStep(models.TextChoices):
    APPROVED = "approved", "Approved"
    DECLINED = "declined", "Declined"
    ENDED = "ended", "Ended"


class ServiceTopUpStep(AppendOnlyModel):
    """What the board did with a rule, in order."""

    rule = models.ForeignKey(ServiceTopUpRule, on_delete=models.PROTECT, related_name="steps")
    step = models.CharField(max_length=8, choices=TopUpStep.choices)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["rule"],
                condition=models.Q(step__in=["approved", "declined"]),
                name="service_topup_decided_once",
            )
        ]

    def __str__(self) -> str:
        return f"{self.step} rule #{self.rule_id}"


class ServiceTopUp(AppendOnlyModel):
    """A bank line booked as a service's top-up, or its refund. Undone where any
    coded line is (the entry's reversal), never here."""

    rule = models.ForeignKey(ServiceTopUpRule, on_delete=models.PROTECT, related_name="topups")
    entry = models.OneToOneField(
        "ledger.GLEntry", on_delete=models.PROTECT, related_name="service_topup"
    )
    refund = models.BooleanField(default=False)
    # Who confirmed it; None when the portal booked it by itself.
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    note = models.CharField(max_length=200, blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-pk"]

    def __str__(self) -> str:
        return f"{'Refund' if self.refund else 'Top-up'} #{self.pk}"

    @property
    def cents(self) -> int:
        return abs(self.entry.amount_cents)
