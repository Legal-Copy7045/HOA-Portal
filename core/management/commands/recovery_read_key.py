"""The off-site bucket's read-only access for a recovery kit (D137), as JSON
on stdout, for the server agent only: ``server-secrets.sh recovery-kit``
sends it to a root-only file in the task's work folder, puts it in the kit
(encrypted with the passphrase) and shreds the file. Prints ``{}`` when no
read-only key is saved. Never the write key the server backs up with.

Audited by name only (``system.recovery_read_key_handed``)."""

import json

from django.core.management.base import BaseCommand
from django.views.decorators.debug import sensitive_variables

from audit.models import Channel
from audit.services import record_event
from core import credentials, offsite


class Command(BaseCommand):
    help = "Print the off-site read-only access for a recovery kit (server agent only)."

    @sensitive_variables("out")
    def handle(self, *args, **options):
        out = {}
        if offsite.read_only_configured():
            out = {
                "bucket": offsite.bucket(),
                "endpoint": offsite.endpoint(),
                "region": offsite.region(),
                "access_key_id": credentials.get("BACKUP_S3_READ_ACCESS_KEY_ID"),
                "secret_access_key": credentials.get("BACKUP_S3_READ_SECRET_ACCESS_KEY"),
            }
        record_event(
            "system.recovery_read_key_handed",
            actor=None,
            channel=Channel.CLI,
            metadata={"included": bool(out)},
        )
        self.stdout.write(json.dumps(out))
