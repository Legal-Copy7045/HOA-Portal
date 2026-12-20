from django.core.management.base import BaseCommand

from analytics.services import KEEP_MONTHS, WORD_KEEP_DAYS, prune


class Command(BaseCommand):
    help = (
        f"Delete site use counts older than {KEEP_MONTHS} months and search words older "
        f"than {WORD_KEEP_DAYS} days (also runs daily)."
    )

    def handle(self, *args, **options):
        deleted = prune()
        self.stdout.write(f"Deleted {deleted} old site use rows.")
