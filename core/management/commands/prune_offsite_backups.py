"""Remove off-site backups the retention counts no longer keep (D118). Run by
the server's agent for "Remove old backups". The bucket's lock (D31) may refuse
a deletion; that is counted and left, never worked around."""

from django.core.management.base import BaseCommand

from core import backup_points, backup_schedule, offsite

# As many as the server removes of its own copies in one run (infra/poc/prune-backups.sh):
# the rest goes on the next nights, so a wrong setting can still be put right.
MAX_REMOVE_PER_RUN = 31


class Command(BaseCommand):
    help = "Remove off-site backups beyond the retention counts (the lock may refuse some)."

    def handle(self, *args, **opts):
        if not offsite.configured():
            self.stdout.write("Off-site: not set up, nothing to remove.")
            return
        with offsite.same_storage():
            self._remove()

    def _remove(self):
        try:
            stamps, kept, parts = offsite.listed()
        except offsite.OffsiteError as exc:
            self.stdout.write(f"Off-site list not read: {exc}")
            raise SystemExit(1) from exc
        # Safety backups sent before the mark went with them (0.174) carry it on the server only.
        kept |= {p.stamp for p in backup_points.inventory()["local"] if p.kept}
        due = backup_schedule.unfinished("offsite", stamps, parts, kept)
        due += backup_schedule.plan_for("offsite", stamps, kept)
        removed = refused = 0
        handled = 0
        for stamp in due:
            done, locked = offsite.remove_backup(stamp)
            handled += 1
            removed += done
            refused += locked
            # What the lock keeps doesn't count, or it would hold up the others for good.
            if removed >= MAX_REMOVE_PER_RUN:
                break
        later = len(due) - handled
        self.stdout.write(
            f"Off-site: {len(stamps)} backups, {removed} removed, {refused} kept by the "
            "bucket's lock." + (f" {later} more are left for the next runs." if later else "")
        )
