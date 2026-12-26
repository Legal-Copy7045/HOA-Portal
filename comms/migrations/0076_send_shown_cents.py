from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("comms", "0075_mail_prices"),
    ]

    operations = [
        migrations.AddField(
            model_name="servicesend",
            name="shown_cents",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
    ]
