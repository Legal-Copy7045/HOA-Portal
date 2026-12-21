"""Row counts of the key tables for a backup's manifest (D137), as JSON on
stdout: counts and table names only, never a row.

    python manage.py backup_manifest > before.json          # just before the dump
    python manage.py backup_manifest --merge < before.json  # just after: the manifest

backup.sh stores the merged manifest as MANIFEST.json beside the dump (under
the keyed checksum); the disaster recovery test compares the restored copy
with it (each table between its before and after count)."""

import json
import sys

from django.core.management.base import BaseCommand, CommandError

from core import dr_test


class Command(BaseCommand):
    help = "Print the key tables' row counts (or the merged manifest with --merge)."

    def add_arguments(self, parser):
        parser.add_argument("--merge", action="store_true")

    def handle(self, *args, merge=False, **options):
        counts = dr_test.manifest_counts()
        if not merge:
            self.stdout.write(json.dumps(counts, sort_keys=True))
            return
        try:
            before = json.loads(sys.stdin.read(2_000_000) or "{}")
        except ValueError as exc:
            raise CommandError("The counts from before the dump are not JSON.") from exc
        if not isinstance(before, dict):
            raise CommandError("The counts from before the dump are not a table list.")
        before = {k: v for k, v in before.items() if isinstance(v, int)}
        self.stdout.write(dr_test.dumps(dr_test.merge_manifest(before, counts)))
