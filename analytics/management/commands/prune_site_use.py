from django.core.management.base import BaseCommand

from analytics.services import KEEP_MONTHS, prune


class Command(BaseCommand):
    help = f"Delete site use counts older than {KEEP_MONTHS} months (also runs daily)."

    def handle(self, *args, **options):
        deleted = prune()
        self.stdout.write(f"Deleted {deleted} old site use rows.")
