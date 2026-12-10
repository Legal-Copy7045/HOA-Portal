# D197 (0.90.0): the owner packet published with each board packet (the
# board's choice per meeting), the "your packet is ready" notice, once, a
# recused member's own copy, and workflow files bundled per item.
# Built as 0040 after governance 0037; at integration (0.90.0) it follows the
# live meeting's 0038_live_meeting_090 and is numbered 0039.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("governance", "0038_live_meeting_090"),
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
        migrations.AddField(
            model_name="meetingpacket",
            name="member",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="meetingpacket",
            name="item_files",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AlterField(
            model_name="meetingpacket",
            name="variant",
            field=models.CharField(
                choices=[
                    ("board", "Board packet"),
                    ("owner", "Owner packet"),
                    ("auditor", "Board packet (without the executive session)"),
                    ("recused", "Board packet (your copy, without your own matter)"),
                ],
                max_length=8,
            ),
        ),
    ]
