"""Invoices drafted from the outside services' own bills (D-SERVICE-INVOICES)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class ServiceInvoiceRule(models.Model):
    """The board's choice for one outside service: draft an invoice from each
    month's real bill, for this vendor and on this expense line."""

    service = models.CharField(max_length=20, unique=True)
    active = models.BooleanField(default=True)
    vendor = models.ForeignKey("operations.Vendor", on_delete=models.PROTECT, related_name="+")
    category = models.ForeignKey(
        "operations.ExpenseCategory", on_delete=models.PROTECT, related_name="+"
    )
    # Bills of earlier months are left alone.
    first_month = models.DateField()
    # Kept as the person who entered each invoice, so they never approve it.
    set_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    set_at = models.DateTimeField(default=timezone.now)
    # Why the last bill could not be entered (the portal's own words), or "".
    trouble = models.CharField(max_length=300, blank=True)

    def __str__(self) -> str:
        return f"{self.service} invoices"


class ServiceInvoiceState(models.TextChoices):
    ENTERED = "entered", "Entered for approval"
    HELD = "held", "Looks already entered"
    SAME = "same", "Already entered by hand"
    NOTHING = "nothing", "Nothing left to pay"


class ServiceInvoice(models.Model):
    """What became of one service's bill for one month: one row, so a month
    is never entered twice, also after its invoice is rejected or voided."""

    service = models.CharField(max_length=20)
    month = models.DateField()  # the 1st of the month
    amount_cents = models.PositiveBigIntegerField()
    state = models.CharField(max_length=8, choices=ServiceInvoiceState.choices)
    invoice = models.OneToOneField(
        "operations.Invoice",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="service_bill",
    )
    created_at = models.DateTimeField(default=timezone.now)
    # The vendor it was checked for and what it looked like ("invoice:12",
    # "claim:3"), so a "same bill" answer isn't asked again for another month.
    vendor = models.ForeignKey("operations.Vendor", on_delete=models.PROTECT, related_name="+")
    matched = models.JSONField(default=list, blank=True)
    # Who answered a held bill.
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-month", "service"]
        constraints = [
            models.UniqueConstraint(fields=["service", "month"], name="service_invoice_per_month"),
            models.CheckConstraint(
                condition=models.Q(state="entered", invoice__isnull=False)
                | (~models.Q(state="entered") & models.Q(invoice__isnull=True)),
                name="service_invoice_state_matches",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.service} {self.month:%Y-%m}"

    def delete(self, *args, **kwargs):
        raise PermissionError("What became of a service's bill is kept.")
