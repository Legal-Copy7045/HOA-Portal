"""Community vendor reviews (D140, optional feature "vendor_reviews").

Businesses owners hire for their own homes, with reviews by residents. This
is a directory separate from the association's own ``operations.Vendor``
records (W-9s, payments, onboarding); the board may link the two, and the
page then only says "also works for the association".

Everything a person writes waits for a board member's decision before it is
visible. What is kept, and how:

* ``CommunityVendor``: the business (name, trade, public business contact
  details). Edited only by the board; history kept. A merged entry keeps its
  row and points at the survivor (``merged_into``), so old links redirect and
  its name is an alias; ``VendorMerge`` rows say who merged and why.
* ``VendorReview``: one resident's review. It holds only the link to the
  login and the home it was written from, plus the cached state the lists
  filter on; the words are in ``ReviewRevision`` rows (one per version).
* ``ReviewRevision``, ``ReviewDecision``, ``ReviewReport``, ``ReportDecision``,
  ``ReviewWithdrawal``, ``VendorMerge``, ``VendorMergeMember``: append-only.
  A decision is approve or decline (a decline needs a reason); an edit is a
  new revision that waits for its own decision while the approved one stays
  shown; a report is decided by "keep" or "hide" (a reason for hide).

Reads go through ``for_user`` only: the public sees approved revisions of
approved reviews, the writer sees all of their own, the board and the manager
see everything (the manager never decides). Change these models only through
``community.vendor_reviews``.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from simple_history.models import HistoricalRecords

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel, ScopedAppendOnlyQuerySet
from core.scoping import ScopedModel, ScopedQuerySet

REVIEW_TEXT_MAX = 2000
REVIEW_TEXT_MIN = 20
REPORT_REASON_MAX = 500
DECISION_REASON_MAX = 500
MAX_REVISIONS = 6  # versions of one review (edits are moderated too)
MAX_PHOTOS = 4  # photos showing or waiting on one review
MAX_PHOTOS_EVER = 8  # including declined and removed ones
PHOTO_MAX_BYTES = 10 * 1024 * 1024
PHOTO_MAX_PIXELS = 40_000_000  # refused before decoding (decompression bombs)
THUMB_SIDE = 400


class _VisibleMixin:
    """``for_user``: what each kind of person may read (never the owner-lot
    pattern of core.scoping: a review belongs to the community once approved).

    ``public_q`` is what any resident with access reads, ``own_q`` what the
    writer reads, ``staff`` is everything (board and manager).
    """

    def public_q(self) -> Q:  # pragma: no cover - overridden
        return Q(pk__in=[])

    def own_q(self, user) -> Q:  # pragma: no cover - overridden
        return Q(pk__in=[])

    def for_user(self, user):
        from core import policy

        clone = self._clone()
        clone._scope_ok = True
        if not policy.can(user, "vendor_review.view"):
            return clone.none()
        if policy.can(user, "vendor_review.queue"):
            return clone
        return clone.filter(self.public_q() | self.own_q(user))


class ReviewQuerySet(_VisibleMixin, ScopedQuerySet):
    def public_q(self):
        return Q(state=VendorReview.State.APPROVED)

    def own_q(self, user):
        return Q(author=user)


class RevisionQuerySet(_VisibleMixin, ScopedAppendOnlyQuerySet):
    def public_q(self):
        # Only the version the board approved, never a later edit still waiting.
        return Q(shown_for__state=VendorReview.State.APPROVED)

    def own_q(self, user):
        return Q(review__author=user)


class OwnOnlyQuerySet(_VisibleMixin, ScopedAppendOnlyQuerySet):
    """Records only the board, the manager and the writer read: a decision
    (its reason goes to the writer), a withdrawal."""

    author_path = "revision__review__author"

    def own_q(self, user):
        return Q(**{self.author_path: user})


class WithdrawalQuerySet(OwnOnlyQuerySet):
    author_path = "review__author"


class ReportQuerySet(_VisibleMixin, ScopedAppendOnlyQuerySet):
    """Reports: staff only, and a reporter reads their own."""

    def own_q(self, user):
        return Q(by=user)


class ReportDecisionQuerySet(_VisibleMixin, ScopedAppendOnlyQuerySet):
    def own_q(self, user):
        return Q(report__by=user)


class PhotoQuerySet(_VisibleMixin, ScopedQuerySet):
    """Photos: the public reads approved photos of approved reviews (the page
    also checks the malware scan); the writer reads their own that are not
    removed; board and manager read all."""

    def public_q(self):
        return Q(state=ReviewPhoto.State.APPROVED, review__state=VendorReview.State.APPROVED)

    def own_q(self, user):
        return Q(review__author=user) & ~Q(state=ReviewPhoto.State.REMOVED)


class PhotoDecisionQuerySet(_VisibleMixin, ScopedAppendOnlyQuerySet):
    def own_q(self, user):
        return Q(photo__review__author=user)


class VendorQuerySet(_VisibleMixin, ScopedQuerySet):
    def public_q(self):
        approved = VendorReview.objects.unscoped("vendor visibility").filter(
            vendor=OuterRef("pk"), state=VendorReview.State.APPROVED
        )
        return Q(merged_into__isnull=True) & Exists(approved)

    def own_q(self, user):
        return Q(created_by=user)

    def with_public_reviews(self):
        """Vendors with at least one approved review (what the list shows)."""
        approved = VendorReview.objects.unscoped("vendor visibility").filter(
            vendor=OuterRef("pk"), state=VendorReview.State.APPROVED
        )
        return self.filter(Exists(approved), merged_into__isnull=True)


class VendorTrade(models.Model):
    """The short, editable list of kinds of work (landscaping, plumbing...)."""

    name = models.CharField(max_length=60, unique=True)
    sort = models.PositiveSmallIntegerField(default=100)
    active = models.BooleanField(default=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["sort", "name"]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args, **kwargs):
        raise PermissionError("Trades are retired, not deleted.")


class CommunityVendor(ScopedModel):
    """A business residents hire for their own homes (not an association vendor)."""

    name = models.CharField(max_length=120)
    trade = models.ForeignKey(VendorTrade, on_delete=models.PROTECT, related_name="vendors")
    phone = models.CharField(max_length=40, blank=True)
    website = models.URLField(max_length=200, blank=True)
    service_area = models.CharField(max_length=120, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    # The board may say this is also one of the association's own vendors.
    association_vendor = models.ForeignKey(
        "operations.Vendor",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="community_entries",
    )
    # Set by a merge (VendorMerge), cleared by an unmerge: this entry's reviews
    # and name now belong to the survivor.
    merged_into = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="merged_entries"
    )
    history = HistoricalRecords()

    objects = VendorQuerySet.as_manager()
    scope_person_path = "created_by__person"
    conflict_noun = "vendor entry"

    class Meta:
        ordering = ["name", "id"]
        indexes = [models.Index(fields=["name"], name="cvendor_name")]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args, **kwargs):
        raise PermissionError("Community vendors are merged, never deleted.")

    def survivor(self) -> CommunityVendor:
        """The entry this one has been merged into, following the chain."""
        seen = {self.pk}
        node = self
        while node.merged_into_id and node.merged_into_id not in seen:
            seen.add(node.merged_into_id)
            node = CommunityVendor.objects.unscoped("merge chain").get(pk=node.merged_into_id)
        return node


class VendorReview(ScopedModel):
    """One resident's review. The words live in ReviewRevision rows."""

    class State(models.TextChoices):
        PENDING = "pending", "Waiting for the board"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"
        WITHDRAWN = "withdrawn", "Withdrawn"
        HIDDEN = "hidden", "Hidden by the board"

    # Where it sits now (moves with merges) and where it was written (never).
    vendor = models.ForeignKey(CommunityVendor, on_delete=models.PROTECT, related_name="reviews")
    original_vendor = models.ForeignKey(
        CommunityVendor, on_delete=models.PROTECT, related_name="originally_reviewed"
    )
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    state = models.CharField(max_length=10, choices=State.choices, default=State.PENDING)
    latest_revision = models.ForeignKey(
        "ReviewRevision", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    shown_revision = models.ForeignKey(
        "ReviewRevision", null=True, blank=True, on_delete=models.PROTECT, related_name="shown_for"
    )
    history = HistoricalRecords()

    objects = ReviewQuerySet.as_manager()
    # The home it was written from makes it that home's own matter (D65): a
    # board member of the same household does not moderate it.
    scope_lot_path = "lot"
    conflict_user_fields = ("author",)
    conflict_noun = "review"

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["author", "-created_at"], name="vreview_author_new")]

    def __str__(self) -> str:
        return f"vendor review #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Reviews are withdrawn, never deleted.")

    @classmethod
    def scope_for_owner(cls, queryset, roles):  # not lot-scoped: see ReviewQuerySet
        return queryset.filter(pk__in=[])

    @property
    def edit_waiting(self) -> bool:
        """An edit of an approved review that no one has decided yet."""
        if (
            self.state != self.State.APPROVED
            or self.latest_revision_id is None
            or self.latest_revision_id == self.shown_revision_id
        ):
            return False
        decided = ReviewDecision.objects.unscoped("is an edit waiting").filter(
            revision_id=self.latest_revision_id
        )
        return not decided.exists()


class ReviewRevision(ScopedAppendOnlyModel):
    """One version of a review's words. A new version is a new row."""

    class CostBand(models.TextChoices):
        NONE = "", "Not given"
        UNDER_500 = "under_500", "Under $500"
        B500_2000 = "500_2000", "$500 to $2,000"
        B2000_10000 = "2000_10000", "$2,000 to $10,000"
        OVER_10000 = "over_10000", "Over $10,000"

    review = models.ForeignKey(VendorReview, on_delete=models.PROTECT, related_name="revisions")
    number = models.PositiveSmallIntegerField()
    rating = models.PositiveSmallIntegerField()
    work_kind = models.CharField(max_length=120)
    worked_on = models.DateField()  # the first of the month of the work
    cost_band = models.CharField(max_length=12, choices=CostBand.choices, blank=True)
    text = models.TextField(max_length=REVIEW_TEXT_MAX)
    hire_again = models.BooleanField()
    show_identity = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    objects = RevisionQuerySet.as_manager()
    scope_person_path = "review__author__person"

    class Meta:
        ordering = ["review_id", "number"]
        constraints = [
            models.UniqueConstraint(fields=["review", "number"], name="vreview_revision_number"),
            models.CheckConstraint(
                condition=Q(rating__gte=1, rating__lte=5), name="vreview_rating_1_5"
            ),
        ]

    def __str__(self) -> str:
        return f"vendor review #{self.review_id} version {self.number}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.filter(pk__in=[])


class ReviewDecision(ScopedAppendOnlyModel):
    """The board's decision on one version: approved, or declined with a reason.
    One per version; never edited."""

    class Outcome(models.TextChoices):
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"

    revision = models.OneToOneField(
        ReviewRevision, on_delete=models.PROTECT, related_name="decision"
    )
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    reason = models.CharField(max_length=DECISION_REASON_MAX, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    objects = OwnOnlyQuerySet.as_manager()
    scope_person_path = "revision__review__author__person"

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome="approved") | ~Q(reason=""), name="vreview_decline_has_reason"
            )
        ]

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.filter(pk__in=[])

    def __str__(self) -> str:
        return f"vendor review decision #{self.pk}"


class ReviewWithdrawal(ScopedAppendOnlyModel):
    """The writer withdrew the review: hidden for good, the record kept."""

    review = models.OneToOneField(VendorReview, on_delete=models.PROTECT, related_name="withdrawal")
    at = models.DateTimeField(default=timezone.now)

    objects = WithdrawalQuerySet.as_manager()
    scope_person_path = "review__author__person"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.filter(pk__in=[])

    def __str__(self) -> str:
        return f"vendor review withdrawal #{self.pk}"


class ReviewPhoto(ScopedModel):
    """One photo of the work on a review. The files are two private
    ``documents.Attachment`` rows owned by this record (labels ``full`` and
    ``thumb``), both re-encoded here: the original is never stored. A photo
    waits for the board on its own, also when added to an approved review."""

    class State(models.TextChoices):
        PENDING = "pending", "Waiting for the board"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"
        REMOVED = "removed", "Removed by the writer"

    review = models.ForeignKey(VendorReview, on_delete=models.PROTECT, related_name="photos")
    caption = models.CharField(max_length=120, blank=True)  # the alt text
    state = models.CharField(max_length=9, choices=State.choices, default=State.PENDING)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    objects = PhotoQuerySet.as_manager()
    scope_person_path = "review__author__person"
    conflict_noun = "photo"

    class Meta:
        ordering = ["review_id", "created_at", "id"]

    def __str__(self) -> str:
        return f"vendor review photo #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Photos are removed or declined, never deleted.")

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.filter(pk__in=[])

    @property
    def alt(self) -> str:
        return self.caption or "Photo of the work from this review"


class PhotoDecision(ScopedAppendOnlyModel):
    """The board's decision on one photo: approved, or declined with a reason.
    A declined photo is kept for the record and never shown."""

    photo = models.OneToOneField(ReviewPhoto, on_delete=models.PROTECT, related_name="decision")
    outcome = models.CharField(max_length=8, choices=ReviewDecision.Outcome.choices)
    reason = models.CharField(max_length=DECISION_REASON_MAX, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    objects = PhotoDecisionQuerySet.as_manager()
    scope_person_path = "photo__review__author__person"

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome="approved") | ~Q(reason=""), name="vreview_photo_decline_reason"
            )
        ]

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.filter(pk__in=[])

    def __str__(self) -> str:
        return f"vendor review photo decision #{self.pk}"


class ReviewReport(ScopedAppendOnlyModel):
    """A resident's report of an approved review. It goes to the board; the
    review stays visible until the board decides to hide it."""

    review = models.ForeignKey(VendorReview, on_delete=models.PROTECT, related_name="reports")
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=REPORT_REASON_MAX)
    at = models.DateTimeField(default=timezone.now)

    objects = ReportQuerySet.as_manager()
    scope_person_path = "by__person"

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["review", "by"], name="vreview_one_report_each")
        ]

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.filter(pk__in=[])

    def __str__(self) -> str:
        return f"vendor review report #{self.pk}"


class ReportDecision(ScopedAppendOnlyModel):
    """The board's decision on one report: keep the review visible, or hide it
    (a reason is required to hide)."""

    class Outcome(models.TextChoices):
        KEPT = "kept", "Kept visible"
        HIDDEN = "hidden", "Hidden"

    report = models.OneToOneField(ReviewReport, on_delete=models.PROTECT, related_name="decision")
    outcome = models.CharField(max_length=6, choices=Outcome.choices)
    reason = models.CharField(max_length=DECISION_REASON_MAX, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    objects = ReportDecisionQuerySet.as_manager()
    scope_person_path = "report__by__person"

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(outcome="kept") | ~Q(reason=""), name="vreview_hide_has_reason"
            )
        ]

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.filter(pk__in=[])

    def __str__(self) -> str:
        return f"vendor review report decision #{self.pk}"


class VendorMerge(AppendOnlyModel):
    """Board members merged duplicate entries into a survivor, or split one
    back out (an unmerge is a new row naming the merge it undoes). Board and
    manager read these through the merge page only."""

    class Kind(models.TextChoices):
        MERGE = "merge", "Merged"
        UNMERGE = "unmerge", "Split back out"

    kind = models.CharField(max_length=7, choices=Kind.choices)
    survivor = models.ForeignKey(CommunityVendor, on_delete=models.PROTECT, related_name="merges")
    reverses = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by"
    )
    reason = models.CharField(max_length=DECISION_REASON_MAX)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)
    reviews_moved = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-at", "-id"]

    def __str__(self) -> str:
        return f"vendor {self.kind} #{self.pk}"


class VendorMergeMember(AppendOnlyModel):
    """An entry taken in (merge) or split out (unmerge) by one VendorMerge."""

    merge = models.ForeignKey(VendorMerge, on_delete=models.PROTECT, related_name="members")
    vendor = models.ForeignKey(CommunityVendor, on_delete=models.PROTECT, related_name="+")
    name = models.CharField(max_length=120)  # the alias: its name at the time

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["merge", "vendor"], name="vendormerge_member_once")
        ]

    def __str__(self) -> str:
        return f"vendor merge member #{self.pk}"
