"""D-APPEAL-CLEAR (owner 2026-12-24): decisions made from now on carry the
plain denial and appeal wording and the appeal date fixed with them; letters of
earlier decisions print as they were sent."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("arc", "0027_decision_notice_ack_box")]

    operations = [
        migrations.AddField(
            model_name="decision",
            name="plain_appeal",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="decision",
            name="appeal_by",
            field=models.DateField(blank=True, null=True),
        ),
    ]
