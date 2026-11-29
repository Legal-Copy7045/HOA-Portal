"""Exit 0 when off-site backups are set up (Keys and connections, or the
server's .env), 1 otherwise (D127: backup.sh asks the portal). Prints
nothing secret: with --name, the bucket's name."""

import sys

from django.core.management.base import BaseCommand

from core import offsite


class Command(BaseCommand):
    help = "Whether an off-site backup bucket is configured."

    def add_arguments(self, parser):
        parser.add_argument("--name", action="store_true")

    def handle(self, *args, name, **options):
        if not offsite.configured():
            sys.exit(1)
        if name:
            self.stdout.write(offsite.bucket())
