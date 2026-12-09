# 0.89.0 (owner 2026-12-09, D192): the resale certificate's item 11 answer for the
# home, and the issuer as the signatory (name, capacity, authority, method, the
# issued file's SHA-256 and its seal).

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0068_capital_contribution_system_recorded"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="resalerequest",
            name="unit_conditions_answer",
            field=models.CharField(
                blank=True,
                choices=[("none_known", "None known"), ("stated", "Known: stated below")],
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="unit_conditions",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="issued_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="issuer_name",
            field=models.CharField(blank=True, max_length=150),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="issuer_capacity",
            field=models.CharField(blank=True, max_length=300),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="issuer_capacity_kind",
            field=models.CharField(blank=True, max_length=12),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="issuer_authority",
            field=models.CharField(blank=True, max_length=300),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="issued_method",
            field=models.CharField(blank=True, max_length=16),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="issued_sha256",
            field=models.CharField(blank=True, db_index=True, max_length=64),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="sealed",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="resalerequest",
            name="seal_certificate_sha256",
            field=models.CharField(blank=True, max_length=64),
        ),
    ]
