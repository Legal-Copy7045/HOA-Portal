"""Document work that runs on the worker with a progress panel
(core/background.py, owner 2026-12-04)."""

from __future__ import annotations

from core import background
from documents import add_document


@background.register(
    add_document.READ_RUN,
    label="Working out what this is",
    permission=add_document.PERMISSION,
    waiting_for="Gemini",
)
def added_read(run, progress):
    from django.urls import reverse

    progress.waiting("Gemini")
    words = add_document.read(run.params["added_id"], actor=run.requested_by)
    return words, reverse("added_document", args=[run.params["added_id"]])
