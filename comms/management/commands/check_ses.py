"""Check Amazon SES's keys on this server (infra/poc/set-ses.sh runs it after
saving them). Calls GetAccount (the sandbox state and SES's daily quota) and
the report queue's GetQueueAttributes: no email is sent and no report is read
or deleted. Prints the region and what failed in plain words; never a key or
an address."""

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Check the Amazon SES keys and report queue with harmless calls (no email is sent)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--server",
            action="store_true",
            help="Check the server's .env values, not what the portal uses (set-*.sh).",
        )

    def handle(self, *args, **options):
        from core import credentials

        note = credentials.override_note("ses")
        if note:
            self.stderr.write(note)
        if not options.get("server"):
            return self._check()
        with credentials.server_only("ses"):
            return self._check()

    def _check(self):
        from comms import ses

        if not ses.selected():
            raise CommandError("EMAIL_PROVIDER is not ses: email goes another way.")
        cfg = ses.config()
        if not cfg.configured:
            raise CommandError(cfg.problem)
        try:
            state = ses.check_key()
        except ses.SesError as exc:
            raise CommandError(f"The check failed: {exc.words}.") from exc
        ses.ask_tracking_again()
        mode = "production" if state["production"] else "sandbox (verified addresses only)"
        quota = state["daily_quota"]
        self.stdout.write(
            f"OK: Amazon SES ({cfg.region}) accepted the keys; {mode}; daily quota "
            f"{quota if quota is not None else 'not given'}; the report queue answered."
        )
