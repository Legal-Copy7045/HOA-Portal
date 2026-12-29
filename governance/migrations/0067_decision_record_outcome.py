from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("governance", "0066_packet_agenda_items"),
    ]

    operations = [
        migrations.AddField(
            model_name="boarddecision",
            name="record_outcome",
            field=models.CharField(blank=True, db_default="", max_length=32),
        ),
    ]
