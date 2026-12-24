"""Rotate CREDENTIALS_KEK (D136): run by the server agent only
(infra/poc/server-secrets.sh rotate-kek), never by a person.

    python manage.py rotate_credentials_kek --check    # every value in use opens
    python manage.py rotate_credentials_kek --reseal   # NEW_CREDENTIALS_KEK (and
                                                       # NEW_CREDENTIALS_WEB_KEK) in the environment
    python manage.py rotate_credentials_kek --verify   # after the restart with the new key
    python manage.py rotate_credentials_kek --given-up # the old key is back: saving works

Run in the worker: since D-KEYS web has no root key. The new keys come
through the container's environment, never the command line. Prints counts
only. Exits non-zero on any refusal (nothing changed)."""

import os

from django.core.management.base import BaseCommand, CommandError

from core import credentials, kek_rotation


class Command(BaseCommand):
    help = "Check, re-seal or verify the saved service keys for a CREDENTIALS_KEK rotation."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--check", action="store_true")
        group.add_argument("--reseal", action="store_true")
        group.add_argument("--verify", action="store_true")
        group.add_argument("--given-up", action="store_true")

    def handle(self, *args, check, reseal, verify, given_up, **options):
        if given_up:
            credentials.mark_rotating(False)
            self.stdout.write("Service keys can be saved again.")
            return
        try:
            if check:
                held = kek_rotation.held_messages()
                if held:
                    raise kek_rotation.RotationError(kek_rotation.HELD_WORDS.format(n=held))
                report = kek_rotation.check()
                if report.unreadable_needed:
                    raise kek_rotation.RotationError(
                        f"{len(report.unreadable_needed)} saved value(s) in use cannot be "
                        "opened with the current key."
                    )
            elif reseal:
                new = os.environ.pop("NEW_CREDENTIALS_KEK", "")
                new_web = os.environ.pop("NEW_CREDENTIALS_WEB_KEK", "")
                report = kek_rotation.reseal(new, new_web_kek=new_web)
            else:
                report = kek_rotation.verify()
        except kek_rotation.RotationError as exc:
            raise CommandError(f"Refusing: {exc}") from exc
        self.stdout.write(report.line())
