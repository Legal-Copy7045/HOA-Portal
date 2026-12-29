"""A file the board adds with "Add a document" (D-ADD-DOC, owner 2026-12-22).

One row per upload, from the moment it is uploaded until it is filed through
one of the portal's own forms, removed by the person, or left alone for
``documents.add_document.KEEP_DAYS`` days. The file and what was read from it
are kept only for that time and only for the person who uploaded it: once the
upload is finished, both are deleted here (the record it was filed in holds
its own copy) and this row keeps ids, dates and the kind.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

__all__ = ["AddedDocument"]


def _added_key(instance, filename):
    return f"added/{uuid.uuid4().hex}"


class AddedDocument(models.Model):
    class State(models.TextChoices):
        READING = "reading", "Being read"
        CHOOSE = "choose", "Waiting for you"
        HANDING = "handing", "Opening its form"  # its own reader has it now
        FILED = "filed", "Filed"
        REMOVED = "removed", "Removed"

    OPEN = (State.READING, State.CHOOSE)
    ENDED = (State.FILED, State.REMOVED)

    state = models.CharField(max_length=8, choices=State.choices, default=State.CHOOSE)
    file = models.FileField(upload_to=_added_key, max_length=200, blank=True)
    original_filename = models.CharField(max_length=200, blank=True)
    ext = models.CharField(max_length=5)
    content_type = models.CharField(max_length=100)
    size = models.PositiveBigIntegerField()
    scan_result = models.CharField(max_length=16)
    # The person chose to file it without the AI.
    by_hand = models.BooleanField(default=False)
    # What the reading said it is, and where the person decided it goes
    # (documents.add_places keys).
    suggested = models.CharField(max_length=24, blank=True)
    place = models.CharField(max_length=24, blank=True)
    # Checked values only (documents.add_document.clean); emptied when finished.
    details = models.JSONField(default=dict, blank=True)
    # Why it was not read, in the portal's own words.
    note = models.CharField(max_length=300, blank=True)
    # The record it was filed in, e.g. "operations.contract" and its id.
    filed_type = models.CharField(max_length=50, blank=True)
    filed_id = models.CharField(max_length=32, blank=True)
    # D-EMAIL-DOC: a copy of a file from an Inbox email (its comms ids; no file
    # id means the email's own text). The email itself stays in the Inbox.
    email_id = models.PositiveBigIntegerField(null=True, blank=True)
    email_file_id = models.PositiveBigIntegerField(null=True, blank=True)
    # Empty: the portal opened an emailed bill itself (D-BILL-AUTO), never a person's.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    handed_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["created_by", "state"], name="added_document_open"),
            models.Index(fields=["email_id"], name="added_document_email"),
        ]

    def __str__(self) -> str:
        return f"added document #{self.pk}"

    @property
    def is_open(self) -> bool:
        return self.state in self.OPEN

    @property
    def email_notice(self):
        """Who sent the email it came in, and its warnings (None without one)."""
        from comms import inbox_documents

        return inbox_documents.notice(self.email_id)

    def delete(self, *args, **kwargs):
        raise PermissionError("An added document is finished, never deleted; its file is.")
