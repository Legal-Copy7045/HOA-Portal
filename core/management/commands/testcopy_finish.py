"""Finish loading a masked copy on the test box (D132).

    python manage.py testcopy_finish --stamp <stamp> [--release <x.y.z>]

Run by infra/poc/refresh-test-copy.sh after the copy was restored and
migrated: writes placeholder files, makes a test operator sysadmin and
emails their one-time sign-in link to TEST_EMAIL_INBOX. Never prints the
link. Test box only.
"""

from django.core.management.base import BaseCommand, CommandError

from core import testcopy_tasks


class Command(BaseCommand):
    help = "Placeholder files and the operator's sign-in link after a test copy is loaded."

    def add_arguments(self, parser):
        parser.add_argument("--stamp", required=True)
        parser.add_argument("--release", default="")

    def handle(self, *args, stamp, release, **opts):
        try:
            result = testcopy_tasks.finish_load(stamp=stamp, release=release)
        except testcopy_tasks.TestCopyRefused as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"Copy {stamp} loaded: {result['files']} placeholder files written; the test "
            "operator's sign-in link was emailed to the test inbox."
        )
