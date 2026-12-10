"""0.90.0 (D198): System status -> Use preview. The preview a test system may
install (the agent's check, UpdateStatus.preview), the tag and commit a
request copies from it, and the install_preview server task."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0043_record_chain_restart_task"),
    ]

    operations = [
        migrations.AddField(
            model_name="hosttask",
            name="preview_commit",
            field=models.CharField(blank=True, db_default="", default="", max_length=40),
        ),
        migrations.AddField(
            model_name="hosttask",
            name="preview_tag",
            field=models.CharField(blank=True, db_default="", default="", max_length=40),
        ),
        migrations.AddField(
            model_name="updatestatus",
            name="preview",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="hosttask",
            name="kind",
            field=models.CharField(
                choices=[
                    ("backup", "Take a backup"),
                    ("restore_drill", "Restore drill"),
                    ("restore_drill_offsite", "Restore drill from the off-site copy"),
                    ("offsite_lock_check", "Check the off-site lock"),
                    ("harden_host", "Re-apply host security"),
                    ("health_check", "Run the health checks"),
                    ("reseed_demo", "Reseed with demo data"),
                    ("restart_app", "Restart the portal"),
                    ("restore_backup", "Restore from a backup"),
                    ("prune_backups", "Remove old backups"),
                    ("rotate_secret_key", "Rotate the Django secret key"),
                    ("rotate_db_password", "Rotate the database passwords"),
                    ("rotate_kek", "Rotate the key-encryption key"),
                    ("replace_tunnel_token", "Replace the Cloudflare tunnel token"),
                    ("restore_secret_key", "Bring back an earlier secret key"),
                    ("tunnel_orphans", "Disconnect an extra tunnel container"),
                    ("files_to_r2", "Move files to Cloudflare R2"),
                    ("files_to_local", "Move files back to the server"),
                    ("files_remove_local", "Remove the local copies of files"),
                    ("repair_agent", "Repair the update agent"),
                    ("repair_health_timer", "Repair the health check timer"),
                    ("recovery_kit", "Make a recovery kit"),
                    ("restore_kit", "Restore from a recovery kit"),
                    ("livepatch_on", "Turn on Livepatch"),
                    ("livepatch_off", "Detach Ubuntu Pro"),
                    ("reboot_server", "Restart the server"),
                    ("test_alert", "Send a test alert"),
                    ("dr_test", "Disaster recovery test"),
                    ("send_test_copy", "Send a masked copy to test"),
                    ("refresh_test_copy", "Refresh from production copy"),
                    ("update_log", "Show the last update log"),
                    ("make_production", "Make this the production site"),
                    ("free_disk", "Free disk space"),
                    ("restart_record_chain", "Start a new records integrity run"),
                    ("install_preview", "Use a preview of the next release"),
                ],
                max_length=30,
            ),
        ),
    ]
