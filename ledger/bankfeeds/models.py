"""Models of the SimpleFIN feed and of statement import (D123), imported by
``ledger/models.py`` so they belong to the ledger app.

Never stored: a full account or routing number (last four digits only), the
SimpleFIN Access URL (Keys and connections holds it, sealed), or bank text in
audit metadata.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyError, AppendOnlyModel


class FeedProvider(models.TextChoices):
    """The kinds of bank connection (D148): each reads bank lines, never
    moves money."""

    SIMPLEFIN = "simplefin", "SimpleFIN Bridge"
    STRIPE_FA = "stripe_fa", "Stripe financial account"


class FeedConnection(models.Model):
    """A named bank connection (D148): one provider login (a SimpleFIN Setup
    Token's bank login, or a Stripe account's read-only key) whose credential
    is its own entry on Keys and connections (``credential``: the service
    key, e.g. ``simplefin`` or ``stripe_fa_1``). Several may be set up at
    once; each association bank account (``BankConnection``) is fed by at
    most one account of one connection. The credential itself is never here."""

    name = models.CharField(max_length=80)
    provider = models.CharField(max_length=10, choices=FeedProvider.choices)
    credential = models.CharField(max_length=40)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    removed_at = models.DateTimeField(null=True, blank=True)
    # A demo dataset's connection (D-RESEED): never reads a bank, whatever
    # key is saved, and is never kept by a reseed.
    demo = models.BooleanField(default=False, db_default=False)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            # One live connection per credential entry on Keys and connections.
            models.UniqueConstraint(
                fields=["credential"],
                condition=models.Q(removed_at__isnull=True),
                name="feed_connection_one_live_per_credential",
            )
        ]

    def __str__(self) -> str:
        return f"bank connection #{self.pk}"

    @property
    def label(self) -> str:
        return f"{self.name} ({self.get_provider_display()})"


class SimpleFINAccount(models.Model):
    """An account a bank connection reports (SimpleFIN Bridge, or a Stripe
    financial account since D148), as last seen: what the board chooses from
    when linking it to an association bank account. A mirror of the
    provider (refreshed on every fetch), never money."""

    feed = models.ForeignKey(
        FeedConnection, null=True, blank=True, on_delete=models.PROTECT, related_name="accounts"
    )
    external_id = models.CharField(max_length=255)
    name = models.CharField(max_length=80)
    org_name = models.CharField(max_length=80, blank=True)
    last_four = models.CharField(max_length=4, blank=True)
    currency = models.CharField(max_length=10, blank=True)
    balance_cents = models.BigIntegerField(null=True, blank=True)
    balance_on = models.DateField(null=True, blank=True)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    # False once the bridge stops listing it.
    listed = models.BooleanField(default=True)
    # What the provider says about the account that the board should know,
    # e.g. a Stripe financial account's deposit-insurance eligibility.
    note = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["org_name", "name", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(last_four__regex=r"^[0-9]{0,4}$"),
                name="simplefin_account_last_four_only",
            ),
            models.UniqueConstraint(
                fields=["feed", "external_id"], name="feed_account_once_per_connection"
            ),
        ]

    def __str__(self) -> str:
        return f"SimpleFIN account #{self.pk}"

    @property
    def label(self) -> str:
        tail = f" ··{self.last_four}" if self.last_four else ""
        org = f" ({self.org_name})" if self.org_name else ""
        return f"{self.name}{tail}{org}"


# The account a connection reports, whatever its provider (D148).
FeedAccount = SimpleFINAccount


class FetchKind(models.TextChoices):
    SYNC = "sync", "Daily or manual sync"
    ACCOUNTS = "accounts", "Account list refreshed"
    TEST = "test", "Keys and connections test"
    CLAIM = "claim", "Setup token claimed"


class BankFeedFetch(AppendOnlyModel):
    """One request to SimpleFIN Bridge: when, what for, and how it went.
    Counts the day's requests (the bridge allows only a few) and is what
    System status shows when the feed fails. Never the Access URL; the
    bridge's own messages only cleaned, masked and capped."""

    kind = models.CharField(max_length=10, choices=FetchKind.choices)
    at = models.DateTimeField(default=timezone.now)
    ok = models.BooleanField()
    code = models.CharField(max_length=40, blank=True)
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    window_start = models.DateField(null=True, blank=True)
    window_end = models.DateField(null=True, blank=True)
    accounts = models.PositiveIntegerField(default=0)
    new_lines = models.PositiveIntegerField(default=0)
    pending_lines = models.PositiveIntegerField(default=0)
    skipped_lines = models.PositiveIntegerField(default=0)
    # Feed lines left out because a statement file already put the same
    # line (account, date and amount, counted) in the books.
    covered_lines = models.PositiveIntegerField(default=0)
    bridge_errors = models.PositiveIntegerField(default=0)
    message = models.CharField(max_length=200, blank=True)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The connection asked (D148); empty on rows from before 0.55, which were
    # all the first SimpleFIN connection's.
    feed = models.ForeignKey(
        FeedConnection, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["at"])]

    def __str__(self) -> str:
        return f"SimpleFIN fetch #{self.pk}"


class ImportKind(models.TextChoices):
    CSV = "csv", "CSV file"
    XLSX = "xlsx", "Excel file (XLSX)"
    OFX = "ofx", "OFX/QFX file"
    PDF = "pdf", "PDF statement (read by Gemini)"


class ImportStatus(models.TextChoices):
    MAPPING = "mapping", "Columns to choose"
    PREVIEW = "preview", "Waiting for a person to confirm"
    COMMITTED = "committed", "Imported"
    DISCARDED = "discarded", "Discarded"


# Once an import is committed (or discarded) its record is final (SEC-005):
# the model refuses changes here, a trigger refuses them in the database
# (migration 0031), and the runtime role may never delete an import.
FINAL_STATUSES = ("committed", "discarded")


class StatementImportQuerySet(models.QuerySet):
    def update(self, **kwargs):
        if self.filter(status__in=FINAL_STATUSES).exists():
            raise AppendOnlyError("A committed or discarded statement import cannot be changed")
        return super().update(**kwargs)

    def delete(self):
        raise AppendOnlyError("Statement imports are kept with their file")


class StatementImportLineQuerySet(models.QuerySet):
    def _refuse_committed(self, what: str) -> None:
        if self.filter(statement__status="committed").exists():
            raise AppendOnlyError(f"The lines of a committed statement import cannot be {what}")

    def update(self, **kwargs):
        self._refuse_committed("changed")
        return super().update(**kwargs)

    def delete(self):
        self._refuse_committed("deleted")
        return super().delete()

    def bulk_update(self, objs, fields, batch_size=None):
        self._refuse_committed("changed")
        return super().bulk_update(objs, fields, batch_size=batch_size)


class StatementImport(models.Model):
    """One uploaded statement file for one association bank account. The
    original file is kept as its evidence (an Attachment, checked, scanned
    and stored privately); its lines wait in a preview until a person
    confirms them. A committed import is never changed again."""

    connection = models.ForeignKey(
        "ledger.BankConnection", on_delete=models.PROTECT, related_name="imports"
    )
    kind = models.CharField(max_length=5, choices=ImportKind.choices)
    status = models.CharField(
        max_length=10, choices=ImportStatus.choices, default=ImportStatus.MAPPING
    )
    mapping = models.JSONField(default=dict, blank=True)
    # A statement's own figures (PDF, OFX): its period and balances.
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    opening_cents = models.BigIntegerField(null=True, blank=True)
    closing_cents = models.BigIntegerField(null=True, blank=True)
    # A PDF that does not balance may be committed only once a person says
    # lines are missing from it, with a note (and the difference).
    missing_marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    missing_note = models.CharField(max_length=300, blank=True)
    # The period the person says the file covers (optional; a PDF's own
    # period is read from it): lines outside it are a warning to confirm.
    chosen_start = models.DateField(null=True, blank=True)
    chosen_end = models.DateField(null=True, blank=True)
    skipped = models.PositiveIntegerField(default=0)
    new_lines = models.PositiveIntegerField(default=0)
    duplicates = models.PositiveIntegerField(default=0)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(default=timezone.now)
    committed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    committed_at = models.DateTimeField(null=True, blank=True)

    objects = StatementImportQuerySet.as_manager()

    class Meta:
        ordering = ["-uploaded_at", "-id"]

    def __str__(self) -> str:
        return f"statement import #{self.pk}"

    def save(self, *args, **kwargs) -> None:
        if (
            not self._state.adding
            and type(self)._base_manager.filter(pk=self.pk, status__in=FINAL_STATUSES).exists()
        ):
            raise AppendOnlyError("A committed or discarded statement import cannot be changed")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Statement imports are kept with their file.")


class StatementImportLine(models.Model):
    """A line read from the file, waiting in the preview. ``duplicate_of``
    is the bank line it repeats (same bank id, or same date, amount and
    description); duplicates are left out unless a person includes one."""

    statement = models.ForeignKey(StatementImport, on_delete=models.CASCADE, related_name="lines")
    row = models.PositiveIntegerField()
    page = models.PositiveSmallIntegerField(null=True, blank=True)
    posted_on = models.DateField()
    amount_cents = models.BigIntegerField()
    description = models.CharField(max_length=200, blank=True)
    check_number = models.CharField(max_length=12, blank=True)
    balance_cents = models.BigIntegerField(null=True, blank=True)
    bank_id = models.CharField(max_length=255)
    duplicate_of = models.ForeignKey(
        "ledger.BankTransaction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # "same": the same bank id, or the same date, amount, description and
    # check number (counted, so two identical lines are two); "possible": the
    # same date and amount as a feed line whose text differs. Neither is ever
    # dropped silently: a person includes or leaves out each one.
    duplicate_kind = models.CharField(max_length=8, blank=True)
    duplicate_in_file = models.BooleanField(default=False)
    problem = models.CharField(max_length=120, blank=True)
    include = models.BooleanField(default=True)

    objects = StatementImportLineQuerySet.as_manager()

    class Meta:
        ordering = ["row", "id"]

    def __str__(self) -> str:
        return f"import line #{self.pk}"

    def save(self, *args, **kwargs) -> None:
        if self._committed():
            raise AppendOnlyError("The lines of a committed statement import cannot be changed")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self._committed():
            raise AppendOnlyError("The lines of a committed statement import cannot be deleted")
        return super().delete(*args, **kwargs)

    def _committed(self) -> bool:
        return StatementImport._base_manager.filter(
            pk=self.statement_id, status="committed"
        ).exists()


class StatementMapping(models.Model):
    """The columns chosen for an account's CSV or Excel files, remembered so
    the next file from the same bank needs no choosing."""

    connection = models.ForeignKey(
        "ledger.BankConnection", on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=5, choices=ImportKind.choices)
    mapping = models.JSONField(default=dict)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["connection", "kind"], name="statement_mapping_once")
        ]

    def __str__(self) -> str:
        return f"statement mapping #{self.pk}"


# --- Committed imports and their reversal (D123, owner's addition) -----------------------


class ImportBatch(AppendOnlyModel):
    """One committed statement import, as it went into the books: the file's
    SHA-256, who confirmed it and when, and its lines' count and totals."""

    statement = models.OneToOneField(
        StatementImport, on_delete=models.PROTECT, related_name="batch"
    )
    connection = models.ForeignKey(
        "ledger.BankConnection", on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64)
    line_count = models.PositiveIntegerField()
    money_in_cents = models.BigIntegerField()
    money_out_cents = models.BigIntegerField()
    first_date = models.DateField(null=True, blank=True)
    last_date = models.DateField(null=True, blank=True)
    # The preview's warnings (dates outside the chosen period, overlap,
    # mostly duplicates) a person confirmed before importing.
    warnings = models.JSONField(default=list, blank=True)
    committed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    committed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-committed_at", "-id"]

    def __str__(self) -> str:
        return f"import batch #{self.pk}"

    @property
    def reversal_waiting(self) -> bool:
        """Someone asked to reverse it, and that is not decided yet."""
        return self.requests.filter(decision__isnull=True).exists()


class ImportReversalRequest(AppendOnlyModel):
    """A request to reverse a batch (the manager may ask; the board reverses)."""

    batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name="requests")
    reason = models.CharField(max_length=300)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-requested_at", "-id"]

    def __str__(self) -> str:
        return f"import reversal request #{self.pk}"


class ImportReversalDecision(AppendOnlyModel):
    """A reversal request the batch was not reversed for: the board refused it
    or the person who asked took it back. The request and the import stay."""

    REFUSED, WITHDRAWN = "refused", "withdrawn"
    OUTCOMES = [(REFUSED, "Refused"), (WITHDRAWN, "Withdrawn")]

    request = models.OneToOneField(
        ImportReversalRequest, on_delete=models.PROTECT, related_name="decision"
    )
    outcome = models.CharField(max_length=10, choices=OUTCOMES)
    reason = models.CharField(max_length=300)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-decided_at", "-id"]

    def __str__(self) -> str:
        return f"import reversal decision #{self.pk}"


class ImportReversal(AppendOnlyModel):
    """A whole batch reversed by a board member, with a reason: each of its
    bank lines is voided (``BankLineVoid``), their matches undone and their
    coding reversed by new records. Nothing is edited or deleted; the file
    stays as evidence."""

    batch = models.OneToOneField(ImportBatch, on_delete=models.PROTECT, related_name="reversal")
    reason = models.CharField(max_length=300)
    request = models.ForeignKey(
        ImportReversalRequest, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    lines_voided = models.PositiveIntegerField(default=0)
    matches_undone = models.PositiveIntegerField(default=0)
    entries_reversed = models.PositiveIntegerField(default=0)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reversed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-reversed_at", "-id"]

    def __str__(self) -> str:
        return f"import reversal #{self.pk}"


class BankLineVoid(AppendOnlyModel):
    """A bank line taken out of the books by a reversal: balances, matching,
    coding, duplicate checks and the close ignore it from now on."""

    transaction = models.OneToOneField(
        "ledger.BankTransaction", on_delete=models.PROTECT, related_name="void"
    )
    reversal = models.ForeignKey(ImportReversal, on_delete=models.PROTECT, related_name="voids")
    voided_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"bank line void #{self.pk}"
