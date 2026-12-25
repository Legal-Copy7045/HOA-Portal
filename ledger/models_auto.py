"""Collection holds, and what the portal did by itself about unpaid accounts
(D-COLLECT-AUTO, D-LATE-FEE-AUTO, owner 2026-12-24). Board and finance records:
owners see neither (``scope_for_owner`` is empty)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import ScopedAppendOnlyModel


class HoldReason(models.TextChoices):
    HARDSHIP = "hardship", "Hardship, terms being agreed"
    DISPUTE = "dispute", "The owner disputes the amount"
    BANKRUPTCY = "bankruptcy", "Bankruptcy"
    PAYMENT = "payment", "A payment is on its way"
    OTHER = "other", "Another reason"


class CollectionHold(ScopedAppendOnlyModel):
    """A home's account is held: no reminder, notice or late fee until the board
    lifts it. The newest row of the owners' account counts; lifting is a new
    row. It holds the account of the owners at the time, never a buyer's."""

    scope_lot_path = "lot"
    conflict_noun = "account"  # own matters (D65)

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    lifted = models.BooleanField(default=False)
    reason = models.CharField(max_length=12, choices=HoldReason.choices, blank=True)
    note = models.CharField(max_length=500, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"Collection hold #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class CollectionAutoStep(ScopedAppendOnlyModel):
    """One thing the portal did, or left to a person, under a standing approval:
    a home's reminder or notice, a home's late fee, or (no ``lot``) a whole day's
    work that stopped. A home left for the same reason is not recorded again."""

    REMINDER, FIRST, SECOND, LATE_FEE = "reminder", "first", "second", "late_fee"
    SENT, HELD, STOPPED = "sent", "held", "stopped"
    CLEARED = "cleared"  # an earlier stop is over: nothing is left to do

    scope_lot_path = "lot"
    conflict_noun = "account"

    standing = models.ForeignKey(
        "operations.StandingApproval", on_delete=models.PROTECT, related_name="+"
    )
    lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    step = models.CharField(max_length=10, blank=True)
    outcome = models.CharField(max_length=8)
    reason = models.CharField(max_length=300, blank=True)  # no names, no homes
    letter = models.OneToOneField(
        "ledger.CollectionLetter",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    estimated_cents = models.PositiveIntegerField(default=0)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:
        return f"Automatic collection step #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()
