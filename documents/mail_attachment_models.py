"""A PDF that goes with a mailing (D-MAIL-ATTACH, owner 2026-12-28: "the feature to be
able to upload an attachment to go with a mailing"). Imported by documents.models.

The board letter version, announcement, owner notice or paper mailing that uses it
names it; the row and its file are never changed, so what was agreed, signed or mailed
stays what it was. The file is an ``Attachment`` of the row: the pages as the portal
laid them out (``documents.mail_attachments``), never the file as it was uploaded."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class MailAttachment(AppendOnlyModel):
    title = models.CharField(max_length=100)  # the file's own name, without its ending
    pages = models.PositiveSmallIntegerField()
    sha256 = models.CharField(max_length=64)  # of the file as it was uploaded
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            # A preview, then Save, uploads the same file twice: it is kept once.
            models.UniqueConstraint(
                fields=["uploaded_by", "sha256", "title"], name="mail_attachment_once"
            ),
        ]

    @property
    def words(self) -> str:
        """As letters, emails and pages name it."""
        return f"{self.title} ({self.pages} page{'' if self.pages == 1 else 's'})"

    def __str__(self) -> str:
        return f"Mail attachment #{self.pk}"
