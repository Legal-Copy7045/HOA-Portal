"""Releases test-first (D132): may production install this release now?

    python manage.py release_soak_check --release 1.2.0

Exit 0 when it may (or the rule is off); exit 1 with the reason otherwise.
The VM agent runs it just before Install update (infra/poc/portal-agent.sh),
so a release tagged after the button was pressed is checked too.
"""

from django.core.management.base import BaseCommand, CommandError

from core import testcopy


class Command(BaseCommand):
    help = "Refuse a release the test box has not run for releases.require_test_soak_hours."

    def add_arguments(self, parser):
        parser.add_argument("--release", required=True)

    def handle(self, *args, release, **opts):
        refusal = testcopy.soak_refusal(release.strip())
        if refusal:
            raise CommandError(refusal)
        self.stdout.write("OK")
