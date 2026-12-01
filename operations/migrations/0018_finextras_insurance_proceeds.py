"""Insurance claim money received into the books (0.55): the coded bank line."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0051_finextras_models"),
        ("operations", "0017_invoiceux_spend_controls"),
    ]

    operations = [
        migrations.AddField(
            model_name="insurancemoney",
            name="gl_entry",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="insurance_money",
                to="ledger.glentry",
            ),
        ),
    ]
