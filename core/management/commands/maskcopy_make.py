"""Mask a temporary copy of production in place (D132, production side).

    python manage.py maskcopy_make --copy-db hoa_maskcopy_<stamp>

Run by infra/poc/send-test-copy.sh in the migrate container (the owner
role), after the newest backup was restored into that temporary database.
Brings the copy up to this release's migrations, masks it
(core/maskcopy.py) and runs the residual scan. Refuses the live database
and any name that is not hoa_maskcopy_<...>. Prints counts only.
"""

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from core import maskcopy


class Command(BaseCommand):
    help = "Mask a temporary copy of the database (never the live one)."

    def add_arguments(self, parser):
        parser.add_argument("--copy-db", required=True)

    def handle(self, *args, copy_db, **opts):
        try:
            with maskcopy.copy_database(copy_db) as alias:
                maskcopy.check_target(alias)
                call_command("migrate", database=alias, interactive=False, verbosity=0)
                report = maskcopy.mask(alias)
        except maskcopy.MaskError as exc:
            raise CommandError(str(exc)) from exc
        for line in report.lines():
            self.stdout.write(line)
