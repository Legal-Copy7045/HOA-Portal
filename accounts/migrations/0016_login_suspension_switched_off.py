# BUG-001 / BUG-004 (0.65.0 security review): a suspension records whether it
# switched the login off, and whether its suspender is unknown (carried over
# a demo reseed). Rows written before this migration did switch the login off
# (the suspension was the only way the portal switched one off), so they get
# True; new rows say it explicitly.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0015_login_suspension"),
    ]

    operations = [
        migrations.AddField(
            model_name="loginstatusevent",
            name="switched_off",
            field=models.BooleanField(default=True),
        ),
        migrations.AlterField(
            model_name="loginstatusevent",
            name="switched_off",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="loginstatusevent",
            name="suspender_unknown",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="loginstatusevent",
            name="kind",
            field=models.CharField(
                choices=[
                    ("suspended", "Suspended"),
                    ("confirmed", "Emergency suspension confirmed"),
                    ("lifted", "Suspension lifted"),
                    ("auto_lifted", "Lifted automatically (not confirmed within 24 hours)"),
                    ("removal_proposed", "Removal proposed"),
                    ("removal_approved", "Removed"),
                    ("removal_declined", "Removal declined"),
                    (
                        "removal_lapsed",
                        "Removal proposal lapsed (not approved within 7 days)",
                    ),
                    ("lift_agreed", "Lift agreed (a second board member lifts it)"),
                ],
                max_length=20,
            ),
        ),
    ]
