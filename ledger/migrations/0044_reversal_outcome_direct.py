"""A proposal closed when its entry is reversed directly (0.54.0 BUG-007)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0043_account_adjustment_credits"),
    ]

    operations = [
        migrations.AlterField(
            model_name="chargereversaldecision",
            name="outcome",
            field=models.CharField(
                choices=[
                    ("approved", "Approved"),
                    ("refused", "Refused"),
                    ("withdrawn", "Withdrawn"),
                    ("direct", "Reversed directly"),
                ],
                max_length=10,
            ),
        ),
    ]
