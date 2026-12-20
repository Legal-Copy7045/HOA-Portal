"""Finance extras (0.55): loans between funds, petty cash and the reserve
study import. All append-only: a record, its schedule and its decision are
never edited or deleted; a correction is a new reversing record.

Imported by ``ledger/models.py`` so Django registers them with the ledger
app. Services: ``ledger/interfund.py`` (loans between funds),
``ledger/petty_cash.py`` (petty cash) and ``ledger/reserve_import.py`` (the
reserve study import).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel
from ledger.books.models import Fund

__all__ = [
    "InterfundLoan",
    "InterfundLoanDecision",
    "InterfundLoanInstallment",
    "InterfundLoanMovement",
    "PettyCashCount",
    "PettyCashReceipt",
    "PettyCashReplenishment",
    "PettyCashSetup",
    "ReserveStudyImport",
    "ReserveStudyImportDecision",
]


# --- Loans between funds -----------------------------------------------------------------------


class InterfundLoan(AppendOnlyModel):
    """A loan from one fund to the other (usually the operating fund
    borrowing from the reserve), proposed by a board member under a board
    resolution with a repayment schedule, and approved by a different board
    member (``InterfundLoanDecision``; alone in initial setup mode)."""

    conflict_user_fields = ("proposed_by",)
    conflict_noun = "loan between funds"

    lender_fund = models.CharField(max_length=10, choices=Fund.choices, default=Fund.RESERVE)
    borrower_fund = models.CharField(max_length=10, choices=Fund.choices, default=Fund.OPERATING)
    principal_cents = models.BigIntegerField()
    purpose = models.CharField(max_length=300)
    resolution = models.CharField(
        max_length=200, help_text="The board resolution approving it (number or date and title)"
    )
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-proposed_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(principal_cents__gt=0), name="interfund_loan_positive"
            ),
            models.CheckConstraint(
                condition=~models.Q(lender_fund=models.F("borrower_fund")),
                name="interfund_loan_two_funds",
            ),
        ]

    def __str__(self) -> str:
        return f"loan between funds L{self.pk}"

    @property
    def number(self) -> str:
        return f"L{self.pk}"


class InterfundLoanInstallment(AppendOnlyModel):
    """One scheduled repayment, set when the loan is proposed."""

    loan = models.ForeignKey(InterfundLoan, on_delete=models.PROTECT, related_name="installments")
    due_on = models.DateField()
    amount_cents = models.BigIntegerField()

    class Meta:
        ordering = ["due_on", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="interfund_installment_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"loan installment #{self.pk}"


class InterfundLoanDecision(AppendOnlyModel):
    APPROVED, REFUSED, WITHDRAWN = "approved", "refused", "withdrawn"
    OUTCOMES = [(APPROVED, "Approved"), (REFUSED, "Refused"), (WITHDRAWN, "Withdrawn")]

    loan = models.OneToOneField(InterfundLoan, on_delete=models.PROTECT, related_name="decision")
    outcome = models.CharField(max_length=10, choices=OUTCOMES)
    note = models.CharField(max_length=500, blank=True)
    alone = models.BooleanField(default=False)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"loan decision #{self.pk}"


class InterfundLoanMovement(AppendOnlyModel):
    """Money moved under a loan: the advance, or a repayment. Each is the
    pair of bank lines of one transfer between the association's accounts
    (one in each fund), coded to the loan's receivable and payable accounts
    (``GLEntry``). An undone coding takes the movement out of the loan's
    balance."""

    ADVANCE, REPAYMENT = "advance", "repayment"
    KINDS = [(ADVANCE, "Advance"), (REPAYMENT, "Repayment")]

    loan = models.ForeignKey(InterfundLoan, on_delete=models.PROTECT, related_name="movements")
    kind = models.CharField(max_length=10, choices=KINDS)
    amount_cents = models.BigIntegerField()
    on = models.DateField()
    lender_entry = models.OneToOneField(
        "ledger.GLEntry", on_delete=models.PROTECT, related_name="loan_lender_side"
    )
    borrower_entry = models.OneToOneField(
        "ledger.GLEntry", on_delete=models.PROTECT, related_name="loan_borrower_side"
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["on", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="interfund_movement_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"loan movement #{self.pk}"


# --- Petty cash -----------------------------------------------------------------------------------


class PettyCashSetup(AppendOnlyModel):
    """The petty cash fund: its custodian and its float (the fixed amount
    the box holds when every receipt is replenished). A change is a new row;
    the newest row is the fund today."""

    custodian = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    float_cents = models.BigIntegerField()
    from_on = models.DateField()
    note = models.CharField(max_length=300, blank=True)
    set_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    set_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-set_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(float_cents__gt=0), name="petty_cash_float_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"petty cash setup #{self.pk}"


class PettyCashReceipt(AppendOnlyModel):
    """Cash paid out of the box against a receipt, charged to an expense
    account of the chart. A reversal (``reverses``) is a negative receipt."""

    spent_on = models.DateField()
    amount_cents = models.BigIntegerField()
    account = models.CharField(max_length=160)
    account_kind = models.CharField(max_length=10, blank=True)
    paid_to = models.CharField(max_length=120)
    description = models.CharField(max_length=300)
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by"
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["spent_on", "id"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(amount_cents=0), name="petty_cash_receipt_nonzero"
            ),
        ]

    def __str__(self) -> str:
        return f"petty cash receipt #{self.pk}"


class PettyCashReplenishment(AppendOnlyModel):
    """A check written to the custodian for the receipts recorded since the
    last replenishment (every receipt up to ``through_receipt_id``)."""

    on = models.DateField()
    check_number = models.CharField(max_length=20)
    amount_cents = models.BigIntegerField()
    through_receipt_id = models.PositiveBigIntegerField()
    receipt_count = models.PositiveIntegerField()
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["on", "id"]

    def __str__(self) -> str:
        return f"petty cash replenishment #{self.pk}"


class PettyCashCount(AppendOnlyModel):
    """The monthly count of the box by someone other than the custodian:
    cash counted against what it should hold (the float less receipts not
    yet replenished)."""

    counted_on = models.DateField()
    cash_cents = models.BigIntegerField()
    expected_cents = models.BigIntegerField()
    difference_cents = models.BigIntegerField()
    note = models.CharField(max_length=300, blank=True)
    counted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    counted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-counted_on", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(cash_cents__gte=0), name="petty_cash_count_not_negative"
            ),
        ]

    def __str__(self) -> str:
        return f"petty cash count #{self.pk}"


# --- Reserve study import ------------------------------------------------------------------------


class ReserveStudyImport(AppendOnlyModel):
    """A reserve study's component list as uploaded (the parsed rows, never
    the file): previewed as a difference against the plan, then applied or
    discarded by a board member (``ReserveStudyImportDecision``)."""

    study_name = models.CharField(max_length=160)
    rows = models.JSONField(default=list)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-uploaded_at", "-id"]

    def __str__(self) -> str:
        return f"reserve study import #{self.pk}"


class ReserveStudyImportDecision(AppendOnlyModel):
    APPLIED, DISCARDED = "applied", "discarded"
    OUTCOMES = [(APPLIED, "Applied"), (DISCARDED, "Discarded")]

    study = models.OneToOneField(
        ReserveStudyImport, on_delete=models.PROTECT, related_name="decision"
    )
    outcome = models.CharField(max_length=10, choices=OUTCOMES)
    added = models.PositiveIntegerField(default=0)
    changed = models.PositiveIntegerField(default=0)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"reserve study decision #{self.pk}"
