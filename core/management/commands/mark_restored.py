"""Note that this database was just restored from a backup (core/restored.py).

    python manage.py mark_restored --backup 2026-12-24T0715Z

``restore-portal.sh`` runs this itself once the backup is loaded. Until the
portal has asked the payment service for the payments made since that
backup, automatic payments charge nothing new and the reminders, late fees
and scheduled emails to owners wait, so nobody is charged twice or chased
for a payment the restored records have forgotten.
"""

from django.core.management.base import BaseCommand, CommandError

from core import restored
from core.backup_points import STAMP_RE


class Command(BaseCommand):
    help = "Hold automatic payments and reminders after a restore from a backup."

    def add_arguments(self, parser):
        parser.add_argument("--backup", required=True, help="The restored backup's time stamp.")

    def handle(self, *args, **opts):
        stamp = opts["backup"]
        if not STAMP_RE.fullmatch(stamp or ""):
            raise CommandError("Give --backup as the backup's time stamp, e.g. 2026-12-24T0715Z.")
        restored.mark(stamp)
        self.stdout.write(
            f"Marked as restored from the backup of {stamp}: automatic payments and reminders "
            "wait until the payments made since then are known."
        )
