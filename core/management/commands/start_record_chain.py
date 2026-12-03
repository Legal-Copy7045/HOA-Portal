"""Start a new run of the record chain after a restore from a backup (D-CHAIN).

    python manage.py start_record_chain --reason restore

A restored database is older than the latest off-site anchors, so the
nightly check reports the records sealed after the backup as missing until a
new run starts. The new run seals every record afresh (from the next hourly
sealing run: a run never seals records younger than its settle time); the board and the
sysadmins are emailed about it at the next check (a new run that nobody
expected is a warning sign). ``restore-portal.sh`` runs this itself.
"""

from django.core.management.base import BaseCommand, CommandError

from core import record_chain

REASONS = ("restore", "restart")


class Command(BaseCommand):
    help = "Start a new record chain run (after a restore from a backup)."

    def add_arguments(self, parser):
        parser.add_argument("--reason", required=True, choices=REASONS)

    def handle(self, *args, **opts):
        if opts["reason"] not in REASONS:
            raise CommandError("Give --reason restore or --reason restart.")
        record_chain.start_epoch(opts["reason"])
        sealed = record_chain.seal_all(settle=None)
        self.stdout.write(
            f"New record chain run started ({opts['reason']}): {sealed['rows']} record(s) "
            f"sealed in {sealed['tables']} table(s) now; the rest are sealed by the next "
            "hourly run."
        )
