from django.db import migrations, models


class Migration(migrations.Migration):
    """A paper statement after a failed email, kept apart from the month's own (#520)."""

    dependencies = [
        ("ledger", "0087_former_owner_notice_again"),
    ]

    operations = [
        migrations.AlterField(
            model_name="formerownernotice",
            name="kind",
            field=models.CharField(
                choices=[
                    ("statement_email", "Statement email"),
                    ("statement", "Paper statement"),
                    ("statement_again", "Paper statement after a failed email"),
                    ("first", "First delinquency notice"),
                    ("second", "Second delinquency notice"),
                    ("final", "Final notice before referral"),
                ],
                max_length=16,
            ),
        ),
    ]
