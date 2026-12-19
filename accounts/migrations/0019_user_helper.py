from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0018_phone_previous_verified_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="helper",
            field=models.CharField(blank=True, db_default="", default="", max_length=20),
        ),
        migrations.AddField(
            model_name="user",
            name="helper_asked",
            field=models.BooleanField(db_default=False, default=False),
        ),
    ]
