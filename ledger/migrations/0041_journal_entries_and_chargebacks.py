"""Adjusting journal entries and charge-backs (0.54.0): all append-only; an
approved entry, a journal proposal and a charge-back are never dated into a
closed month (the D70 trigger)."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

from core.append_only import append_only_trigger_operations

CLOSED = [
    ("ledger_journalentry", "entry_on"),
    ("ledger_journaldecision", "posted_on"),
    ("ledger_chargeback", "charge_on"),
]


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0031_short_name"),
        ("ledger", "0040_chart_of_accounts"),
        ("operations", "0015_invoice_accrual_details"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ChargeBack",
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
                ("amount_cents", models.BigIntegerField()),
                ("description", models.CharField(max_length=160)),
                (
                    "citation_kind",
                    models.CharField(
                        choices=[
                            ("declaration", "Declaration"),
                            ("bylaws", "Bylaws"),
                            ("policy", "Board policy or resolution"),
                        ],
                        max_length=12,
                    ),
                ),
                ("citation", models.CharField(max_length=160)),
                ("charge_on", models.DateField()),
                (
                    "proposed_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "account",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="community.account",
                    ),
                ),
                (
                    "invoice",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="operations.invoice",
                    ),
                ),
                (
                    "lot",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="community.lot",
                    ),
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
            name="ChargeBackDecision",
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
                    "outcome",
                    models.CharField(
                        choices=[
                            ("approved", "Approved"),
                            ("refused", "Refused"),
                            ("withdrawn", "Withdrawn"),
                        ],
                        max_length=10,
                    ),
                ),
                ("note", models.CharField(blank=True, max_length=500)),
                ("alone", models.BooleanField(default=False)),
                ("decided_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "chargeback",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="decision",
                        to="ledger.chargeback",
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
                (
                    "entry",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="ledger.ledgerentry",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="JournalEntry",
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
                ("entry_on", models.DateField()),
                ("reason", models.TextField()),
                (
                    "basis",
                    models.CharField(
                        choices=[
                            ("both", "Both bases"),
                            ("accrual", "Accrual basis only"),
                        ],
                        default="both",
                        max_length=8,
                    ),
                ),
                ("total_cents", models.BigIntegerField()),
                ("entered_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "entered_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "reverses",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reversals",
                        to="ledger.journalentry",
                    ),
                ),
            ],
            options={
                "ordering": ["-entry_on", "-id"],
            },
        ),
        migrations.CreateModel(
            name="JournalDecision",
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
                    "outcome",
                    models.CharField(
                        choices=[
                            ("approved", "Approved"),
                            ("refused", "Refused"),
                            ("withdrawn", "Withdrawn"),
                        ],
                        max_length=10,
                    ),
                ),
                ("note", models.CharField(blank=True, max_length=500)),
                ("posted_on", models.DateField(blank=True, null=True)),
                ("alone", models.BooleanField(default=False)),
                ("decided_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "decided_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "entry",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="decision",
                        to="ledger.journalentry",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="JournalLine",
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
                ("position", models.PositiveSmallIntegerField()),
                ("account", models.CharField(max_length=160)),
                ("account_kind", models.CharField(blank=True, max_length=10)),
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
                ("debit_cents", models.BigIntegerField(default=0)),
                ("credit_cents", models.BigIntegerField(default=0)),
                ("memo", models.CharField(blank=True, max_length=200)),
                (
                    "entry",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="ledger.journalentry",
                    ),
                ),
            ],
            options={
                "ordering": ["entry_id", "position"],
            },
        ),
        migrations.AddConstraint(
            model_name="chargeback",
            constraint=models.CheckConstraint(
                condition=models.Q(("amount_cents__gt", 0)), name="chargeback_positive"
            ),
        ),
        migrations.AddConstraint(
            model_name="chargebackdecision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("entry__isnull", False), ("outcome", "approved")),
                    models.Q(
                        models.Q(("outcome", "approved"), _negated=True),
                        ("entry__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="chargeback_decision_entry_when_approved",
            ),
        ),
        migrations.AddConstraint(
            model_name="journalentry",
            constraint=models.CheckConstraint(
                condition=models.Q(("total_cents__gt", 0)),
                name="journal_entry_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="journaldecision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("outcome", "approved"), ("posted_on__isnull", False)),
                    models.Q(
                        models.Q(("outcome", "approved"), _negated=True),
                        ("posted_on__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="journal_decision_posted_when_approved",
            ),
        ),
        migrations.AddConstraint(
            model_name="journalline",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("credit_cents", 0), ("debit_cents__gt", 0)),
                    models.Q(("credit_cents__gt", 0), ("debit_cents", 0)),
                    _connector="OR",
                ),
                name="journal_line_one_side",
            ),
        ),
        migrations.AddConstraint(
            model_name="journalline",
            constraint=models.UniqueConstraint(
                fields=("entry", "position"), name="journal_line_position"
            ),
        ),
        *append_only_trigger_operations("ledger_journalentry"),
        *append_only_trigger_operations("ledger_journalline"),
        *append_only_trigger_operations("ledger_journaldecision"),
        *append_only_trigger_operations("ledger_chargeback"),
        *append_only_trigger_operations("ledger_chargebackdecision"),
        *[
            migrations.RunSQL(
                f'CREATE TRIGGER "{table}_books_closed" BEFORE INSERT ON "{table}" FOR EACH ROW '
                f"EXECUTE FUNCTION ledger_books_refuse_closed('{column}');",
                reverse_sql=f'DROP TRIGGER IF EXISTS "{table}_books_closed" ON "{table}";',
            )
            for table, column in CLOSED
        ],
    ]
