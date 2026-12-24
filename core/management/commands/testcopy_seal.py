"""Encrypt a masked dump to the test box and upload it (D132, production).

    { pg_dump ... && printf <end mark>; } \\
      | python manage.py testcopy_seal --stamp <YYYY-MM-DDTHHMMZ>

Reads the masked database dump on stdin (never a file; one without the end
mark ``testcopy.END_MARK`` was cut short and is refused), encrypts it to the
test box's public key (Keys and connections), signs it with production's
copy-signing key (MASKCOPY_SIGNING_SEED, the server's .env), writes only
the sealed bytes to a private temporary file and uploads them to the backup
bucket under test-copies/. Records when on the Test box page.
"""

import os
import sys
import tempfile

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core import environment, testcopy


class Command(BaseCommand):
    help = "Seal a masked dump from stdin for the test box and upload it."

    def add_arguments(self, parser):
        parser.add_argument("--stamp", required=True)

    def handle(self, *args, stamp, **opts):
        from core.models import TestCopyState

        if environment.is_test():
            raise CommandError("Refusing: the test box does not send copies.")
        box_key = testcopy.configured_box_key()
        if not box_key:
            raise CommandError("No test box public key on Keys and connections.")
        if not settings.MASKCOPY_SIGNING_SEED:
            raise CommandError("MASKCOPY_SIGNING_SEED is missing from the server's .env.")
        fd, path = tempfile.mkstemp(prefix="hoacopy-", suffix=".sealed")
        try:
            os.chmod(path, 0o600)
            with os.fdopen(fd, "wb") as out:
                size = testcopy.seal(
                    testcopy.WholeDump(sys.stdin.buffer),
                    out,
                    box_key=box_key,
                    signing_seed=settings.MASKCOPY_SIGNING_SEED,
                    stamp=stamp,
                    release=settings.APP_RELEASE,
                )
            with open(path, "rb") as sealed:
                testcopy.push_copy(stamp, sealed)
        except testcopy.CopyError as exc:
            raise CommandError(str(exc)) from exc
        finally:
            if os.path.exists(path):
                os.unlink(path)
        state = TestCopyState.get()
        state.last_sent_at = timezone.now()
        state.last_sent_stamp = stamp
        state.save(update_fields=["last_sent_at", "last_sent_stamp"])
        self.stdout.write(f"Sealed copy {stamp} uploaded ({size // 1024} KB).")
