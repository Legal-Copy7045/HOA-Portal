"""The accrual reporting basis (D138): invoice accruals and the official
basis by fiscal year, all append-only; nothing is dated into a closed month."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

from core.append_only import append_only_trigger_operations


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0035_signing_capacity"),
        ("operations", "0015_invoice_accrual_details"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ReportingBasisChange",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("fiscal_year", models.PositiveSmallIntegerField()),
                (
                    "basis",
                    models.CharField(
                        choices=[
                            ("accrual", "Accrual"),
                            ("modified_cash", "Modified cash"),
                        ],
                        max_length=14,
                    ),
                ),
                ("citation", models.CharField(max_length=200)),
                ("note", models.CharField(blank=True, max_length=500)),
                (
                    "proposed_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "proposed_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["-proposed_at", "-id"],
            },
        ),
        migrations.CreateModel(
            name="ReportingBasisDecision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("agreed", models.BooleanField()),
                ("note", models.CharField(blank=True, max_length=500)),
                ("decided_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "change",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="decision",
                        to="ledger.reportingbasischange",
                    ),
                ),
                (
                    "decided_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="InvoiceAccrual",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            (
                                "approved",
                                "Invoice approved: expense against accounts payable",
                            ),
                            (
                                "reversed",
                                "Invoice voided or declined: the approval reversed",
                            ),
                        ],
                        max_length=8,
                    ),
                ),
                ("posted_on", models.DateField()),
                ("incurred_on", models.DateField()),
                ("amount_cents", models.BigIntegerField()),
                ("expense_account", models.CharField(max_length=160)),
                (
                    "fund",
                    models.CharField(
                        choices=[
                            ("operating", "Operating fund"),
                            ("reserve", "Reserve fund"),
                        ],
                        max_length=10,
                    ),
                ),
                ("covers_from", models.DateField(blank=True, null=True)),
                (
                    "covers_months",
                    models.PositiveSmallIntegerField(blank=True, null=True),
                ),
                ("reference", models.CharField(blank=True, max_length=160)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "invoice",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="operations.invoice",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "reverses",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reversed_by",
                        to="ledger.invoiceaccrual",
                    ),
                ),
            ],
            options={
                "ordering": ["posted_on", "id"],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("amount_cents__gt", 0)),
                        name="invoice_accrual_positive",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("kind", "approved")),
                        fields=("invoice",),
                        name="invoice_accrual_once_per_invoice",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("covers_from__isnull", True),
                                ("covers_months__isnull", True),
                            ),
                            models.Q(
                                ("covers_from__isnull", False),
                                ("covers_months__gte", 1),
                                ("covers_months__lte", 60),
                            ),
                            _connector="OR",
                        ),
                        name="invoice_accrual_coverage_whole",
                    ),
                ],
            },
        ),
        *append_only_trigger_operations("ledger_invoiceaccrual"),
        *append_only_trigger_operations("ledger_reportingbasischange"),
        *append_only_trigger_operations("ledger_reportingbasisdecision"),
        migrations.RunSQL(
            'CREATE TRIGGER "ledger_invoiceaccrual_books_closed" BEFORE INSERT ON '
            '"ledger_invoiceaccrual" FOR EACH ROW '
            "EXECUTE FUNCTION ledger_books_refuse_closed('posted_on');",
            reverse_sql='DROP TRIGGER IF EXISTS "ledger_invoiceaccrual_books_closed" '
            'ON "ledger_invoiceaccrual";',
        ),
    ]
