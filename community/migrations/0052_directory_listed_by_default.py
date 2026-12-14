"""0.108 (owner 2026-12-14): the neighbor directory lists every current
owner's name and address unless they tick "Hide my details" (property
ownership is public). New profiles start listed; a one-time data step lists
the existing ones (before go-live, so test data only). Email, phone and
photo stay opt-in and are not touched."""

from django.db import migrations, models


def list_everyone(apps, schema_editor):
    ContactProfile = apps.get_model("community", "ContactProfile")
    ContactProfile._base_manager.filter(in_directory=False).update(in_directory=True)


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0051_setup_split_steps"),
    ]

    operations = [
        migrations.AlterField(
            model_name="contactprofile",
            name="in_directory",
            field=models.BooleanField(default=True),
        ),
        migrations.AlterField(
            model_name="historicalcontactprofile",
            name="in_directory",
            field=models.BooleanField(default=True),
        ),
        migrations.RunPython(list_everyone, migrations.RunPython.noop),
    ]
