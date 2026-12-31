"""The background worker, started with each job's time of day already in force
(D-JOB-TIMES, ``core.schedule.apply``): a job moved to another time never runs at its
usual one in the first minutes. A job that hangs is freed beside it (D-JOB-FREED,
``core.worker_watch``), and each run and the worker's own end are kept (D-JOB-LOG,
``core.job_log``). The container's entrypoint starts this one."""

from __future__ import annotations

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import DatabaseError


class Command(BaseCommand):
    help = "Run the background worker with the job times set on Scheduled jobs."

    def add_arguments(self, parser):
        parser.add_argument("--concurrency", type=int, default=2)

    def handle(self, *args, **options):
        from procrastinate.contrib.django import app

        from core import job_log, schedule, worker_watch

        try:
            schedule.apply()
        except DatabaseError as exc:  # the worker starts all the same; its pulse applies them
            self.stderr.write(f"Job times not read yet: {type(exc).__name__}")
        job_log.began()
        job_log.install(app)
        worker_watch.start()
        try:
            call_command("procrastinate", "worker", "--concurrency", str(options["concurrency"]))
        except (Exception, SystemExit) as exc:
            # Procrastinate's command turns every error into an exit of its own.
            job_log.ended("error", type(exc.__context__ or exc).__name__)
            raise
        job_log.stopped()
