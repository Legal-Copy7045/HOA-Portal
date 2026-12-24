"""Score the help assistant on made-up questions (D-ASSISTANT-MANUALS; ``assistant_score``).

    python manage.py score_helper             what the AI picks: score, tokens and seconds
    python manage.py score_helper --misses    also each question it got wrong
    python manage.py score_helper --search    the word search alone, without the AI

For the test site, with the key it already has: about 70 short requests, counted with the month's
AI use and stopped by its limit like any other, a few seconds apart (a free key allows only so
many a minute; ``--pause`` changes it). Refused on a live portal, whose allowance is for
its owners. Stores nothing but those counts.
"""

from __future__ import annotations

import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from community import assistant_score as score


class Command(BaseCommand):
    help = "Score the help assistant's picks on made-up questions (test site only)."

    def add_arguments(self, parser):
        parser.add_argument("--misses", action="store_true", help="list the questions it missed")
        parser.add_argument("--search", action="store_true", help="the word search, without the AI")
        parser.add_argument("--pause", type=float, default=4.0, help="seconds between questions")

    def handle(self, *args, **options):
        if options["search"]:
            return self._search(options["misses"])
        if settings.DEPLOYMENT_STAGE == "production":
            raise CommandError("This uses the AI allowance: run it on the test site.")
        self._ai(options["misses"], options["pause"])

    def _miss(self, case: dict, got: list[str]) -> None:
        wanted = case["guides"] or case.get("sections") or ["nothing"]
        self.stdout.write(
            f"MISS {case['as']}: {case['ask']}\n  wanted {wanted}\n  got    {got or ['nothing']}"
        )

    def _search(self, misses: bool) -> None:
        cases = [c for c in score.cases() if "sections" not in c]
        right = 0
        for case in cases:
            ok = score.found_by_search(case)
            right += ok
            if misses and not ok:
                self._miss(case, score.by_search(case))
        self.stdout.write(f"Search: {right} of {len(cases)} right")

    def _ai(self, misses: bool, pause: float) -> None:
        from django.db.models import Sum

        from core import ai_usage
        from core.models import AIUsage

        if not ai_usage.usable():
            raise CommandError(
                "The AI can't be used now: no key, or this month's limit is reached."
            )
        cases = score.cases()
        last = AIUsage.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
        asked, right, unanswered, seconds = 0, 0, 0, 0.0
        for r in score.run_ai(cases):
            asked += 1
            right += r.right
            seconds += r.seconds
            unanswered += bool(r.error)
            if misses and not r.right:
                self._miss(r.case, [r.error] if r.error else [*r.guides, *r.sections])
            if r.error and not ai_usage.available():
                self.stdout.write(f"Stopped after {asked} of {len(cases)}: the month's AI limit.")
                break
            if asked < len(cases):
                time.sleep(max(0.0, pause))
        used = AIUsage.objects.filter(pk__gt=last, feature="assistant").aggregate(
            read=Sum("input_tokens"), written=Sum("output_tokens"), cost=Sum("cost_micros")
        )
        self.stdout.write(
            f"{right} of {asked} right, {unanswered} with no reply. Each: "
            f"{(used['read'] or 0) // asked} tokens read, {(used['written'] or 0) // asked} "
            f"written, {seconds / asked:.1f} seconds. "
            f"In all: ${(used['cost'] or 0) / 1_000_000:.3f}"
        )
