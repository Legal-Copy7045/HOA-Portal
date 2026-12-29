"""Bank lines settled against approved bills (D-BILL-SETTLE), imported by ``ledger/models.py``."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel

__all__ = ["BankSettlement", "BankSettlementItem"]


class BankSettlement(AppendOnlyModel):
    """One bank line recorded as the payment of one vendor's approved invoices.
    Undoing is a new row pointing at the one it undoes, with its own items."""

    transaction = models.ForeignKey(
        "ledger.BankTransaction", on_delete=models.PROTECT, related_name="settlements"
    )
    undoes = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="undone_by"
    )
    # Empty when the portal did it by itself.
    settled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    settled_at = models.DateTimeField(default=timezone.now)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-pk"]

    def __str__(self) -> str:
        return f"bank settlement #{self.pk}"


class BankSettlementItem(AppendOnlyModel):
    """One invoice's payment (negative when undone) and its match to the line."""

    settlement = models.ForeignKey(BankSettlement, on_delete=models.PROTECT, related_name="items")
    payment = models.OneToOneField(
        "operations.InvoicePayment", on_delete=models.PROTECT, related_name="settlement_item"
    )
    match = models.OneToOneField(
        "ledger.BankMatch", on_delete=models.PROTECT, related_name="settlement_item"
    )

    class Meta:
        ordering = ["pk"]

    def __str__(self) -> str:
        return f"bank settlement item #{self.pk}"
