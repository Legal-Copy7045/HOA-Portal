# D194 (owner 2026-12-09): a home's document may go with the home. Follows the
# resale branch's 0016 (repointed at the 0.89.0 merge, so the chain has one leaf).

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0016_governing_amended_through"),
    ]

    operations = [
        migrations.AddField(
            model_name="document",
            name="transfers_with_lot",
            field=models.BooleanField(default=False),
        ),
    ]
