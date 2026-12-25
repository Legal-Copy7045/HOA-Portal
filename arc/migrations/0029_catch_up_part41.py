from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("arc", "0028_decision_plain_appeal"),
    ]

    operations = [
        migrations.AddField(
            model_name="signoffresponse",
            name="ask_round",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
    ]
