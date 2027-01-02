"""Exit 0 when off-site backups are set up (Keys and connections, or the
server's .env), 3 otherwise (D136: backup.sh asks the portal; 1 is what a command
that could not run at all gives, and never means no). Prints
nothing secret: with --name, the bucket's name. --for-upload: only when the
write key is here too (backup.sh)."""

import sys

from django.core.management.base import BaseCommand

from core import credentials, offsite

NO = 3


class Command(BaseCommand):
    help = "Whether an off-site backup bucket is configured."

    def add_arguments(self, parser):
        parser.add_argument("--name", action="store_true")
        parser.add_argument(
            "--for-upload", action="store_true", help="exit 0 only when the write key is here too"
        )
        parser.add_argument(
            "--saved-in-portal",
            action="store_true",
            help="exit 0, with the bucket's name, only when it is saved in the portal",
        )

    def handle(self, *args, name, saved_in_portal=False, for_upload=False, **options):
        if saved_in_portal:
            saved = credentials.state().values.get("BACKUP_S3_BUCKET")
            if saved is None or not saved.value:
                sys.exit(1)
            self.stdout.write(saved.value)
            return
        ask = offsite.can_upload if for_upload else offsite.configured
        if not ask():
            # A database that is away reads as "nothing saved" (credentials.state): read it once
            # more here, where its error ends this with 1, before "no" is the answer.
            credentials._load()
            if not ask():
                sys.exit(NO)
        if name:
            self.stdout.write(offsite.bucket())
