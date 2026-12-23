"""Reserve and operating investments (0.54.0, owner-approved): CDs, Treasury
bills and notes, money market and brokerage holdings, each in one fund.

Imported by ledger/models.py so Django registers the models in the ledger
app. Every row is append-only (model, trigger, runtime role): a holding's
facts never change; what happens to it is a new ``InvestmentEvent``
(purchase, interest, redemption, rollover), a mistake is a reversing event,
and a holding's status is worked out from its events
(``ledger.investments.status``). Only the last four digits of an account are
kept, never a full account number.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel
from ledger.books.models import Fund


class InvestmentKind(models.TextChoices):
    CD = "cd", "Certificate of deposit (CD)"
    TREASURY = "treasury", "Treasury bill or note"
    MONEY_MARKET = "money_market", "Money market"
    BROKERAGE = "brokerage", "Brokerage account"


class InterestPaid(models.TextChoices):
    AT_MATURITY = "maturity", "At maturity"
    MONTHLY = "monthly", "Monthly, to the bank account"
    REINVESTED = "reinvested", "Reinvested in the holding"


class Investment(AppendOnlyModel):
    """One holding as bought: what, where, which fund, how much, at what rate
    and until when. Proposed by one board member; a reserve purchase needs a
    second (``InvestmentDecision``) before anything is posted."""

    kind = models.CharField(max_length=14, choices=InvestmentKind.choices)
    institution = models.CharField(max_length=80)
    # Never a full account number: the last four digits at most.
    last_four = models.CharField(max_length=4, blank=True)
    fund = models.CharField(max_length=10, choices=Fund.choices)
    purchased_on = models.DateField()
    principal_cents = models.BigIntegerField()
    rate_bp = models.PositiveIntegerField()  # basis points: 4.25% = 425
    matures_on = models.DateField(null=True, blank=True)
    interest_paid = models.CharField(max_length=10, choices=InterestPaid.choices)
    # The bank account (in the books) the money comes from.
    connection = models.ForeignKey(
        "ledger.BankConnection", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The bank line showing the money leaving, when already known: linked to
    # the purchase once it is approved.
    transaction = models.ForeignKey(
        "ledger.BankTransaction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # A rollover: the holding this one replaced at its maturity. Not unique
    # (BUG-007, 0.55.0 full check): a reversed rollover's holding is kept
    # (append-only) and the real rollover then makes another.
    rolled_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="rolled_into"
    )
    note = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["matures_on", "purchased_on", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(principal_cents__gt=0), name="investment_principal_positive"
            ),
            models.CheckConstraint(
                condition=models.Q(last_four__regex=r"^[0-9]{0,4}$"),
                name="investment_last_four_digits_only",
            ),
            models.CheckConstraint(
                condition=models.Q(matures_on__isnull=True)
                | models.Q(matures_on__gte=models.F("purchased_on")),
                name="investment_matures_after_purchase",
            ),
        ]

    def __str__(self) -> str:
        return f"investment #{self.pk}"


class InvestmentDecision(AppendOnlyModel):
    """The second board member's decision on a purchase (always two for
    reserve money, D111; in initial setup mode one board member with a fresh
    second factor). An operating purchase below the second-approval amount
    is decided by the one who records it."""

    investment = models.OneToOneField(Investment, on_delete=models.PROTECT, related_name="decision")
    approved = models.BooleanField()
    note = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"investment decision #{self.pk}"


class InvestmentEventKind(models.TextChoices):
    PURCHASE = "purchase", "Purchase"
    INTEREST = "interest", "Interest"
    REDEMPTION = "redemption", "Redemption"
    ROLLOVER = "rollover", "Rolled over"
    ROLLED_IN = "rolled_in", "Rolled in from an earlier holding"


class InvestmentEvent(AppendOnlyModel):
    """Something that happened to a holding, with its money: the change in
    principal, the interest earned and the money into (+) or out of (-) the
    bank account, and principal moved from (+) or to (-) another holding in
    a rollover. Each balances: principal change = interest - cash + moved
    (a database constraint; the journal posts it). A reversal
    (``reverses``) has every amount negated."""

    investment = models.ForeignKey(Investment, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=10, choices=InvestmentEventKind.choices)
    posted_on = models.DateField()
    principal_cents = models.BigIntegerField(default=0)
    interest_cents = models.BigIntegerField(default=0)
    cash_cents = models.BigIntegerField(default=0)
    # Principal moved from (+) or to (-) another holding: a rollover.
    moved_cents = models.BigIntegerField(default=0)
    fund = models.CharField(max_length=10, choices=Fund.choices)
    asset_account = models.CharField(max_length=80)
    income_account = models.CharField(max_length=80, blank=True)
    cash_account = models.CharField(max_length=80, blank=True)
    cash_fund = models.CharField(max_length=10, choices=Fund.choices, blank=True)
    connection = models.ForeignKey(
        "ledger.BankConnection", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by"
    )
    memo = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["posted_on", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    principal_cents=models.F("interest_cents")
                    - models.F("cash_cents")
                    + models.F("moved_cents")
                ),
                name="investment_event_balances",
            ),
        ]

    def __str__(self) -> str:
        return f"investment event #{self.pk}"


class InvestmentBankLink(AppendOnlyModel):
    """The bank line where an event's money moved: it handles that line for
    the books (not coded, not matched) and dates the item's clearing in the
    reconciliation. A reversed event's link stays on record and no longer
    counts, so the line can be linked to the corrected entry: one standing
    link per line, kept by ``investments._link`` under the books' lock."""

    event = models.OneToOneField(
        InvestmentEvent, on_delete=models.PROTECT, related_name="bank_link"
    )
    transaction = models.ForeignKey(
        "ledger.BankTransaction", on_delete=models.PROTECT, related_name="investment_links"
    )
    linked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    linked_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"investment bank link #{self.pk}"
