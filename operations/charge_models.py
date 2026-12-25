"""Costs a send authorized, and vendors' bank charges settled against their open
invoices (D-SEND-AUTHORIZES, D-USE-CHARGES). Imported by ``operations/models.py``."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel

__all__ = ["SpendAuthorization", "VendorCharge", "VendorChargeBill"]


class SpendAuthorization(AppendOnlyModel):
    """Who authorized an invoice's cost before the invoice was entered, so nobody
    approves it a second time: the person who saw the estimate and took the step
    (sent the mailing, accepted a charge), or the board's standing approval."""

    conflict_user_fields = ("person",)

    invoice = models.OneToOneField(
        "operations.Invoice", on_delete=models.PROTECT, related_name="authorization"
    )
    person = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    standing = models.ForeignKey(
        "operations.StandingApproval",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="authorized",
    )
    # The amount the person was shown, or the approval allowed for.
    estimated_cents = models.PositiveBigIntegerField()
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(person__isnull=False, standing__isnull=True)
                | models.Q(person__isnull=True, standing__isnull=False),
                name="spend_authorized_by_one",
            )
        ]

    def __str__(self) -> str:
        return f"Authorization of invoice #{self.invoice_id}"


class VendorCharge(AppendOnlyModel):
    """One bank charge that settled a vendor's open invoices for another amount than
    they came to: within the board's tolerance (``approval``), or a board member
    accepted the difference (``accepted_by``). Undone with its settlement."""

    settlement = models.OneToOneField(
        "ledger.BankSettlement", on_delete=models.PROTECT, related_name="vendor_charge"
    )
    approval = models.ForeignKey(
        "operations.StandingApproval",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="charges",
    )
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    expected_cents = models.PositiveBigIntegerField()
    charged_cents = models.PositiveBigIntegerField()
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(approval__isnull=False, accepted_by__isnull=True)
                | models.Q(approval__isnull=True, accepted_by__isnull=False),
                name="vendor_charge_one_basis",
            )
        ]

    def __str__(self) -> str:
        return f"Vendor charge #{self.pk}"

    @property
    def difference_cents(self) -> int:
        return self.charged_cents - self.expected_cents


class VendorChargeBill(AppendOnlyModel):
    """One invoice a charge covered: what it was entered at, its share of the charge,
    and how the difference is in the books. More: ``difference``, one invoice for each
    expense line. Less: the largest invoices of the line were voided and entered again
    for less (``replacement``)."""

    charge = models.ForeignKey(VendorCharge, on_delete=models.PROTECT, related_name="bills")
    invoice = models.ForeignKey(
        "operations.Invoice", on_delete=models.PROTECT, related_name="charge_bills"
    )
    estimated_cents = models.PositiveBigIntegerField()
    charged_cents = models.PositiveBigIntegerField()
    difference = models.ForeignKey(
        "operations.Invoice", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    replacement = models.ForeignKey(
        "operations.Invoice",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="replaces_bills",
    )

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["charge", "invoice"], name="vendor_charge_bill_once")
        ]

    def __str__(self) -> str:
        return f"Invoice #{self.invoice_id} of vendor charge #{self.charge_id}"
