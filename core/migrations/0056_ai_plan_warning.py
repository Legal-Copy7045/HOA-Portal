"""D-AI-PAID-KEY-OLDER: the older readers of papers ask for a paid Gemini key too. A portal
already in use is warned first, from the day this update is installed; a new one never read a
paper on an unconfirmed key, so it gets no row and asks at once."""

import django.utils.timezone
from django.db import migrations, models

from core.append_only import append_only_trigger_operations


def begin_the_warning(apps, schema_editor):
    if apps.get_model("accounts", "User").objects.filter(last_login__isnull=False).exists():
        apps.get_model("core", "AIPlanWarning").objects.create()


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0055_service_invoices"),
        ("accounts", "0021_weather_units"),
    ]

    operations = [
        migrations.CreateModel(
            name="AIPlanWarning",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={"ordering": ["id"]},
        ),
        migrations.RunPython(begin_the_warning, migrations.RunPython.noop, elidable=False),
        *append_only_trigger_operations("core_aiplanwarning"),
    ]
