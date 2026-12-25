"""Something a person is still writing (D-DRAFTS, owner 2026-12-25: "Can we save
for draft on things?"). Working text, not a record: theirs alone, deleted when it
is sent or when they delete it."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

__all__ = ["SavedDraft"]


class SavedDraft(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=16)  # comms.drafts.KINDS
    # What it belongs to: the announcement being corrected, "arc-12" for a reply.
    key = models.CharField(max_length=40, blank=True)
    data = models.JSONField()
    saved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-saved_at", "-id"]
        indexes = [models.Index(fields=["user", "kind", "key"], name="comms_draft_whose")]

    def __str__(self) -> str:
        return f"Draft #{self.pk} ({self.kind})"

    @property
    def label(self) -> str:
        """Its first words, for the list."""
        for name in ("title", "message", "body", "text_message"):
            if words := " ".join(self.data.get(name, "").split()):
                return words if len(words) <= 60 else words[:59] + "…"
        return "Draft"
