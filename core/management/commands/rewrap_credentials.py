"""Give every web-readable saved key its copy under the web key (D-KEYS).

    python manage.py rewrap_credentials

Run by the server's one-shot ``keys-rewrap`` service before web starts (so an
install upgraded from before D-KEYS, a restored database, the test box's
kept keys or a new web key are readable in web at once) and by the worker
every 10 minutes. Needs CREDENTIALS_KEK (never given to web). Idempotent.
Prints counts only, never a value. Exits 0 when there is nothing it can do
(no root key or web key here), so web still starts and the page says why.
"""

from django.core.management.base import BaseCommand
from django.db import DatabaseError

from core import kek_rotation


class Command(BaseCommand):
    help = "Seal each web-readable saved service key under the web key in use (D-KEYS)."

    def handle(self, *args, **options):
        try:
            report = kek_rotation.rewrap()
        except kek_rotation.RotationError as exc:
            self.stdout.write(f"Skipped: {exc}")
            return
        except DatabaseError:
            # Before the first migration (no tables yet): nothing to wrap.
            self.stdout.write("Skipped: the database is not ready.")
            return
        self.stdout.write(report.line())
