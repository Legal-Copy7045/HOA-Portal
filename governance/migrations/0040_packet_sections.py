# D197 (0.90.0): the owner packet published with each board packet (the
# board's choice per meeting) and the "your packet is ready" notice, once.
# Slot 0040: 0038 and 0039 belong to the live-meeting branch; at integration
# this depends on the last of those.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("governance", "0037_packet_auditor_copy"),
    ]

    operations = [
        migrations.AddField(
            model_name="meeting",
            name="owner_packet_with_board",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="meeting",
            name="packet_ready_notified_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
