"""Paper amendment ballots (release 2 of amendment voting, owner 2026-12-18).

A home that gets the cover letter by mail also gets the booklet and a coded
paper ballot. The ballot carries the home's reference in large type
(``AMD-<n>-<code>``) and a QR code. The QR opens one public page that only
takes a photo of the signed ballot for that home (owner's card 2026-12-18,
"Photo upload by code; voting signs in"); voting online still needs a sign-in.

A signed ballot comes back three ways: a photo through that page, a scan
emailed to the association's inbox (matched by its reference or QR, like
paper ARC forms), or the paper itself, which the teller scans and adds.
Each arrival is an ``AmendmentPaperScan``; nothing counts until the ballot's
independent teller checks it (``AmendmentPaperCheck``), and the first ballot
received for a home counts (owner's card 2026-12-18): a later one is kept,
not counted. All three are never changed.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import ScopedAppendOnlyModel, ScopedAppendOnlyQuerySet


class TellerOnlyQuerySet(ScopedAppendOnlyQuerySet):
    """Paper ballots are read only by the services, which check that the
    reader is the ballot's teller: no role reads them through a page's
    scoped query."""

    def for_user(self, user):
        clone = self._clone()
        clone._scope_ok = True
        return clone.none()


class PaperSource(models.TextChoices):
    PHOTO = "photo", "Photo sent from the ballot's QR code"
    EMAIL = "email", "Scan emailed to the association"
    MAIL = "mail", "Paper ballot received by mail, scanned by the teller"


class PaperOutcome(models.TextChoices):
    COUNTED = "counted", "Counted"
    KEPT = "kept", "Kept, not counted (the home's first ballot already counts)"
    LATE = "late", "Kept, not counted (arrived after voting closed)"
    INVALID = "invalid", "Not valid"
    RETURNED = "returned", "Not a ballot: back to the Inbox"


class AmendmentPaperCode(ScopedAppendOnlyModel):
    """One home's paper ballot reference for one amendment ballot: made the
    first time that home's ballot is printed; a reprint carries the same.
    The code is 8 random characters (no 0/O, 1/I/L); the QR's link is a
    keyed hash of it (``governance.amendment_paper.photo_token``), never
    stored."""

    ballot = models.ForeignKey(
        "governance.AmendmentBallot", on_delete=models.PROTECT, related_name="+"
    )
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    code = models.CharField(max_length=8)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    objects = TellerOnlyQuerySet.as_manager()
    scope_lot_path = "lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["ballot", "lot"], name="amendment_paper_code_once"),
        ]

    def __str__(self) -> str:  # never the code
        return f"paper ballot reference #{self.pk}"

    @property
    def text(self) -> str:
        return f"AMD-{self.pk}-{self.code}"


class AmendmentPaperScan(ScopedAppendOnlyModel):
    """A signed paper ballot that came back: its home (from the reference),
    how it came, when, and its files. Waits for the teller's check."""

    ballot = models.ForeignKey(
        "governance.AmendmentBallot", on_delete=models.PROTECT, related_name="+"
    )
    reference = models.ForeignKey(AmendmentPaperCode, on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    source = models.CharField(max_length=8, choices=PaperSource.choices)
    # An emailed scan: the email and its released (clean) attachment ids.
    email = models.ForeignKey(
        "comms.InboundEmail", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    attachment_ids = models.JSONField(default=list)
    # A paper ballot the teller scanned and added.
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    received_at = models.DateTimeField(default=timezone.now)
    # When it was added to the portal. ``received_at`` may be earlier: the day
    # the teller says the letter arrived (catch-up #295 BUG-007). Empty on
    # ballots added before this was kept.
    added_at = models.DateTimeField(default=timezone.now, null=True, blank=True)

    objects = TellerOnlyQuerySet.as_manager()
    scope_lot_path = "lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()

    class Meta:
        ordering = ["received_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["email"],
                condition=models.Q(email__isnull=False),
                name="amendment_paper_scan_once_per_email",
            ),
            models.CheckConstraint(
                condition=models.Q(source="email", email__isnull=False)
                | (~models.Q(source="email") & models.Q(email__isnull=True)),
                name="amendment_paper_scan_email_source",
            ),
        ]

    def __str__(self) -> str:
        return f"paper ballot received #{self.pk}"


class AmendmentPaperCheck(ScopedAppendOnlyModel):
    """The teller's check of one paper ballot: which owner signed (the name as
    written), what was marked on each amendment, and the outcome. The counted
    choices are ``Ballot`` rows (cast by the teller, at the time the paper
    ballot was received). One per scan; never changed. Scoped through its
    scan's home (D-SEC002; 0.141 release review SEC-001)."""

    scope_lot_path = "scan__lot"

    scan = models.OneToOneField(
        AmendmentPaperScan, on_delete=models.PROTECT, related_name="paper_check"
    )
    outcome = models.CharField(max_length=8, choices=PaperOutcome.choices)
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    signer = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    signer_name = models.CharField(max_length=200, blank=True)
    # amendment id (as text) -> "for" | "against" | "blank", as read.
    marks = models.JSONField(default=dict)
    ballot_ids = models.JSONField(default=list)  # Ballot rows written
    # Amendments marked on this paper that were not counted because the
    # home's first ballot on that question already counts.
    not_counted = models.JSONField(default=list)
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"paper ballot check #{self.pk}"
