"""The base operational calendar (0.94.0, owner 2026-12-11).

The board sets its timing once (governing rules ``opcal.*``); for a fiscal
year the portal proposes the required meetings (regular board meetings, the
budget adoption meeting, the annual owners' meeting) and the owner
publications and deadlines around them (governance/opcal.py). Nothing is
created until a board member confirms. Each confirmed line is recorded here
once per fiscal year and key, append-only: running the plan again for the
same year adds only what is still missing.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class BaseCalendarLineKind(models.TextChoices):
    MEETING = "meeting", "Meeting"
    PUBLICATION = "publication", "Publication to owners"
    DEADLINE = "deadline", "Deadline"


class BaseCalendarEntry(AppendOnlyModel):
    """One confirmed line of a fiscal year's base calendar and the record it
    made, or the existing record it was matched to (``matched``)."""

    fiscal_year = models.PositiveSmallIntegerField()
    key = models.CharField(max_length=40)
    kind = models.CharField(max_length=12, choices=BaseCalendarLineKind.choices)
    title = models.CharField(max_length=200)
    due_on = models.DateField()
    citation = models.CharField(max_length=300, blank=True)
    meeting = models.ForeignKey(
        "governance.Meeting", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    compliance_item = models.ForeignKey(
        "operations.ComplianceItem",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # True when the line was already on the calendar or the deadlines list and
    # was linked, not made again.
    matched = models.BooleanField(default=False)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    confirmed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["fiscal_year", "due_on", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["fiscal_year", "key"], name="governance_base_calendar_line_once"
            )
        ]

    def __str__(self) -> str:
        return f"base calendar line #{self.pk}"
