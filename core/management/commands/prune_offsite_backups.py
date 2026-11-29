"""Remove off-site backups the retention counts no longer keep (D118). Run by
the server's agent for "Remove old backups". The bucket's lock (D31) may refuse
a deletion; that is counted and left, never worked around."""

from django.core.management.base import BaseCommand

from core import backup_schedule, offsite


class Command(BaseCommand):
    help = "Remove off-site backups beyond the retention counts (the lock may refuse some)."

    def handle(self, *args, **opts):
        if not offsite.configured():
            self.stdout.write("No off-site copy set up: nothing to remove.")
            return
        try:
            stamps = offsite.stamps()
        except offsite.OffsiteError as exc:
            self.stdout.write(f"Off-site list not read: {exc}")
            raise SystemExit(1) from exc
        remove = backup_schedule.plan_for("offsite", stamps)
        removed = refused = 0
        for stamp in remove:
            done, locked = offsite.remove_backup(stamp)
            removed += done
            refused += locked
        self.stdout.write(
            f"Off-site: {len(stamps)} backups, {removed} removed, {refused} kept by the "
            "bucket's lock."
        )
