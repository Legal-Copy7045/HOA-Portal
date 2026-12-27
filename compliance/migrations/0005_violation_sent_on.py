from django.db import migrations, models
from django.db.models.functions import TruncDate


def already_sent(apps, schema_editor):
    """A notice recorded before this counted its days from that day: its letter keeps them."""
    violations = apps.get_model("compliance", "Violation").objects.filter(noticed_at__isnull=False)
    violations.update(sent_on=TruncDate("noticed_at"))


class Migration(migrations.Migration):
    dependencies = [("compliance", "0004_violation_hearing")]

    operations = [
        migrations.AddField(
            model_name="violation",
            name="sent_on",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RunPython(already_sent, migrations.RunPython.noop),
    ]
