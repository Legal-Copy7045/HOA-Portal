"""Fetch and open the newest masked copy (D132, test box).

    python manage.py testcopy_fetch --newest          # prints its stamp
    python manage.py testcopy_fetch --stamp <stamp>   # the dump on stdout

Downloads the sealed copy to a private temporary file, checks production's
signature over the whole file, then decrypts it with this test box's own key
(TEST_COPY_SEED, never leaves this server) straight to stdout, for
pg_restore. Test box only.
"""

import os
import sys
import tempfile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core import environment, testcopy


class Command(BaseCommand):
    help = "Print the newest test copy's stamp, or decrypt one to stdout."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--newest", action="store_true")
        group.add_argument("--stamp")

    def handle(self, *args, newest, stamp, **opts):
        if not environment.is_test():
            raise CommandError("Refusing: only the test box (ENVIRONMENT=test) loads copies.")
        try:
            if newest:
                names = testcopy.list_copies()
                if not names:
                    raise CommandError("No test copy in the bucket yet.")
                self.stdout.write(testcopy.COPY_NAME_RE.fullmatch(names[-1]).group(1))
                return
            name = testcopy.copy_name(stamp)
            production_key = testcopy.configured_production_key()
            if not production_key:
                raise CommandError("PRODUCTION_COPY_PUBLIC_KEY is not set on this test box.")
            fd, path = tempfile.mkstemp(prefix="hoacopy-", suffix=".sealed")
            try:
                os.chmod(path, 0o600)
                with os.fdopen(fd, "wb") as out:
                    testcopy.fetch_copy(name, out)
                info = testcopy.verify_signature(path, production_key)
                if info.get("stamp") != stamp:
                    raise CommandError("The copy's signed stamp is not the one asked for.")
                testcopy.open_copy(
                    path,
                    sys.stdout.buffer,
                    seed=settings.TEST_COPY_SEED,
                    production_key=production_key,
                )
                sys.stdout.buffer.flush()
            finally:
                os.unlink(path)
        except testcopy.CopyError as exc:
            raise CommandError(str(exc)) from exc
