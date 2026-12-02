"""Go-live records (owner's go-live plan, 2026-12-01; D169).

Three append-only records, each the board's own (owners never see them):

- ``CarriedCollectionStage``: where an account stood in collections with the
  previous management company when the books started (none, reminder sent,
  first, second or final notice, with the attorney), the date of the last
  notice and the citation to the old company's records. The newest record of
  an account is in force; a correction is a new record naming the one it
  replaces, with a reason (ledger/carried_stage.py).
- ``OpeningStatementSend``: the opening statement sent for one account (by
  email, on paper, or both), once; a re-send for one account is its own
  explicit record (ledger/opening_statements.py).
- ``OpeningStatementEmailFailure``: emails of one such send that the mail
  server refused after the commit (a count, never addresses), so the board
  sees the home was not reached and sends it again (BUG-004).
- ``DoublePaymentCheck``: a board member looked at a possible double payment
  of one account in one month and marked it checked (ledger/double_payments.py).

Counts and ids only: no addresses, names or amounts typed by people.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import ScopedAppendOnlyModel

__all__ = [
    "CarriedCollectionStage",
    "CarriedStage",
    "DoublePaymentCheck",
    "OpeningStatementEmailFailure",
    "OpeningStatementSend",
]


class CarriedStage(models.TextChoices):
    NONE = "none", "None"
    REMINDER = "reminder", "Reminder sent"
    FIRST = "first", "First notice sent"
    SECOND = "second", "Second notice sent"
    FINAL = "final", "Final notice sent"
    ATTORNEY = "attorney", "Lien or attorney"


class CarriedCollectionStage(ScopedAppendOnlyModel):
    scope_lot_path = "lot"
    conflict_noun = "account"  # own matters (D65)

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()  # the board's record; owners never see it

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    # The ownership account it is about (today's owners' account when recorded).
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    stage = models.CharField(max_length=8, choices=CarriedStage.choices)
    last_notice_on = models.DateField(null=True, blank=True)
    # The day the stage describes (the books' start, else the day recorded):
    # it carries over while a charge posted on or before it is still open.
    as_of = models.DateField()
    citation = models.CharField(max_length=200)
    source = models.CharField(
        max_length=8, choices=[("import", "Register import"), ("page", "Collections page")]
    )
    replaces = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="replaced_by"
    )
    reason = models.CharField(max_length=300, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-recorded_at", "-id"]
        indexes = [models.Index(fields=["lot", "recorded_at"])]

    def __str__(self) -> str:
        return f"carried collection stage #{self.pk}"


class OpeningStatementSend(ScopedAppendOnlyModel):
    scope_lot_path = "account__lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()

    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    day_zero = models.DateField()
    emailed = models.PositiveIntegerField(default=0)  # how many addresses, never which
    paper_letters = models.PositiveIntegerField(default=0)
    mailing = models.ForeignKey(
        "comms.Mailing", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resend = models.BooleanField(default=False)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-sent_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["account"],
                condition=models.Q(resend=False),
                name="opening_statement_once_per_account",
            )
        ]

    def __str__(self) -> str:
        return f"opening statement #{self.pk}"


class OpeningStatementEmailFailure(ScopedAppendOnlyModel):
    """Emails of one opening statement send that failed (append-only: the
    send record keeps what was attempted, this one what did not arrive)."""

    scope_lot_path = "send__account__lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()

    send = models.ForeignKey(
        OpeningStatementSend, on_delete=models.PROTECT, related_name="email_failures"
    )
    failed = models.PositiveIntegerField()  # how many addresses, never which
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-recorded_at", "-id"]

    def __str__(self) -> str:
        return f"opening statement email failure #{self.pk}"


class DoublePaymentCheck(ScopedAppendOnlyModel):
    scope_lot_path = "account__lot"
    conflict_noun = "account"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()

    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    month = models.CharField(max_length=7)  # YYYY-MM
    note = models.CharField(max_length=300, blank=True)
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["account", "month"], name="double_payment_checked_once")
        ]

    def __str__(self) -> str:
        return f"double payment check {self.month}"
