# D-PAPERFEE + D-FEES (0.129.0): the paper statement fee (0.128.0, posted as
# an other charge to 4910) gets its own income account and budget source.

import calendar
import datetime

from django.db import migrations, models

NEW_ACCOUNT = "4920 Paper statement fees"
KEY = "paper_fee"


def _other_charge_account(AccountingSetup) -> str:
    """The account other owner charges post to today (AccountingSetup.accounts
    as of this migration): the saved line, else 4900 for a setup saved before
    0.52.0, else the standard 4910."""
    setup = AccountingSetup.objects.filter(pk=1).first()
    if setup is None:
        return "4910 Other owner charges"
    for line in (setup.gl_accounts or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "other_charge" and value.strip():
            return value.strip()[:80]
    return "4900 Other owner charges"


def keep_closed_months(apps, schema_editor):
    """Paper statement fees posted in months already closed stay on the other
    owner charges account (finance review F7: closed months never change);
    the new account applies from the first open day, as if a board member
    had changed the account in Accounting setup."""
    PeriodClose = apps.get_model("ledger", "PeriodClose")
    PeriodReopenDecision = apps.get_model("ledger", "PeriodReopenDecision")
    AccountingSetup = apps.get_model("ledger", "AccountingSetup")
    GLMappingChange = apps.get_model("ledger", "GLMappingChange")
    reopened = set(
        PeriodReopenDecision.objects.filter(approved=True).values_list(
            "request__close_id", flat=True
        )
    )
    latest = {}
    for close in PeriodClose.objects.filter(kind="month").order_by("id"):
        latest[close.period] = close
    own = sorted(k for k, c in latest.items() if c.pk not in reopened and c.how != "past")
    if not own or GLMappingChange.objects.filter(key=KEY).exists():
        return
    year, month = (int(x) for x in own[-1].split("-"))
    first_open = datetime.date(
        year, month, calendar.monthrange(year, month)[1]
    ) + datetime.timedelta(days=1)
    old = _other_charge_account(AccountingSetup)
    if old == NEW_ACCOUNT:
        return
    GLMappingChange.objects.create(
        key=KEY, old_account=old, new_account=NEW_ACCOUNT, effective_from=first_open
    )


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0081_check_fee"),
    ]

    operations = [
        migrations.AlterField(
            model_name="budgetline",
            name="income_source",
            field=models.CharField(
                blank=True,
                choices=[
                    ("assessments", "Assessments"),
                    ("resale_fees", "Resale certificate fees"),
                    ("other", "Other income"),
                    ("special", "Special assessment"),
                    ("capital", "Capital contributions"),
                    ("late_fees", "Late fees"),
                    ("interest", "Interest on overdue balances"),
                    ("collection_costs", "Collection costs recovered"),
                    ("returned_checks", "Returned check fees"),
                    ("card_surcharge", "Credit card surcharges"),
                    ("check_fees", "Check payment fees"),
                    ("paper_fees", "Paper statement fees"),
                ],
                help_text="Income lines: actuals come from the ledger.",
                max_length=16,
            ),
        ),
        migrations.RunPython(keep_closed_months, migrations.RunPython.noop),
    ]
