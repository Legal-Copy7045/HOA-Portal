from django.db import migrations, models


def ask_before_replacing(apps, schema_editor):
    """Whether a person wrote the motion of an item from before this was kept
    is not known: it counts as theirs, so its words are never replaced and
    whoever sends it is asked to check them when the figures changed."""
    apps.get_model("governance", "AgendaItem").objects.exclude(source_fingerprint="").update(
        motion_reworded=True
    )


class Migration(migrations.Migration):
    dependencies = [
        ("governance", "0059_vote_records"),
    ]

    operations = [
        migrations.AddField(
            model_name="agendaitem",
            name="motion_reworded",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.RunPython(ask_before_replacing, migrations.RunPython.noop),
    ]
