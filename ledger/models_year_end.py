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
    # A sweep the board restates (0.111.0, owner 2026-12-15): the earlier
    # adopted sweep of the same year this one follows. Its money already
    # moved or waits (in transit, credits awaiting approval), so this one
    # works only on what is left.
    restates = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The budgeted reserve contribution the operating fund owes the reserve
    # when proposed, and the part of it released because the reserve target
    # had no room for it (owner 2026-12-15: the target caps it all).
    due_cents = models.BigIntegerField(default=0)
    release_cents = models.BigIntegerField(default=0)
    # A reserve target restated to take effect at once (0.111.0): the day it
    # is in force from; blank = the coming fiscal year's first day.
    effective_on = models.DateField(null=True, blank=True)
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
    negative, into reserve positive), matched when the real lines arrive: one,
    or several that add up to it (D-YEAR-END-TRANSFER)."""

    sweep = models.ForeignKey(ReserveSweep, on_delete=models.PROTECT, related_name="lines")
    connection = models.ForeignKey(
        "ledger.BankConnection", on_delete=models.PROTECT, related_name="+"
    )
    amount_cents = models.BigIntegerField()
    expected_on = models.DateField()

    def __str__(self) -> str:
        return f"expected transfer line #{self.pk}"


class ExpectedTransferMatch(AppendOnlyModel):
    """A real bank line that arrived for an expected line, coded as a
    transfer between the association's accounts."""

    expected = models.ForeignKey(
        ExpectedTransferLine, on_delete=models.PROTECT, related_name="matches"
    )
    # Once for each booking: a line whose booking was undone may be booked and matched again.
    transaction = models.ForeignKey(
        "ledger.BankTransaction", on_delete=models.PROTECT, related_name="+"
    )
    gl_entry = models.OneToOneField("ledger.GLEntry", on_delete=models.PROTECT, related_name="+")
    matched_at = models.DateTimeField(default=timezone.now)
    # The board member who chose the line on the Reserve page; empty when the portal found it.
    matched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    def __str__(self) -> str:
        return f"expected transfer match #{self.pk}"


class ExpectedTransferClose(AppendOnlyModel):
    """The board said nothing more comes for an expected line: the transfer
    was not made, or not in full. What had not arrived is on its way no more."""

    expected = models.OneToOneField(
        ExpectedTransferLine, on_delete=models.PROTECT, related_name="closed"
    )
    reason = models.CharField(max_length=300)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    closed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"expected transfer close #{self.pk}"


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


class ReserveDueKind(models.TextChoices):
    ACCRUED = "accrued", "Budgeted reserve contribution for the month"
    SETTLED = "settled", "Paid to the reserve by a bank transfer"
    RELEASED = "released", "Released to operating at the sweep (reserve at its target)"
    # The other way round (D-RESERVE-REPAID): bills of the reserve that operating paid.
    REPAID = "repaid", "Paid back to operating by a bank transfer from the reserve"


class ReserveDue(AppendOnlyModel):
    """What the operating fund owes the reserve fund for the budget's reserve
    contribution (D-RESERVE-DUE, owner 2026-12-15): each month's budgeted
    contribution is recorded as due to the reserve while the cash stays in
    operating, until a transfer to the reserve clears the bank (settled) or
    the November sweep finds no room under the reserve target and the board's
    resolution releases it (released). In the journal: accrued is a transfer
    between the funds against "Due to the reserve fund" / "Due from the
    operating fund"; settled and released take it back out. The other way round,
    repaid is a transfer from the reserve to operating that pays back the reserve's
    bills operating paid (D-RESERVE-REPAID)."""

    kind = models.CharField(max_length=8, choices=ReserveDueKind.choices)
    fiscal_year = models.PositiveSmallIntegerField()
    # The budget month an accrual is for (first day); blank for the others.
    month = models.DateField(null=True, blank=True)
    posted_on = models.DateField()
    amount_cents = models.BigIntegerField()
    budget = models.ForeignKey(
        "ledger.Budget", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Settled and repaid: the reserve side of the transfer that paid it. A transfer that
    # covers two months has a row for each part (#656), never more than it moved.
    gl_entry = models.ForeignKey(
        "ledger.GLEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Released: the sweep that found no room for it.
    proposal = models.ForeignKey(
        YearEndProposal, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["posted_on", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="reserve_due_positive"
            ),
            models.UniqueConstraint(
                fields=["month"],
                condition=models.Q(kind="accrued"),
                name="reserve_due_accrued_once_per_month",
            ),
            models.UniqueConstraint(
                fields=["proposal"],
                condition=models.Q(kind="released"),
                name="reserve_due_released_once_per_sweep",
            ),
        ]

    def __str__(self) -> str:
        return f"reserve due #{self.pk}"
