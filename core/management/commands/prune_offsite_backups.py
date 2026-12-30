"""Remove off-site backups the retention counts no longer keep (D118). Run by
the server's agent for "Remove old backups". The bucket's lock (D31) may refuse
a deletion; that is counted and left, never worked around."""

from django.core.management.base import BaseCommand
from django.db import connection

from core import backup_points, backup_schedule, offsite

# As many as the server removes of its own copies in one run (infra/poc/prune-backups.sh):
# the rest goes on the next nights, so a wrong setting can still be put right.
MAX_REMOVE_PER_RUN = 31


class Command(BaseCommand):
    help = "Remove off-site backups beyond the retention counts (the lock may refuse some)."

    def handle(self, *args, **opts):
        try:
            # A database that doesn't answer reads as "not set up" below: fail here instead.
            connection.ensure_connection()
            if not offsite.configured():
                self.stdout.write("Off-site: not set up, nothing to remove.")
                return
            with offsite.same_storage():
                self._remove()
        except Exception as exc:
            # Named by its kind only; the details follow in the task's output.
            self.stdout.write(self._failed("the off-site clean-up failed", type(exc).__name__))
            raise

    def _stop(self, what, exc):
        """The first line that begins so is what the task's result shows (infra/poc/host-tasks.sh);
        prune-backups.sh adds no words of its own to it, and doesn't try again."""
        self.stdout.write(self._failed(what, exc))
        raise SystemExit(1) from exc

    @staticmethod
    def _failed(what, why):
        return f"ERROR: {what} ({why}). No backup is lost; it runs again after the next backup."

    def _remove(self):
        try:
            stamps, kept, parts = offsite.listed()
        except offsite.OffsiteError as exc:
            self._stop("the old off-site backups could not be checked", exc)
        # Safety backups sent before the mark went with them (0.174) carry it on the server only.
        kept |= {p.stamp for p in backup_points.inventory()["local"] if p.kept}
        due = backup_schedule.unfinished("offsite", stamps, parts, kept)
        due += backup_schedule.plan_for("offsite", stamps, kept)
        removed = refused = 0
        handled = 0
        for stamp in due:
            try:
                done, locked = offsite.remove_backup(stamp)
            except offsite.OffsiteError as exc:
                self._stop(f"the off-site clean-up stopped after removing {removed}", exc)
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
