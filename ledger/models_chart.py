"""The chart of accounts (0.54.0): one row per account, the one place its
number, name, type, fund and parent are kept.

Imported by ledger/models.py so Django registers it with the ledger app. A
row is configuration with history (``HistoricalRecords``), not a money
record: its identity is the row, so renaming or renumbering it moves every
posting with it (``ledger.chart``). Never deleted; an account no longer used
is retired (hidden from new choices).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone
from simple_history.models import HistoricalRecords

from ledger.books.models import Fund


class AccountKind(models.TextChoices):
    ASSET = "asset", "Asset"
    LIABILITY = "liability", "Liability"
    EQUITY = "equity", "Fund balance"
    INCOME = "income", "Income"
    EXPENSE = "expense", "Expense"


class ChartAccount(models.Model):
    """An account of the chart. ``number`` is unique (a database
    constraint); it is empty only for an account found in the books without
    a number of its own, or whose number another account already had when
    the chart was built (``found_as`` keeps the label it was found with,
    so its postings still find it until the board gives it a number)."""

    # NULL, not "", for "no number yet": the unique constraint skips NULLs.
    number = models.CharField(max_length=20, null=True, blank=True)  # noqa: DJ001
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=10, choices=AccountKind.choices)
    # Blank: any fund (the bank account's or the posting's own).
    fund = models.CharField(max_length=10, choices=Fund.choices, blank=True)
    parent = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="children"
    )
    active = models.BooleanField(default=True)
    found_as = models.CharField(max_length=160, blank=True)
    # The books' own accounts (accounts payable, interfund...): their number
    # and name are read by the statements and cannot change.
    fixed = models.BooleanField(default=False)
    # Merged into another account by the board (or matched to one by name when
    # the chart was built): retired, and every label it had now finds the
    # account it was merged into, so its earlier records follow (D-CHARTMERGE).
    merged_into = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="merged"
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    class Meta:
        ordering = ["number", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["number"],
                condition=models.Q(number__isnull=False),
                name="chart_account_number_unique",
            ),
            models.CheckConstraint(
                condition=~models.Q(number=""), name="chart_account_number_not_blank"
            ),
        ]

    def __str__(self) -> str:
        return self.label

    @property
    def label(self) -> str:
        """The account as the books write it: "5300 Administration"."""
        if self.number:
            return f"{self.number} {self.name}"
        return self.found_as or self.name

    def delete(self, *args, **kwargs):
        raise PermissionError("Accounts are kept; retire one instead.")
