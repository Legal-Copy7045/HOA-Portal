import re

from django.db import migrations, models

# Draft budgets made before 0.101 carried the capital contribution as "Other
# income", which lowered the operating assessment (owner 2026-12-12). A draft's
# income line named for it, or for account 4600, is re-tagged; adopted budgets
# are kept as adopted.
CAPITAL = re.compile(r"capital contribution|^\s*4600\b", re.IGNORECASE)


def tag_capital(apps, schema_editor):
    BudgetLine = apps.get_model("ledger", "BudgetLine")
    for line in BudgetLine.objects.filter(
        budget__status="draft", kind="income", income_source="other"
    ):
        if CAPITAL.search(line.name or ""):
            BudgetLine.objects.filter(pk=line.pk).update(income_source="capital")


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0071_resale_answers_per_certificate"),
    ]

    operations = [
        migrations.AddField(
            model_name="budget",
            name="keep_current_assessment",
            field=models.BooleanField(default=True),
        ),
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
                ],
                help_text="Income lines: actuals come from the ledger.",
                max_length=16,
            ),
        ),
        migrations.RunPython(tag_capital, migrations.RunPython.noop),
    ]
