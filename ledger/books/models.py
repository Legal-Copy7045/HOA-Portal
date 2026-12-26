"""Books and close (D69, D70, D71): the association's own books.

Imported by ledger/models.py so Django registers these models in the ledger
app. Configuration (bank accounts' funds, categories, coding rules) is
ordinary rows with history; everything that is money, a decision or a
record of the close is append-only (model, trigger and runtime role, rule 5).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone
from simple_history.models import HistoricalRecords

from core.append_only import AppendOnlyModel


class Fund(models.TextChoices):
    OPERATING = "operating", "Operating fund"
    RESERVE = "reserve", "Reserve fund"


class BankAccountSetup(models.Model):
    """One association bank account in the books (D69): its fund, the account
    it is in the chart, and its balance on the books' start date. The bank
    lines themselves are the bank feed's (BankConnection, BankTransaction)."""

    connection = models.OneToOneField(
        "ledger.BankConnection", on_delete=models.PROTECT, related_name="books"
    )
    fund = models.CharField(max_length=10, choices=Fund.choices, default=Fund.OPERATING)
    gl_account = models.CharField(max_length=80)
    # Deposits, Stripe payouts, vendor payments and owner checks are in this
    # account unless matched to a line of another account.
    is_primary = models.BooleanField(default=False)
    # Payouts landed here until another account became the primary one (#619).
    was_primary = models.BooleanField(default=False)
    opening_balance_cents = models.BigIntegerField(null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    class Meta:
        ordering = ["-is_primary", "fund", "id"]

    def __str__(self) -> str:
        return f"books account #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Bank accounts in the books are kept.")


class OpeningBalance(AppendOnlyModel):
    """A bank account's balance on the books' start date, as recorded with
    its evidence (D123): the newest row is the one in force. Recorded only
    while the account is unlocked (no bank line from the feed or a file yet,
    and no closed month); afterwards a difference is an OpeningCorrection.
    ``BankAccountSetup.opening_balance_cents`` carries the figure in force."""

    connection = models.ForeignKey(
        "ledger.BankConnection", on_delete=models.PROTECT, related_name="+"
    )
    as_of = models.DateField()
    balance_cents = models.BigIntegerField()
    note = models.CharField(max_length=300, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-recorded_at", "-id"]

    def __str__(self) -> str:
        return f"opening balance #{self.pk}"


class OpeningCorrection(AppendOnlyModel):
    """A correction of a locked opening balance (D123): a journal entry in an
    open month between the bank account and the fund balance at the start
    (3000), with a reason. It counts once a different board member agrees;
    undoing one is a reversing correction (``reverses``)."""

    connection = models.ForeignKey(
        "ledger.BankConnection", on_delete=models.PROTECT, related_name="+"
    )
    posted_on = models.DateField()
    amount_cents = models.BigIntegerField()
    reason = models.CharField(max_length=300)
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by"
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["posted_on", "id"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(amount_cents=0), name="opening_correction_nonzero"
            ),
        ]

    def __str__(self) -> str:
        return f"opening correction #{self.pk}"


class OpeningCorrectionAgreement(AppendOnlyModel):
    correction = models.OneToOneField(
        OpeningCorrection, on_delete=models.PROTECT, related_name="agreement"
    )
    agreed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    agreed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"opening correction agreement #{self.pk}"


class CategoryKind(models.TextChoices):
    INCOME = "income", "Income"
    EXPENSE = "expense", "Expense"
    TRANSFER = "transfer", "Transfer between the association's accounts"
    ASSET = "asset", "Asset"
    LIABILITY = "liability", "Liability"
    EQUITY = "equity", "Fund balance"


class GLCategory(models.Model):
    """A category bank lines are coded to (D69): interest income, bank fees,
    insurance paid by bank debit, a transfer to the reserve account... Never
    deleted; a category no longer used is switched off."""

    key = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    account = models.CharField(max_length=80)
    kind = models.CharField(max_length=10, choices=CategoryKind.choices)
    # Blank: the fund of the bank account the line is on.
    fund = models.CharField(max_length=10, choices=Fund.choices, blank=True)
    # Form 1120-H: income from members in their capacity as members.
    exempt_function = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    class Meta:
        ordering = ["kind", "account", "id"]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args, **kwargs):
        raise PermissionError("Categories are kept; switch one off instead.")


class LineSign(models.TextChoices):
    ANY = "any", "Money in or out"
    IN = "in", "Money in"
    OUT = "out", "Money out"


class CodingRule(models.Model):
    """A board rule that codes new bank lines by itself (D69): the words the
    bank's description contains, money in or out, optionally one account and
    an amount range. The first matching active rule (lowest priority number)
    wins. Ending a rule keeps it for the record."""

    name = models.CharField(max_length=80)
    contains = models.CharField(max_length=80)
    sign = models.CharField(max_length=4, choices=LineSign.choices, default=LineSign.ANY)
    connection = models.ForeignKey(
        "ledger.BankConnection", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    min_cents = models.BigIntegerField(null=True, blank=True)
    max_cents = models.BigIntegerField(null=True, blank=True)
    category = models.ForeignKey(GLCategory, on_delete=models.PROTECT, related_name="rules")
    priority = models.PositiveSmallIntegerField(default=100)
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    ended_at = models.DateTimeField(null=True, blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["priority", "id"]

    def __str__(self) -> str:
        return f"coding rule #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Coding rules are kept; end one instead.")


class GLEntry(AppendOnlyModel):
    """A bank line coded to a category: the journal entry for money that does
    not pass through an owner account or an invoice (D69). Positive amounts
    are money into the bank account. Undoing is a reversing entry
    (``reverses``), dated in an open month."""

    transaction = models.ForeignKey(
        "ledger.BankTransaction", on_delete=models.PROTECT, related_name="gl_entries"
    )
    posted_on = models.DateField()
    category = models.ForeignKey(GLCategory, on_delete=models.PROTECT, related_name="+")
    fund = models.CharField(max_length=10, choices=Fund.choices)
    cash_fund = models.CharField(max_length=10, choices=Fund.choices)
    cash_account = models.CharField(max_length=80)
    category_account = models.CharField(max_length=80)
    amount_cents = models.BigIntegerField()
    memo = models.CharField(max_length=200, blank=True)
    reference = models.CharField(max_length=60, blank=True)
    rule = models.ForeignKey(
        CodingRule, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    coded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["posted_on", "id"]
        constraints = [
            models.CheckConstraint(condition=~models.Q(amount_cents=0), name="gl_entry_nonzero"),
        ]

    def __str__(self) -> str:
        return f"GL entry #{self.pk}"


class PeriodKind(models.TextChoices):
    MONTH = "month", "Month"
    YEAR = "year", "Fiscal year"


class CloseHow(models.TextChoices):
    AUTO = "auto", "Closed automatically"
    MANUAL = "manual", "Closed by a board member"
    # D-HISTORY-CLOSE (owner 2026-12-15): closed in one go with the imported
    # history; the books for it are kept and closed outside the portal.
    PAST = "past", "Closed with the history (outside the portal)"


class PeriodClose(AppendOnlyModel):
    """A month or fiscal year closed (D70). Nothing may be posted, backdated
    or moved into a closed month (services and a database trigger). A reopen
    needs a request and a different board member's approval."""

    kind = models.CharField(max_length=5, choices=PeriodKind.choices)
    period = models.CharField(max_length=8)  # "2026-10" or "FY2026"
    starts_on = models.DateField()
    ends_on = models.DateField()
    how = models.CharField(max_length=6, choices=CloseHow.choices)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    closed_at = models.DateTimeField(default=timezone.now)
    # The checks and per-account reconciliation figures as they stood (ids,
    # counts and amounts only).
    summary = models.JSONField(default=dict)

    class Meta:
        ordering = ["-starts_on", "-id"]
        indexes = [models.Index(fields=["kind", "starts_on", "ends_on"])]

    def __str__(self) -> str:
        return f"close {self.period}"


class ClosedFigures(AppendOnlyModel):
    """The trial balance of a closed month as it stood when it closed
    (finance review F7): the month's net per fund and account, on each
    basis, in cents. The month close compares every closed month with the
    figures the books give now, so a change that would move a closed month
    is found. A close from before 0.12x gets its figures the first time the
    check runs (``backfilled``)."""

    close = models.OneToOneField(PeriodClose, on_delete=models.PROTECT, related_name="figures")
    # {basis: {"fund|account": net debit cents}}; zero nets left out.
    figures = models.JSONField(default=dict)
    backfilled = models.BooleanField(default=False)
    recorded_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"closed figures #{self.pk}"


class GLMappingChange(AppendOnlyModel):
    """An income or expense account in Accounting setup changed to another
    account while months are closed (finance review F7): the new account is
    used from ``effective_from`` (the first day after the last closed
    month); earlier postings keep the account they had, so closed months
    never change."""

    key = models.CharField(max_length=40)
    old_account = models.CharField(max_length=160)
    new_account = models.CharField(max_length=160)
    effective_from = models.DateField()
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    changed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["effective_from", "id"]

    def __str__(self) -> str:
        return f"account change #{self.pk}"


class PeriodReopenRequest(AppendOnlyModel):
    close = models.ForeignKey(PeriodClose, on_delete=models.PROTECT, related_name="reopen_requests")
    reason = models.TextField()
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-requested_at", "-id"]

    def __str__(self) -> str:
        return f"reopen request #{self.pk}"


class PeriodReopenDecision(AppendOnlyModel):
    request = models.OneToOneField(
        PeriodReopenRequest, on_delete=models.PROTECT, related_name="decision"
    )
    approved = models.BooleanField()
    note = models.TextField(blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"reopen decision #{self.pk}"


class ExceptionNote(AppendOnlyModel):
    """A close exception explained (D70): a known difference on an account, a
    late fee deliberately waived, a warning acknowledged. A money difference
    (``amount_cents`` not zero), or a note the manager recorded, counts only
    once a different board member agrees."""

    period = models.CharField(max_length=8)
    check_key = models.CharField(max_length=30)
    item = models.CharField(max_length=40, blank=True)
    amount_cents = models.BigIntegerField(default=0)
    reason = models.TextField()
    # False when a board member noted something that moves no money (a
    # waived late fee, an acknowledged warning): it counts at once.
    needs_agreement = models.BooleanField(default=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-recorded_at", "-id"]
        indexes = [models.Index(fields=["period", "check_key"])]

    def __str__(self) -> str:
        return f"exception note #{self.pk}"


class ExceptionAgreement(AppendOnlyModel):
    note = models.OneToOneField(ExceptionNote, on_delete=models.PROTECT, related_name="agreement")
    agreed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    agreed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"exception agreement #{self.pk}"


class CloseRun(AppendOnlyModel):
    """One evaluation of a period's checks by the automatic close (D70), kept
    so My items and the package show what was found and when."""

    kind = models.CharField(max_length=5, choices=PeriodKind.choices)
    period = models.CharField(max_length=8)
    ran_at = models.DateTimeField(default=timezone.now)
    passed = models.BooleanField()
    closed = models.BooleanField(default=False)
    blocking = models.PositiveIntegerField(default=0)
    warnings = models.PositiveIntegerField(default=0)
    results = models.JSONField(default=list)

    class Meta:
        ordering = ["-ran_at", "-id"]

    def __str__(self) -> str:
        return f"close run {self.period}"


def _package_key(instance, filename):
    import uuid

    return f"books/packages/{uuid.uuid4().hex}"


class YearEndPackage(AppendOnlyModel):
    """A year-end package (D71): the .zip as built, stored privately under a
    random key, with its manifest and the keyed signature."""

    fiscal_year = models.PositiveSmallIntegerField()
    year_closed = models.BooleanField()
    file = models.FileField(upload_to=_package_key, max_length=200)
    size = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    manifest = models.JSONField(default=dict)
    signature = models.CharField(max_length=64)
    file_count = models.PositiveIntegerField()
    skipped_count = models.PositiveIntegerField(default=0)
    automatic = models.BooleanField(default=False)
    built_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    built_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-built_at", "-id"]

    def __str__(self) -> str:
        return f"year-end package FY{self.fiscal_year}"


# --- Accrual basis (D138) -------------------------------------------------------------------------


class Basis(models.TextChoices):
    ACCRUAL = "accrual", "Accrual"
    MODIFIED_CASH = "modified_cash", "Modified cash"


class AccrualKind(models.TextChoices):
    APPROVED = "approved", "Invoice approved: expense against accounts payable"
    REVERSED = "reversed", "Invoice voided or declined: the approval reversed"


class InvoiceAccrual(AppendOnlyModel):
    """A vendor invoice in the accrual books (D138). On approval the cost is
    an expense (by the invoice's category and fund) against accounts payable,
    or, for an invoice covering a period, a prepaid expense spread evenly over
    those months (computed from this row, never posted month by month); the
    payment clears accounts payable against cash. A voided or declined
    invoice gets a reversing row (``reverses``). The modified cash view never
    reads these rows. Everything the books need is frozen here at approval."""

    invoice = models.ForeignKey("operations.Invoice", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=8, choices=AccrualKind.choices)
    posted_on = models.DateField()
    # The invoice's date (the cost's date); posted_on differs only when that
    # month is closed or before the books' start (``reference`` says so).
    incurred_on = models.DateField()
    amount_cents = models.BigIntegerField()
    expense_account = models.CharField(max_length=160)
    fund = models.CharField(max_length=10, choices=Fund.choices)
    # The liability the cost is owed under until paid: empty is 2100 Accounts
    # payable (every row before D-ADVANCES); a reimbursement claim is owed to
    # the board or committee member who paid it (2150, ``funds``).
    payable_account = models.CharField(max_length=160, blank=True, default="")
    # A prepaid invoice: the first month it covers and how many months.
    covers_from = models.DateField(null=True, blank=True)
    covers_months = models.PositiveSmallIntegerField(null=True, blank=True)
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by"
    )
    reference = models.CharField(max_length=160, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["posted_on", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0), name="invoice_accrual_positive"
            ),
            models.UniqueConstraint(
                fields=["invoice"],
                condition=models.Q(kind="approved"),
                name="invoice_accrual_once_per_invoice",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(covers_from__isnull=True, covers_months__isnull=True)
                    | models.Q(
                        covers_from__isnull=False,
                        covers_months__gte=1,
                        covers_months__lte=60,
                    )
                ),
                name="invoice_accrual_coverage_whole",
            ),
        ]

    def __str__(self) -> str:
        return f"invoice accrual #{self.pk}"


class ReportingBasisChange(AppendOnlyModel):
    """A proposal to change the official reporting basis from a fiscal year
    on (D138): a board member proposes, with the citation (the board
    resolution, the preparer's advice); a different board member agrees,
    both with a fresh second factor. Only for the next fiscal year, never
    for one under way or closed. The newest agreed change in force wins."""

    fiscal_year = models.PositiveSmallIntegerField()
    basis = models.CharField(max_length=14, choices=Basis.choices)
    citation = models.CharField(max_length=200)
    note = models.CharField(max_length=500, blank=True)
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-proposed_at", "-id"]

    def __str__(self) -> str:
        return f"reporting basis change #{self.pk}"


class ReportingBasisDecision(AppendOnlyModel):
    change = models.OneToOneField(
        ReportingBasisChange, on_delete=models.PROTECT, related_name="decision"
    )
    agreed = models.BooleanField()
    note = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"reporting basis decision #{self.pk}"


class BooksStartRequest(AppendOnlyModel):
    """A board member asks to start the books where the history ends (owner,
    2026-11-29: the override of the opening-balance lock needs a second
    board member). What they saw is kept: the batch, the last month, the
    closings, the start and each account's new figure (the split). A
    different board member confirms with a fresh second factor; in initial
    setup mode the asker completes it alone (D112)."""

    batch = models.ForeignKey("ledger.HistoricBatch", on_delete=models.PROTECT, related_name="+")
    last_month = models.DateField()
    old_start = models.DateField(null=True, blank=True)
    new_start = models.DateField()
    closings = models.JSONField(default=dict)
    # One per account: connection_id, fund, old_cents, new_cents.
    accounts = models.JSONField(default=list)
    # The plan's key when asked: a change before the confirmation stops it.
    plan_key = models.CharField(max_length=300)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-requested_at", "-id"]

    def __str__(self) -> str:
        return f"books start request #{self.pk}"

    def split(self) -> dict[int, int]:
        return {int(a["connection_id"]): int(a["new_cents"]) for a in self.accounts}


class BooksStartDecision(AppendOnlyModel):
    """Confirmed by a different board member (or alone in setup mode), or
    declined; the asker declining withdraws it."""

    request = models.OneToOneField(
        BooksStartRequest, on_delete=models.PROTECT, related_name="decision"
    )
    approved = models.BooleanField()
    note = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"books start decision #{self.pk}"


class HistoryCloseRequest(AppendOnlyModel):
    """D-HISTORY-CLOSE (owner 2026-12-15): a board member asks to close every
    month and fiscal year up to ``through`` (first day of the last month) in
    one go, so the portal's books start fresh and the history is reference
    only, closed outside the portal. What they saw is kept (the months, the
    years, the months of the portal's books with open exceptions); a
    different board member confirms (alone in initial setup mode, D112)."""

    through = models.DateField()
    months = models.JSONField(default=list)  # ["2019-01", ...]
    years = models.JSONField(default=list)  # ["FY2019", ...]
    plan_key = models.CharField(max_length=300)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-requested_at", "-id"]

    def __str__(self) -> str:
        return f"history close request #{self.pk}"


class HistoryCloseDecision(AppendOnlyModel):
    """Confirmed (the periods closed, how=past) or declined; the asker
    declining withdraws it."""

    request = models.OneToOneField(
        HistoryCloseRequest, on_delete=models.PROTECT, related_name="decision"
    )
    approved = models.BooleanField()
    how = models.CharField(max_length=8, blank=True)  # "agreed" / "alone" when approved
    note = models.CharField(max_length=500, blank=True)
    closed_months = models.PositiveIntegerField(default=0)
    closed_years = models.PositiveIntegerField(default=0)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"history close decision #{self.pk}"


class BooksStartFromHistory(AppendOnlyModel):
    """The books started where the historic import ends (owner, 2026-11-29):
    one board action moves the books' start to the end of the last historic
    month and records each account's opening balance from that month's
    imported closing balances. The evidence is the historic batch; the old
    start and every old and new figure stay here, and each account's new
    figure is a new ``OpeningBalance`` (never an edit)."""

    request = models.OneToOneField(
        BooksStartRequest, on_delete=models.PROTECT, related_name="record"
    )
    batch = models.ForeignKey("ledger.HistoricBatch", on_delete=models.PROTECT, related_name="+")
    # First day of the last historic month; the new start is its last day
    # (balances as at the end of that day, so the books cover the next month).
    last_month = models.DateField()
    old_start = models.DateField(null=True, blank=True)
    new_start = models.DateField()
    # The Accounting setup figure before (the primary account's carries on).
    old_cash_cents = models.BigIntegerField(default=0)
    # fund -> the last historic month's closing balance, in cents.
    closings = models.JSONField(default=dict)
    # One per account: connection_id, fund, old_cents, new_cents, opening_id.
    accounts = models.JSONField(default=list)
    # Who confirmed it (the asker is on the request).
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-recorded_at", "-id"]

    def __str__(self) -> str:
        return f"books start from history #{self.pk}"
