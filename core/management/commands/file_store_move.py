"""Move uploaded files between the server's file store and Cloudflare R2
(D136): run by the server agent only (infra/poc/file-store-move.sh).

    python manage.py file_store_move --to r2 --task <id>
    python manage.py file_store_move --to local --task <id>
    python manage.py file_store_move --to remove_local --task <id>

Every file is copied and checked (count and SHA-256) before the portal
switches; progress goes to the task's row. Counts only, never file names."""

from django.core.management.base import BaseCommand, CommandError

from core import file_store


class Command(BaseCommand):
    help = "Copy, check and switch the portal's file store (System administration, D136)."

    def add_arguments(self, parser):
        parser.add_argument("--to", required=True, choices=["r2", "local", "remove_local"])
        parser.add_argument("--task", type=int, default=None)

    def handle(self, *args, to, task, **options):
        try:
            counts = file_store.move(to, task_id=task)
        except file_store.MoveError as exc:
            raise CommandError(f"Refusing: {exc}") from exc
        if to == "remove_local":
            self.stdout.write(f"Removed {counts['removed']} local copies; every file is in R2.")
        else:
            where = "R2" if to == "r2" else "the server's file store"
            self.stdout.write(
                f"Copied {counts['copied']} files ({counts['kept']} already there); "
                f"verified {counts['total']} files in {where}{file_store.unknown_words(counts)}."
            )
