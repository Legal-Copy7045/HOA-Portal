"""Scheduled jobs that do several unrelated things in a row.

One part (or one record) that raises must not hold up the others, on that run
or on every later one. Each part runs on its own; an error is logged by its
class only (an error's text can name a person or a home), the other parts go
on, and the first error is raised at the end so the job still shows as failed
on System status.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)


class Parts:
    """``parts = Parts("job name")``; ``parts.run("label", callable)`` for each
    part (its result, or ``default`` when it raised); ``parts.finish()`` last."""

    def __init__(self, job: str):
        self.job = job
        self.first: Exception | None = None

    def run(self, label: str, part: Callable, default=0):
        try:
            return part()
        except Exception as exc:
            logger.error(
                "job.part_failed",
                extra={"job": self.job, "part": label, "error": type(exc).__name__},
            )
            if self.first is None:
                self.first = exc
            return default

    def finish(self) -> None:
        if self.first is not None:
            raise self.first
