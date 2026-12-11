"""D-AUTOINSTALL: test systems may install each new release by themselves.
Database defaults, so the update agent's tolerant statements work before and
after these columns exist (an update pulls the agent before it migrates)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0045_updatestatus_check_error"),
    ]

    operations = [
        migrations.AddField(
            model_name="updatestatus",
            name="auto_install",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="updatestatus",
            name="auto_install_commit",
            field=models.CharField(blank=True, db_default="", default="", max_length=40),
        ),
        migrations.AddField(
            model_name="updatestatus",
            name="auto_requested",
            field=models.BooleanField(db_default=False, default=False),
        ),
    ]
