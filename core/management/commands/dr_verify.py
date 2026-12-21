"""The disaster recovery test's checks inside the throwaway copy (D137):
migrations, row counts against the backup's manifest (JSON on stdin), a
sample of files by SHA-256, the append-only protections. Prints the checks
as JSON (names, ok, short words); exit 1 when any fails. Run only by
infra/poc/dr-test.sh in the copy's own web container, never on the live
portal."""

import json
import sys

from django.core.management.base import BaseCommand, CommandError

from core import dr_test


class Command(BaseCommand):
    help = "Check a restored throwaway copy against its backup's manifest (DR test)."

    def add_arguments(self, parser):
        parser.add_argument("--sample", type=int, default=dr_test.SAMPLE_FILES)
        parser.add_argument("--only", default="", help="comma-separated check names")
        parser.add_argument("--skip", default="", help="comma-separated check names")

    def handle(self, *args, sample, only="", skip="", **options):
        wanted = [n for n in only.split(",") if n] or list(dr_test.CHECK_NAMES)
        names = [n for n in wanted if n in dr_test.CHECK_NAMES and n not in skip.split(",")]
        if not names:
            raise CommandError("No known check to run.")
        try:
            manifest = json.loads(sys.stdin.read(2_000_000) or "{}")
        except ValueError:
            manifest = {}
        checks = dr_test.verify(manifest, sample=max(1, min(sample, 200)), names=names)
        self.stdout.write(dr_test.dumps(checks))
        if not all(c["ok"] for c in checks.values()):
            sys.exit(1)
