from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0061_job_log"),
    ]

    operations = [
        migrations.AddField(
            model_name="updatestatus",
            name="code_key_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="updatestatus",
            name="code_key_public",
            field=models.CharField(blank=True, db_default="", default="", max_length=200),
        ),
        migrations.AddField(
            model_name="updatestatus",
            name="code_key_state",
            field=models.CharField(blank=True, db_default="", default="", max_length=20),
        ),
    ]
