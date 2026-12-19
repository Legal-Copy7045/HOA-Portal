"""The Community guide (D-COMMUNITY-GUIDE, owner 2026-12-18; ``community/community_guide.py``).

``GuideEntry``: one saved version of one guide topic (a ready-made topic's answers, or a
question and answer the board added). Append-only: every save is a new row, the newest row
of a key is the one shown, the rest are its history. Public facts only (offices,
companies, numbers, websites), never a person's details.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel

__all__ = ["GuideEntry"]


class GuideEntry(AppendOnlyModel):
    # A ready-made topic's key (community.guide_catalogue), or "qa-<n>" for a board answer.
    key = models.CharField(max_length=40)
    section = models.CharField(max_length=20)
    # Board answers only: the question and the other ways people asked it, one per line.
    question = models.CharField(max_length=200, blank=True)
    wordings = models.TextField(blank=True)
    # A ready-made topic's blanks, {field key: text}.
    values = models.JSONField(default=dict, blank=True)
    # Free text: a topic's "anything else", a board answer's answer.
    note = models.TextField(blank=True)
    runner = models.CharField(max_length=100, blank=True)  # who runs it: "Lakeview Township"
    link = models.CharField(max_length=300, blank=True)  # https:// only, shown, never opened
    check_months = models.PositiveSmallIntegerField(default=12)
    checked_on = models.DateField(null=True, blank=True)
    switched_off = models.BooleanField(default=False)  # not for this community
    removed = models.BooleanField(default=False)  # a board answer taken down
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    saved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["key", "-saved_at", "-id"]
        indexes = [models.Index(fields=["key", "-saved_at"], name="guideentry_key_newest")]

    def __str__(self) -> str:
        return f"guide entry {self.key}"
