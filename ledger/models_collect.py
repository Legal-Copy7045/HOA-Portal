"""Records of the collection tools of 0.55.0 (ledger/returned_checks.py).

A returned (bounced) paper check is one append-only ``ReturnedCheck`` row:
the payment the bank returned, the reversal that took it off the account and,
when the board's rule sets one, the returned-check fee charged with its
citation. Board and manager records: owners see only the ledger entries.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import ScopedAppendOnlyModel


class ReturnedCheck(ScopedAppendOnlyModel):
    scope_lot_path = "payment__lot"
    conflict_noun = "account"  # own matters (D65)

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Owners see the reversal and the fee on their account, not this record.
        return queryset.none()

    payment = models.OneToOneField(
        "ledger.LedgerEntry", on_delete=models.PROTECT, related_name="returned_check"
    )
    reversal = models.OneToOneField(
        "ledger.LedgerEntry", on_delete=models.PROTECT, related_name="+"
    )
    fee = models.OneToOneField(
        "ledger.LedgerEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The rule's citation when the fee was charged ("" without a fee).
    fee_citation = models.CharField(max_length=200, blank=True)
    # How many addresses the owners' notice went to (never the addresses).
    emailed = models.PositiveSmallIntegerField(default=0)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Returned check #{self.pk}"
