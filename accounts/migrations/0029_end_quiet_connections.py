from datetime import timedelta

from django.db import migrations
from django.db.models import Q
from django.utils import timezone


def end_quiet(apps, schema_editor):
    """The quiet limit goes from 24 hours to 7 days with this release. A connection that had
    run out under the old one was never marked, so it would come back: it is ended here."""
    grants = apps.get_model("accounts", "ConnectorGrant").objects
    now = timezone.now()
    grants.filter(ended_at__isnull=True).filter(
        Q(expires_at__lte=now) | Q(last_used_at__lte=now - timedelta(hours=24))
    ).update(ended_at=now, ended_reason="expired")


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0028_connector_renewal"),
    ]

    operations = [
        migrations.RunPython(end_quiet, migrations.RunPython.noop),
    ]
