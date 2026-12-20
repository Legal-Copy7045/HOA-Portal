"""The Annual Board Letter (D128): the year-end letter to every owner.

``PresidentsLetter`` is the board's working copy for one fiscal year: the
facts sheet (aggregate figures only, computed from the books and records by
``governance.letter_facts`` and editable by the board), the style choices,
the draft text and who signs it. It changes while it is being written and is
locked once published.

What is decided is append-only: each board approval or return
(``PresidentsLetterApproval``, bound to the SHA-256 of the exact text), the
published letter itself (``PublishedLetter``: text, signature, facts and the
SHA-256 of the text and of the PDF) and the one email run per published
letter (``PublishedLetterDelivery``).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from core.scoping import ScopedModel, ScopedQuerySet


class LetterState(models.TextChoices):
    FACTS = "facts", "Checking the facts"
    DRAFTING = "drafting", "Writing the letter"
    BOARD_REVIEW = "board_review", "With the board for approval"
    APPROVED = "approved", "Approved, waiting for sign-off"
    PUBLISHED = "published", "Published"


class LetterTone(models.TextChoices):
    WARM = "warm", "Warm and friendly"
    FORMAL = "formal", "Formal and businesslike"
    UPBEAT = "upbeat", "Upbeat and encouraging"


class DraftSource(models.TextChoices):
    NONE = "", "Not drafted yet"
    AI = "ai", "Drafted with AI from the facts sheet"
    TEMPLATE = "template", "Drafted from the facts sheet (no AI)"


class PresidentsLetter(ScopedModel):
    scope_person_path = "signer"
    objects = ScopedQuerySet.as_manager()

    fiscal_year = models.PositiveSmallIntegerField(unique=True)
    state = models.CharField(max_length=16, choices=LetterState.choices, default=LetterState.FACTS)
    # The facts sheet as the board edited it, and as first computed.
    facts = models.JSONField(default=dict)
    computed_facts = models.JSONField(default=dict)
    facts_approved_at = models.DateTimeField(null=True, blank=True)
    facts_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    tone = models.CharField(max_length=8, choices=LetterTone.choices, default=LetterTone.WARM)
    length_words = models.PositiveSmallIntegerField(default=600)
    personal_notes = models.TextField(blank=True)
    title = models.CharField(max_length=200, blank=True)
    body = models.TextField(blank=True)
    draft_source = models.CharField(
        max_length=8, choices=DraftSource.choices, blank=True, default=DraftSource.NONE
    )
    drafted_at = models.DateTimeField(null=True, blank=True)
    # The signer when nobody holds the office of president (the board's choice).
    signer = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    sent_for_approval_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    sent_for_approval_at = models.DateTimeField(null=True, blank=True)
    sent_sha256 = models.CharField(max_length=64, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-fiscal_year"]

    def __str__(self) -> str:
        return f"Annual Board Letter FY{self.fiscal_year}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Annual Board Letters are kept.")


class ApprovalDecision(models.TextChoices):
    APPROVE = "approve", "Approved"
    RETURN = "return", "Returned with comments"


class PresidentsLetterApproval(AppendOnlyModel):
    """One board member's decision on the exact text sent for approval.

    Interim (until the board agenda's asynchronous decisions are merged, see
    ``governance.presidents_letter.send_for_approval``): one board member
    other than the one who sent it approves or returns it."""

    letter = models.ForeignKey(PresidentsLetter, on_delete=models.PROTECT, related_name="approvals")
    body_sha256 = models.CharField(max_length=64)
    decision = models.CharField(max_length=8, choices=ApprovalDecision.choices)
    note = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-decided_at", "-id"]


class PublishedLetter(ScopedAppendOnlyModel):
    """The letter as signed and published. Never changed: a correction would
    be a new letter that says so."""

    scope_person_path = "signer_person"

    letter = models.OneToOneField(
        PresidentsLetter, on_delete=models.PROTECT, related_name="published"
    )
    fiscal_year = models.PositiveSmallIntegerField(unique=True)
    title = models.CharField(max_length=200)
    body = models.TextField()
    signature = models.CharField(max_length=300)
    facts = models.JSONField(default=dict)
    # SHA-256 of title, body and signature (letter_text), and of the PDF.
    sha256 = models.CharField(max_length=64)
    pdf_sha256 = models.CharField(max_length=64)
    approval = models.ForeignKey(
        PresidentsLetterApproval, on_delete=models.PROTECT, related_name="+"
    )
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    signer_person = models.ForeignKey(
        "community.Person", on_delete=models.PROTECT, related_name="+"
    )
    signed_at = models.DateTimeField(default=timezone.now)
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    # The paper mailing prepared for owners who get notices on paper (D55).
    mailing_id = models.PositiveBigIntegerField(null=True, blank=True)
    paper_letters = models.PositiveIntegerField(default=0)
    # Shown in the community area of owners' dashboards until this day.
    dashboard_until = models.DateField()

    class Meta:
        ordering = ["-signed_at", "-id"]

    def __str__(self) -> str:
        return self.title


class PublishedLetterDelivery(AppendOnlyModel):
    """The one email run of a published letter (a second run is refused by
    the unique letter), with counts only."""

    published = models.OneToOneField(
        PublishedLetter, on_delete=models.PROTECT, related_name="delivery"
    )
    emailed = models.PositiveIntegerField(default=0)
    paper = models.PositiveIntegerField(default=0)
    sent_at = models.DateTimeField(default=timezone.now)


class LetterSkip(AppendOnlyModel):
    """The board's choice not to send the Annual Board Letter for a year
    (owner 2026-12-15, D-LETTER-SKIP), or to send it after all. The newest
    row for a year stands; earlier ones stay as the record. Nothing in the
    Declaration or the Act requires the letter (D128 was the owner's idea),
    so skipping it is the board's call."""

    fiscal_year = models.PositiveSmallIntegerField()
    # True: not sending this year's letter; False: sending it after all.
    skipped = models.BooleanField(default=True)
    reason = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-decided_at", "-id"]
