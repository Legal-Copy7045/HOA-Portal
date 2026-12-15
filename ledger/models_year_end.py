"""The year-end reserve process as three board resolutions (0.48.0, D115,
D124): the new minimum for the coming year, the sweep from operating to
reserve, and the owner credit of the reserve above the minimum.

Imported by ledger/models.py so Django registers the models in the ledger
app. Every row is append-only (model, trigger, runtime role).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class YearEndStep(models.TextChoices):
    MINIMUM = "minimum", "Reserve target and operating minimum for the coming year"
    SWEEP = "sweep", "November sweep to reserve and owner credit"
    # Retired in 0.109.0 (D-NOVEMBER): the reserve is never paid out. Kept so
    # earlier proposals still read.
    CREDIT = "credit", "Owner credit of the reserve above the minimum (retired)"


class YearEndProposal(AppendOnlyModel):
    """One proposal the board decides on its agenda: the amount and the
    working that led to it (figures and words, never personal data). The
    agenda item links it (source ``year_end_<step>``)."""

    step = models.CharField(max_length=8, choices=YearEndStep.choices)
    fiscal_year = models.PositiveSmallIntegerField()  # the year that ended
    amount_cents = models.BigIntegerField()
    # The November sweep (0.109.0, D-NOVEMBER): what is left in operating above
    # the operating minimum once the reserve reaches its target, credited to
    # the owners (Declaration § 8.10). ``amount_cents`` is the transfer.
    credit_cents = models.BigIntegerField(default=0)
    # The other figures the resolution sets with the reserve target
    # (step "minimum"): the operating minimum.
    operating_minimum_cents = models.BigIntegerField(null=True, blank=True)
    working = models.JSONField(default=list, blank=True)  # [[label, cents or text], ...]
    excess = models.ForeignKey(
        "ledger.ReserveExcess", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gte=0), name="year_end_amount_not_negative"
            ),
            models.CheckConstraint(
                condition=models.Q(credit_cents__gte=0), name="year_end_credit_not_negative"
            ),
        ]

    def __str__(self) -> str:
        return f"year-end {self.step} proposal #{self.pk}"


class ReserveSweep(AppendOnlyModel):
    """The interfund transfer the board adopted: operating to reserve, under
    its resolution. Two expected bank lines (one per account) wait for the
    real ones; until then the money is in transit."""

    proposal = models.OneToOneField(YearEndProposal, on_delete=models.PROTECT, related_name="sweep")
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    amount_cents = models.BigIntegerField()
    transfer_on = models.DateField()
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="reserve_sweep_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"reserve sweep #{self.pk}"


class ExpectedTransferLine(AppendOnlyModel):
    """A bank line the books expect on one account (signed: out of operating
    negative, into reserve positive), matched when the real line arrives."""

    sweep = models.ForeignKey(ReserveSweep, on_delete=models.PROTECT, related_name="lines")
    connection = models.ForeignKey(
        "ledger.BankConnection", on_delete=models.PROTECT, related_name="+"
    )
    amount_cents = models.BigIntegerField()
    expected_on = models.DateField()

    def __str__(self) -> str:
        return f"expected transfer line #{self.pk}"


class ExpectedTransferMatch(AppendOnlyModel):
    """The real bank line that arrived for an expected line, coded as a
    transfer between the association's accounts."""

    expected = models.OneToOneField(
        ExpectedTransferLine, on_delete=models.PROTECT, related_name="match"
    )
    transaction = models.OneToOneField(
        "ledger.BankTransaction", on_delete=models.PROTECT, related_name="+"
    )
    gl_entry = models.ForeignKey("ledger.GLEntry", on_delete=models.PROTECT, related_name="+")
    matched_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"expected transfer match #{self.pk}"


class YearEndOutcome(AppendOnlyModel):
    """What the board's adopted resolution did with a proposal: the new
    minimum, the sweep or the credit proposal (each links its resolution)."""

    proposal = models.OneToOneField(
        YearEndProposal, on_delete=models.PROTECT, related_name="outcome"
    )
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    minimum = models.ForeignKey(
        "ledger.ReserveMinimum", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    sweep = models.ForeignKey(
        ReserveSweep, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    credit = models.ForeignKey(
        "ledger.ReserveExcessProposal",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # The November owner credit (0.109.0): the surplus distribution proposed
    # under the resolution, which posts once its approvals are given.
    credit_batch = models.ForeignKey(
        "ledger.DisbursementBatch",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    applied_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"year-end outcome #{self.pk}"
