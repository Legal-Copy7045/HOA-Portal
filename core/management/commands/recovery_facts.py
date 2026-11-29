"""Non-secret facts for a recovery kit (D127), as JSON, for the server
agent: the site name, the release, the off-site bucket's name."""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from core import offsite


class Command(BaseCommand):
    help = "Print the recovery kit's non-secret facts as JSON."

    def handle(self, *args, **options):
        try:
            version = (Path(settings.BASE_DIR) / "VERSION").read_text().strip()
        except OSError:
            version = ""
        self.stdout.write(
            json.dumps(
                {
                    "site": settings.SITE_NAME,
                    "version": version,
                    "offsite": offsite.bucket() if offsite.configured() else "not set up",
                }
            )
        )
