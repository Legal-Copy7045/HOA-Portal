"""Request a transfer to a new owner (0.88.0, owner 2026-12-08).

The owners on the deed tell the board their home is being sold: a new
account change request action ``transfer`` with the expected closing date
(``settlement_date``); the board records the sale with Transfer to new
owner, which closes the request.

Profile photo (owner 2026-12-08): ``ContactProfile.photo``,
``photo_updated_at`` and ``directory_show_photo`` (off by default).

Also (owner 2026-12-08: "If the HO hasn't opted into email, then we should
mail everything, including statements"): paper statements are always on, so
the rule ``statements.paper_frequency`` lost its "off" choice. A stored "off"
becomes "monthly" (what the portal now does), with a note and a history row.
"""

from django.db import migrations, models
from django.utils import timezone

import community.models

NOTE = (
    "0.88.0: paper statements are always on for owners without email (owner "
    "2026-12-08); the former Off became Every month."
)


def off_to_monthly(apps, schema_editor):
    GoverningRule = apps.get_model("community", "GoverningRule")
    History = apps.get_model("community", "HistoricalGoverningRule")
    for row in GoverningRule.objects.filter(key="statements.paper_frequency", value="off"):
        row.value = "monthly"
        row.notes = (row.notes + "\n" if row.notes else "") + NOTE
        row.save(update_fields=["value", "notes", "updated_at"])
        History.objects.create(
            id=row.pk,
            key=row.key,
            value=row.value,
            citation=row.citation,
            notes=row.notes,
            updated_by_id=None,
            updated_at=row.updated_at,
            history_date=timezone.now(),
            history_change_reason="0.88.0 paper statements always on",
            history_type="~",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0046_one_delivery_choice"),
    ]

    operations = [
        migrations.AddField(
            model_name="accountchangerequest",
            name="settlement_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="accountchangerequest",
            name="action",
            field=models.CharField(
                choices=[
                    ("add", "Add someone"),
                    ("remove", "Remove someone"),
                    ("add_owner", "Add an owner on the deed"),
                    ("remove_owner", "Remove an owner from the deed"),
                    ("rename_owner", "Change an owner's name"),
                    ("transfer", "Sale to a new owner"),
                ],
                max_length=12,
            ),
        ),
        migrations.RunPython(off_to_monthly, migrations.RunPython.noop),
        # Profile photo (owner 2026-12-08): the person's own, private.
        migrations.AddField(
            model_name="contactprofile",
            name="photo",
            field=models.FileField(
                blank=True, max_length=200, upload_to=community.models._photo_key
            ),
        ),
        migrations.AddField(
            model_name="contactprofile",
            name="photo_updated_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="contactprofile",
            name="directory_show_photo",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="historicalcontactprofile",
            name="directory_show_photo",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="historicalcontactprofile",
            name="photo",
            field=models.TextField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name="historicalcontactprofile",
            name="photo_updated_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
