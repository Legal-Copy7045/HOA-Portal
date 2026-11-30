"""Finance extras (0.55): loans between funds, petty cash and the reserve
study import, all append-only (triggers), petty cash receipts refused in a
closed month (the D70 trigger), and the four new bank categories."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

from core.append_only import append_only_trigger_operations


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0041_journal_entries_and_chargebacks"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="InterfundLoan",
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
                    "lender_fund",
                    models.CharField(
                        choices=[
                            ("operating", "Operating fund"),
                            ("reserve", "Reserve fund"),
                        ],
                        default="reserve",
                        max_length=10,
                    ),
                ),
                (
                    "borrower_fund",
                    models.CharField(
                        choices=[
                            ("operating", "Operating fund"),
                            ("reserve", "Reserve fund"),
                        ],
                        default="operating",
                        max_length=10,
                    ),
                ),
                ("principal_cents", models.BigIntegerField()),
                ("purpose", models.CharField(max_length=300)),
                (
                    "resolution",
                    models.CharField(
                        help_text="The board resolution approving it (number or date and title)",
                        max_length=200,
                    ),
                ),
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
            name="InterfundLoanDecision",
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
                    "decided_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "loan",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="decision",
                        to="ledger.interfundloan",
                    ),
                ),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="InterfundLoanInstallment",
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
                ("due_on", models.DateField()),
                ("amount_cents", models.BigIntegerField()),
                (
                    "loan",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="installments",
                        to="ledger.interfundloan",
                    ),
                ),
            ],
            options={
                "ordering": ["due_on", "id"],
            },
        ),
        migrations.CreateModel(
            name="InterfundLoanMovement",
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
                        choices=[("advance", "Advance"), ("repayment", "Repayment")],
                        max_length=10,
                    ),
                ),
                ("amount_cents", models.BigIntegerField()),
                ("on", models.DateField()),
                (
                    "recorded_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "borrower_entry",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="loan_borrower_side",
                        to="ledger.glentry",
                    ),
                ),
                (
                    "lender_entry",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="loan_lender_side",
                        to="ledger.glentry",
                    ),
                ),
                (
                    "loan",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="movements",
                        to="ledger.interfundloan",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["on", "id"],
            },
        ),
        migrations.CreateModel(
            name="PettyCashCount",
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
                ("counted_on", models.DateField()),
                ("cash_cents", models.BigIntegerField()),
                ("expected_cents", models.BigIntegerField()),
                ("difference_cents", models.BigIntegerField()),
                ("note", models.CharField(blank=True, max_length=300)),
                ("counted_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "counted_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["-counted_on", "-id"],
            },
        ),
        migrations.CreateModel(
            name="PettyCashReceipt",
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
                ("spent_on", models.DateField()),
                ("amount_cents", models.BigIntegerField()),
                ("account", models.CharField(max_length=160)),
                ("account_kind", models.CharField(blank=True, max_length=10)),
                ("paid_to", models.CharField(max_length=120)),
                ("description", models.CharField(max_length=300)),
                (
                    "recorded_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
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
                        to="ledger.pettycashreceipt",
                    ),
                ),
            ],
            options={
                "ordering": ["spent_on", "id"],
            },
        ),
        migrations.CreateModel(
            name="PettyCashReplenishment",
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
                ("on", models.DateField()),
                ("check_number", models.CharField(max_length=20)),
                ("amount_cents", models.BigIntegerField()),
                ("through_receipt_id", models.PositiveBigIntegerField()),
                ("receipt_count", models.PositiveIntegerField()),
                (
                    "recorded_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["on", "id"],
            },
        ),
        migrations.CreateModel(
            name="PettyCashSetup",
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
                ("float_cents", models.BigIntegerField()),
                ("from_on", models.DateField()),
                ("note", models.CharField(blank=True, max_length=300)),
                ("set_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "custodian",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "set_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["-set_at", "-id"],
            },
        ),
        migrations.CreateModel(
            name="ReserveStudyImport",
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
                ("study_name", models.CharField(max_length=160)),
                ("rows", models.JSONField(default=list)),
                (
                    "uploaded_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "uploaded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["-uploaded_at", "-id"],
            },
        ),
        migrations.CreateModel(
            name="ReserveStudyImportDecision",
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
                        choices=[("applied", "Applied"), ("discarded", "Discarded")],
                        max_length=10,
                    ),
                ),
                ("added", models.PositiveIntegerField(default=0)),
                ("changed", models.PositiveIntegerField(default=0)),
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
                    "study",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="decision",
                        to="ledger.reservestudyimport",
                    ),
                ),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.AddConstraint(
            model_name="interfundloan",
            constraint=models.CheckConstraint(
                condition=models.Q(("principal_cents__gt", 0)),
                name="interfund_loan_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="interfundloan",
            constraint=models.CheckConstraint(
                condition=models.Q(("lender_fund", models.F("borrower_fund")), _negated=True),
                name="interfund_loan_two_funds",
            ),
        ),
        migrations.AddConstraint(
            model_name="interfundloaninstallment",
            constraint=models.CheckConstraint(
                condition=models.Q(("amount_cents__gt", 0)),
                name="interfund_installment_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="interfundloanmovement",
            constraint=models.CheckConstraint(
                condition=models.Q(("amount_cents__gt", 0)),
                name="interfund_movement_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="pettycashcount",
            constraint=models.CheckConstraint(
                condition=models.Q(("cash_cents__gte", 0)),
                name="petty_cash_count_not_negative",
            ),
        ),
        migrations.AddConstraint(
            model_name="pettycashreceipt",
            constraint=models.CheckConstraint(
                condition=models.Q(("amount_cents", 0), _negated=True),
                name="petty_cash_receipt_nonzero",
            ),
        ),
        migrations.AddConstraint(
            model_name="pettycashsetup",
            constraint=models.CheckConstraint(
                condition=models.Q(("float_cents__gt", 0)),
                name="petty_cash_float_positive",
            ),
        ),
    ]


APPEND_ONLY = [
    "ledger_interfundloan",
    "ledger_interfundloaninstallment",
    "ledger_interfundloandecision",
    "ledger_interfundloanmovement",
    "ledger_pettycashsetup",
    "ledger_pettycashreceipt",
    "ledger_pettycashreplenishment",
    "ledger_pettycashcount",
    "ledger_reservestudyimport",
    "ledger_reservestudyimportdecision",
]
CATEGORIES = [
    ("insurance_proceeds", "Insurance claim proceeds", "4850 Insurance claim proceeds", "income"),
    ("petty_cash", "Petty cash (float or replenishment)", "1060 Petty cash", "asset"),
    ("interfund_loan_receivable", "Loan to another fund", "1950 Loans to other funds", "asset"),
    (
        "interfund_loan_payable",
        "Loan from another fund",
        "2950 Loans from other funds",
        "liability",
    ),
]


def _categories(apps, schema_editor):
    GLCategory = apps.get_model("ledger", "GLCategory")
    for key, name, account, kind in CATEGORIES:
        GLCategory.objects.get_or_create(
            key=key,
            defaults={"name": name, "account": account, "kind": kind, "exempt_function": False},
        )


Migration.operations += [
    op for table in APPEND_ONLY for op in append_only_trigger_operations(table)
]
Migration.operations += [
    migrations.RunSQL(
        'CREATE TRIGGER "ledger_pettycashreceipt_books_closed" BEFORE INSERT ON '
        '"ledger_pettycashreceipt" FOR EACH ROW '
        "EXECUTE FUNCTION ledger_books_refuse_closed('spent_on');",
        reverse_sql='DROP TRIGGER IF EXISTS "ledger_pettycashreceipt_books_closed" '
        'ON "ledger_pettycashreceipt";',
    ),
    migrations.RunPython(_categories, migrations.RunPython.noop),
]
