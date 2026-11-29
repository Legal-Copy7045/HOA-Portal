"""Which backups the retention counts no longer keep (D118). Run by the
server's agent in the web container for "Remove old backups"; takes stamps on
standard input (one per line, ``<stamp>`` or ``<stamp> kept`` for a safety
backup) and prints the stamps to remove, oldest first. It decides; the agent
only removes well-formed stamps that exist.

    python manage.py backup_prune_plan --where local < stamps.txt
"""

import sys

from django.core.management.base import BaseCommand

from core import backup_points, backup_schedule


class Command(BaseCommand):
    help = "Print the stamps of backups to remove (reads stamps on standard input)."

    def add_arguments(self, parser):
        parser.add_argument("--where", choices=["local", "offsite"], required=True)

    def handle(self, *args, **opts):
        stamps, kept = [], set()
        for line in sys.stdin.read().splitlines():
            parts = line.split()
            if parts and backup_points.STAMP_RE.fullmatch(parts[0]):
                stamps.append(parts[0])
                if "kept" in parts[1:]:
                    kept.add(parts[0])
        for stamp in backup_schedule.plan_for(opts["where"], stamps, frozenset(kept)):
            self.stdout.write(stamp)
