"""BUG-012 (0.48.0 review): an install upgrading to D111 keeps the behaviour
it had. High is the portal's behaviour before D111, so a database that already
has people or homes, and no recorded level, records High; a fresh install (an
empty database) has no row and starts at the Medium default."""

from django.conf import settings
from django.db import migrations


def keep_existing_installs_at_high(apps, schema_editor):
    level_change = apps.get_model("core", "SecurityLevelChange")
    if level_change._base_manager.exists():
        return  # a level was already chosen
    user = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    lot = apps.get_model("community", "Lot")
    if not (user._base_manager.exists() or lot._base_manager.exists()):
        return  # a fresh install: the Medium default
    level_change._base_manager.create(level="high", previous="")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0022_backup_schedule_and_label"),
        ("community", "0027_time_zone_and_logo"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(keep_existing_installs_at_high, migrations.RunPython.noop),
    ]
