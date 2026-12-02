from django.core.management.base import BaseCommand

from core.policy import thinly_covered_actions


class Command(BaseCommand):
    help = (
        "List actions fewer than two people can perform (decision D4), and open ARC "
        "requests fewer eligible reviewers may decide than decisions are required."
    )

    def handle(self, *args, **options) -> None:
        from arc.services import reviewer_shortfalls

        thin = thinly_covered_actions()
        if not thin:
            self.stdout.write("Every action can be performed by at least two people.")
        for action, count in sorted(thin.items()):
            self.stdout.write(self.style.WARNING(f"{action}: {count} person(s)"))
        # Ids and counts only: never a name or an address.
        for req, eligible, need in reviewer_shortfalls():
            self.stdout.write(
                self.style.WARNING(
                    f"ARC request #{req.pk}: {eligible} eligible reviewer(s), {need} decisions"
                    " required: appoint another ARC reviewer"
                )
            )
