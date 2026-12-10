"""0.91.2: why the update agent's last release check failed (System status),
so a failed fetch no longer leaves "Last checked" frozen without a reason."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0044_release_preview"),
    ]

    operations = [
        migrations.AddField(
            model_name="updatestatus",
            name="check_error",
            field=models.CharField(blank=True, db_default="", default="", max_length=200),
        ),
    ]
