"""Check the Brevo API key on this server (infra/poc/set-brevo.sh runs it
after saving the key). Asks Brevo for the account's plan, which sends no
email, and reads the last hour of transactional events (counts only). Prints
the host and what failed in plain words; never the key or an address."""

import datetime

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone


class Command(BaseCommand):
    help = "Check the Brevo API key with a harmless call (no email is sent)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--server",
            action="store_true",
            help="Check the server's .env values, not what the portal uses (set-*.sh).",
        )

    def handle(self, *args, **options):
        # As check_smtp2go: with --server this checks what was just written to
        # .env; either way it says when the portal's values win (EXP-006).
        from core import credentials

        note = credentials.override_note("brevo")
        if note:
            self.stderr.write(note)
        if not options.get("server"):
            return self._check(*args, **options)
        with credentials.server_only("brevo"):
            return self._check(*args, **options)

    def _check(self, *args, **options):
        from comms import brevo

        if not brevo.selected():
            raise CommandError("EMAIL_PROVIDER is not brevo: email goes another way.")
        cfg = brevo.config()
        if not cfg.configured:
            raise CommandError(cfg.problem)
        try:
            brevo.check_key()
        except brevo.BrevoError as exc:
            raise CommandError(f"The key check failed: {exc.words}.") from exc
        now = timezone.now()
        try:
            events, _ = brevo.search_activity(now - datetime.timedelta(hours=1), now)
        except brevo.BrevoError as exc:
            raise CommandError(
                f"The key works, but reading delivery reports failed: {exc.words}."
            ) from exc
        self.stdout.write(
            f"OK: Brevo ({cfg.host}) accepted the key; {len(events)} delivery report"
            f"{'' if len(events) == 1 else 's'} in the last hour."
        )
