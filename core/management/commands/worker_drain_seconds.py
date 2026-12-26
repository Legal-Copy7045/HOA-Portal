"""How long a restart waits for the background worker to finish what it is doing
(infra/poc/lib.sh ``drain_worker``): one number, in seconds."""

from __future__ import annotations

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Seconds to wait for running background jobs before a restart."

    def handle(self, *args, **options):
        from core import restart_window

        restart_window.note_drain()
        self.stdout.write(str(restart_window.drain_seconds()))
