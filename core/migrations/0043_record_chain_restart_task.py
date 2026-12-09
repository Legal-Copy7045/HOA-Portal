"""0.88.0 (after 0042_free_disk_task; both kinds in the choices): Server tasks -> Start a new records integrity run (a new record chain run after a
known schema change, core.chain_restarts) and the reason typed with it."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0042_free_disk_task"),
    ]

    operations = [
        migrations.AddField(
            model_name="hosttask",
            name="reason",
            field=models.CharField(blank=True, db_default="", default="", max_length=300),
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
                ],
                max_length=30,
            ),
        ),
    ]
