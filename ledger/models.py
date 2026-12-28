"""Owner accounts (one per ownership period of a lot), budgets, collections
and resale certificates.

Ledger entries are append-only integer cents (CLAUDE.md rules 5 and 7):
positive amounts are charges (the lot owes more), negative amounts are
payments and credits. The balance is the sum. A prepayment simply leaves the
balance negative, and each monthly assessment draws it down. Mistakes are
corrected with a reversing entry.
"""

from __future__ import annotations

import contextvars

from django.conf import settings
from django.db import models
from django.utils import timezone
from simple_history.models import HistoricalRecords

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from core.scoping import ScopedModel, ScopedQuerySet


class EntryKind(models.TextChoices):
    ASSESSMENT = "assessment", "Monthly assessment"
    LATE_FEE = "late_fee", "Late fee"
    OTHER_CHARGE = "other_charge", "Other charge"
    RESALE_FEE = "resale_fee", "Resale certificate fee"
    PAYMENT = "payment", "Payment received"
    CREDIT = "credit", "Credit / adjustment"
    REVERSAL = "reversal", "Reversal"
    # Part of an online payment the board refunded at Stripe, recorded on the
    # account (positive: the owner has that money back). D33-acctfix-5.
    REFUND = "refund", "Payment refunded"
    # Finance options (D80, D82): simple interest on overdue assessments,
    # posted monthly by ledger/interest.py; collection costs and attorney
    # fees the Declaration lets the association charge (ledger/legal.py).
    # The journal maps both to their own income accounts on the operating
    # fund (OWNER_FINANCE_GL); both are member (exempt-function) income.
    INTEREST = "interest", "Interest on overdue balance"
    LEGAL_COST = "legal_cost", "Collection costs and attorney fees"
    # A special assessment installment (D75, ledger/special_assessments.py).
    # The journal credits special assessment income in the levy's fund
    # (SpecialAssessment.fund, operating or reserve).
    SPECIAL_ASSESSMENT = "special_assess", "Special assessment"
    # The buyer's capital contribution on a sale (0.55.0,
    # ledger/capital_contribution.py): income of the fund the governing rule
    # names (CapitalContribution.fund), owed in operating receivables.
    CAPITAL_CONTRIBUTION = "capital_contrib", "Capital contribution"
    # Bad-debt write-offs (0.55.0, ledger/writeoffs.py): a board-approved
    # write-off closes what is open on one charge (negative, applied to that
    # charge; the charge itself stays, it is never reversed). Money received
    # later reinstates that much (positive) and pays it at once (recovery).
    WRITE_OFF = "write_off", "Written off"
    WRITE_OFF_RECOVERY = "wo_recovery", "Written-off charges recovered"


CHARGE_KINDS = {
    EntryKind.ASSESSMENT,
    EntryKind.LATE_FEE,
    EntryKind.OTHER_CHARGE,
    EntryKind.RESALE_FEE,
    EntryKind.REFUND,
    EntryKind.INTEREST,  # D80
    EntryKind.LEGAL_COST,  # D82
    EntryKind.SPECIAL_ASSESSMENT,  # D75
    EntryKind.CAPITAL_CONTRIBUTION,  # 0.55.0
    EntryKind.WRITE_OFF_RECOVERY,  # 0.55.0: reinstated, paid at once
}


class LedgerEntry(ScopedAppendOnlyModel):
    scope_lot_path = "lot"
    conflict_noun = "account"  # own matters (D65)

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    # The ownership account this entry belongs to (D33-acctfix-1): set when
    # the entry is first saved, from its posting date (ledger/accounts.py).
    # Money is applied only within one account; a sale starts a new one.
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    posted_on = models.DateField()
    kind = models.CharField(max_length=16, choices=EntryKind.choices)
    amount_cents = models.BigIntegerField()
    description = models.CharField(max_length=200)
    reference = models.CharField(max_length=40, blank=True)
    period = models.CharField(max_length=7, blank=True, help_text="YYYY-MM for assessments")
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by"
    )
    # Set on the copy of an entry moved to the ownership account it belongs
    # to after the account periods changed (a sale recorded with an earlier
    # date, D34-fixmoney-1): the original is reversed on its old account and
    # this copy, same date, kind and amount, is posted on the right one.
    moved_from = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="moved_to"
    )
    # A month's charge posted again after it was reversed (#708): how many came before it,
    # so the database still refuses the same one twice.
    again = models.PositiveSmallIntegerField(default=0)
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["posted_on", "id"]
        indexes = [
            models.Index(fields=["lot", "posted_on"]),
            models.Index(fields=["account", "posted_on"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["lot", "period", "again"],
                condition=models.Q(kind="assessment", moved_from__isnull=True),
                name="one_assessment_per_lot_per_month",
            ),
            models.UniqueConstraint(
                fields=["lot", "period"],
                condition=models.Q(kind="late_fee", moved_from__isnull=True) & ~models.Q(period=""),
                name="one_late_fee_per_lot_per_month",
            ),
            models.CheckConstraint(
                condition=~models.Q(amount_cents=0), name="ledger_entry_nonzero"
            ),
            # Interest on overdue balances (D80): one posting per ownership
            # account and month, whatever runs the task or presses the button.
            models.UniqueConstraint(
                fields=["account", "period"],
                condition=models.Q(kind="interest", moved_from__isnull=True) & ~models.Q(period=""),
                name="one_interest_per_account_per_month",
            ),
        ]

    def __str__(self) -> str:
        return f"entry #{self.pk}"

    def save(self, *args, **kwargs) -> None:
        if (
            self._state.adding
            and self.account_id is None
            and not kwargs.get("raw")
            # A move to "no owner on record" (D-OWN-ERA) stays there, even
            # when its closed month dates the copy today (0.117 review BUG-001).
            and not getattr(self, "_no_account", False)
        ):
            from ledger.accounts import for_new_entry

            self.account_id = for_new_entry(self)
        super().save(*args, **kwargs)


class EntryMoveNotice(ScopedModel):
    """A board to-do after entries were moved to another ownership account
    (fixres BUG-003): which entries, from and to which accounts. The board
    checks the list (a seller's settlement check may have moved with the
    buyer's dues) and marks it checked; never deleted."""

    scope_lot_path = "lot"
    objects = ScopedQuerySet.as_manager()

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    copy_ids = models.JSONField(default=list)
    from_accounts = models.CharField(max_length=200, blank=True)
    to_accounts = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    checked_at = models.DateTimeField(null=True, blank=True)
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Entries moved on lot {self.lot_id}"

    @property
    def count(self) -> int:
        return len(self.copy_ids)

    def delete(self, *args, **kwargs):
        raise PermissionError("Move notices are checked, not deleted.")


# --- Budgets ---------------------------------------------------------------------------


# Set only by ledger.budget_versions.restate (D115).
BUDGET_RESTATING: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "budget_restating", default=False
)


class BudgetStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    ADOPTED = "adopted", "Adopted"


class Budget(models.Model):
    fiscal_year = models.PositiveSmallIntegerField(unique=True)
    status = models.CharField(
        max_length=8, choices=BudgetStatus.choices, default=BudgetStatus.DRAFT
    )
    adopted_on = models.DateField(null=True, blank=True)
    adopted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    notes = models.TextField(blank=True)
    # Owner notices (Milestone 4): the proposed budget before the meeting, and
    # the adopted budget with the new dues afterwards.
    proposed_notice_sent_at = models.DateTimeField(null=True, blank=True)
    adopted_notice_sent_at = models.DateTimeField(null=True, blank=True)
    # Owner 2026-12-12: when a draft needs less than today's monthly amount,
    # the board chooses; ticked by default, today's amount is kept and the
    # difference goes into the reserve contribution at adoption
    # (``ledger.budget_prep.assessment_split``).
    keep_current_assessment = models.BooleanField(default=True)
    # Owner 2026-12-15, "Propose assessment amount": the monthly amount per
    # home a draft is modeled on (blank: today's amount when it covers the
    # costs, else the need); the reserve contribution is the rest. Adopting
    # the draft schedules it (``ledger.dues.schedule_from_budget``).
    proposed_monthly_cents = models.PositiveIntegerField(null=True, blank=True)
    # Owner 2026-12-15: the homes expected to pay the {term}; the assessment
    # income is amount x these homes x months. None: every home.
    paying_homes = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["-fiscal_year"]

    def __str__(self) -> str:
        return f"FY{self.fiscal_year} budget"

    def delete(self, *args, **kwargs):
        raise PermissionError("Budgets are kept.")


class LineKind(models.TextChoices):
    INCOME = "income", "Income"
    EXPENSE = "expense", "Expense"


class IncomeSource(models.TextChoices):
    ASSESSMENTS = "assessments", "Assessments"
    RESALE_FEES = "resale_fees", "Resale certificate fees"
    OTHER = "other", "Other income"
    # D115: a special assessment line raised to balance the operating budget.
    SPECIAL = "special", "Special assessment"
    # Owner 2026-12-12: the capital contribution buyers pay on a sale. Its
    # fund is rule ``resale.capital_contribution_fund``: in the reserve fund
    # (the default) it never lowers the operating {term}.
    CAPITAL = "capital", "Capital contributions"
    # Fees and fines (D-FEES, owner 2026-12-17): each owner fee may have its
    # own budget line, read from its own income account; without one, the
    # fee stays part of "Other income".
    LATE_FEES = "late_fees", "Late fees"
    INTEREST = "interest", "Interest on overdue balances"
    COLLECTION_COSTS = "collection_costs", "Collection costs recovered"
    RETURNED_CHECKS = "returned_checks", "Returned check fees"
    CARD_SURCHARGE = "card_surcharge", "Credit card surcharges"
    CHECK_FEES = "check_fees", "Check payment fees"
    # D-PAPERFEE: the paper statement fee owners who ask for a monthly paper
    # statement pay (comms/paper_fee.py).
    PAPER_FEES = "paper_fees", "Paper statement fees"


class LineRole(models.TextChoices):
    """D115: what a line is for in the balanced budget. Ordinary lines are
    operating income or expense; the reserve contribution is the equity
    contribution transferred to the reserve fund (shown apart)."""

    OPERATING = "", "Operating"
    RESERVE_CONTRIBUTION = "reserve", "Reserve contribution (to the reserve fund)"


class BudgetLine(models.Model):
    budget = models.ForeignKey(Budget, on_delete=models.PROTECT, related_name="lines")
    kind = models.CharField(max_length=8, choices=LineKind.choices)
    name = models.CharField(max_length=120)
    category = models.ForeignKey(
        "operations.ExpenseCategory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text="Expense lines: actuals come from invoices.",
    )
    income_source = models.CharField(
        max_length=16,
        choices=IncomeSource.choices,
        blank=True,
        help_text="Income lines: actuals come from the ledger.",
    )
    annual_cents = models.BigIntegerField()
    # D115: the twelve fiscal months as entered (cents, fiscal month order);
    # empty: an even spread of annual_cents. annual_cents is always their sum.
    month_cents = models.JSONField(default=list, blank=True)
    role = models.CharField(max_length=8, choices=LineRole.choices, default="", blank=True)

    class Meta:
        ordering = ["kind", "name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        # D115: an adopted budget's lines change only by restatement (a new
        # append-only BudgetVersion with its board resolution).
        if not BUDGET_RESTATING.get() and self.budget.status != BudgetStatus.DRAFT:
            raise PermissionError("An adopted budget changes only by restatement.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.budget.status != BudgetStatus.DRAFT:
            raise PermissionError("An adopted budget's lines are kept.")
        return super().delete(*args, **kwargs)

    def monthly_cents(self) -> list[int]:
        """The months as entered, else an even monthly spread; any remainder
        lands in the last month."""
        if len(self.month_cents or []) == 12:
            return [int(c) for c in self.month_cents]
        base = self.annual_cents // 12
        months = [base] * 12
        months[-1] += self.annual_cents - base * 12
        return months


# --- Collections (tracking only) ------------------------------------------------------


class CollectionCase(ScopedModel):
    scope_lot_path = "lot"
    conflict_noun = "collection case"  # own matters (D65)
    objects = ScopedQuerySet.as_manager()

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    # Whose arrears it is about (``ledger.accounts.case_account_id``).
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    state = models.CharField(max_length=24, default="open")
    state_changed_at = models.DateTimeField(default=timezone.now)
    # None: the portal, under the board's standing approval (D-COLLECT-AUTO).
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    opened_at = models.DateTimeField(default=timezone.now)
    notes = models.TextField(blank=True)
    follow_up_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-opened_at"]
        constraints = [
            # One open case per lot, even under concurrent requests (review D10).
            models.UniqueConstraint(
                fields=["lot"],
                condition=~models.Q(state="closed"),
                name="collection_one_open_case_per_lot",
            )
        ]

    def __str__(self) -> str:
        return f"Collection case #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Collection cases are closed, not deleted.")


# --- Resale certificates --------------------------------------------------------------


class ResaleRequest(ScopedModel):
    scope_lot_path = "lot"

    @property
    def conflict_noun(self) -> str:  # own matters (D65)
        return "payoff page" if self.payoff_only else "resale certificate"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        from core.scoping import owner_era_q

        return queryset.filter(owner_era_q(roles))

    objects = ScopedQuerySet.as_manager()

    @property
    def number_label(self) -> str:
        """The certificate request's number: the lot number and its place
        among that home's requests, "117-01" for lot 117's first (owner
        2026-12-14). Requests are never deleted, so the number never moves."""
        label = self.__dict__.get("_number_label")
        if label is None:
            ResaleRequest.fill_numbers([self])
            label = self.__dict__["_number_label"]
        return label

    @classmethod
    def by_number_label(cls, lot_number: int, seq: int):
        """The certificate numbered ``<lot_number>-<seq>`` (:attr:`number_label`),
        or None. The caller reads it within its own access (Verify runs under
        system access, as for an id)."""
        from community.models import Lot

        if seq < 1:
            return None
        lot = Lot.objects.unscoped("resale certificate numbers").filter(number=lot_number).first()
        if lot is None:
            return None
        ids = list(
            cls.objects.unscoped("resale certificate numbers")
            .filter(lot=lot)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if seq > len(ids):
            return None
        return cls.objects.unscoped("resale certificate numbers").filter(pk=ids[seq - 1]).first()

    @classmethod
    def fill_numbers(cls, rows) -> None:
        """Work out :attr:`number_label` for ``rows`` in one query."""
        from community.models import Lot

        rows = [r for r in rows if r.pk is not None]
        lot_ids = {r.lot_id for r in rows}
        if not lot_ids:
            return
        by_lot: dict[int, list[int]] = {}
        for pk, lot_id in (
            cls.objects.unscoped("resale certificate numbers")
            .filter(lot_id__in=lot_ids)
            .order_by("pk")
            .values_list("pk", "lot_id")
        ):
            by_lot.setdefault(lot_id, []).append(pk)
        numbers = dict(
            Lot.objects.unscoped("resale certificate numbers")
            .filter(pk__in=lot_ids)
            .values_list("pk", "number")
        )
        for r in rows:
            order = by_lot.get(r.lot_id, [])
            seq = order.index(r.pk) + 1 if r.pk in order else 1
            r.__dict__["_number_label"] = f"{numbers.get(r.lot_id, 0)}-{seq:02d}"

    # What was asked for (D-PAYOFF, owner 2026-12-25): the certificate, which goes
    # out with its payoff page, or the payoff page by itself.
    SALE, PAYOFF_SALE, PAYOFF = "sale", "payoff_sale", "payoff"
    PURPOSES = (
        (SALE, "Resale certificate with its payoff page (a sale)"),
        (PAYOFF_SALE, "Updated payoff page only (a sale whose certificate was issued)"),
        (PAYOFF, "Payoff page only (a refinance, or to see what the home owes)"),
    )

    @property
    def payoff_only(self) -> bool:
        return self.purpose != self.SALE

    @property
    def for_sale(self) -> bool:
        return self.purpose != self.PAYOFF

    @property
    def doc_name(self) -> str:
        """What the page, the emails and the lists call it."""
        return "Payoff page" if self.payoff_only else "Resale certificate"

    purpose = models.CharField(max_length=12, choices=PURPOSES, default=SALE)
    # The payment recorded from this request's payoff page (D-PAYOFF); the
    # latest one, when a returned check was replaced.
    closing_payment = models.ForeignKey(
        "ledger.LedgerEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    # The selling owners' ownership account when the request was made (0.89.0
    # review C-1): every figure and Attachment A come from it, never from a
    # buyer's account opened after the transfer.
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requester_name = models.CharField(max_length=120, help_text="Seller, buyer or agent")
    requester_email = models.EmailField(blank=True)
    expected_settlement = models.DateField(null=True, blank=True)
    state = models.CharField(max_length=16, default="submitted")
    state_changed_at = models.DateTimeField(default=timezone.now)
    fee_cents = models.BigIntegerField(null=True, blank=True)
    due_on = models.DateField(null=True, blank=True)
    other_disclosures = models.TextField(
        blank=True, help_text="Board statements required by law not held elsewhere in the portal"
    )
    created_at = models.DateTimeField(default=timezone.now)
    issued_at = models.DateTimeField(null=True, blank=True)
    # Item 11 for this home (0.89.0, 68 Pa.C.S. § 5407(a)(11)): the board's
    # knowledge of violations of governmental requirements or hazardous
    # conditions on the unit and its limited common elements. Blank until
    # the board answers; Issue is refused until then.
    unit_conditions_answer = models.CharField(
        max_length=12,
        blank=True,
        choices=[("none_known", "None known"), ("stated", "Known: stated below")],
    )
    unit_conditions = models.TextField(blank=True)
    # D-NEEDS (owner 2026-12-12): what the board knows on the day, answered on
    # each certificate (prefilled from the last one, ledger.resale.prefill),
    # not standing settings. Blank until answered; Issue is refused until then.
    # Item 3: other fees payable by unit owners ("None" is an answer).
    other_fees = models.TextField(blank=True)
    # Item 5: reserves designated for specified projects, "amount | project" a line.
    reserve_designations = models.TextField(blank=True)
    # Item 8: judgments against the association and pending suits.
    judgments = models.TextField(blank=True)
    # Item 11 for the rest of the community: governmental requirements and
    # hazardous conditions (68 Pa.C.S. § 5402(a)(27)).
    area_gov_answer = models.CharField(
        max_length=12,
        blank=True,
        choices=[("none_known", "None known"), ("stated", "Known: stated below")],
    )
    area_gov = models.TextField(blank=True)
    hazardous_answer = models.CharField(
        max_length=12,
        blank=True,
        choices=[("none_known", "None known"), ("stated", "Known: stated below")],
    )
    hazardous = models.TextField(blank=True)
    # Item 14: an agreement to terminate submitted to the owners and outstanding.
    termination_answer = models.CharField(
        max_length=12,
        blank=True,
        choices=[
            ("none", "None submitted and outstanding"),
            ("outstanding", "One was submitted and remains outstanding"),
        ],
    )
    termination = models.TextField(blank=True)
    # The issuer is the signatory (D192, owner 2026-12-09): set once, at Issue.
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    issuer_name = models.CharField(max_length=150, blank=True)
    # "Treasurer, <legal name>" (the D142 capacity wording, core.capacity).
    issuer_capacity = models.CharField(max_length=300, blank=True)
    issuer_capacity_kind = models.CharField(max_length=12, blank=True)
    issuer_authority = models.CharField(max_length=300, blank=True)
    # How the issuer's session was confirmed (passkey, authenticator, session).
    issued_method = models.CharField(max_length=16, blank=True)
    issued_sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    sealed = models.BooleanField(default=False)
    seal_certificate_sha256 = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Resale #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Resale requests are canceled, not deleted.")


class ResaleCertificateRevision(ScopedAppendOnlyModel):
    """Each certificate issued for a resale request (D-RESALE-CORRECT, owner
    2026-12-13): number 1 is the first issue, each later number a corrected
    certificate that supersedes the one before. Never changed or removed:
    the superseded certificate's stored file, signer and answers stay. The
    buyer's five days under 68 Pa.C.S. § 5407(d) start again with a
    corrected certificate (owner 2026-12-13)."""

    scope_lot_path = "resale__lot"
    conflict_noun = "resale certificate"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        from core.scoping import owner_era_q

        return queryset.filter(
            owner_era_q(roles, lot_path="resale__lot", created_field="resale__created_at")
        )

    resale = models.ForeignKey(ResaleRequest, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveSmallIntegerField()
    # The stored PDF exactly as issued (documents.Attachment on the request).
    attachment = models.ForeignKey(
        "documents.Attachment", on_delete=models.PROTECT, related_name="+"
    )
    issued_at = models.DateTimeField()
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    issuer_name = models.CharField(max_length=150, blank=True)
    issuer_capacity = models.CharField(max_length=300, blank=True)
    issuer_capacity_kind = models.CharField(max_length=12, blank=True)
    issuer_authority = models.CharField(max_length=300, blank=True)
    issued_method = models.CharField(max_length=16, blank=True)
    sha256 = models.CharField(max_length=64, db_index=True)
    sealed = models.BooleanField(default=False)
    seal_certificate_sha256 = models.CharField(max_length=64, blank=True)
    # The certificate's own answers as printed (ledger.resale.PER_CERT_FIELDS,
    # other disclosures and item 11 for the home).
    answers = models.JSONField(default=dict, blank=True)
    # The payoff page's figures as printed (D-PAYOFF): the total, the buyer's capital
    # contribution inside it and the last day it is good. Empty before it existed.
    payoff_cents = models.BigIntegerField(null=True, blank=True)
    payoff_contribution_cents = models.BigIntegerField(null=True, blank=True)
    good_through = models.DateField(null=True, blank=True)
    # What a correction changed, in the issuer's words ("" for number 1).
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["resale_id", "number"]
        constraints = [
            models.UniqueConstraint(fields=["resale", "number"], name="resale_revision_number_once")
        ]

    def __str__(self) -> str:
        return f"Resale #{self.resale_id} certificate {self.number}"


# --- Letter templates (Milestone 4) ------------------------------------------------------


class LetterKind(models.TextChoices):
    STATEMENT = "statement", "Account statement message"
    FIRST = "first", "First delinquency notice"
    SECOND = "second", "Second delinquency notice"
    FINAL = "final", "Final notice before referral"


class LetterTemplate(models.Model):
    """Board-edited wording for statements and delinquency notices. Plain
    text with {placeholders}; nothing else is interpreted."""

    kind = models.CharField(max_length=10, choices=LetterKind.choices, primary_key=True)
    subject = models.CharField(max_length=200, blank=True)  # the "RE:" line
    body = models.TextField()
    certified = models.BooleanField(default=False)  # "CERTIFIED AND REGULAR MAIL"
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return self.get_kind_display()


# --- Money tools (Milestone 4 part 3) ---------------------------------------------------

DEFAULT_GL = (
    "cash = 1000 Operating cash\n"
    "receivable = 1200 Owner receivables\n"
    "assessment = 4000 Assessment income\n"
    "late_fee = 4100 Late fee income\n"
    "resale_fee = 4200 Resale certificate fees\n"
    "other_charge = 4910 Other owner charges\n"
    "credit = 4950 Owner credits and adjustments"
)
# Before 0.52.0 the standard account for other owner charges was 4900, the
# same number as the books' "4900 Other income" category. New installs use
# 4910. An install that saved its setup before then without naming the
# account (the standard was left in place, so no line was stored) keeps the
# 4900 it has been posting to: nothing saved is changed.
LEGACY_GL = {"other_charge": "4900 Other owner charges"}
# Saved explicitly with every setup save from 0.52.0 on, so a stored setup
# without the line can only be one saved before (LEGACY_GL applies).
PINNED_GL_KEYS = ("other_charge",)
# Online payments (D32-payments): added to every setup without changing the
# stored default above.
ONLINE_GL = {
    "stripe_clearing": "1050 Stripe clearing",
    "card_surcharge": "4300 Credit card surcharge income",
    "processing_fees": "6150 Payment processing fees",
}
# Disbursements (D52): where a surplus distribution is paid from.
# Finance review F9 (2026-12-16): the operating surplus credited to owners,
# posted in the operating fund (0.109.0: nothing is paid from the reserve).
# Was "3100 Reserve and surplus fund" (renamed by ledger migration 0079).
DISBURSEMENT_GL = {"surplus_fund": "3100 Surplus credited to owners"}
# Special assessments (D75): their income account, in the fund of
# SpecialAssessment.fund (ledger.accounting.journal_lines).
SPECIAL_ASSESSMENT_GL = {"special_assess": "4400 Special assessment income"}
# Capital contribution on a sale (0.55.0): its income account, in the fund
# recorded on CapitalContribution.fund (ledger.accounting.journal_lines).
CAPITAL_GL = {"capital_contrib": "4600 Capital contributions"}
# Finance options (D80, D82): interest charged on overdue balances and
# collection costs recovered from owners, operating fund, member income.
OWNER_FINANCE_GL = {
    "interest": "4150 Interest on overdue balances",
    "legal_cost": "4250 Collection costs recovered",
}

# Fees and fines (D-FEES, owner 2026-12-17: "the most appropriate accounting
# practice" for every fee): the returned-check fee is income of its own, not
# one of the other owner charges (it was 4910 before 0.129; ledger migration
# 0080 keeps closed months on the old account).
FEE_GL = {
    "returned_check_fee": "4120 Returned check fees",
    # Owner 2026-12-17: the optional convenience fee for paying by check.
    "check_fee": "4130 Check payment fees",
    # D-PAPERFEE (0.128.0, posted as an other charge to 4910 until 0.129.0;
    # ledger migration 0082 keeps closed months there).
    "paper_fee": "4920 Paper statement fees",
}
# Each fee's budget income source and the Accounting setup keys its actual is
# read from (ledger.books.statements.income_accounts). A source not listed
# here (assessments, resale fees, special assessments, capital contributions)
# keeps its own table entry there.
FEE_INCOME_KEYS = {
    "late_fees": ("late_fee",),
    "interest": ("interest",),
    "collection_costs": ("legal_cost",),
    "returned_checks": ("returned_check_fee",),
    "card_surcharge": ("card_surcharge",),
    "check_fees": ("check_fee",),
    "paper_fees": ("paper_fee",),
}

# Bad-debt write-offs (0.55.0, ledger/writeoffs.py): the expense a write-off
# posts to, in the fund of the charge's income, and the income a recovery of
# a charge written off in an earlier fiscal year posts to (accrual: the
# receivable is reinstated, then paid).
WRITE_OFF_GL = {
    "bad_debt": "6800 Bad debt",
    "bad_debt_recovered": "4960 Recovered bad debt",
}


class AccountingSetup(models.Model):
    """One row: chart-of-accounts mapping for the export, and the bank
    balance the cash book starts from."""

    gl_accounts = models.TextField(default=DEFAULT_GL)
    opening_cash_cents = models.BigIntegerField(default=0)
    opening_cash_on = models.DateField(null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return "accounting setup"

    @classmethod
    def get(cls) -> AccountingSetup:
        """Read once while a page is only read; afresh everywhere else."""
        from core import request_cache

        return request_cache.remember(
            "ledger.accounting_setup", lambda: cls.objects.get_or_create(pk=1)[0]
        )

    def accounts(self) -> dict[str, str]:
        out = {}
        # An empty text is a setup saved before 0.52.0 with every box on the standard.
        for line in (self.gl_accounts or "").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() and value.strip():
                out[key.strip()] = value.strip()[:80]
        defaults = {
            k.strip(): v.strip()
            for k, _, v in (line.partition("=") for line in DEFAULT_GL.splitlines())
        }
        legacy = {k: v for k, v in LEGACY_GL.items() if k not in out}
        return {
            **defaults,
            **legacy,
            **ONLINE_GL,
            **DISBURSEMENT_GL,
            **SPECIAL_ASSESSMENT_GL,
            **OWNER_FINANCE_GL,
            **FEE_GL,
            **CAPITAL_GL,
            **WRITE_OFF_GL,
            **out,
        }


class DepositBatch(AppendOnlyModel):
    """Owner payments taken to the bank together. A mistaken batch is voided by
    a reversing batch (negative total, ``voids`` set), never edited."""

    deposited_on = models.DateField()
    bank_reference = models.CharField(max_length=40, blank=True)
    total_cents = models.BigIntegerField()
    voids = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="voided_by"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-deposited_on", "-id"]

    def __str__(self) -> str:
        return f"deposit #{self.pk}"


class DepositItem(ScopedAppendOnlyModel):
    scope_lot_path = "entry__lot"

    batch = models.ForeignKey(DepositBatch, on_delete=models.PROTECT, related_name="items")
    entry = models.ForeignKey(LedgerEntry, on_delete=models.PROTECT, related_name="+")
    amount_cents = models.BigIntegerField()

    def __str__(self) -> str:
        return f"deposit item #{self.pk}"


# Cash-book items a bank statement clears. A "payout" is a Stripe payout
# (payments.StripePayout) reaching the bank: online payments reach the bank
# only that way, never in deposit batches (D33-acctfix-6).
CASH_ITEM_KINDS = [
    ("deposit", "Deposit"),
    ("payment", "Payment"),
    ("returned", "Returned item"),
    ("payout", "Stripe payout"),
    # A disbursement check to an owner or former owner (D52).
    ("check", "Owner check"),
]


class BankReconciliation(AppendOnlyModel):
    """A month's bank statement matched to the cash book. Kept as recorded;
    a redo is a new reconciliation for the same date."""

    statement_date = models.DateField()
    statement_balance_cents = models.BigIntegerField()
    book_balance_cents = models.BigIntegerField()
    outstanding_deposits_cents = models.BigIntegerField()
    outstanding_payments_cents = models.BigIntegerField()
    difference_cents = models.BigIntegerField()
    note = models.TextField(blank=True)
    # The account reconciled and the uploaded statement kept as its evidence
    # (D123), when the statement was imported from this page.
    connection = models.ForeignKey(
        "BankConnection", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    statement_import = models.ForeignKey(
        "ledger.StatementImport", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reconciled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-statement_date", "-id"]

    def __str__(self) -> str:
        return f"reconciliation {self.statement_date}"


class ReconciledItem(AppendOnlyModel):
    """A deposit or vendor payment marked as cleared on a statement."""

    reconciliation = models.ForeignKey(
        BankReconciliation, on_delete=models.PROTECT, related_name="items"
    )
    kind = models.CharField(max_length=8, choices=CASH_ITEM_KINDS)
    object_id = models.PositiveBigIntegerField()
    amount_cents = models.BigIntegerField()

    def __str__(self) -> str:
        return f"cleared {self.kind} #{self.object_id}"


class CourtesyReminder(ScopedAppendOnlyModel):
    """One courtesy email per lot per month, so a re-run never repeats it."""

    scope_lot_path = "lot"

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    period = models.CharField(max_length=7)  # YYYY-MM
    amount_cents = models.BigIntegerField()
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["lot", "period"], name="courtesy_once_per_month")
        ]

    def __str__(self) -> str:
        return f"courtesy reminder {self.period}"


class StatementEmail(ScopedAppendOnlyModel):
    """The monthly statement emailed for one account and month (D42): one
    row per account per month, so a re-run or a second posting never sends
    it twice. Counts only; no addresses."""

    scope_lot_path = "account__lot"

    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    period = models.CharField(max_length=7)  # YYYY-MM
    recipients = models.PositiveIntegerField(default=0)
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "period"], name="statement_email_once_per_month"
            )
        ]

    def __str__(self) -> str:
        return f"statement email {self.period}"


class CollectionLetter(ScopedAppendOnlyModel):
    """A delinquency notice generated for a collection case, printed and
    mailed by the board; a copy is emailed to the owners who accepted email
    notice (``emailed_to`` addresses, D153)."""

    scope_lot_path = "case__lot"

    case = models.ForeignKey(CollectionCase, on_delete=models.PROTECT, related_name="letters")
    kind = models.CharField(max_length=10, choices=LetterKind.choices)
    amount_cents = models.BigIntegerField()
    # None: the portal, under the board's standing approval (D-COLLECT-AUTO).
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    generated_on = models.DateField(default=timezone.localdate)
    emailed_to = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["case", "kind"], name="collection_letter_once_per_kind")
        ]

    def __str__(self) -> str:
        return f"{self.kind} letter"


class FormerOwnerNotice(ScopedAppendOnlyModel):
    """A statement or delinquency notice about a former owner's dormant
    (closed) account that still has a balance due (owner 2026-12-02,
    ledger/former_owners.py): the monthly statement email, the paper
    statement, or the first, second or final notice. Once per account per
    kind and period (``period`` is "YYYY-MM" for statements, "" for notices),
    so a re-run or a double click never sends it twice; a paper statement whose
    letter was marked not sent may be made again (``attempt``). ``STATEMENT_AGAIN`` is
    the paper statement to those whose email failed after the month's paper one was made
    for others; without a ``mailing_id`` it names in ``missed`` who got the month's
    statement neither way. Counts and ids only;
    never an address. Board and finance pages only: the home's current
    owners never see it."""

    scope_lot_path = "account__lot"
    STATEMENT_EMAIL = "statement_email"
    STATEMENT = "statement"
    STATEMENT_AGAIN = "statement_again"
    KINDS = (
        (STATEMENT_EMAIL, "Statement email"),
        (STATEMENT, "Paper statement"),
        (STATEMENT_AGAIN, "Paper statement after a failed email"),
        (LetterKind.FIRST, "First delinquency notice"),
        (LetterKind.SECOND, "Second delinquency notice"),
        (LetterKind.FINAL, "Final notice before referral"),
    )

    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=16, choices=KINDS)
    period = models.CharField(max_length=7, blank=True, default="")
    amount_cents = models.BigIntegerField(default=0)
    emailed = models.PositiveIntegerField(default=0)
    mailing_id = models.PositiveBigIntegerField(null=True, blank=True)
    # A paper statement made again after its letter was marked not sent (#538).
    attempt = models.PositiveSmallIntegerField(default=0)
    # Statement email: the people (ids) it did not reach, who get paper (#542).
    missed = models.JSONField(default=list, blank=True)
    sent_on = models.DateField(default=timezone.localdate)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["account", "kind", "period", "attempt"], name="former_owner_notice_once"
            )
        ]

    def __str__(self) -> str:
        return f"former owner {self.kind}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Board and finance pages only; never an owner's (the buyer's) view.
        return queryset.none()


# --- Reserve plan (in-house reserve study) -------------------------------------------------


class ReserveCategory(models.TextChoices):
    ROADS = "roads", "Roads and paving"
    STORMWATER = "stormwater", "Stormwater and ponds"
    SIGNS = "signs", "Signs and entrance"
    LANDSCAPING = "landscaping", "Landscaping"
    FENCING = "fencing", "Fencing"
    LIGHTING = "lighting", "Lighting"
    OTHER = "other", "Other"


class ReserveComponent(models.Model):
    """Something the association will one day replace, at today's cost.
    Changing the plan is a board decision; every change is kept (history)."""

    name = models.CharField(max_length=120)
    category = models.CharField(
        max_length=12, choices=ReserveCategory.choices, default=ReserveCategory.OTHER
    )
    quantity = models.CharField(max_length=60, blank=True, help_text='e.g. "1,200 sq yd"')
    replacement_cost_cents = models.BigIntegerField()
    useful_life_years = models.PositiveSmallIntegerField()
    remaining_life_years = models.PositiveSmallIntegerField(null=True, blank=True)
    # The calendar year the "years left" figure was stated in (BUG-007), so
    # it ages: 5 years left stated in 2026 means due in 2031, whatever year
    # the plan starts in.
    remaining_life_as_of = models.PositiveSmallIntegerField(null=True, blank=True)
    last_replaced_year = models.PositiveSmallIntegerField(null=True, blank=True)
    notes = models.TextField(blank=True, help_text="Board only")
    active = models.BooleanField(default=True)
    # Archived: out of the plan and off the Components table, kept
    # with its history; restoring brings it back out of the plan (active
    # False) for the board to decide. ledger.reserve_plan.archive_component.
    archived_at = models.DateTimeField(null=True, blank=True)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    class Meta:
        ordering = ["category", "name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(archived_at__isnull=True) | models.Q(active=False),
                name="reserve_component_archived_not_in_plan",
            ),
            models.CheckConstraint(
                condition=models.Q(replacement_cost_cents__gte=0),
                name="reserve_component_cost_not_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(useful_life_years__gte=1),
                name="reserve_component_life_at_least_one",
            ),
            models.CheckConstraint(
                condition=models.Q(remaining_life_years__isnull=False)
                | models.Q(last_replaced_year__isnull=False),
                name="reserve_component_remaining_or_last_replaced",
            ),
            models.CheckConstraint(
                condition=models.Q(remaining_life_years__isnull=True)
                | models.Q(remaining_life_as_of__isnull=False),
                name="reserve_component_years_left_has_year",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args, **kwargs):
        raise PermissionError(
            "Reserve components are archived, not deleted; only "
            "ledger.reserve_plan.remove_component removes a mistake."
        )

    def _remove_mistake(self):
        """The one delete path: ledger.reserve_plan.remove_component, after its
        checks (never in an adopted plan, no spending). The history keeps a
        deletion row."""
        return super().delete()

    def due_year(self) -> int:
        """The calendar year it next comes due."""
        if self.remaining_life_years is not None:
            as_of = self.remaining_life_as_of or timezone.localdate().year
            return as_of + self.remaining_life_years
        return self.last_replaced_year + self.useful_life_years

    def remaining_life(self, start_year: int) -> int:
        """Years left at the start of ``start_year`` (0 = due that year, or
        overdue). "Years left" ages from the year it was stated (BUG-007)."""
        return max(0, self.due_year() - start_year)

    @property
    def years_left_now(self) -> int:
        """Years left counted from this calendar year (what the form shows)."""
        return self.remaining_life(timezone.localdate().year)


class ReservePlanSettings(models.Model):
    """One row: the board's reserve plan inputs. Rates are basis points."""

    starting_balance_cents = models.BigIntegerField(null=True, blank=True)
    balance_as_of = models.DateField(null=True, blank=True)
    annual_contribution_cents = models.BigIntegerField(default=0)
    inflation_bp = models.PositiveIntegerField(default=300)
    interest_bp = models.PositiveIntegerField(default=100)
    horizon_years = models.PositiveSmallIntegerField(default=30)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    def __str__(self) -> str:
        return "reserve plan settings"

    def delete(self, *args, **kwargs):
        raise PermissionError("The reserve plan settings are kept.")

    @classmethod
    def get(cls) -> ReservePlanSettings:
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class ReserveStudySnapshot(AppendOnlyModel):
    """A reserve plan as the board adopted it: the inputs and the figures it
    produced, kept as recorded. A later adoption is a new snapshot."""

    adopted_on = models.DateField(default=timezone.localdate)
    adopted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    start_year = models.PositiveSmallIntegerField()
    horizon_years = models.PositiveSmallIntegerField()
    starting_balance_cents = models.BigIntegerField()
    balance_as_of = models.DateField(null=True, blank=True)
    annual_contribution_cents = models.BigIntegerField()
    inflation_bp = models.PositiveIntegerField()
    interest_bp = models.PositiveIntegerField()
    fully_funded_cents = models.BigIntegerField()
    percent_funded = models.IntegerField(null=True, blank=True)
    needed_contribution_cents = models.BigIntegerField()
    total_expense_cents = models.BigIntegerField()
    lowest_end_cents = models.BigIntegerField()
    lowest_year = models.PositiveSmallIntegerField()
    first_negative_year = models.PositiveSmallIntegerField(null=True, blank=True)
    # Components as adopted (no board notes) and the next items due.
    components = models.JSONField(default=list)
    next_items = models.JSONField(default=list)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-adopted_on", "-id"]

    def __str__(self) -> str:
        return f"reserve plan adopted {self.adopted_on}"


# --- Bank feed (optional feature "bank_feeds", D32-bankfeeds, D123) ---------------------
# Lines mirrored from the HOA's bank (SimpleFIN Bridge, or a statement file:
# CSV, XLSX, OFX/QFX or a PDF read by Gemini). Never full account or routing
# numbers: the last four digits only.


class BankProvider(models.TextChoices):
    FILE = "file", "Statement files"
    SIMPLEFIN = "simplefin", "SimpleFIN Bridge"
    # A Stripe financial account, read-only (D148).
    STRIPE_FA = "stripe_fa", "Stripe financial account"


# The providers that feed an account from a bank connection (D148).
FEED_PROVIDERS = ("simplefin", "stripe_fa")


class BankConnectionStatus(models.TextChoices):
    ACTIVE = "active", "Connected"
    NEEDS_REAUTH = "needs_reauth", "Needs reconnecting"
    DISCONNECTED = "disconnected", "Disconnected"


class BankConnection(models.Model):
    """One association bank account the portal reads. It has exactly one
    source (D148): a bank connection's account (``feed`` and the provider's
    own account id), or statement import only (``feed`` empty). Statement
    files can be imported into any account. Stopping the feed keeps every
    line."""

    provider = models.CharField(max_length=10, choices=BankProvider.choices)
    display_name = models.CharField(max_length=80)
    institution_name = models.CharField(max_length=80, blank=True)
    account_last_four = models.CharField(max_length=4, blank=True)
    # The provider's own opaque account id (SimpleFIN's, or Stripe's fa_...),
    # never a bank number.
    external_account_id = models.CharField(max_length=255, blank=True)
    # The bank connection feeding it (D148); empty for statement import only.
    feed = models.ForeignKey(
        "ledger.FeedConnection",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="bank_accounts",
    )
    status = models.CharField(
        max_length=14, choices=BankConnectionStatus.choices, default=BankConnectionStatus.ACTIVE
    )
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_error_status = models.PositiveSmallIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    disconnected_at = models.DateTimeField(null=True, blank=True)
    disconnected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["display_name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(account_last_four__regex=r"^[0-9]{0,4}$"),
                name="bank_connection_last_four_only",
            ),
            # Exactly one source (D148): a connection's account, or files only.
            models.CheckConstraint(
                condition=(
                    models.Q(provider="file", feed__isnull=True)
                    | (
                        models.Q(provider__in=FEED_PROVIDERS, feed__isnull=False)
                        & ~models.Q(external_account_id="")
                    )
                ),
                name="bank_connection_one_source",
            ),
            # One association account per connection account, while fed.
            models.UniqueConstraint(
                fields=["feed", "external_account_id"],
                condition=models.Q(feed__isnull=False) & ~models.Q(status="disconnected"),
                name="bank_connection_fed_once",
            ),
        ]

    def __str__(self) -> str:
        return f"bank connection #{self.pk}"

    @property
    def label(self) -> str:
        tail = f" ··{self.account_last_four}" if self.account_last_four else ""
        return f"{self.display_name}{tail}"


class BankTransactionSource(models.TextChoices):
    # Lines imported through Teller before it shut down (kept, D123).
    TELLER = "teller", "Teller (retired feed)"
    SIMPLEFIN = "simplefin", "SimpleFIN Bridge"
    STRIPE_FA = "stripe_fa", "Stripe financial account"
    OFX = "ofx", "OFX/QFX file"
    CSV = "csv", "CSV file"
    XLSX = "xlsx", "Excel file"
    PDF = "pdf", "PDF statement"
    # A month-end statement balance typed by the treasurer (D70).
    ENTERED = "entered", "Entered from the statement"


class BankTransaction(AppendOnlyModel):
    """A line from the bank: positive amounts are money in. Mirrors the bank,
    so never corrected here; re-imports are skipped by the bank's own id."""

    connection = models.ForeignKey(
        BankConnection, on_delete=models.PROTECT, related_name="transactions"
    )
    bank_id = models.CharField(max_length=255)
    posted_on = models.DateField()
    amount_cents = models.BigIntegerField()
    description = models.CharField(max_length=200, blank=True)
    kind = models.CharField(max_length=40, blank=True)
    source = models.CharField(max_length=10, choices=BankTransactionSource.choices)
    imported_at = models.DateTimeField(default=timezone.now)
    imported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The statement file it came from (the evidence), when imported (D123).
    statement_import = models.ForeignKey(
        "ledger.StatementImport", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    check_number = models.CharField(max_length=12, blank=True)

    class Meta:
        ordering = ["-posted_on", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["connection", "bank_id"], name="bank_transaction_once_per_connection"
            )
        ]
        indexes = [models.Index(fields=["posted_on", "amount_cents"])]

    def __str__(self) -> str:
        return f"bank line #{self.pk}"


class BankBalance(AppendOnlyModel):
    """The bank's ledger balance on a date, as reported by the feed or file."""

    connection = models.ForeignKey(BankConnection, on_delete=models.PROTECT, related_name="+")
    as_of = models.DateField()
    balance_cents = models.BigIntegerField()
    source = models.CharField(max_length=10, choices=BankTransactionSource.choices)
    # The statement import it came from; ignored once that import is reversed.
    statement_import = models.ForeignKey(
        "ledger.StatementImport", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-as_of", "-id"]

    def __str__(self) -> str:
        return f"bank balance {self.as_of}"


class BankMatch(AppendOnlyModel):
    """A bank line confirmed as one cash-book item (deposit, vendor payment or
    returned payment). Undoing is a new row pointing at the match it undoes."""

    transaction = models.ForeignKey(BankTransaction, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=8, choices=CASH_ITEM_KINDS)
    object_id = models.PositiveBigIntegerField()
    undoes = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="undone_by"
    )
    # Empty when the automatic close confirmed an unambiguous match (D70).
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    confirmed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"bank match #{self.pk}"


# --- Open-item accounting (decision D32-payments) ----------------------------------------
# Every payment or credit is applied to specific charges, so each charge has
# its own open balance. Applications are append-only: undoing one is a new,
# negative application. ledger/allocation.py is the only writer.


class ChargeNumber(ScopedAppendOnlyModel):
    """The human number of a charge ("Charge 2026-0142"): year and a
    sequence within the year, given once when the charge posts."""

    scope_lot_path = "entry__lot"

    entry = models.OneToOneField(
        LedgerEntry, on_delete=models.PROTECT, primary_key=True, related_name="charge_number"
    )
    year = models.PositiveSmallIntegerField()
    seq = models.PositiveIntegerField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["year", "seq"], name="charge_number_unique")]

    def __str__(self) -> str:
        return self.label

    @property
    def label(self) -> str:
        return f"{self.year}-{self.seq:04d}"


class ApplicationKind(models.TextChoices):
    AUTO = "auto", "By the application rule"
    DIRECTED = "directed", "To the charges chosen"
    REVERSAL = "reversal", "Reversal matched to its entry"
    UNWIND = "unwind", "Undone by a reversal"
    MIGRATION = "migration", "Rebuilt from history"


class PaymentApplication(ScopedAppendOnlyModel):
    """``amount_cents`` of a payment or credit (``source``, a negative entry)
    applied to a charge (``charge``, a positive entry). Negative rows undo
    earlier ones."""

    scope_lot_path = "lot"

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    source = models.ForeignKey(
        LedgerEntry, on_delete=models.PROTECT, related_name="applications_out"
    )
    charge = models.ForeignKey(
        LedgerEntry, on_delete=models.PROTECT, related_name="applications_in"
    )
    amount_cents = models.BigIntegerField()
    kind = models.CharField(max_length=10, choices=ApplicationKind.choices)
    # The posting date of the entry whose posting made this row (the date the
    # application took effect), so views "as of" a past date leave out rows a
    # later entry made, such as the undo rows of a later reversal
    # (D33-acctfix-3). Applying existing credit by hand takes the local date.
    effective_on = models.DateField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]
        indexes = [models.Index(fields=["lot", "id"])]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(amount_cents=0), name="payment_application_nonzero"
            )
        ]

    def __str__(self) -> str:
        return f"application #{self.pk}"


class PostingFailure(models.TextChoices):
    NOT_RUN = "not_run", "The automatic posting did not run"
    NO_AMOUNT = "no_amount", "No monthly amount is set in Community settings"
    ERROR = "error", "The automatic posting stopped with an error"


class AssessmentPostingCheck(models.Model):
    """One row per month the automatic posting (rule ``dues.auto_post``) was
    found missing or failed (D48): why, and when the board was emailed, so
    the email goes once a month. Operational state, no personal data; the
    alert clears itself once the month is posted."""

    period = models.CharField(max_length=7, primary_key=True, help_text="YYYY-MM")
    reason = models.CharField(
        max_length=16, choices=PostingFailure.choices, default=PostingFailure.NOT_RUN
    )
    failed_at = models.DateTimeField(null=True, blank=True)
    emailed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return self.period


# --- Disbursements (optional feature "disbursements", D52) ------------------------------
# Money the association pays back to owners: a surplus distribution to every
# home, or a refund of one account's credit (typically a seller's dormant
# account after a sale). Every record is append-only: a batch is proposed
# once with its lines, approvals and declines are separate rows, checks are
# recorded when issued, and clearing or voiding a check is an event row. The
# state of a batch, line or check is derived from those rows.


class DisbursementKind(models.TextChoices):
    SURPLUS = "surplus", "Surplus distribution"
    REFUND = "refund", "Owner refund"


class DisbursementMethod(models.TextChoices):
    CREDIT = "credit", "Statement credit"
    CHECK = "check", "Check"


class DisbursementBatch(AppendOnlyModel):
    """One proposal: its kind, total and the approvals it needs, fixed when
    proposed (a later change of the threshold rule cannot lower them)."""

    kind = models.CharField(max_length=8, choices=DisbursementKind.choices)
    title = models.CharField(max_length=120)
    total_cents = models.BigIntegerField()
    note = models.TextField(blank=True)
    # A surplus distribution needs the board's resolution: one recorded in
    # the portal, or the reference of one adopted elsewhere.
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resolution_ref = models.CharField(max_length=120, blank=True)
    required_approvals = models.PositiveSmallIntegerField()
    second_approval_cents = models.BigIntegerField()
    rule_citation = models.CharField(max_length=200, blank=True)
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(total_cents__gt=0), name="disbursement_total_positive"
            )
        ]

    def __str__(self) -> str:
        return f"disbursement #{self.pk}"


class DisbursementLine(ScopedAppendOnlyModel):
    """One home's share: the ownership account it goes to, the method, and
    for a check the payee and mailing address as proposed."""

    scope_lot_path = "lot"
    conflict_noun = "refund"  # own matters (D65)

    batch = models.ForeignKey(DisbursementBatch, on_delete=models.PROTECT, related_name="lines")
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    amount_cents = models.BigIntegerField()
    method = models.CharField(max_length=8, choices=DisbursementMethod.choices)
    payee_name = models.CharField(max_length=120, blank=True)
    mail_to = models.CharField(max_length=300, blank=True)
    # "structured", "home", "old" (community.services.postal_address) or
    # "forwarding" when typed on the proposal.
    address_source = models.CharField(max_length=12, blank=True)

    class Meta:
        ordering = ["batch", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="disbursement_line_positive"
            ),
            models.UniqueConstraint(
                fields=["batch", "account"], name="disbursement_line_once_per_account"
            ),
        ]

    def __str__(self) -> str:
        return f"disbursement line #{self.pk}"


class DisbursementDecisionKind(models.TextChoices):
    APPROVE = "approve", "Approved"
    DECLINE = "decline", "Declined"


class DisbursementDecision(AppendOnlyModel):
    """A board member's approval or decline. ``is_recipient``: the approver
    is an owner on one of the batch's accounts (allowed only for a surplus
    distribution, which then needs two approvals)."""

    batch = models.ForeignKey(DisbursementBatch, on_delete=models.PROTECT, related_name="decisions")
    decision = models.CharField(max_length=8, choices=DisbursementDecisionKind.choices)
    approver = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    is_recipient = models.BooleanField(default=False)
    amount_cents = models.BigIntegerField()  # the total the approver saw
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["batch", "approver"], name="disbursement_decision_once_per_person"
            )
        ]

    def __str__(self) -> str:
        return f"disbursement decision #{self.pk}"


class DisbursementEntry(ScopedAppendOnlyModel):
    """The ledger entry a line posted: a statement credit (on approval) or a
    refund by check (on issue)."""

    scope_lot_path = "line__lot"

    line = models.ForeignKey(DisbursementLine, on_delete=models.PROTECT, related_name="entries")
    entry = models.OneToOneField(LedgerEntry, on_delete=models.PROTECT, related_name="+")
    check_record = models.ForeignKey(
        "DisbursementCheck", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    def __str__(self) -> str:
        return f"disbursement entry #{self.pk}"


class DisbursementCheck(ScopedAppendOnlyModel):
    """A check written for a line, recorded when issued (the number comes
    from the pre-printed stock or the bank's bill pay). A voided check stays;
    the line may then get a new check."""

    scope_lot_path = "line__lot"

    line = models.ForeignKey(DisbursementLine, on_delete=models.PROTECT, related_name="checks")
    number = models.CharField(max_length=20)
    issued_on = models.DateField()
    amount_cents = models.BigIntegerField()
    payee_name = models.CharField(max_length=120)
    mail_to = models.CharField(max_length=300, blank=True)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["issued_on", "id"]
        constraints = [
            models.UniqueConstraint(fields=["number"], name="disbursement_check_number_unique"),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="disbursement_check_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"check #{self.number}"


class CheckEventKind(models.TextChoices):
    CLEARED = "cleared", "Cleared"
    VOIDED = "voided", "Voided"


class DisbursementCheckEvent(ScopedAppendOnlyModel):
    """A check cleared the bank or was voided (once each, never both)."""

    scope_lot_path = "check_record__line__lot"

    check_record = models.ForeignKey(
        DisbursementCheck, on_delete=models.PROTECT, related_name="events"
    )
    kind = models.CharField(max_length=8, choices=CheckEventKind.choices)
    on = models.DateField()
    reason = models.CharField(max_length=200, blank=True)
    bank_transaction = models.ForeignKey(
        "BankTransaction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reversal = models.OneToOneField(
        LedgerEntry, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["check_record"], name="disbursement_check_one_event")
        ]

    def __str__(self) -> str:
        return f"check event #{self.pk}"


class CheckPrintSettings(models.Model):
    """Where each field prints on the association's pre-printed check stock,
    in hundredths of an inch from the page's top-left corner (one check per
    letter page, check at the top). ``nudge_*`` shifts everything, for a
    printer that feeds slightly off."""

    date_x = models.PositiveIntegerField(default=680)
    date_y = models.PositiveIntegerField(default=75)
    payee_x = models.PositiveIntegerField(default=110)
    payee_y = models.PositiveIntegerField(default=135)
    amount_x = models.PositiveIntegerField(default=700)
    amount_y = models.PositiveIntegerField(default=135)
    words_x = models.PositiveIntegerField(default=50)
    words_y = models.PositiveIntegerField(default=170)
    address_x = models.PositiveIntegerField(default=110)
    address_y = models.PositiveIntegerField(default=205)
    memo_x = models.PositiveIntegerField(default=90)
    memo_y = models.PositiveIntegerField(default=290)
    stub1_y = models.PositiveIntegerField(default=400)
    stub2_y = models.PositiveIntegerField(default=750)
    nudge_x = models.IntegerField(default=0)
    nudge_y = models.IntegerField(default=0)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return "check print settings"

    @classmethod
    def get(cls) -> CheckPrintSettings:
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


# --- SimpleFIN and statement import (D123): ledger/bankfeeds/models.py ----------------
from ledger.bankfeeds.models import *  # noqa: E402, F403

# Bank lines recorded as the payment of approved bills (D-BILL-SETTLE).
from ledger.bankfeeds.settle_models import *  # noqa: E402, F403

# --- Books and close (D69-D71): ledger/books/models.py ---------------------------------
from ledger.books.models import *  # noqa: E402, F403

# Historic data (D129) and finance insights flags (D130): their own module, a
# separate layer that is never part of the live books.
from ledger.historic.models import *  # noqa: E402, F403

# Release 0.54.0: adjusting journal entries and charge-backs (append-only).
from ledger.models_adjustments import *  # noqa: E402, F403

# Release 0.49.0: financial anomaly checks (D106), budget versions and the
# reserve minimum (D115).
from ledger.models_anomalies import *  # noqa: E402, F403

# Collection holds and the automatic collection steps (D-COLLECT-AUTO).
from ledger.models_auto import CollectionAutoStep, CollectionHold  # noqa: E402, F401
from ledger.models_budget import *  # noqa: E402, F403

# Capital contribution on a sale (0.55.0).
from ledger.models_capital import *  # noqa: E402, F403

# The chart of accounts (0.54.0): one row per account, renamed or renumbered
# in place (ledger/chart.py).
from ledger.models_chart import *  # noqa: E402, F403

# Release 0.55.0: returned (bounced) checks as one action (ledger/returned_checks.py).
from ledger.models_collect import CheckFee, CollectionMailingCost, ReturnedCheck  # noqa: E402, F401

# Financial controls (0.55.0): bank signers, check signatures and owners'
# approval of an assessment increase above the cap (append-only).
from ledger.models_controls import *  # noqa: E402, F403

# The monthly assessment per home, effective-dated (D149).
from ledger.models_dues import *  # noqa: E402, F403

# Special assessments (D75) and payment plans (D76): their own module, so the
# models merge cleanly with other ledger work.
from ledger.models_finance_gaps import *  # noqa: E402, F403

# Finance extras (0.55): loans between funds, petty cash, the reserve study import.
from ledger.models_finextras import *  # noqa: E402, F403

# Go-live (D169): carried-over collection stage, opening statements,
# double-payment checks.
from ledger.models_golive import *  # noqa: E402, F403

# Reserve and operating investments (0.54.0): holdings and their append-only
# history (ledger/investments.py).
from ledger.models_investments import *  # noqa: E402, F403

# Finance options (D80-D85): collections legal records live in their own
# module; imported here so Django registers them with the ledger app.
from ledger.models_options import LegalEvent  # noqa: E402, F401

# Reversing an owner's charge needs a board member's approval (D146).
from ledger.models_reversals import *  # noqa: E402, F403

# One home's statement sent from its account page (owner 2026-12-02).
from ledger.models_statement_send import *  # noqa: E402, F403

# Bad-debt write-offs (0.55.0): ledger/writeoffs.py.
from ledger.models_writeoff import *  # noqa: E402, F403

# Release 0.48.0: the year-end reserve process as three board resolutions.
from ledger.models_year_end import *  # noqa: E402, F403
