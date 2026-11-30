"""The monthly assessment per home, effective-dated (D146): two append-only
tables, and today's amount (rule ``dues.monthly_cents``) carried over as the
first row so nothing changes on upgrade."""

import datetime

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

from core.append_only import append_only_trigger_operations

CARRIED_FROM = datetime.date(2000, 1, 1)


def carry_today(apps, schema_editor):
    GoverningRule = apps.get_model("community", "GoverningRule")
    AssessmentRate = apps.get_model("ledger", "AssessmentRate")
    row = GoverningRule.objects.filter(key="dues.monthly_cents").first()
    value = (row.value if row else "").strip()
    if not value.isdigit() or int(value) <= 0:
        return
    AssessmentRate.objects.create(
        amount_cents=int(value),
        effective_month=CARRIED_FROM,
        source="carried",
        citation=row.citation[:200],
    )


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0031_short_name"),
        ("governance", "0026_signing_capacity"),
        ("ledger", "0041_journal_entries_and_chargebacks"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="AssessmentRate",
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
                ("amount_cents", models.PositiveIntegerField()),
                ("effective_month", models.DateField()),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("carried", "The amount in effect before scheduling"),
                            ("rule", "Community settings"),
                            ("budget", "Budget adoption"),
                            ("restated", "Budget restatement"),
                        ],
                        max_length=10,
                    ),
                ),
                ("citation", models.CharField(blank=True, max_length=200)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "budget",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="ledger.budget",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "resolution",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="governance.resolution",
                    ),
                ),
            ],
            options={
                "ordering": ["effective_month", "created_at", "id"],
            },
        ),
        migrations.CreateModel(
            name="AssessmentRateCancel",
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
                ("reason", models.CharField(max_length=300)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "cancelled_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "rate",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="cancellation",
                        to="ledger.assessmentrate",
                    ),
                ),
            ],
            options={
                "ordering": ["created_at", "id"],
            },
        ),
        migrations.AddConstraint(
            model_name="assessmentrate",
            constraint=models.CheckConstraint(
                condition=models.Q(("effective_month__day", 1)),
                name="assessment_rate_first_of_month",
            ),
        ),
        # Append-only (CLAUDE.md rule 5): triggers here, grants by core.db_roles.
        *append_only_trigger_operations("ledger_assessmentrate"),
        *append_only_trigger_operations("ledger_assessmentratecancel"),
        migrations.RunPython(carry_today, migrations.RunPython.noop),
    ]
