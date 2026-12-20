"""Financial controls (0.55.0): the bank signers register, the signatures
recorded on checks, and owners' votes approving an assessment increase above
the Declaration's cap. Every table is append-only (CLAUDE.md rule 5): a
signer is removed by a new "removed" row, never by editing the "added" one.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel


class SignerChange(models.TextChoices):
    ADDED = "added", "Added"
    REMOVED = "removed", "Removed"


class BankSignerEvent(ScopedAppendOnlyModel):
    """A person added to, or removed from, the signers the bank holds for one
    association bank account, with the board resolution behind it. The
    person's current state on the account is their newest row."""

    scope_person_path = "person"

    connection = models.ForeignKey(
        "ledger.BankConnection", on_delete=models.PROTECT, related_name="signer_events"
    )
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    change = models.CharField(max_length=8, choices=SignerChange.choices)
    on = models.DateField()
    # The seat or office the person held when added ("Treasurer", "Board
    # member"), kept as it was for the history.
    capacity = models.CharField(max_length=40, blank=True)
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resolution_ref = models.CharField(max_length=120, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["on", "created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(resolution__isnull=False) | ~models.Q(resolution_ref=""),
                name="bank_signer_event_has_resolution",
            ),
        ]

    def __str__(self) -> str:
        return f"bank signer event #{self.pk}"


class CheckKind(models.TextChoices):
    DISBURSEMENT = "disbursement", "Owner refund or distribution"
    VENDOR = "vendor", "Invoice or reimbursement"


class CheckSignature(ScopedAppendOnlyModel):
    """A signer who signed one association check, recorded with the check
    when it is issued. ``two_required``: the check was at or above the
    two-signature rule then (its citation kept)."""

    scope_person_path = "person"

    check_kind = models.CharField(max_length=12, choices=CheckKind.choices)
    check_id = models.PositiveBigIntegerField()
    check_number = models.CharField(max_length=20)
    amount_cents = models.BigIntegerField()
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    two_required = models.BooleanField(default=False)
    rule_citation = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["check_kind", "check_id", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["check_kind", "check_id", "person"], name="check_signature_once_per_signer"
            ),
        ]

    def __str__(self) -> str:
        return f"check signature #{self.pk}"


class AssessmentIncreaseApproval(AppendOnlyModel):
    """The owners' vote approving a monthly assessment increase above the
    Declaration's yearly cap (rule ``assessment.max_increase_bp``), linked
    before the budget is adopted. It holds only for the amounts it names: a
    budget whose per-home amount changed afterwards needs it linked again."""

    budget = models.ForeignKey(
        "ledger.Budget", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    vote = models.ForeignKey("governance.Vote", on_delete=models.PROTECT, related_name="+")
    old_cents = models.BigIntegerField()
    new_cents = models.BigIntegerField()
    cap_bp = models.PositiveIntegerField()
    rule_citation = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(new_cents__gt=models.F("old_cents")),
                name="assessment_increase_is_an_increase",
            ),
        ]

    def __str__(self) -> str:
        return f"assessment increase approval #{self.pk}"
