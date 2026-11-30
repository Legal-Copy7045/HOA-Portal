"""Several bank connections at once (D146, 0.55): a named ``FeedConnection``
per provider login, each with its own entry on Keys and connections; every
association bank account linked to one connection's account or to statement
import only. An install with the single SimpleFIN feed becomes one connection
named "SimpleFIN" that keeps the credential entry ``simplefin`` already saved
(nothing is typed again); its mirrored accounts and fed bank accounts are
linked to it. The constraints follow in 0102 (after the data is moved)."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

LEGACY_NAME = "SimpleFIN"
LEGACY_CREDENTIAL = "simplefin"


def existing_simplefin_to_connection(apps, schema_editor):
    FeedConnection = apps.get_model("ledger", "FeedConnection")
    SimpleFINAccount = apps.get_model("ledger", "SimpleFINAccount")
    BankConnection = apps.get_model("ledger", "BankConnection")
    CredentialChange = apps.get_model("core", "CredentialChange")
    fed = BankConnection.objects.filter(provider="simplefin")
    in_use = (
        SimpleFINAccount.objects.exists()
        or fed.exists()
        or CredentialChange.objects.filter(service=LEGACY_CREDENTIAL).exists()
    )
    if not in_use:
        return  # an install set up only in .env gets its connection on first use
    conn = FeedConnection.objects.create(
        name=LEGACY_NAME, provider="simplefin", credential=LEGACY_CREDENTIAL
    )
    SimpleFINAccount.objects.filter(feed__isnull=True).update(feed=conn)
    # A row marked SimpleFIN without the bridge's account id never had a
    # source: it is a statement-file account (the one-source rule, 0102).
    fed.filter(external_account_id="").update(provider="file")
    fed.exclude(external_account_id="").update(feed=conn)


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0041_journal_entries_and_chargebacks"),
        ("core", "0015_service_credentials"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="simplefinaccount",
            name="note",
            field=models.CharField(blank=True, max_length=120),
        ),
        migrations.AlterField(
            model_name="bankbalance",
            name="source",
            field=models.CharField(
                choices=[
                    ("teller", "Teller (retired feed)"),
                    ("simplefin", "SimpleFIN Bridge"),
                    ("stripe_fa", "Stripe financial account"),
                    ("ofx", "OFX/QFX file"),
                    ("csv", "CSV file"),
                    ("xlsx", "Excel file"),
                    ("pdf", "PDF statement"),
                    ("entered", "Entered from the statement"),
                ],
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="bankconnection",
            name="provider",
            field=models.CharField(
                choices=[
                    ("file", "Statement files"),
                    ("simplefin", "SimpleFIN Bridge"),
                    ("stripe_fa", "Stripe financial account"),
                ],
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="banktransaction",
            name="source",
            field=models.CharField(
                choices=[
                    ("teller", "Teller (retired feed)"),
                    ("simplefin", "SimpleFIN Bridge"),
                    ("stripe_fa", "Stripe financial account"),
                    ("ofx", "OFX/QFX file"),
                    ("csv", "CSV file"),
                    ("xlsx", "Excel file"),
                    ("pdf", "PDF statement"),
                    ("entered", "Entered from the statement"),
                ],
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name="simplefinaccount",
            name="external_id",
            field=models.CharField(max_length=255),
        ),
        migrations.CreateModel(
            name="FeedConnection",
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
                ("name", models.CharField(max_length=80)),
                (
                    "provider",
                    models.CharField(
                        choices=[
                            ("simplefin", "SimpleFIN Bridge"),
                            ("stripe_fa", "Stripe financial account"),
                        ],
                        max_length=10,
                    ),
                ),
                ("credential", models.CharField(max_length=40)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("removed_at", models.DateTimeField(blank=True, null=True)),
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
                    "removed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["name", "id"],
            },
        ),
        migrations.AddField(
            model_name="bankconnection",
            name="feed",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="bank_accounts",
                to="ledger.feedconnection",
            ),
        ),
        migrations.AddField(
            model_name="bankfeedfetch",
            name="feed",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="ledger.feedconnection",
            ),
        ),
        migrations.AddField(
            model_name="simplefinaccount",
            name="feed",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="accounts",
                to="ledger.feedconnection",
            ),
        ),
        migrations.RunPython(existing_simplefin_to_connection, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="feedconnection",
            constraint=models.UniqueConstraint(
                condition=models.Q(("removed_at__isnull", True)),
                fields=("credential",),
                name="feed_connection_one_live_per_credential",
            ),
        ),
    ]
