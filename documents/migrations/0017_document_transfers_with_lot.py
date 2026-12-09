# D194 (owner 2026-12-09): a home's document may go with the home. Numbered
# 0017 after the resale branch's 0016; until that merges it follows 0015
# (point it at 0016 when both are in, so the chain has one leaf).

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0015_records_request_documents"),
    ]

    operations = [
        migrations.AddField(
            model_name="document",
            name="transfers_with_lot",
            field=models.BooleanField(default=False),
        ),
    ]
