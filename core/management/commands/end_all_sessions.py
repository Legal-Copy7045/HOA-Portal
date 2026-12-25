"""End every session (D136: after the Django secret key is rotated). Run by
the server agent; prints a count only."""

from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Sign everyone out (every session ends)."

    def handle(self, *args, **options):
        from accounts import connector

        count, _ = Session.objects.all().delete()
        connector.end_all("signed_out")  # Claude connections are sign-ins too
        self.stdout.write(f"Ended {count} sessions.")
