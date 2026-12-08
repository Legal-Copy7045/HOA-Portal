from django.db import migrations, models

CHOICES = [("strict", "Strict"), ("wording", "Show the portal's own wording")]


class Migration(migrations.Migration):
    dependencies = [
        ("community", "0042_clarity_setting"),
    ]

    operations = [
        migrations.AddField(
            model_name="communityprofile",
            name="clarity_masking",
            field=models.CharField(choices=CHOICES, default="strict", max_length=16),
        ),
        migrations.AddField(
            model_name="historicalcommunityprofile",
            name="clarity_masking",
            field=models.CharField(choices=CHOICES, default="strict", max_length=16),
        ),
    ]
