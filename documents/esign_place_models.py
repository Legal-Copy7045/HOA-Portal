"""Placing signatures on the pages before sending (D-ESIGN-PLACE). Imported
by documents.models.

A ``SigningDraft`` keeps what the sender typed on Send for signature while
they click where each signature goes; a ``SigningDraftPage`` is one page of
the PDF drawn by the worker. Neither is a record: nobody has been asked to
sign yet. Both are deleted when the document is sent, when the sender puts it
away, or after a week (``documents.esign_place.purge``); what was sent is the
append-only envelope and its signer slots."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from documents.esign_models import EnvelopeKind, SigningOrder

__all__ = ["SigningDraft", "SigningDraftPage"]


class SigningDraft(models.Model):
    document = models.ForeignKey("documents.Document", on_delete=models.CASCADE, related_name="+")
    # The places are on this version's pages; a newer one needs new places.
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.CASCADE, related_name="+"
    )
    pages = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=16, choices=EnvelopeKind.choices)
    order = models.CharField(max_length=12, choices=SigningOrder.choices)
    due_on = models.DateField(null=True, blank=True)
    message = models.TextField(blank=True, max_length=2000)
    share_with_owners = models.BooleanField(default=False)
    # The signer lines as chosen ("office:treasurer", "person:12"): who they
    # are is read again when the page opens and when it is sent.
    lines = models.JSONField()
    # D-ONE-PATH: started from an uploaded board letter's page. Any other signing of the
    # same file is not the letter's.
    letter_version = models.ForeignKey(
        "documents.BoardLetterVersion",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="+",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Signing draft #{self.pk}"


class SigningDraftPage(models.Model):
    draft = models.ForeignKey(SigningDraft, on_delete=models.CASCADE, related_name="page_rows")
    number = models.PositiveIntegerField()
    asked_at = models.DateTimeField(default=timezone.now)
    # Drawn: the picture and the page's size as seen, in points.
    png = models.BinaryField(blank=True)
    width = models.FloatField(default=0)
    height = models.FloatField(default=0)
    # Not drawn: why (documents.esign_place.PROBLEMS).
    problem = models.CharField(max_length=12, blank=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["draft", "number"], name="esign_draft_page_once"),
        ]

    def __str__(self) -> str:
        return f"Signing draft #{self.draft_id} page {self.number}"
