"""Expense reimbursements and vendor checks (D77).

Imported at the bottom of ``operations/models.py`` so Django registers them
in the ``operations`` app. Append-only throughout (CLAUDE.md rule 5): a
claim is submitted once, each decision, payment, check and check event is
its own row, and the state is derived from them.

Money reaches the books the way every vendor payment does: an approved
claim becomes an ``Invoice`` in the claim's expense category (state
"approved", its approvals copied from the claim's), and paying it records an
``InvoicePayment`` (``ledger.accounting.journal_rows`` books it to that
category). A check printed on the association's stock is a ``VendorCheck``
on that payment; voiding it records a negative ``InvoicePayment``.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel

# --- Expense reimbursements -----------------------------------------------------------


class ReimbursementRequest(ScopedAppendOnlyModel):
    """Several expenses claimed together (D-CLAIM-ITEMS): each item is a claim
    of its own, with its amount, date, expense line and receipt, and the
    request is approved, paid or credited in one step
    (``operations.claim_requests``)."""

    scope_person_path = "claimant"
    conflict_noun = "reimbursement claim"

    claimant = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # Of every item as submitted: the approvals needed are counted on this.
    total_cents = models.BigIntegerField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(total_cents__gt=0), name="reimbursement_request_positive"
            )
        ]

    def __str__(self) -> str:
        return f"reimbursement request #{self.pk}"


class ReimbursementClaim(ScopedAppendOnlyModel):
    """Someone paid an association expense out of pocket and asks to be paid
    back. Scoped to the claimant (a committee member sees only
    their own claims; the board and manager see all)."""

    scope_person_path = "claimant"
    conflict_noun = "reimbursement claim"  # own matters (D65)

    claimant = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    amount_cents = models.BigIntegerField()
    spent_on = models.DateField()
    payee = models.CharField(max_length=120, help_text="The shop or vendor that was paid.")
    category = models.ForeignKey(
        "operations.ExpenseCategory", on_delete=models.PROTECT, related_name="+"
    )
    description = models.TextField()
    # Approvals needed, fixed when submitted (rule reimbursement.second_approval_cents).
    required_approvals = models.PositiveSmallIntegerField(default=1)
    # Startup costs (D-ADVANCES, owner 2026-12-17): paid before the
    # association had its own bank account. Listed together with what each
    # person is still owed; the books treat them like any claim (expense,
    # owed to the member under 2150 until repaid).
    startup = models.BooleanField(default=False)
    # A cost that covers a period (an insurance premium, a year's domain):
    # the first month and how many months, as on an invoice (prepaid, D138).
    covers_from = models.DateField(null=True, blank=True)
    covers_months = models.PositiveSmallIntegerField(null=True, blank=True)
    # Set when it is one item of a request with several (D-CLAIM-ITEMS).
    request = models.ForeignKey(
        ReimbursementRequest,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="items",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="reimbursement_positive"
            )
        ]

    def __str__(self) -> str:
        return f"reimbursement claim #{self.pk}"


class ReimbursementDecisionKind(models.TextChoices):
    APPROVE = "approve", "Approved"
    DECLINE = "decline", "Declined"
    WITHDRAW = "withdraw", "Withdrawn by the claimant"


class ReimbursementDecision(AppendOnlyModel):
    claim = models.ForeignKey(
        ReimbursementClaim, on_delete=models.PROTECT, related_name="decisions"
    )
    decision = models.CharField(max_length=8, choices=ReimbursementDecisionKind.choices)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    amount_cents = models.BigIntegerField()  # what the approver saw
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["claim", "by"], name="reimbursement_decision_once")
        ]

    def __str__(self) -> str:
        return f"reimbursement decision #{self.pk}"


class ReimbursementInvoice(AppendOnlyModel):
    """The invoice an approved claim became (paid like any approved invoice)."""

    claim = models.OneToOneField(
        ReimbursementClaim, on_delete=models.PROTECT, related_name="invoice_link"
    )
    invoice = models.OneToOneField(
        "operations.Invoice", on_delete=models.PROTECT, related_name="reimbursement"
    )
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"reimbursement invoice #{self.pk}"


class RequestPayout(AppendOnlyModel):
    """One check or transfer that paid a request's approved items: the bank
    sees one amount, the books one payment for each item's expense line."""

    request = models.ForeignKey(
        ReimbursementRequest, on_delete=models.PROTECT, related_name="payouts"
    )
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"request payout #{self.pk}"


class RequestPayoutItem(AppendOnlyModel):
    payout = models.ForeignKey(RequestPayout, on_delete=models.PROTECT, related_name="items")
    payment = models.OneToOneField(
        "operations.InvoicePayment", on_delete=models.PROTECT, related_name="request_payout"
    )

    def __str__(self) -> str:
        return f"request payout item #{self.pk}"


class CreditWish(models.TextChoices):
    CREDIT = "credit", "Asked for a credit to the homeowner account"
    PAYOUT = "payout", "Asked to be paid back instead"


class ClaimCreditChoice(ScopedAppendOnlyModel):
    """How the claimant wants an approved claim paid back (D-CLAIM-CREDIT):
    the newest row counts. A credit names the home's account and keeps the
    words the claimant agreed to, because a credit belongs to every owner on
    the account."""

    scope_person_path = "claim__claimant"
    conflict_noun = "reimbursement claim"

    claim = models.ForeignKey(
        ReimbursementClaim, on_delete=models.PROTECT, related_name="credit_choices"
    )
    wish = models.CharField(max_length=6, choices=CreditWish.choices)
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    agreed_words = models.TextField(blank=True)
    # The words named every owner on the account: they agreed to share the credit.
    shared = models.BooleanField(default=False)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(wish="payout", account__isnull=True)
                | (models.Q(wish="credit", account__isnull=False) & ~models.Q(agreed_words="")),
                name="claim_credit_choice_agreed",
            )
        ]

    def __str__(self) -> str:
        return f"claim credit choice #{self.pk}"


class ClaimCredit(AppendOnlyModel):
    """An approved claim put on the claimant's homeowner account: the payment
    on the claim's invoice (no cash) and the credit on the account, recorded
    together."""

    choice = models.OneToOneField(
        ClaimCreditChoice, on_delete=models.PROTECT, related_name="credit"
    )
    payment = models.OneToOneField(
        "operations.InvoicePayment", on_delete=models.PROTECT, related_name="claim_credit"
    )
    entry = models.OneToOneField(
        "ledger.LedgerEntry", on_delete=models.PROTECT, related_name="claim_credit"
    )
    amount_cents = models.BigIntegerField()
    credited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="claim_credit_positive"
            )
        ]

    def __str__(self) -> str:
        return f"claim credit #{self.pk}"


class ClaimCreditUndo(AppendOnlyModel):
    """A claim credit taken back: both sides reversed together, and the claim
    is owed to the member again."""

    credit = models.OneToOneField(ClaimCredit, on_delete=models.PROTECT, related_name="undone")
    payment = models.OneToOneField(
        "operations.InvoicePayment", on_delete=models.PROTECT, related_name="+"
    )
    entry = models.OneToOneField("ledger.LedgerEntry", on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=150)
    undone_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"claim credit undo #{self.pk}"


# --- Vendor checks (D77) ------------------------------------------------------------------


class VendorCheck(AppendOnlyModel):
    """A check printed on the association's pre-printed stock (or written by
    hand) for an invoice: recorded when issued, with the ``InvoicePayment``
    it made. Check numbers are unique across every association check
    (``ledger.check_numbers``). A check for a request with several items is for
    all of them: ``payment`` is the first item's, and its ``RequestPayout``
    lists the others."""

    invoice = models.ForeignKey(
        "operations.Invoice", on_delete=models.PROTECT, related_name="checks"
    )
    payment = models.OneToOneField(
        "operations.InvoicePayment", on_delete=models.PROTECT, related_name="check_record"
    )
    number = models.CharField(max_length=20)
    issued_on = models.DateField()
    amount_cents = models.BigIntegerField()
    payee_name = models.CharField(max_length=120)
    mail_to = models.CharField(max_length=300, blank=True)
    memo = models.CharField(max_length=80, blank=True)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-issued_on", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["number"], name="vendor_check_number_unique"),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="vendor_check_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"check #{self.number}"


class VendorCheckEventKind(models.TextChoices):
    CLEARED = "cleared", "Cleared"
    VOIDED = "voided", "Voided"


class VendorCheckEvent(AppendOnlyModel):
    check_record = models.ForeignKey(VendorCheck, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=8, choices=VendorCheckEventKind.choices)
    on = models.DateField()
    reason = models.CharField(max_length=200, blank=True)
    bank_transaction = models.ForeignKey(
        "ledger.BankTransaction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The negative InvoicePayment a void recorded.
    reversal = models.OneToOneField(
        "operations.InvoicePayment",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            # A check marked cleared by mistake may still be voided (#830): one of each.
            models.UniqueConstraint(
                fields=["check_record", "kind"], name="vendor_check_one_event_each"
            )
        ]

    def __str__(self) -> str:
        return f"vendor check event #{self.pk}"
