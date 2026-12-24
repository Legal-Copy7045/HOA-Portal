from django.db import migrations, models


def keep_begun(apps, schema_editor):
    """0036 kept the checklist of the drafts someone had begun, but not of one saved with
    only a summary or a rating (#574): those keep today's now."""
    Inspection = apps.get_model("operations", "Inspection")
    begun = Inspection.objects.filter(state="draft", checklist__isnull=True).filter(
        ~models.Q(summary="") | ~models.Q(rating="")
    )
    for inspection in begun.select_related("plan"):
        inspection.checklist = inspection.plan.checklist
        inspection.places = [p.name for p in inspection.plan.places.all()]
        inspection.save(update_fields=["checklist", "places"])


class Migration(migrations.Migration):
    dependencies = [
        ("operations", "0041_volunteer_yes_ended"),
    ]

    operations = [
        migrations.RunPython(keep_begun, migrations.RunPython.noop),
    ]
