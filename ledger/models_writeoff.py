"""Bad-debt write-offs (owner-approved, 0.55.0): ``ledger/writeoffs.py``.

Imported at the bottom of ``ledger/models.py`` so Django registers these
models in the ``ledger`` app. Every record here is append-only (CLAUDE.md
rule 5): a write-off's state is derived from its rows, never stored and
edited. Owners never see a proposal (``scope_for_owner`` is empty); what an
approved write-off does to their account they read on their statement, as
the ``write_off`` ledger entries it posted.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel


class WriteOffReason(models.TextChoices):
    BANKRUPTCY = "bankruptcy", "Bankruptcy discharge"
    FORECLOSURE = "foreclosure", "Foreclosure or sheriff's sale"
    LIMITATIONS = "limitations", "Statute of limitations has run"
    SMALL = "small", "Small balance, not worth collecting"
    UNCOLLECTIBLE = "other", "Uncollectible for another reason"


class WriteOffLien(models.TextChoices):
    # Writing a debt off never releases a lien by itself (owner, 0.55.0):
    # the board says which applies, and records any release on the case.
    NONE = "none", "No lien is recorded for these charges"
    KEPT = "kept", "A lien is recorded and stays (the write-off does not release it)"
    RELEASE = "release", "The board is also releasing the lien (record the release on the case)"


class WriteOffFund(models.TextChoices):
    OPERATING = "operating", "Operating fund"
    RESERVE = "reserve", "Reserve fund"


class WriteOff(ScopedAppendOnlyModel):
    """A proposal to write off specific open charges of one ownership
    account, with its reason and citation. Approved or declined by a
    ``WriteOffDecision``; never edited."""

    scope_lot_path = "lot"
    conflict_noun = "write-off"  # own matters (D65)

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Proposals and the board's reasons are board records: owners see
        # only what an approved write-off posted on their statement.
        return queryset.none()

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    # The ownership account the charges are on: one's own account, even a
    # dormant one, is an own matter (core.conflicts, D87).
    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=12, choices=WriteOffReason.choices)
    citation = models.CharField(
        max_length=300, help_text="The collection policy section or board resolution."
    )
    note = models.TextField(blank=True)
    lien = models.CharField(max_length=8, choices=WriteOffLien.choices)
    total_cents = models.BigIntegerField()
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(total_cents__gt=0), name="write_off_total_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"write-off #{self.pk}"


class WriteOffCharge(AppendOnlyModel):
    """One charge in the proposal, with what was open on it then and the
    fund its income belongs to (a special assessment's levy fund)."""

    write_off = models.ForeignKey(WriteOff, on_delete=models.PROTECT, related_name="charges")
    charge = models.ForeignKey("ledger.LedgerEntry", on_delete=models.PROTECT, related_name="+")
    amount_cents = models.BigIntegerField()
    fund = models.CharField(max_length=10, choices=WriteOffFund.choices)

    class Meta:
        ordering = ["write_off", "id"]
        constraints = [
            models.UniqueConstraint(fields=["write_off", "charge"], name="write_off_charge_once"),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="write_off_charge_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"write-off charge #{self.pk}"


class WriteOffDecisionKind(models.TextChoices):
    APPROVED = "approved", "Approved"
    DECLINED = "declined", "Declined"


class WriteOffDecision(AppendOnlyModel):
    """The board's decision on a proposal: one per write-off."""

    write_off = models.OneToOneField(WriteOff, on_delete=models.PROTECT, related_name="decision")
    kind = models.CharField(max_length=8, choices=WriteOffDecisionKind.choices)
    note = models.CharField(max_length=500, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"write-off decision #{self.pk}"


class WriteOffPosting(AppendOnlyModel):
    """The ``write_off`` ledger entry approval posted against one charge:
    what was still open on it then (never a reversal: the charge stays)."""

    write_off = models.ForeignKey(WriteOff, on_delete=models.PROTECT, related_name="postings")
    charge = models.ForeignKey("ledger.LedgerEntry", on_delete=models.PROTECT, related_name="+")
    entry = models.OneToOneField(
        "ledger.LedgerEntry", on_delete=models.PROTECT, related_name="write_off_posting"
    )
    amount_cents = models.BigIntegerField()
    fund = models.CharField(max_length=10, choices=WriteOffFund.choices)

    class Meta:
        ordering = ["write_off", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="write_off_posting_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"write-off posting #{self.pk}"


class RecoveryMethod(models.TextChoices):
    # Accrual (D138): the receivable is reinstated and the money collects it.
    # Written off in the same fiscal year: the reinstatement takes the bad
    # debt expense back. Written off in an earlier year (closed or reported):
    # it is income of this year, "Recovered bad debt".
    EXPENSE = "expense", "Bad debt expense reduced (written off this fiscal year)"
    INCOME = "income", "Recovered bad debt income (written off in an earlier year)"


class WriteOffRecovery(AppendOnlyModel):
    """Money later received for written-off charges: a ``wo_recovery``
    entry reinstating that much of one posting, paid at once by the money
    (a payment recorded with it, or credit already on the account)."""

    write_off = models.ForeignKey(WriteOff, on_delete=models.PROTECT, related_name="recoveries")
    posting = models.ForeignKey(
        WriteOffPosting, on_delete=models.PROTECT, related_name="recoveries"
    )
    entry = models.OneToOneField(
        "ledger.LedgerEntry", on_delete=models.PROTECT, related_name="write_off_recovery"
    )
    # The payment recorded with the recovery, or None when credit already on
    # the account paid it.
    payment = models.ForeignKey(
        "ledger.LedgerEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    amount_cents = models.BigIntegerField()
    fund = models.CharField(max_length=10, choices=WriteOffFund.choices)
    method = models.CharField(max_length=8, choices=RecoveryMethod.choices)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["write_off", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="write_off_recovery_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"write-off recovery #{self.pk}"
