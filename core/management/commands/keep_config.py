"""Keep the association's configuration across a demo reseed (D53, D-RESEED).

    python manage.py keep_config export --out -   # JSON on stdout
    python manage.py keep_config import --in -    # JSON on stdin

Run by infra/poc/reseed-demo.sh with the owner database role: export before
the database is emptied (into a root-only temporary file, shredded after),
import after keep_logins import and before seeding. Only on a demo
deployment (SEED_DEMO_ALLOWED=true). What is kept: core/keep_config.py. The
file holds sealed service keys and settings: never copy it anywhere. Nothing
here prints a value.
"""

import json
import sys

from django.core.management.base import BaseCommand, CommandError

from core import keep_config


class Command(BaseCommand):
    help = "Export or import the association's configuration around a demo reseed."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["export", "import"])
        parser.add_argument("--out", help="export: '-' for stdout, or a file path")
        parser.add_argument("--in", dest="source", help="import: '-' for stdin, or a file path")

    def handle(self, *args, action, out=None, source=None, **opts):
        try:
            if action == "export":
                if not out:
                    raise CommandError("export needs --out (- for stdout).")
                text = keep_config.dumps(keep_config.export_data())
                if out == "-":
                    sys.stdout.write(text)
                    sys.stdout.flush()
                else:
                    with open(out, "w", encoding="utf-8") as fh:
                        fh.write(text)
                return
            if not source:
                raise CommandError("import needs --in (- for stdin).")
            if source == "-":
                raw = sys.stdin.read()
            else:
                with open(source, encoding="utf-8") as fh:
                    raw = fh.read()
            try:
                data = json.loads(raw)
            except ValueError as exc:
                raise CommandError("The keep_config file is not valid JSON.") from exc
            result = keep_config.import_data(data)
        except keep_config.KeepConfigError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(keep_config.summary(result))
