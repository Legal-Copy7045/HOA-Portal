"""Keep the test box's own Keys and connections across a refresh (D132).

    python manage.py testcopy_credentials --export   # sealed blob on stdout
    python manage.py testcopy_credentials --restore  # sealed blob on stdin

Run by infra/poc/refresh-test-copy.sh inside the worker container on the test
box: --export before the database is emptied, --restore after the masked copy
is loaded and migrated. The blob is sealed under a key derived from this
box's own CREDENTIALS_KEK, goes only to a root-only temporary file on the
same server and is shredded. Prints counts only, never a value. Test box only.
"""

import sys

from django.core.management.base import BaseCommand, CommandError

from core import testcopy_credentials as transfer


class Command(BaseCommand):
    help = "Export or restore the test box's own Keys and connections around a refresh."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--export", action="store_true")
        group.add_argument("--restore", action="store_true")

    def handle(self, *args, export, restore, **opts):
        try:
            if export:
                blob, result = transfer.export_sealed()
                sys.stdout.buffer.write(blob)
                sys.stdout.buffer.flush()
                self.stderr.write(
                    f"Kept {result.values} setting(s) of {result.services} service(s)"
                    + (f"; {result.unreadable} unreadable skipped." if result.unreadable else ".")
                )
            else:
                result = transfer.restore_sealed(sys.stdin.buffer.read())
                self.stdout.write(
                    f"Put back {result.values} setting(s) of {result.services} service(s)."
                )
        except transfer.TransferError as exc:
            raise CommandError(str(exc)) from exc
