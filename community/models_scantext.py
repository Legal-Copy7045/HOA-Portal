"""Text read from scanned governing documents (D-SCAN-TEXT, owner 2026-12-21).

A scan is pictures of pages with no text in it. The worker reads every page
twice: Tesseract on the server (through OCRmyPDF, which also writes a hidden
text layer into a searchable copy of the PDF) and Gemini. Where the two
readings agree word for word the text is used; where they disagree the board
checks the line against the page picture (``ScanLineCheck``). Only agreed or
checked text reaches the help assistant, search and the amendment tools
(``community.scantext``).

``ScanReading`` keeps its progress only (queued, running, done, failed);
what was read is append-only (``ScanPage``, ``ScanLine``) and so is every
check (a correction is a newer ``ScanLineCheck``, the newest wins). Logs and
audit events carry ids and counts, never the text.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel

__all__ = ["ScanLine", "ScanLineCheck", "ScanPage", "ScanReading"]


def _image_key(instance, filename):
    return f"scantext/{uuid.uuid4().hex}"


class ScanReading(models.Model):
    """One reading of one scanned version of a governing document."""

    class State(models.TextChoices):
        QUEUED = "queued", "Waiting to start"
        RUNNING = "running", "Reading the pages"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    class Readers(models.TextChoices):
        BOTH = "both", "Read twice and compared"
        TESSERACT = "tesseract", "Read once (not compared)"

    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    # The scan that was read, and the searchable copy filed after it (the
    # library's next version of the same document).
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    output_version = models.ForeignKey(
        "documents.DocumentVersion",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    state = models.CharField(max_length=8, choices=State.choices, default=State.QUEUED)
    readers = models.CharField(max_length=10, choices=Readers.choices, blank=True)
    # Why the second reading was not made (Gemini off, busy, the month's limit).
    second_note = models.CharField(max_length=200, blank=True)
    error = models.CharField(max_length=200, blank=True)
    pages = models.PositiveIntegerField(default=0)
    lines_to_check = models.PositiveIntegerField(default=0)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["version", "state"], name="scanreading_version_state")]

    def __str__(self) -> str:
        return f"scan reading #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Readings are kept.")


class ScanPage(AppendOnlyModel):
    """One page as each reader read it. ``image``: the page's picture, kept
    only for a page with lines to check."""

    reading = models.ForeignKey(ScanReading, on_delete=models.PROTECT, related_name="page_rows")
    number = models.PositiveIntegerField()
    tesseract = models.TextField(blank=True)
    gemini = models.TextField(blank=True)
    image = models.FileField(upload_to=_image_key, max_length=200, blank=True)

    class Meta:
        ordering = ["reading", "number"]
        constraints = [
            models.UniqueConstraint(fields=["reading", "number"], name="scanpage_reading_number")
        ]

    def __str__(self) -> str:
        return f"scan page {self.reading_id}/{self.number}"


class ScanLine(AppendOnlyModel):
    """Lines of a page where the two readings disagree: ``first`` is the
    first of ``count`` lines of the Tesseract reading (0-based)."""

    page = models.ForeignKey(ScanPage, on_delete=models.PROTECT, related_name="lines")
    first = models.PositiveIntegerField()
    count = models.PositiveIntegerField(default=1)
    tesseract = models.TextField(blank=True)
    gemini = models.TextField(blank=True)

    class Meta:
        ordering = ["page", "first"]

    def __str__(self) -> str:
        return f"scan line {self.page_id}:{self.first}"


class ScanLineCheck(AppendOnlyModel):
    """A board member's check of a line against the page picture: the text
    the line really reads. The newest check of a line wins."""

    class Choice(models.TextChoices):
        TESSERACT = "tesseract", "First reading"
        GEMINI = "gemini", "Second reading"
        TYPED = "typed", "Typed from the page"

    line = models.ForeignKey(ScanLine, on_delete=models.PROTECT, related_name="checks")
    choice = models.CharField(max_length=10, choices=Choice.choices)
    text = models.TextField(blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["line", "-at", "-id"]

    def __str__(self) -> str:
        return f"scan line check #{self.pk}"
