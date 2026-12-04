"""Every request's single kind and place become a one-item list (0.71.0).

Only ``ArcRequest`` is rewritten. ``ArcRequestRevision`` is append-only (a
database trigger refuses any change), so earlier wording keeps its single
value in the old columns and reads as a one-item list (``arc.choices``). The
old columns stay on both tables, as the record of what was first entered.
"""

from django.db import migrations


def carry_over(apps, schema_editor):
    ArcRequest = apps.get_model("arc", "ArcRequest")
    for req in ArcRequest.objects.all().only("pk", "project_type", "location"):
        kinds = [req.project_type.strip()] if req.project_type.strip() else []
        places = [req.location] if req.location else []
        if kinds or places:
            ArcRequest.objects.filter(pk=req.pk).update(project_types=kinds, locations=places)


class Migration(migrations.Migration):
    dependencies = [
        ("arc", "0015_multiple_types_and_locations"),
    ]

    operations = [
        migrations.RunPython(carry_over, migrations.RunPython.noop),
    ]
