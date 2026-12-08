"""Capital contribution on a sale (0.55.0, owner-approved): what the buyer of a
home pays the association when the sale is recorded, under the Declaration
(``resale.capital_contribution_*`` rules, with their citation).

Imported by ledger/models.py so Django registers the models with the ledger
app. Every row is append-only (model, trigger, runtime role): the
contribution as recorded with the transfer, the board's decision on an
exemption, and the ledger entries it posted.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel


class ContributionMethod(models.TextChoices):
    CHARGE = "charge", "Charged to the buyer's account"
    CLOSING = "closing", "Collected at closing by the title company"
    EXEMPT = "exempt", "Exemption requested"


class CapitalContribution(ScopedAppendOnlyModel):
    """One sale's capital contribution, fixed when the transfer is recorded:
    the buyers' new ownership account, the amount and fund from the governing
    rule (and its citation), and how it is settled. An exemption waits for a
    second board member (``CapitalContributionDecision``)."""

    scope_lot_path = "lot"
    conflict_noun = "capital contribution"  # own matters (D65)

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    # The buyers' account (the one charged) and the sellers' (None for a
    # home with no owner before); both are parties to the matter.
    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    seller_account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    transfer_date = models.DateField()
    amount_cents = models.BigIntegerField()
    fund = models.CharField(max_length=10)  # "reserve" or "operating"
    basis = models.CharField(max_length=120)  # "2 months of the $150.00 assessment"
    citation = models.CharField(max_length=200, blank=True)
    method = models.CharField(max_length=8, choices=ContributionMethod.choices)
    # Collected at closing: the title company's check number or reference
    # (never a bank account number).
    check_reference = models.CharField(max_length=40, blank=True)
    exemption = models.CharField(max_length=10, blank=True)  # a rule choice key
    exemption_reason = models.CharField(max_length=300, blank=True)
    # Empty when the system recorded the sale (0.85.0: demo seeding), as on
    # its ledger lines and its audit row; never for an exemption, which the
    # service refuses from the system (it needs a second board member).
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="capital_contribution_positive"
            ),
            models.UniqueConstraint(fields=["account"], name="capital_contribution_once"),
        ]

    def __str__(self) -> str:
        return f"Capital contribution #{self.pk}"


class CapitalContributionDecision(AppendOnlyModel):
    """A board member's decision on an exemption: approved (nothing is
    charged) or declined (the contribution is charged to the buyers'
    account then). One per contribution."""

    contribution = models.OneToOneField(
        CapitalContribution, on_delete=models.PROTECT, related_name="decision"
    )
    approve = models.BooleanField()
    note = models.CharField(max_length=300, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"capital contribution decision #{self.pk}"


class CapitalContributionEntry(ScopedAppendOnlyModel):
    """A ledger entry the contribution posted: the charge, and for one
    collected at closing the title company's payment."""

    scope_lot_path = "contribution__lot"

    contribution = models.ForeignKey(
        CapitalContribution, on_delete=models.PROTECT, related_name="entries"
    )
    entry = models.OneToOneField("ledger.LedgerEntry", on_delete=models.PROTECT, related_name="+")
    role = models.CharField(max_length=8)  # "charge" or "payment"

    def __str__(self) -> str:
        return f"capital contribution entry #{self.pk}"


__all__ = [
    "CapitalContribution",
    "CapitalContributionDecision",
    "CapitalContributionEntry",
    "ContributionMethod",
]
