"""May the release the portal put down for tonight install now (D-AUTO-RELEASE)?

    python manage.py overnight_install_check --commit <40 hex> --release 1.2.0

The server's agent asks just before it installs (infra/poc/portal-agent.sh, ``overnight_go``).
The last line is GO or NO; on NO the portal has put it off or taken it back itself.
"""

from django.core.management.base import BaseCommand

from core import overnight


class Command(BaseCommand):
    help = "The last check before a release installs by itself at night."

    def add_arguments(self, parser):
        parser.add_argument("--commit", required=True)
        parser.add_argument("--release", required=True)

    def handle(self, *args, commit, release, **opts):
        self.stdout.write("GO" if overnight.decide(commit.strip(), release.strip()) else "NO")
