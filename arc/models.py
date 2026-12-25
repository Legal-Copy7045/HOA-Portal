"""Architectural review requests (CLAUDE.md "ARC workflow")."""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.functional import cached_property

from arc import choices, permits
from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel, ScopedAppendOnlyQuerySet
from core.capacity import SigningCapacityFields
from core.scoping import ScopedModel, ScopedQuerySet


class ArcState(models.TextChoices):
    DRAFT = "draft", "Draft"
    NEIGHBORS = "neighbors", "Awaiting neighbor acknowledgments"
    SUBMITTED = "submitted", "Submitted (completeness check)"
    IN_REVIEW = "in_review", "In review"
    APPROVED = "approved", "Approved"
    APPROVED_WITH_CONDITIONS = "approved_with_conditions", "Approved with conditions"
    # D119: a conditional approval that waits for the township permit(s); the
    # committee then confirms the permit and gives the full approval.
    APPROVED_PENDING_PERMIT = "approved_pending_permit", "Approved pending township permit"
    PERMIT_REVIEW = "permit_review", "Permit submitted (committee to confirm)"
    DENIED = "denied", "Denied"
    # Owner 2026-12-01: the committee sent it back for changes; the owner
    # revises and resubmits the same request (the review clock is paused).
    CHANGES_REQUESTED = "changes_requested", "Changes requested"
    APPEAL = "appeal", "Under appeal"
    APPEAL_DECIDED = "appeal_decided", "Appeal decided"
    COMPLETED = "completed", "Completed"
    WITHDRAWN = "withdrawn", "Withdrawn"


# The states an ARC request is still open in: waiting on the owner, neighbors,
# the committee or a township permit (0.61.0 review BUG-001: one list for the
# ARC list's and My requests' "Open" tabs).
OPEN_STATES = (
    ArcState.DRAFT,
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.CHANGES_REQUESTED,
    ArcState.APPROVED_PENDING_PERMIT,
    ArcState.PERMIT_REVIEW,
    ArcState.APPEAL,
)

# The committee's decision is still to come, so its due date is shown (#722).
AWAITING_DECISION = {
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.CHANGES_REQUESTED,
}


DECIDED = {ArcState.APPROVED, ArcState.APPROVED_WITH_CONDITIONS, ArcState.DENIED}
# Owner 2026-12-12 (D-ARC-APPEAL): only a decision that imposes something on
# the owner may be appealed: a denial, or an approval with conditions. A plain
# approval (deemed or after the permit included) has nothing to appeal; an
# approval pending the permit is not final yet (the permit check decides).
APPEALABLE = {ArcState.APPROVED_WITH_CONDITIONS, ArcState.DENIED}


class ArcRequestQuerySet(ScopedQuerySet):
    def for_user(self, user):
        from core import policy

        if policy.can(user, "arc.view_all"):
            clone = self._clone()
            clone._scope_ok = True
            return clone
        return super().for_user(user)


class ArcRequest(ScopedModel):
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    applicant = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    title = models.CharField(max_length=200)
    description = models.TextField()
    # Legacy single kind (before 0.71.0); new rows keep the choices in
    # ``project_types``. Read both through ``type_names``.
    project_type = models.CharField(max_length=60, blank=True)
    project_types = models.JSONField(
        default=list,
        blank=True,
        help_text="The kinds of project chosen (names), one or more.",  # us-english: keep
    )
    # Size the owner gave for a kind that has a size rule: {"Shed": "150"}.
    project_sizes = models.JSONField(default=dict, blank=True)
    planned_start = models.DateField(null=True, blank=True)
    # From the association's alteration request form (Milestone 4).
    planned_completion = models.DateField(null=True, blank=True)
    location = models.CharField(
        max_length=8,
        blank=True,
        choices=[("front", "Front"), ("side", "Side"), ("rear", "Rear"), ("other", "Other")],
        help_text="Where the alteration is, with respect to the nearest unit.",
    )
    # Legacy single place (before 0.71.0); see ``location_codes``.
    locations = models.JSONField(
        default=list, blank=True, help_text="Where the alteration is: one or more place codes."
    )
    location_detail = models.CharField(max_length=200, blank=True)
    materials = models.TextField(
        blank=True, help_text="Materials (or shrubs) installed or removed, quantities, contractors."
    )
    affected_lots = models.ManyToManyField(
        "community.Lot",
        blank=True,
        related_name="+",
        help_text="Neighboring lots affected (recusal).",
    )
    state = models.CharField(max_length=32, choices=ArcState.choices, default=ArcState.DRAFT)
    state_changed_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(default=timezone.now)
    submitted_at = models.DateTimeField(null=True, blank=True)
    complete_at = models.DateTimeField(null=True, blank=True)
    review_due_on = models.DateField(null=True, blank=True)
    # Owner 2026-12-08 (0.88.0): when the daily check first found too few ARC
    # reviewers not recused to decide this round (the board is asked to
    # appoint another); cleared when enough are back before any referral.
    reviewer_short_since = models.DateTimeField(null=True, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    appeal_due_on = models.DateField(null=True, blank=True)

    @property
    def appeal_by(self):
        """The appeal deadline to show: only while the decision may be (or is
        being) appealed. A plain approval decided before D-ARC-APPEAL kept a
        date; it is no longer shown."""
        if self.state in APPEALABLE or self.state == ArcState.APPEAL:
            return self.appeal_due_on
        return None

    # Owner 2026-12-01: decisions need matching votes (DecisionVote); a send
    # back opens a new review round, so earlier votes no longer count.
    review_round = models.PositiveIntegerField(default=1)
    changes_requested_at = models.DateTimeField(null=True, blank=True)
    paused_days_left = models.IntegerField(
        null=True, blank=True, help_text="Review days left when sent back (rule: continue)."
    )
    neighbors_again = models.BooleanField(
        default=False, help_text="The changes asked for affect the neighbors: ask them again."
    )
    # Too few people could decide: referred to the next board meeting.
    referred_stage = models.CharField(max_length=10, blank=True)
    referred_at = models.DateTimeField(null=True, blank=True)

    objects = ArcRequestQuerySet.as_manager()
    scope_lot_path = "lot"
    # Own matters (D65): the applicant, and the recusal rule below.
    conflict_person_fields = ("applicant",)
    conflict_noun = "architectural request"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        from core.scoping import owner_era_q

        # The applicant keeps their own request only while they still own the lot.
        mine = (
            models.Q(applicant_id=roles.filer_person_id, lot_id__in=roles.owned_lot_ids)
            if roles.filer_person_id
            else models.Q(pk__in=[])
        )
        return queryset.filter(owner_era_q(roles) | mine)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"ARC #{self.pk}: {self.title}"

    @property
    def type_names(self) -> list[str]:
        return choices.type_names(self.project_types, self.project_type)

    @property
    def location_codes(self) -> list[str]:
        return choices.location_codes(self.locations, self.location)

    @property
    def types_display(self) -> str:
        return choices.join_types(self.type_names)

    @property
    def locations_display(self) -> str:
        return choices.join_locations(self.location_codes)

    @property
    def permit_summary(self):
        """The township permit finding (arc/permits.py, D172). A list sets
        ``_permit_summary`` once for every row; otherwise it is worked out."""
        cached = getattr(self, "_permit_summary", None)
        if cached is None:
            from arc import services

            cached = self._permit_summary = services.permit_summary(self)
        return cached

    @cached_property
    def _appeal_label(self) -> str:
        """The board's answer, not only that there is one (#722). At most one
        appeal is decided for a request, so few rows ever ask."""
        last = self.decisions.filter(is_appeal=True).order_by("-decided_at", "-id").first()
        if last is None:
            return self.get_state_display()
        if last.outcome == ArcState.DENIED:
            return "Appeal denied"
        if last.outcome == ArcState.APPROVED_WITH_CONDITIONS:
            return "Appeal approved with conditions"
        return "Appeal approved"

    @property
    def decision_due(self):
        """The day a decision is due, only while one is still to come (#722)."""
        return self.review_due_on if self.state in AWAITING_DECISION else None

    @property
    def state_label(self) -> str:
        """The state as the pages show it. Owner 2026-12-14: pending a permit is
        no longer an approval, so it reads as the step it is; the stored label
        stays for decisions recorded before 0.108."""
        if self.state == ArcState.APPROVED_PENDING_PERMIT:
            return "Pending Homeowner Update: township permit"
        if self.state == ArcState.APPEAL_DECIDED:
            return self._appeal_label
        return self.get_state_display()

    def conflict_of_interest(self, user) -> bool:
        """Own matters (D65) include the ARC recusal rule: an owner of an
        affected or neighboring home takes no staff step on it either."""
        from arc.services import is_recused

        return is_recused(user, self)

    def conflict_message(self, user) -> str:
        """The recusal wording ARC has always used, saying why."""
        from core import conflicts

        if conflicts.own_matter(user, self, hooks=False):
            return (
                "You are recused from this request: it is your own home's, so another board"
                " member handles it."
            )
        return "You are recused from this request: your home is affected by it."

    def delete(self, *args, **kwargs):
        raise PermissionError("ARC requests are kept; withdraw instead.")


class ArcRequestRevision(AppendOnlyModel):
    """What a draft said before its owner edited it. Every edit keeps the
    earlier wording, so a request returned as incomplete still shows what was
    first submitted. Never changed."""

    request = models.ForeignKey(ArcRequest, on_delete=models.PROTECT, related_name="revisions")
    title = models.CharField(max_length=200)
    description = models.TextField()
    project_type = models.CharField(max_length=60, blank=True)
    project_types = models.JSONField(default=list, blank=True)
    project_sizes = models.JSONField(default=dict, blank=True)
    planned_start = models.DateField(null=True, blank=True)
    planned_completion = models.DateField(null=True, blank=True)
    location = models.CharField(max_length=8, blank=True)
    locations = models.JSONField(default=list, blank=True)
    location_detail = models.CharField(max_length=200, blank=True)
    materials = models.TextField(blank=True)
    was_submitted = models.BooleanField(
        default=False, help_text="This wording had been submitted to the committee."
    )
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"ARC revision #{self.pk}"

    # Rows from before 0.71.0 hold one value in the old columns (append-only,
    # so never rewritten): they read as one-item lists.
    @property
    def type_names(self) -> list[str]:
        return choices.type_names(self.project_types, self.project_type)

    @property
    def location_codes(self) -> list[str]:
        return choices.location_codes(self.locations, self.location)

    @property
    def types_display(self) -> str:
        return choices.join_types(self.type_names)

    @property
    def locations_display(self) -> str:
        return choices.join_locations(self.location_codes)


class Position(models.TextChoices):
    APPROVE = "approve", "Approve"
    APPROVE_WITH_CONDITIONS = "approve_with_conditions", "Approve with conditions"
    DENY = "deny", "Deny"


class ReviewerVote(AppendOnlyModel):
    """A reviewer's position (deliberation). Hidden from the applicant and from
    recused reviewers. A changed mind is a new row; the latest counts."""

    request = models.ForeignKey(ArcRequest, on_delete=models.PROTECT, related_name="+")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    position = models.CharField(max_length=32, choices=Position.choices)
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"vote #{self.pk}"


class Decision(AppendOnlyModel):
    """The ARC (or, on appeal, the board) decision. Never changed."""

    request = models.ForeignKey(ArcRequest, on_delete=models.PROTECT, related_name="decisions")
    outcome = models.CharField(max_length=32, choices=ArcState.choices)
    conditions = models.TextField(blank=True)
    reasons = models.TextField(blank=True)
    citation = models.CharField(max_length=200, blank=True)
    is_appeal = models.BooleanField(default=False)
    deemed = models.BooleanField(default=False, help_text="Approved because the clock ran out.")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)
    # Owner 2026-12-01: the people whose matching votes made the decision
    # (user ids, in the order they voted); empty for deemed approvals.
    agreed_by = models.JSONField(default=list, blank=True)
    at_board_meeting = models.CharField(
        max_length=200, blank=True, help_text="Minutes or resolution, when referred to a meeting."
    )
    # D-APPEAL-CLEAR (owner 2026-12-24): the letter says plainly not to start
    # denied work and how to appeal, by the date fixed here. False on decisions
    # from before it, so a letter already sent prints the same again.
    plain_appeal = models.BooleanField(default=False, db_default=False)
    appeal_by = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["decided_at", "id"]

    def __str__(self) -> str:
        return f"decision #{self.pk}"


SEND_BACK = "send_back"
# How each vote reads on the page (owner 2026-12-14: never the stored value).
VOTE_WORDS = {
    "approved": "Approve",
    "approved_with_conditions": "Approve with conditions",
    "approved_pending_permit": "Approve pending township permit",
    "denied": "Deny",
    SEND_BACK: "Send back for changes",
}


class VoteStage(models.TextChoices):
    REVIEW = "review", "Committee review"
    APPEAL = "appeal", "Appeal"


class DecisionVote(AppendOnlyModel):
    """One person's vote toward a decision (owner 2026-12-01): the decision
    takes effect when enough people not recused record the same outcome in
    the same round. A changed mind is a new row; the latest counts. Never
    shown to the applicant."""

    request = models.ForeignKey(ArcRequest, on_delete=models.PROTECT, related_name="+")
    stage = models.CharField(max_length=10, choices=VoteStage.choices)
    round = models.PositiveIntegerField(default=1)
    voter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    # An ArcState decision value, or SEND_BACK.
    outcome = models.CharField(max_length=32)
    conditions = models.TextField(blank=True)
    reasons = models.TextField(blank=True)
    citation = models.CharField(max_length=200, blank=True)
    affects_neighbors = models.BooleanField(default=False)
    at_board_meeting = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    @property
    def outcome_label(self) -> str:
        return VOTE_WORDS.get(self.outcome, self.outcome.replace("_", " ").capitalize())

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"ARC vote #{self.pk}"


class VoteReminder(AppendOnlyModel):
    """A reminder to vote sent from the decision panel (owner 2026-12-09,
    0.88.0): who sent it, to whom, for which stage and round. Also the rate
    limit: one per voter per request per day."""

    request = models.ForeignKey(ArcRequest, on_delete=models.PROTECT, related_name="+")
    stage = models.CharField(max_length=10, choices=VoteStage.choices)
    round = models.PositiveIntegerField(default=1)
    voter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"ARC vote reminder #{self.pk}"


class ArcFileRemoval(AppendOnlyModel):
    """An applicant took a plan or photo off their draft (owner 2026-12-09,
    0.88.0). The file itself is never deleted (attachments are append-only
    and every version is kept): this record hides it from the request's
    Plans and photos and from everyone it is sent to from then on."""

    request = models.ForeignKey(ArcRequest, on_delete=models.PROTECT, related_name="+")
    attachment = models.OneToOneField(
        "documents.Attachment", on_delete=models.PROTECT, related_name="+"
    )
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["removed_at", "id"]

    def __str__(self) -> str:
        return f"ARC file removal #{self.pk}"


class ArcProjectType(models.Model):
    """A kind of project owners choose when they apply (fence, shed, paint...).
    Board-configured; what each type needs comes from the Declaration or the
    ARC guidelines, cited here."""

    name = models.CharField(max_length=60, unique=True)
    # Names it had before: requests keep the name they were made with, and the
    # permit rule goes on applying to them (``arc.services.permit_rules``).
    former_names = models.JSONField(default=list, blank=True)
    guidance = models.TextField(
        blank=True, help_text="What to include: drawings, materials, colors, a plot plan..."
    )
    citation = models.CharField(max_length=200, blank=True)
    # Township permit rule (0.73.0), set by the board; blank = not decided,
    # which requires nothing. See arc/permits.py.
    permit_rule = models.CharField(
        max_length=12,
        blank=True,
        choices=permits.RULE_CHOICES[1:],
        # us-english: keep (stored in migration state)
        help_text="Does the township ask for a permit for this kind of project?",
    )
    permit_threshold = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="With 'needed above a size': a permit is needed above this size.",
    )
    permit_unit = models.CharField(max_length=10, blank=True, choices=permits.UNIT_CHOICES)
    permit_note = models.CharField(max_length=300, blank=True)
    permit_citation = models.CharField(
        max_length=200, blank=True, help_text="Township code section or ordinance."
    )
    active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=100)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args, **kwargs):
        raise PermissionError("Project types are retired, not deleted (requests refer to them).")


# --- Neighbor sign-off (Milestone 3 phase 7) ------------------------------------------


class NeighborSide(models.TextChoices):
    LEFT = "left", "Left"
    RIGHT = "right", "Right"
    OTHER = "other", "Also affected"


class LotNeighbor(ScopedModel):
    """For each lot, the board records its left and right neighbors (from the
    development plan) and any other lots a project there affects. They are
    asked to sign off on that lot's ARC requests, and are treated as affected
    lots (their owners are recused from reviewing). Defined per lot: a corner
    lot's neighbors need not mirror."""

    scope_lot_path = "lot"
    objects = ScopedQuerySet.as_manager()

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    neighbor = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    side = models.CharField(max_length=8, choices=NeighborSide.choices, default=NeighborSide.OTHER)

    class Meta:
        ordering = ["lot", "side", "neighbor"]
        constraints = [
            models.UniqueConstraint(fields=["lot", "neighbor"], name="lot_neighbor_once"),
            models.CheckConstraint(
                condition=~models.Q(lot=models.F("neighbor")), name="lot_not_own_neighbor"
            ),
            models.UniqueConstraint(
                fields=["lot", "side"],
                condition=models.Q(side__in=["left", "right"]),
                name="lot_one_left_one_right",
            ),
        ]

    def __str__(self) -> str:
        return f"neighbor #{self.pk}"


def _neighbor_import_key(instance, filename):
    import uuid

    return f"neighbor-imports/{uuid.uuid4().hex}"


class NeighborImport(models.Model):
    """A home neighbors file uploaded by the board (D176): each home's left
    and right neighbors and other affected homes, by lot number. Like the
    register import (D54): the file is private (random key, board only,
    streamed after a permission and scan check), removed by the board after
    the import or automatically after ``REGISTER_IMPORT_FILE_DAYS``; this
    record of who, when and how many stays. Counts only."""

    class Kind(models.TextChoices):
        CSV = "csv", "CSV"
        XLSX = "xlsx", "Excel workbook"

    file = models.FileField(upload_to=_neighbor_import_key, max_length=200, blank=True)
    kind = models.CharField(max_length=4, choices=Kind.choices)
    original_filename = models.CharField(max_length=200)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    scan_result = models.CharField(max_length=16)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(default=timezone.now)
    imported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    imported_at = models.DateTimeField(null=True, blank=True)
    # Numbers only: rows, homes_set, neighbors_added, unchanged, conflicts, changed.
    counts = models.JSONField(default=dict, blank=True)
    file_removed_at = models.DateTimeField(null=True, blank=True)
    file_removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-uploaded_at", "-id"]

    def __str__(self) -> str:
        return f"Neighbor import #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("NeighborImport records are never deleted.")

    @property
    def has_file(self) -> bool:
        return bool(self.file) and self.file_removed_at is None


class NeighborImportScan(AppendOnlyModel):
    """A later malware scan of a neighbors file ("Check again" after the
    scanner was unavailable). The newest row wins over the first result."""

    neighbor_import = models.ForeignKey(
        NeighborImport, on_delete=models.PROTECT, related_name="scans"
    )
    result = models.CharField(max_length=16)
    scanner = models.CharField(max_length=50)
    scanned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-scanned_at", "-id"]

    def __str__(self) -> str:
        return f"scan {self.result}"


class SignoffState(models.TextChoices):
    PENDING = "pending", "Waiting"
    APPROVED = "approved", "Acknowledged, no objection"
    OBJECTED = "objected", "Acknowledged, objects"
    WITHDRAWN = "withdrawn", "No longer asked"
    # 0.48.0: the deadline passed without an answer; neither an approval nor
    # an objection. A late answer is still recorded (and shown as late).
    NO_RESPONSE = "no_response", "No response"
    # 0.62.0 (BUG-001): a signed paper or scanned form shows only that the
    # neighbor was told. Neither "no objection" nor an objection: it counts as
    # answered, and an owner of the home may still answer in the portal.
    ACKNOWLEDGED = "acknowledged", "Acknowledged on paper (signed form)"


# Request states in which a neighbor can still view and answer a waiting request.
NEIGHBOR_VISIBLE_STATES = (
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.APPEAL,
)


class SignoffRequest(ScopedModel):
    """One neighbor (a lot, or an extra address) asked to sign off on an ARC
    request. Their answer is an append-only SignoffResponse; ``state`` mirrors
    the latest one for listing. A neighbor without a portal login gets a
    single-use, expiring emailed link (only its hash is stored)."""

    arc_request = models.ForeignKey(ArcRequest, on_delete=models.PROTECT, related_name="signoffs")
    lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Extra addresses (not a lot in the community, or a specific person).
    name = models.CharField(max_length=200, blank=True)
    address = models.CharField(max_length=300, blank=True)
    email = models.EmailField(blank=True)
    state = models.CharField(
        max_length=12, choices=SignoffState.choices, default=SignoffState.PENDING
    )
    token_hash = models.CharField(max_length=64, blank=True)
    token_expires_at = models.DateTimeField(null=True, blank=True)
    # When this neighbor was first asked, in this round: the time to answer counts from here.
    sent_at = models.DateTimeField(null=True, blank=True)
    # The latest email from Send a reminder (the wait between two); never moves the deadline.
    last_emailed_at = models.DateTimeField(null=True, blank=True)
    # Counts the times they were asked afresh after the project changed: each round has its
    # own reminders and its own "no response".
    ask_round = models.PositiveSmallIntegerField(default=1)
    # From the lot's neighbor list, or added by the board: the homeowner
    # cannot remove it; the board can.
    locked = models.BooleanField(default=False)
    # 0.62.0 (BUG-004): put on the list because the home was recorded on the
    # request's Affected homes card; removing it there withdraws it while
    # still waiting (an answer stays on record).
    asked_as_affected = models.BooleanField(default=False)
    # Owner 2026-12-08 (review 0.85.0 M2): put on the list by the committee
    # or the board (the plan neighbors, the Affected homes card, or added by
    # ARC staff), not by the applicant. Only such a home recuses its people
    # (``arc.services.is_recused``); a home the applicant added is asked all
    # the same but recuses nobody. Set when the row is (re)added, never
    # cleared while the home stays on the list.
    committee_added = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    objects = ScopedQuerySet.as_manager()
    scope_lot_path = "lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Owners see the acknowledgements asked of their own lot (their
        neighbors' projects) once they were actually asked: never a draft, and
        only while the request is still open (BUG-002, BUG-008, SEC-001), and
        only those sent since they own the lot: a buyer never sees what the
        seller was asked or answered (SEC-001); and those on their own ARC
        requests."""
        from core.scoping import owned_since_q

        asked = models.Q(pk__in=[])
        for lot_id, since in roles.owned_since:
            if lot_id in roles.owned_lot_ids:
                # The sale day splits at the transfer (Aikido #6).
                asked |= owned_since_q(roles, lot_id, since, field="sent_at")
        still_open = models.Q(arc_request__state__in=NEIGHBOR_VISIBLE_STATES)
        return queryset.filter(
            (asked & still_open)
            | models.Q(
                arc_request__applicant_id=roles.person_id,
                arc_request__lot_id__in=roles.owned_lot_ids,
            )
        )

    class Meta:
        ordering = ["arc_request", "lot__number", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["arc_request", "lot"],
                condition=models.Q(lot__isnull=False),
                name="signoff_once_per_lot",
            ),
            models.CheckConstraint(
                condition=models.Q(lot__isnull=False) | ~models.Q(address=""),
                name="signoff_lot_or_address",
            ),
        ]

    def __str__(self) -> str:
        return f"sign-off #{self.pk}"

    @property
    def label(self) -> str:
        names = getattr(self, "owner_names", "")
        if self.lot_id:
            who = f"{names}, " if names else ""
            return f"{who}{self.lot.label}"
        return f"{self.name}, {self.address}" if self.name else self.address


class SignoffChannel(models.TextChoices):
    PORTAL = "portal", "In the portal"
    LINK = "link", "By emailed review link"
    PAPER = "paper", "Signed paper form (entered by staff)"
    AI = "ai", "Signed paper form (read automatically)"


# WD-HOME-027: the short "how" on a neighbor's row of the request page.
CHANNEL_WORDS = {
    SignoffChannel.PORTAL: "in the portal",
    SignoffChannel.LINK: "by emailed link",
    SignoffChannel.PAPER: "on paper",
    SignoffChannel.AI: "read automatically",
}


class SignoffResponse(AppendOnlyModel, SigningCapacityFields):
    """A neighbor's answer. Never changed; a change of mind is a new row.
    D142: it keeps the capacity the neighbor answered in and the street line
    of the neighboring home it was asked of, as they were at that moment
    (never looked up again: a neighbor who sells still shows that address)."""

    signoff = models.ForeignKey(SignoffRequest, on_delete=models.PROTECT, related_name="responses")
    position = models.CharField(
        max_length=12,
        choices=[
            (SignoffState.APPROVED, "Acknowledged, no objection"),
            (SignoffState.OBJECTED, "Acknowledged, objects"),
            (SignoffState.ACKNOWLEDGED, "Acknowledged on paper (signed form)"),
        ],
    )
    signer_name = models.CharField(max_length=200)
    comment = models.TextField(blank=True)
    signed_on = models.DateField(null=True, blank=True)
    channel = models.CharField(max_length=8, choices=SignoffChannel.choices)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The scanned form this came from, if any (an attachment on the ARC request).
    evidence_attachment_id = models.PositiveBigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"sign-off response #{self.pk}"

    @property
    def answered_on(self):
        """The date signed, else the day it was recorded (WD-HOME-027)."""
        return self.signed_on or timezone.localtime(self.created_at).date()

    @property
    def channel_words(self) -> str:
        """How it came in, in a few words for the request page's one line."""
        return CHANNEL_WORDS.get(self.channel, self.get_channel_display().lower())


class ScanReading(models.Model):
    """One automatic reading of an uploaded signed form. Its proposals wait
    for a person to confirm, unless the board switched on automatic confirming."""

    arc_request = models.ForeignKey(ArcRequest, on_delete=models.PROTECT, related_name="+")
    attachment_id = models.PositiveBigIntegerField()
    state = models.CharField(max_length=12, default="queued")  # queued, done, failed
    error = models.CharField(max_length=200, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"scan reading #{self.pk}"


class SignoffProposal(models.Model):
    """What the reader thinks one signature says. Never trusted on its own."""

    reading = models.ForeignKey(ScanReading, on_delete=models.PROTECT, related_name="proposals")
    signoff = models.ForeignKey(
        SignoffRequest, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    signer_name = models.CharField(max_length=200, blank=True)
    position = models.CharField(max_length=12, blank=True)
    signed_on = models.DateField(null=True, blank=True)
    confidence = models.PositiveSmallIntegerField(default=0)  # 0-100
    state = models.CharField(max_length=12, default="pending")  # pending, confirmed, rejected
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    def __str__(self) -> str:
        return f"proposal #{self.pk}"


class SignoffReminder(AppendOnlyModel):
    """A reminder to a neighbor who has not answered (0.48.0): by email to a
    neighbor with a login, else a paper reminder for the staff to mail."""

    signoff = models.ForeignKey(SignoffRequest, on_delete=models.PROTECT, related_name="reminders")
    ask_round = models.PositiveSmallIntegerField(default=1)  # SignoffRequest.ask_round
    number = models.PositiveSmallIntegerField()  # 1: the first reminder, 2: the last
    channel = models.CharField(max_length=8)  # email | paper
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["sent_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["signoff", "ask_round", "number"], name="one_reminder_each"
            ),
        ]

    def __str__(self) -> str:
        return f"acknowledgment reminder #{self.pk}"


class SignoffLapse(AppendOnlyModel):
    """The deadline passed without an answer (0.48.0): recorded as "no
    response after N reminders", neither an approval nor an objection."""

    signoff = models.ForeignKey(SignoffRequest, on_delete=models.PROTECT, related_name="lapses")
    ask_round = models.PositiveSmallIntegerField(default=1)  # SignoffRequest.ask_round
    reminders = models.PositiveSmallIntegerField()
    deadline = models.DateField()
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["signoff", "ask_round"], name="one_lapse_each_round"),
        ]

    def __str__(self) -> str:
        return f"acknowledgment lapse #{self.pk}"

    @property
    def words(self) -> str:
        n = self.reminders
        return f"No response after {n} reminder{'' if n == 1 else 's'}"


# --- Paper forms through the association inbox (0.71.0 part D) ------------------------


class PaperFormKind(models.TextChoices):
    # The alteration request form printed from a request: the owner's
    # application on paper and the neighbors' acknowledgements.
    REQUEST = "request", "Alteration request form (with neighbor acknowledgments)"
    # A blank application printed for a home that has no request yet.
    APPLICATION = "application", "Blank paper application"


class PaperQuerySet(ScopedAppendOnlyQuerySet):
    """Paper references and scans: the people who check paper forms (ARC
    reviewers and the board, ``arc.paper_confirm``) see them all; nobody else
    sees any (owners see only the status line on their request)."""

    def for_user(self, user):
        from core import policy

        clone = self._clone()
        clone._scope_ok = True
        if policy.can(user, "arc.paper_confirm"):
            return clone
        return clone.none()


class ArcPaperReference(ScopedAppendOnlyModel):
    """The short reference printed in large type on a paper ARC form, and in
    its QR code: ``ARC-<request>-<code>`` (or ``ARC-A<n>-<code>`` for a blank
    application). The code is random and unguessable: a reference whose code
    does not match goes to the Inbox for a person, never onto a request.
    One per request (reprints carry the same reference); never changed."""

    kind = models.CharField(max_length=12, choices=PaperFormKind.choices)
    arc_request = models.ForeignKey(
        ArcRequest, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # A blank application: the home (and the person) it was printed for.
    lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    code = models.CharField(max_length=8)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    objects = PaperQuerySet.as_manager()
    scope_lot_path = "lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["arc_request"],
                condition=models.Q(kind="request"),
                name="arc_paper_reference_once_per_request",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="request", arc_request__isnull=False)
                    | models.Q(kind="application", arc_request__isnull=True, lot__isnull=False)
                ),
                name="arc_paper_reference_kind_fields",
            ),
        ]

    def __str__(self) -> str:
        return f"paper reference #{self.pk}"

    @property
    def text(self) -> str:
        if self.kind == PaperFormKind.APPLICATION:
            return f"ARC-A{self.pk}-{self.code}"
        return f"ARC-{self.arc_request_id}-{self.code}"


class PaperScanState(models.TextChoices):
    RECEIVED = "received", "Paper form received, check it"
    CONFIRMED = "confirmed", "Checked: acknowledgments recorded"
    FILED = "filed", "Checked: kept with the request, nothing to record"
    RETURNED = "returned", "Not for this request: returned to the Inbox"


class ArcPaperScan(ScopedAppendOnlyModel):
    """An emailed scan or photo of a paper ARC form that the Inbox matched by
    its reference (subject, text or the QR code in an attachment). It waits as
    "Paper form received, check it" until an ARC reviewer or board member
    confirms what it shows (``ArcPaperCheck``): nothing counts from an unread
    scan. Only files that passed the upload checks and the safety scan are
    listed; quarantined files never are. Never changed."""

    reference = models.ForeignKey(ArcPaperReference, on_delete=models.PROTECT, related_name="+")
    arc_request = models.ForeignKey(
        ArcRequest, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    email = models.ForeignKey("comms.InboundEmail", on_delete=models.PROTECT, related_name="+")
    # Inbound attachment ids that were released (clean scan) at matching.
    attachment_ids = models.JSONField(default=list)
    found_in = models.CharField(max_length=10)  # subject | text | qr
    created_at = models.DateTimeField(default=timezone.now)

    objects = PaperQuerySet.as_manager()
    scope_lot_path = "lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["email"], name="arc_paper_scan_once_per_email"),
        ]

    def __str__(self) -> str:
        return f"paper scan #{self.pk}"


class ArcPaperCheck(AppendOnlyModel):
    """A reviewer's check of one paper scan: what they read on it. The
    acknowledgements themselves are ``SignoffResponse`` rows (channel paper,
    the copied scan as evidence). One per scan; never changed."""

    scan = models.OneToOneField(ArcPaperScan, on_delete=models.PROTECT, related_name="paper_check")
    outcome = models.CharField(max_length=10, choices=PaperScanState.choices)
    checked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    note = models.CharField(max_length=500, blank=True)
    responses = models.JSONField(default=list)  # SignoffResponse ids recorded
    # Neighbors (sign-off ids) whose signature came with an objection written
    # on the form: recorded as acknowledged, and flagged for the committee.
    objection_marked = models.JSONField(default=list)
    evidence_attachment_id = models.PositiveBigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"paper check #{self.pk}"


# --- The approval notice and the owner's acknowledgment (D-ARC-ACK, owner 2026-12-04) ---


class ApprovalNoticeVersion(AppendOnlyModel):
    """The board's wording of "About this approval", printed on every ARC
    approval (letter, request page and email). Every save is a new row; the
    newest is used. ``{association}`` is filled with the association's legal
    name when a decision is recorded. Never changed."""

    text = models.TextField()
    citation = models.CharField(max_length=200, blank=True)
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    saved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-saved_at", "-id"]

    def __str__(self) -> str:
        return f"approval notice version #{self.pk}"


class DecisionNotice(AppendOnlyModel):
    """The exact approval wording an approval decision was sent with: the
    version and the filled text, written with the decision. Later edits of
    the wording never change it. Never changed."""

    decision = models.OneToOneField(
        Decision, on_delete=models.PROTECT, related_name="approval_notice"
    )
    version = models.ForeignKey(ApprovalNoticeVersion, on_delete=models.PROTECT, related_name="+")
    text = models.TextField()
    # How the letter asks for the acknowledgment: in a box under the decision
    # (owner 2026-12-24), or, on approvals from before it (False), in a sentence
    # after the wording, so a letter already sent prints the same again.
    ack_box = models.BooleanField(default=False, db_default=False)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"decision notice #{self.pk}"


class ApprovalAcknowledgement(ScopedAppendOnlyModel):
    """An owner of the home read and acknowledged the approval wording
    (who, when, which decision, which wording). One owner's acknowledgment
    covers the home. Never changed."""

    scope_lot_path = "lot"
    scope_person_path = "person"

    decision = models.ForeignKey(Decision, on_delete=models.PROTECT, related_name="+")
    notice = models.ForeignKey(DecisionNotice, on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["decision"], name="arc_approval_ack_once"),
        ]

    def __str__(self) -> str:
        return f"approval acknowledgment #{self.pk}"


class ApprovalReminder(AppendOnlyModel):
    """A reminder to acknowledge an approval, emailed with the letter attached
    (recorded once a message went). Paper goes once through Paper mail and is
    not recorded here. On a denial (D-APPEAL-CLEAR) it is the one reminder
    before the appeal deadline, channel "appeal" (arc/appeals.py)."""

    decision = models.ForeignKey(Decision, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveSmallIntegerField()
    channel = models.CharField(max_length=8)  # email, appeal
    recipients = models.PositiveSmallIntegerField(default=0)  # messages actually sent
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["sent_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["decision", "number"], name="arc_approval_reminder_once"
            ),
        ]

    def __str__(self) -> str:
        return f"approval reminder #{self.pk}"


class ApprovalReminderStop(AppendOnlyModel):
    """A board member stopped the reminders for an approval nobody
    acknowledged. Never changed."""

    decision = models.OneToOneField(
        Decision, on_delete=models.PROTECT, related_name="approval_reminders_stopped"
    )
    stopped_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"approval reminders stopped #{self.pk}"


class CompletionReminder(AppendOnlyModel):
    """A reminder to the owner to mark an approved ARC project complete
    (owner 2026-12-14): after the planned completion date, or three months
    after the approval when none was given, then every three months. Also
    the record that keeps them three months apart."""

    request = models.ForeignKey(ArcRequest, on_delete=models.PROTECT, related_name="+")
    emailed = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"ARC completion reminder #{self.pk}"
