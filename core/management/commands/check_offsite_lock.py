"""Prove the off-site bucket refuses to delete backups (its bucket lock).

    python manage.py check_offsite_lock

Writes a tiny probe file under backups/, tries to delete it, and checks it is
still there. Exits non-zero when the delete succeeded (no lock). The result
is audited and shown on System status (Backups).
"""

from django.core.management.base import BaseCommand, CommandError

from audit.models import Channel
from audit.services import record_event
from core import credentials, offsite


class Command(BaseCommand):
    help = "Check the off-site bucket's lock stops backups being deleted."

    def handle(self, *args, **opts):
        # One reading of the keys for all of it: saved ones changed meanwhile never mix two
        # storages, nor prove one that wasn't checked (#553).
        with credentials.as_of(credentials.snapshot()):
            self._check()

    def _check(self):
        place = offsite.lock_place()
        try:
            locked = offsite.lock_probe()
        except offsite.OffsiteError as exc:
            offsite.record_lock_check(None, place)
            raise CommandError(str(exc)) from exc
        record_event(
            "system.offsite_lock_checked",
            actor=None,
            channel=Channel.CLI,
            metadata={"locked": locked},
        )
        offsite.record_lock_check(locked, place)
        if not locked:
            raise CommandError(
                "The bucket let a backup be deleted: add a bucket lock rule for the prefix "
                "backups/ (R2 -> bucket -> Settings -> Bucket lock rules), then run this again."
            )
        self.stdout.write("Locked: the bucket refused to delete a backup file.")
