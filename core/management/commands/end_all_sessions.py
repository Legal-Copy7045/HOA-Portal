"""End every session (D127: after the Django secret key is rotated). Run by
the server agent; prints a count only."""

from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Sign everyone out (every session ends)."

    def handle(self, *args, **options):
        count, _ = Session.objects.all().delete()
        self.stdout.write(f"Ended {count} sessions.")
