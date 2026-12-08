# Brevo as a third email provider (0.87.0): its own delivery-report cursor.
# Numbered 0050: a 0049 from the inbox-privacy branch may arrive later; the
# integration then adds a merge migration (or renumbers this one's dependency).

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("comms", "0048_test_phone"),
    ]

    operations = [
        migrations.AddField(
            model_name="emailproviderstate",
            name="brevo_cursor_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
