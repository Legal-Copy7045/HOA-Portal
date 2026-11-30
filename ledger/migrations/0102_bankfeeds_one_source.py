"""The one-source rule of D146, once 0101 has moved the data: an
association bank account is fed by one connection's account or by statement
files only, a connection's account feeds one association account, and a
connection lists each of its accounts once."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0101_bankfeeds_connections"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="bankconnection",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("feed__isnull", True), ("provider", "file")),
                    models.Q(
                        ("feed__isnull", False),
                        ("provider__in", ("simplefin", "stripe_fa")),
                        models.Q(("external_account_id", ""), _negated=True),
                    ),
                    _connector="OR",
                ),
                name="bank_connection_one_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="bankconnection",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("feed__isnull", False),
                    models.Q(("status", "disconnected"), _negated=True),
                ),
                fields=("feed", "external_account_id"),
                name="bank_connection_fed_once",
            ),
        ),
        migrations.AddConstraint(
            model_name="simplefinaccount",
            constraint=models.UniqueConstraint(
                fields=("feed", "external_id"), name="feed_account_once_per_connection"
            ),
        ),
    ]
