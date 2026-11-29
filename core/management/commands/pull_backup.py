"""Read backups back from the off-site bucket (for the restore drill or a
real restore onto a new server).

    python manage.py pull_backup --list                 # complete backups, oldest first
    python manage.py pull_backup --name <stamp>-<file> > file
    python manage.py pull_backup --read-only ...        # only with the read-only key (D137)
    python manage.py pull_backup --size <stamp>         # that backup's size in KB (D137)

Files come back still encrypted; restore-drill.sh checks their keyed checksum
before anything is decrypted.
"""

import sys

from django.core.management.base import BaseCommand, CommandError

from core import offsite


class Command(BaseCommand):
    help = "List or download encrypted backups from the off-site bucket."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--list", action="store_true")
        group.add_argument("--name")
        group.add_argument("--size")
        parser.add_argument("--read-only", action="store_true", dest="read_only")

    def handle(self, *args, list, name, size=None, read_only=False, **opts):
        try:
            if size:
                rows = offsite.inventory(read_only=read_only, limit=5)
                found = next((r for r in rows if r["stamp"] == size), None)
                if found is None:
                    raise CommandError("No such complete backup in the off-site bucket.")
                self.stdout.write(str(found["size_kb"]))
                return
            if list:
                for stamp in offsite.stamps(read_only=read_only):
                    self.stdout.write(stamp)
                return
            offsite.fetch(name, sys.stdout.buffer, read_only=read_only)
            sys.stdout.buffer.flush()
        except offsite.OffsiteError as exc:
            raise CommandError(str(exc)) from exc
