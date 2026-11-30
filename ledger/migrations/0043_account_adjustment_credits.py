"""The manager's credits on an owner's account become proposals a board
member approves (owner decision 2026-11-30, D146 addendum B): a proposal is
a reversal of a charge or a credit of an amount. The tables stay
append-only (trigger and grants from 0042)."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0031_short_name"),
        ("ledger", "0042_charge_reversal_requests"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="chargereversalrequest",
            name="amount_cents",
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="chargereversalrequest",
            name="kind",
            field=models.CharField(
                choices=[
                    ("reversal", "Reverse a charge"),
                    ("credit", "Credit the account"),
                ],
                default="reversal",
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="chargereversalrequest",
            name="entry",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="reversal_requests",
                to="ledger.ledgerentry",
            ),
        ),
        migrations.AddConstraint(
            model_name="chargereversalrequest",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("amount_cents__isnull", True),
                        ("entry__isnull", False),
                        ("kind", "reversal"),
                    ),
                    models.Q(
                        ("amount_cents__gt", 0),
                        ("entry__isnull", True),
                        ("kind", "credit"),
                    ),
                    _connector="OR",
                ),
                name="charge_reversal_request_kind_fields",
            ),
        ),
    ]
