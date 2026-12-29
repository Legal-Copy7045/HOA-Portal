"""An insurance declarations page uploaded to fill in a policy (D199).

One row per upload on Record a policy (or a policy's correction form). The
file is an ``Attachment`` of this row: checked, scanned and stored privately
like every upload. Once the scan is clean and the AI connection is on, the
page is read and the validated values are kept here as a proposal; nothing
is saved to a policy until the person who uploaded it checks the form and
saves. ``document`` is the library document the file was filed in by the
first policy saved from it.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class DeclarationsState(models.TextChoices):
    READ = "read", "Read"
    AI_OFF = "ai_off", "AI reading off"
    NOT_SCANNED = "not_scanned", "Waiting for the malware scan"
    FAILED = "failed", "Could not be read"


class DeclarationsReading(models.Model):
    state = models.CharField(max_length=12, choices=DeclarationsState.choices)
    # Validated values only (operations.declarations.clean): codes, dates as
    # text, integer cents and short single-line names.
    proposal = models.JSONField(default=dict, blank=True)
    # Comma-separated names of the proposal's fields (never their values).
    fields_found = models.CharField(max_length=300, blank=True)
    model_name = models.CharField(max_length=64, blank=True)
    # The one line shown when the page was not read (the portal's own words).
    message = models.CharField(max_length=200, blank=True)
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # When a policy was saved from it, also with another file than this page.
    saved_at = models.DateTimeField(null=True, blank=True)
    # The policy its form was opened as the next term of (#616).
    renews_id = models.PositiveBigIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"declarations reading #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Declarations readings are kept with their file.")
