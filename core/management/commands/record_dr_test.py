"""Record a disaster recovery test's result on the live portal (D137), run
by infra/poc/dr-test.sh with the result as JSON on stdin (fixed check
names, numbers and short words; each value is checked again here).

    python manage.py record_dr_test --task <id> < result.json
"""

import json
import sys

from django.core.management.base import BaseCommand, CommandError

from core import dr_test
from core.models import HostTask


class Command(BaseCommand):
    help = "Record a disaster recovery test result (server agent only)."

    def add_arguments(self, parser):
        parser.add_argument("--task", type=int, required=True)

    def handle(self, *args, task, **options):
        row = HostTask.objects.filter(pk=task, kind=HostTask.Kind.DR_TEST).first()
        if row is None:
            raise CommandError("No such disaster recovery test task.")
        try:
            data = json.loads(sys.stdin.read(200_000) or "{}")
        except ValueError:
            data = {"outcome": "failed", "reason": "The test's result could not be read."}
        dr = dr_test.record(row, data)
        self.stdout.write(f"Recorded disaster recovery test #{dr.pk}: {dr.outcome}")
