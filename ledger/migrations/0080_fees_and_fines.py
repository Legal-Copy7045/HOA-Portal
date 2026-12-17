# Fees and fines (D-FEES, owner 2026-12-17): each owner fee may have its own
# budget income line, and the returned-check fee has its own income account.

import calendar
import datetime

from django.db import migrations, models

NEW_ACCOUNT = "4120 Returned check fees"
KEY = "returned_check_fee"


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
    """Returned-check fees posted in months already closed stay on the other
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
        ("ledger", "0079_finance_fix2"),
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
                ],
                help_text="Income lines: actuals come from the ledger.",
                max_length=16,
            ),
        ),
        migrations.RunPython(keep_closed_months, migrations.RunPython.noop),
    ]
