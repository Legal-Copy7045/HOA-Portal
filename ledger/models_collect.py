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


class CheckFee(ScopedAppendOnlyModel):
    """The convenience fee charged for one payment by check (D-FEES, owner
    2026-12-17; rule ``payments.check_fee_cents`` with its board resolution):
    the payment and the fee entry, so the books find the fee (its own income
    account) and a returned check takes it back."""

    scope_lot_path = "payment__lot"
    conflict_noun = "account"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Owners see the fee on their account, not this record.
        return queryset.none()

    payment = models.OneToOneField(
        "ledger.LedgerEntry", on_delete=models.PROTECT, related_name="check_fee"
    )
    fee = models.OneToOneField("ledger.LedgerEntry", on_delete=models.PROTECT, related_name="+")
    citation = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Check fee #{self.pk}"


class CollectionMailingCost(ScopedAppendOnlyModel):
    """The cost of mailing one collection-case letter, charged to the
    owner's account (D155): only when the board's rule
    ``collections.mailing_costs_chargeable`` says yes with its citation; once
    per letter. ``how`` is "service" (sent through the print-and-mail
    service, the price rules' cost) or "by_hand" (mailed by the board, the
    postage a person entered)."""

    scope_lot_path = "letter__case__lot"
    conflict_noun = "account"

    SERVICE, BY_HAND = "service", "by_hand"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Owners see the charge on their account, not this record.
        return queryset.none()

    letter = models.OneToOneField(
        "ledger.CollectionLetter", on_delete=models.PROTECT, related_name="+"
    )
    entry = models.OneToOneField("ledger.LedgerEntry", on_delete=models.PROTECT, related_name="+")
    mailing_id = models.PositiveBigIntegerField(null=True, blank=True)
    amount_cents = models.PositiveIntegerField()
    citation = models.CharField(max_length=200)
    how = models.CharField(max_length=10)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Collection mailing cost #{self.pk}"
