"""Adjusting journal entries in the books and charge-backs to an owner's
account (0.54.0). All append-only: a proposal, its lines and its decision
are never edited or deleted; a correction is a new reversing proposal.

Imported by ``ledger/models.py`` so Django registers them with the ledger
app. Services: ``ledger/books/adjustments.py`` (journal entries) and
``ledger/chargebacks.py`` (charge-backs).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from ledger.books.models import Fund

__all__ = [
    "ChargeBack",
    "ChargeBackDecision",
    "CitationKind",
    "JournalBasis",
    "JournalDecision",
    "JournalEntry",
    "JournalLine",
    "Outcome",
]


class Outcome(models.TextChoices):
    APPROVED = "approved", "Approved"
    REFUSED = "refused", "Refused"
    WITHDRAWN = "withdrawn", "Withdrawn"


class JournalBasis(models.TextChoices):
    BOTH = "both", "Both bases"
    ACCRUAL = "accrual", "Accrual basis only"


class JournalEntry(AppendOnlyModel):
    """An adjusting journal entry: a proposal (date, reason, its balanced
    lines) until a different board member approves it (``JournalDecision``).
    The person who entered it never approves it (``conflict_user_fields``,
    core.conflicts); the manager prepares, never decides. A reversal is a
    new entry with ``reverses`` set and every line's sides swapped."""

    conflict_user_fields = ("entered_by",)
    conflict_noun = "journal entry"

    entry_on = models.DateField()
    reason = models.TextField()
    basis = models.CharField(max_length=8, choices=JournalBasis.choices, default=JournalBasis.BOTH)
    total_cents = models.BigIntegerField()
    reverses = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversals"
    )
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    entered_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-entry_on", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(total_cents__gt=0), name="journal_entry_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"journal entry J{self.pk}"

    @property
    def number(self) -> str:
        return f"J{self.pk}"


class JournalLine(AppendOnlyModel):
    entry = models.ForeignKey(JournalEntry, on_delete=models.PROTECT, related_name="lines")
    position = models.PositiveSmallIntegerField()
    account = models.CharField(max_length=160)
    # asset, liability, equity, income, expense: from the account list when entered.
    account_kind = models.CharField(max_length=10, blank=True)
    fund = models.CharField(max_length=10, choices=Fund.choices)
    debit_cents = models.BigIntegerField(default=0)
    credit_cents = models.BigIntegerField(default=0)
    memo = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["entry_id", "position"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(debit_cents__gt=0, credit_cents=0)
                    | models.Q(debit_cents=0, credit_cents__gt=0)
                ),
                name="journal_line_one_side",
            ),
            models.UniqueConstraint(fields=["entry", "position"], name="journal_line_position"),
        ]

    def __str__(self) -> str:
        return f"journal line #{self.pk}"


class JournalDecision(AppendOnlyModel):
    """Approved by a different board member (or alone in initial setup
    mode), refused with a reason, or withdrawn by the person who entered it.
    An approved entry is in the books from ``posted_on`` (its date; refused
    in a closed month by the database too)."""

    entry = models.OneToOneField(JournalEntry, on_delete=models.PROTECT, related_name="decision")
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    note = models.CharField(max_length=500, blank=True)
    posted_on = models.DateField(null=True, blank=True)
    alone = models.BooleanField(default=False)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(outcome="approved", posted_on__isnull=False)
                    | (~models.Q(outcome="approved") & models.Q(posted_on__isnull=True))
                ),
                name="journal_decision_posted_when_approved",
            ),
        ]

    def __str__(self) -> str:
        return f"journal decision #{self.pk}"


class CitationKind(models.TextChoices):
    DECLARATION = "declaration", "Declaration"
    BYLAWS = "bylaws", "Bylaws"
    POLICY = "policy", "Board policy or resolution"


class ChargeBack(ScopedAppendOnlyModel):
    """A board member proposes charging an association cost to one home's
    account (damage repair, a returned-check fee, a legal cost...) under the
    governing rule cited. A different board member approves (alone in
    initial setup mode); never on a board member's own home (core.conflicts:
    the lot, the ownership account and the proposer). On approval an
    other-charge ledger entry posts (``ChargeBackDecision.entry``) and the
    owners are emailed."""

    scope_lot_path = "lot"
    conflict_user_fields = ("proposed_by",)
    conflict_noun = "account"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Owners see a charge-back once it is on their account (never a
        # proposal): the home's current account for the homes whose account
        # they may see today, and a former owner's own past accounts. A buyer
        # never sees the seller's.
        from community.models import Account

        today = timezone.localdate()
        current = (
            Account.objects.unscoped("charge-backs: the viewer's accounts")
            .filter(lot_id__in=roles.account_lot_ids, opened_on__lte=today)
            .filter(models.Q(closed_on__isnull=True) | models.Q(closed_on__gt=today))
            .values("pk")
        )
        return queryset.filter(
            models.Q(account_id__in=current) | models.Q(account_id__in=roles.former_account_ids),
            decision__outcome=Outcome.APPROVED,
        )

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    amount_cents = models.BigIntegerField()
    description = models.CharField(max_length=160)
    citation_kind = models.CharField(max_length=12, choices=CitationKind.choices)
    citation = models.CharField(max_length=160)
    charge_on = models.DateField()
    invoice = models.ForeignKey(
        "operations.Invoice", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)
    # The form it came from: the same form sent twice is one press, two forms are two
    # costs, however alike (#619).
    form_key = models.CharField(max_length=32, blank=True, default="")

    class Meta:
        ordering = ["-proposed_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="chargeback_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"charge-back #{self.pk}"

    @property
    def citation_text(self) -> str:
        return f"{self.get_citation_kind_display()} {self.citation}".strip()


class ChargeBackDecision(AppendOnlyModel):
    chargeback = models.OneToOneField(ChargeBack, on_delete=models.PROTECT, related_name="decision")
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    note = models.CharField(max_length=500, blank=True)
    alone = models.BooleanField(default=False)
    entry = models.OneToOneField(
        "ledger.LedgerEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(outcome="approved", entry__isnull=False)
                    | (~models.Q(outcome="approved") & models.Q(entry__isnull=True))
                ),
                name="chargeback_decision_entry_when_approved",
            ),
        ]

    def __str__(self) -> str:
        return f"charge-back decision #{self.pk}"
