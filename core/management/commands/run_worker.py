"""The background worker, started with each job's time of day already in force
(D-JOB-TIMES, ``core.schedule.apply``): a job moved to another time never runs at its
usual one in the first minutes. The container's entrypoint starts this one."""

from __future__ import annotations

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import DatabaseError


class Command(BaseCommand):
    help = "Run the background worker with the job times set on Scheduled jobs."

    def add_arguments(self, parser):
        parser.add_argument("--concurrency", type=int, default=2)

    def handle(self, *args, **options):
        from core import schedule

        try:
            schedule.apply()
        except DatabaseError as exc:  # the worker starts all the same; its pulse applies them
            self.stderr.write(f"Job times not read yet: {type(exc).__name__}")
        call_command("procrastinate", "worker", "--concurrency", str(options["concurrency"]))
