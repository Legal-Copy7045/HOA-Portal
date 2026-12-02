"""The web container's view of the root key (D-KEYS): its public key and id.

    python manage.py credentials_public_key          # from CREDENTIALS_KEK
    python manage.py credentials_public_key --new    # from NEW_CREDENTIALS_KEK

Run by the server (start-portal.sh, and server-secrets.sh rotate-kek in the
worker) to write ``CREDENTIALS_PUBLIC_KEY`` and ``CREDENTIALS_KEK_ID`` into
``.env``. Neither is a secret: the public key only seals values for the
worker, and the id is a one-way fingerprint (the recovery kit's). The root
key comes through the container's environment, never the command line, and
is never printed. Touches no database.
"""

import os

from django.core.management.base import BaseCommand, CommandError

from core import credentials, recovery_kit


class Command(BaseCommand):
    help = "Print CREDENTIALS_PUBLIC_KEY and CREDENTIALS_KEK_ID for .env (no secret)."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--new", action="store_true", help="Use NEW_CREDENTIALS_KEK.")

    def handle(self, *args, new, **options):
        from django.conf import settings

        kek = os.environ.get("NEW_CREDENTIALS_KEK", "") if new else settings.CREDENTIALS_KEK
        if len(kek or "") < credentials.MIN_KEK_LENGTH:
            raise CommandError("Refusing: no root key (CREDENTIALS_KEK) here.")
        self.stdout.write(f"CREDENTIALS_PUBLIC_KEY={credentials.derived_public_key(kek)}")
        self.stdout.write(f"CREDENTIALS_KEK_ID={recovery_kit.key_id(kek)}")
