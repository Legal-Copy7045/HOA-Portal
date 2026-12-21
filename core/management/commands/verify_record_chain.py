"""Verify the tamper-evident record chain on demand (D-CHAIN).

    python manage.py verify_record_chain            # seal new rows, then verify
    python manage.py verify_record_chain --no-seal  # verify only

Run it in the worker container, which holds the off-site bucket's keys (the
off-site anchors are compared only there). Recomputes every append-only
table's chain and compares it with its seals, the local anchors and every
off-site anchor of the current chain run. Prints the result in operations
words (table names, steps, counts; never a value), keeps it for System
status, and exits non-zero on a mismatch, which is also audited, put on the
incident timeline and emailed to the board and the sysadmins. Nothing is
ever repaired.
"""

from django.core.management.base import BaseCommand, CommandError

from core import record_chain


class Command(BaseCommand):
    help = "Verify the append-only records against their hash chains and anchors."

    def add_arguments(self, parser):
        parser.add_argument("--no-seal", action="store_true", help="Do not seal new rows first.")
        parser.add_argument(
            "--no-offsite", action="store_true", help="Do not compare the off-site anchors."
        )

    def handle(self, *args, **opts):
        if not opts["no_seal"]:
            sealed = record_chain.seal_all()
            self.stdout.write(
                f"Sealed {sealed['rows']} new record(s) in {sealed['tables']} table(s)."
            )
        record_chain.notice_new_epoch()
        report = record_chain.verify(use_offsite=not opts["no_offsite"])
        record_chain.record(report, "command")
        if not report.ok:
            for problem in report.problems:
                self.stderr.write(f"  - {problem}")
            raise CommandError(
                f"Mismatch: {len(report.problems)} problem(s). Nothing was repaired; the board "
                "and the sysadmins were emailed."
            )
        self.stdout.write(
            f"All records match: {report.chains} table(s), {report.rows} record(s); "
            f"off-site anchors: {report.offsite}."
        )
