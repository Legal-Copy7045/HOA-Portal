"""Historic data (D129): the association's figures from before the portal's
books, imported from management company reports in the exchange format v2
(v1 still accepted; docs/historic-import-format.md, D139).

A separate layer: nothing here is a ledger entry, a GL entry or a bank line,
and every page that shows these figures marks them "unaudited, from
management company reports". Every table is append-only (model, trigger and
runtime role, rule 5): an upload is evidence, a batch records one import, a
row's value changes only by a new version made from an accepted correction,
and a category mapping changes by a newer mapping row.

Imported by ``ledger/models.py`` so Django registers these models in the
ledger app.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel

UNAUDITED = "Unaudited, from management company reports"


class HistoricFile(models.TextChoices):
    LINES = "lines", "Income and spending lines"
    BALANCES = "balances", "Bank balances at month end"
    BUDGETS = "budgets", "Budget lines"
    COLLECTIONS = "collections", "Collections by month"
    RECONCILING = "reconciling", "Reconciling items at month end"


class Basis(models.TextChoices):
    """The reporting basis a package states (format v2); v1 states none."""

    ACCRUAL = "accrual", "Accrual basis"
    MODIFIED_CASH = "modified_cash", "Modified cash basis"
    NOT_STATED = "not_stated", "Basis not stated"


class MapSide(models.TextChoices):
    INCOME = "income", "Income"
    EXPENSE = "expense", "Spending"


def _upload_key(instance, filename):
    return f"historic/uploads/{uuid.uuid4().hex}"


class HistoricUpload(AppendOnlyModel):
    """One uploaded package (.zip or .xlsx), kept privately as the evidence
    of what was imported: random key, streamed to finance readers only after
    the permission and scan checks. Never removed."""

    class Kind(models.TextChoices):
        ZIP = "zip", "Package (.zip of CSV files)"
        XLSX = "xlsx", "Excel workbook"

    file = models.FileField(upload_to=_upload_key, max_length=200)
    kind = models.CharField(max_length=4, choices=Kind.choices)
    original_filename = models.CharField(max_length=200)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    scan_result = models.CharField(max_length=16)
    # The manifest as checked (format, version, period, per-file row counts and
    # SHA-256, source and generator labels): no personal data by the format.
    manifest = models.JSONField(default=dict)
    period_start = models.CharField(max_length=7)
    period_end = models.CharField(max_length=7)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-uploaded_at", "-id"]

    def __str__(self) -> str:
        return f"historic upload #{self.pk}"


class HistoricUploadScan(AppendOnlyModel):
    """A later malware scan of an upload ("Check again"); the newest wins."""

    upload = models.ForeignKey(HistoricUpload, on_delete=models.PROTECT, related_name="scans")
    result = models.CharField(max_length=16)
    scanner = models.CharField(max_length=50)
    scanned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-scanned_at", "-id"]

    def __str__(self) -> str:
        return f"historic scan {self.result}"


class HistoricBatch(AppendOnlyModel):
    """One import of an upload, by a board member: what it added, skipped,
    queued as corrections and did not find. One per upload."""

    upload = models.OneToOneField(HistoricUpload, on_delete=models.PROTECT, related_name="batch")
    sha256 = models.CharField(max_length=64)
    period_start = models.CharField(max_length=7)
    period_end = models.CharField(max_length=7)
    # The basis the package's manifest states (format v2), else "not stated".
    basis = models.CharField(max_length=16, choices=Basis.choices, default=Basis.NOT_STATED)
    # Numbers only: {"new": n, "skipped": n, "corrections": n, "pending": n,
    # "not_in_export": n, "files": {file: {...}}}.
    counts = models.JSONField(default=dict)
    committed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    committed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-committed_at", "-id"]

    def __str__(self) -> str:
        return f"historic import #{self.pk}"


class HistoricRecord(AppendOnlyModel):
    """One version of one row of the package, identified by its stable
    ``row_id``. Version 1 comes from the batch that first brought the row;
    each later version from an accepted correction (the earlier version
    stays on record). The current value is the highest version."""

    file = models.CharField(max_length=12, choices=HistoricFile.choices)
    row_id = models.CharField(max_length=160)
    version = models.PositiveSmallIntegerField(default=1)
    batch = models.ForeignKey(HistoricBatch, on_delete=models.PROTECT, related_name="records")
    correction = models.OneToOneField(
        "ledger.HistoricCorrection",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="new_version",
    )
    # The row's values as checked: text as written, amounts in integer cents,
    # counts as integers.
    values = models.JSONField(default=dict)
    # First day of the row's month (lines, balances, collections); budgets
    # carry their fiscal year and month in ``values``.
    month = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["file", "month", "row_id", "version"]
        constraints = [
            models.UniqueConstraint(
                fields=["file", "row_id", "version"], name="historic_record_version_unique"
            ),
        ]
        indexes = [models.Index(fields=["file", "row_id"], name="historic_record_row")]

    def __str__(self) -> str:
        return f"historic {self.file} row v{self.version}"


class HistoricCorrection(AppendOnlyModel):
    """A later package gave different values for a row already imported:
    nothing is overwritten. A board member accepts it (a new version with a
    reason) or rejects it (``HistoricCorrectionDecision``)."""

    batch = models.ForeignKey(HistoricBatch, on_delete=models.PROTECT, related_name="corrections")
    file = models.CharField(max_length=12, choices=HistoricFile.choices)
    row_id = models.CharField(max_length=160)
    # The version this correction would replace.
    current = models.ForeignKey(HistoricRecord, on_delete=models.PROTECT, related_name="+")
    values = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"historic correction #{self.pk}"


class HistoricCorrectionDecision(AppendOnlyModel):
    correction = models.OneToOneField(
        HistoricCorrection, on_delete=models.PROTECT, related_name="decision"
    )
    accepted = models.BooleanField()
    reason = models.TextField(blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"historic correction decision #{self.pk}"


class HistoricCategoryMap(AppendOnlyModel):
    """Where a source category (``category_code``, income or spending) goes in
    the chart of accounts. The newest row for a code is the mapping; it is
    remembered for every later package."""

    side = models.CharField(max_length=8, choices=MapSide.choices)
    category_code = models.CharField(max_length=60)
    account = models.CharField(max_length=80)
    mapped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    mapped_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["side", "category_code", "-mapped_at", "-id"]
        indexes = [models.Index(fields=["side", "category_code"], name="historic_map_code")]

    def __str__(self) -> str:
        return f"historic mapping {self.side}:{self.category_code}"


class HistoricMonthBasis(AppendOnlyModel):
    """The reporting basis of an imported month (D139): recorded by each
    import for the months its package has figures for. A package that states
    its basis records it (the newest stated basis wins); a version 1 package
    records "not stated" only for months that have no basis yet."""

    batch = models.ForeignKey(HistoricBatch, on_delete=models.PROTECT, related_name="bases")
    month = models.DateField()
    basis = models.CharField(max_length=16, choices=Basis.choices)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["month", "created_at", "id"]
        indexes = [models.Index(fields=["month"], name="historic_basis_month")]

    def __str__(self) -> str:
        return f"historic month basis {self.month:%Y-%m}"


class HistoricDifferenceNote(AppendOnlyModel):
    """A board member noted a fund's unexplained month-end difference (the
    bank against the books after the reconciling items) with a reason, e.g.
    rounding. A note never changes any figure: it is not a plug. It holds
    for the difference it was made on (``difference_cents``); if a later
    import or correction changes that difference, the month shows as not
    noted again. One record per fund and month noted, even in a batch."""

    upload = models.ForeignKey(HistoricUpload, on_delete=models.PROTECT, related_name="notes")
    month = models.DateField()
    fund = models.CharField(max_length=10)
    difference_cents = models.BigIntegerField()
    basis = models.CharField(max_length=16, choices=Basis.choices)
    reason = models.TextField()
    rounding = models.BooleanField(default=False)
    noted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    noted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["month", "fund", "-noted_at", "-id"]
        indexes = [models.Index(fields=["month", "fund"], name="historic_note_month")]

    def __str__(self) -> str:
        return f"historic difference note {self.month:%Y-%m} {self.fund}"


class InsightAccountFlag(AppendOnlyModel):
    """Finance insights (D130): an income account the board marks as one-off
    (an initiation fee, an insurance payout), shown apart from regular income
    in the trends. The newest row for an account wins."""

    account = models.CharField(max_length=80)
    one_off = models.BooleanField()
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    set_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["account", "-set_at", "-id"]

    def __str__(self) -> str:
        return "insight account flag"
