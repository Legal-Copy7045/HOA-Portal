"""The board agenda and its decisions (D124).

An ``AgendaItem`` is one topic awaiting the board: fed by an approval source
(a proposed budget, a reserve plan, a contract above the two-approver
limit, a collection case ready for counsel...), added by a board member or
the manager, or asked for by an owner (``TopicRequest``). "Send for board
approval" decides it either without a meeting (written consent) or at the
next board meeting. Every decision attempt, every vote and every outcome is
append-only (``BoardDecision``, ``BoardVote``, ``BoardDecisionResult``); the
item itself is the working record people edit until it is decided.

Private items (executive session) are board-only: owners never see their
title, topic, timing or count; the published agenda and minutes carry one
generic line per meeting (governance/agenda.py).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from core.scoping import ScopedModel, ScopedQuerySet


class AgendaState(models.TextChoices):
    PROPOSED = "proposed", "On the agenda"
    SENT = "sent", "Sent for board approval"
    VOTING = "voting", "Voting"
    ADOPTED = "adopted", "Adopted"
    RECORDED = "recorded", "Recorded"
    FAILED = "failed", "Not adopted"
    LAPSED = "lapsed", "Lapsed"
    NOTED = "noted", "Discussed (no decision)"
    WITHDRAWN = "withdrawn", "Withdrawn"


# Still on the board's agenda inbox (a failed or lapsed item comes back).
OPEN_STATES = (
    AgendaState.PROPOSED,
    AgendaState.SENT,
    AgendaState.VOTING,
    AgendaState.ADOPTED,
    AgendaState.FAILED,
    AgendaState.LAPSED,
)

# Simple topic tags the board puts on public items, for the owners' meeting
# archive (filters and the resolutions index).
TOPIC_TAGS: tuple[tuple[str, str], ...] = (
    ("budget", "Budget"),
    ("reserves", "Reserves"),
    ("assessments", "Assessments"),
    ("landscaping", "Landscaping"),
    ("maintenance", "Maintenance"),
    ("rules", "Rules and policies"),
    ("contracts", "Contracts"),
    ("insurance", "Insurance"),
    ("amenities", "Common areas"),
    ("community", "Community"),
    ("other", "Other"),
)


class AgendaItem(ScopedModel):
    # Items about one home (an owner's own-account topic, a manual item the
    # board ties to a home) are scoped by it; the board and manager see all.
    scope_lot_path = "subject_lot"
    conflict_noun = "agenda item"
    objects = ScopedQuerySet.as_manager()

    kind = models.CharField(max_length=32)  # community.rules.BOARD_ITEM_KINDS or a source's
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    # Where it came from: an approval source (governance/agenda_sources.py).
    source_key = models.CharField(max_length=40, blank=True)
    source_id = models.PositiveBigIntegerField(null=True, blank=True)
    subject_lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    meeting = models.ForeignKey(
        "governance.Meeting",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="agenda_items",
    )
    position = models.PositiveSmallIntegerField(default=0)
    added_at_meeting = models.BooleanField(default=False)
    # Brought forward from the floor (owner 2026-12-12, D-FORWARD): an
    # existing or suggested item the chair took up at a running meeting it
    # was not scheduled for. The minutes say so ("not in the posted
    # notice"); ``brought_forward_from`` is the meeting it was on before
    # (none: it was waiting for a meeting or newly suggested).
    brought_forward = models.BooleanField(default=False)
    brought_forward_from = models.ForeignKey(
        "governance.Meeting",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="items_brought_forward",
    )
    needs_decision = models.BooleanField(default=True)
    motion_text = models.TextField(blank=True)
    # Executive session. ``private_locked``: the source makes it private
    # (a named owner's collections, violations, own account) and it cannot
    # be made public.
    private = models.BooleanField(default=False)
    private_topic = models.CharField(max_length=16, blank=True)  # rules.EXECUTIVE_TOPICS
    private_reason = models.CharField(max_length=200, blank=True)
    private_locked = models.BooleanField(default=False)
    # A private item's outcome the board writes for publication (no home,
    # owner or vendor named unless the board deliberately writes it).
    publish_outcome = models.BooleanField(default=False)
    public_outcome_text = models.TextField(blank=True)
    # Comma-separated TOPIC_TAGS keys (public items only).
    tags = models.CharField(max_length=200, blank=True)
    documents = models.ManyToManyField("documents.Document", blank=True, related_name="+")
    state = models.CharField(
        max_length=12, choices=AgendaState.choices, default=AgendaState.PROPOSED
    )
    state_changed_at = models.DateTimeField(default=timezone.now)
    outcome_note = models.CharField(max_length=300, blank=True)
    # A source record's figures when the item was sent for approval (0.48.0,
    # BUG-003): adoption applies only those figures.
    source_fingerprint = models.CharField(max_length=64, blank=True)
    # A person wrote or changed the motion: the portal never replaces it with
    # its own wording when the source record changes.
    motion_reworded = models.BooleanField(default=False, db_default=False)
    # Governance calendar items (governance/govcal.py): when it is due and
    # the page it is about.
    due_on = models.DateField(null=True, blank=True)
    link_url = models.CharField(max_length=300, blank=True)
    # "Discuss offline": board-only comments until this date, then the
    # board sends it for approval, puts it on a meeting, or (an owner's
    # topic) closes it with a reply two board members agree.
    offline = models.BooleanField(default=False)
    offline_until = models.DateField(null=True, blank=True)
    # The public resolution: recorded on adoption for a public item, or at
    # publishing for a private item whose outcome the board publishes.
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["position", "created_at", "pk"]
        constraints = [
            # One open item per source object (D124).
            models.UniqueConstraint(
                fields=["source_key", "source_id"],
                condition=models.Q(source_id__isnull=False)
                & ~models.Q(state__in=["recorded", "noted", "withdrawn"]),
                name="agenda_item_one_open_per_source",
            ),
        ]

    def __str__(self) -> str:
        return f"agenda item #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Agenda items are withdrawn, not deleted.")

    @property
    def tag_list(self) -> list[str]:
        return [t for t in self.tags.split(",") if t]

    @property
    def stage_label(self) -> str:
        """The stage in plain words (WD-BOARD-030): a proposed item is "On the
        agenda for Dec 13" once on a meeting, else "Waiting for a meeting";
        the other states keep their own label."""
        if self.state == AgendaState.PROPOSED:
            if self.meeting_id is None:
                return "Waiting for a meeting"
            from django.utils import timezone

            from core.dates import short_date

            return f"On the agenda for {short_date(timezone.localtime(self.meeting.starts_at))}"
        return self.get_state_display()


class DecisionPath(models.TextChoices):
    CONSENT = "consent", "Decided without a meeting (written consent)"
    MEETING = "meeting", "Decided at a board meeting"


class BoardDecision(AppendOnlyModel):
    """One attempt to decide an item: the motion as sent, the rule that
    applies and who may vote. Its outcome is a ``BoardDecisionResult``."""

    item = models.ForeignKey(AgendaItem, on_delete=models.PROTECT, related_name="decisions")
    path = models.CharField(max_length=8, choices=DecisionPath.choices)
    text = models.TextField()
    rule = models.CharField(max_length=12)  # unanimous | majority | meeting
    rule_citation = models.CharField(max_length=300, blank=True)
    meeting = models.ForeignKey(
        "governance.Meeting", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    opens_at = models.DateTimeField(default=timezone.now)
    closes_at = models.DateTimeField(null=True, blank=True)
    # Person ids: who may vote, and who abstains because it is their own
    # matter (excluded from the count, noted on the record).
    eligible = models.JSONField(default=list)
    excluded = models.JSONField(default=list)
    # Initial setup mode (D112 addendum, owner 2026-11-30): a written consent
    # proposed in setup mode is signed only by the board members who had a
    # portal login with a second factor then (``eligible``); this is how many
    # were seated at that moment (0: not proposed in setup mode).
    setup_seated = models.PositiveSmallIntegerField(default=0)
    # [{"document_id", "version", "sha256"}] as they were when it was sent.
    documents = models.JSONField(default=list)
    # The outcome this motion records on the item's own record when it is adopted
    # without a live meeting's chair (a written consent, votes typed in afterward):
    # an ARC request referred to the board (0.222.0, D-ARC-BOARD-ANY-WAY).
    record_outcome = models.CharField(max_length=32, blank=True, db_default="")
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self) -> str:
        return f"board decision #{self.pk}"


class BoardDecisionReminder(AppendOnlyModel):
    """The one reminder sent about two days before a written consent closes."""

    decision = models.OneToOneField(
        BoardDecision, on_delete=models.PROTECT, related_name="reminder"
    )
    people = models.PositiveSmallIntegerField(default=0)
    sent_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"board decision reminder #{self.pk}"


class VoteChoice(models.TextChoices):
    APPROVE = "approve", "Approve"
    OBJECT = "object", "Object"
    ABSTAIN = "abstain", "Abstain"
    ABSENT = "absent", "Absent"
    # The guided meeting (D-LIVE): checked in but did not vote; counts for
    # the quorum, not for the result.
    NOT_VOTING = "novote", "Present, did not vote"


class BoardVote(ScopedAppendOnlyModel):
    scope_person_path = "person"

    decision = models.ForeignKey(BoardDecision, on_delete=models.PROTECT, related_name="votes")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    choice = models.CharField(max_length=8, choices=VoteChoice.choices)
    # signed (written consent, by the member, after a fresh passkey or
    # authenticator check) | recorded (at a meeting, by the recorder; in a
    # guided meeting, by the chair for a member present by phone) | own (in
    # a guided meeting, by the member on their own device, D-LIVE)
    how = models.CharField(max_length=10)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)
    fresh_check = models.BooleanField(default=False)
    # The member's reason for an objection (board only, never published).
    note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["recorded_at", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["decision", "person"], name="board_vote_once")
        ]

    def __str__(self) -> str:
        return f"board vote #{self.pk}"


class DecisionOutcome(models.TextChoices):
    ADOPTED = "adopted", "Adopted"
    FAILED = "failed", "Not adopted"
    LAPSED = "lapsed", "Lapsed"
    WITHDRAWN = "withdrawn", "Withdrawn"


class BoardDecisionResult(AppendOnlyModel):
    decision = models.OneToOneField(BoardDecision, on_delete=models.PROTECT, related_name="result")
    outcome = models.CharField(max_length=10, choices=DecisionOutcome.choices)
    approvals = models.PositiveSmallIntegerField(default=0)
    objections = models.PositiveSmallIntegerField(default=0)
    abstentions = models.PositiveSmallIntegerField(default=0)
    absent = models.PositiveSmallIntegerField(default=0)
    excluded = models.PositiveSmallIntegerField(default=0)
    # Guided meeting (D-LIVE): checked in, did not vote.
    not_voting = models.PositiveSmallIntegerField(default=0)
    # A public item's resolution; a private one's board-only record number
    # (its own sequence, so the public numbers have no gaps).
    resolution = models.ForeignKey(
        "governance.Resolution", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    executive_number = models.CharField(max_length=20, blank=True)
    how = models.CharField(max_length=12)  # signature | objection | deadline | meeting | withdrawn
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["executive_number"],
                condition=~models.Q(executive_number=""),
                name="board_result_executive_number_once",
            )
        ]

    def __str__(self) -> str:
        return f"board decision result #{self.pk}"


class MeetingMinutesNotes(models.Model):
    """The board's working notes for a meeting's minutes: a public part and
    a board-only executive session part (a draft until published)."""

    meeting = models.OneToOneField(
        "governance.Meeting", on_delete=models.PROTECT, related_name="minutes_notes"
    )
    public_notes = models.TextField(blank=True)
    private_notes = models.TextField(blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"minutes notes #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Minutes notes are kept.")


class MeetingPublication(AppendOnlyModel):
    """One publication of a meeting's agenda and minutes to owners: the
    published content (what the archive page shows), the PDF filed in the
    owners' library (the official copy) and its hash. Republishing adds a
    row; the latest is current."""

    meeting = models.ForeignKey(
        "governance.Meeting", on_delete=models.PROTECT, related_name="publications"
    )
    number = models.PositiveSmallIntegerField()
    content = models.JSONField()
    search_text = models.TextField()
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64)
    # The board-only executive session minutes filed alongside, if any.
    private_document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    published_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-published_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["meeting", "number"], name="meeting_publication_once")
        ]

    def __str__(self) -> str:
        return f"meeting publication #{self.pk}"


class TopicRequestState(models.TextChoices):
    SUBMITTED = "submitted", "Waiting for the board"
    CONSIDERING = "considering", "Being considered by the board"
    ACCEPTED = "accepted", "On a meeting agenda"
    ANSWERED = "answered", "Answered by the board"
    DECLINED = "declined", "Declined"
    WITHDRAWN = "withdrawn", "Withdrawn"


# Still waiting for an answer: counts towards the limit per home.
TOPIC_OPEN_STATES = (TopicRequestState.SUBMITTED, TopicRequestState.CONSIDERING)


class TopicRequest(ScopedModel):
    """An owner's (or household member's) request for a board meeting
    topic. It lands on the board agenda as a proposed item."""

    scope_lot_path = "lot"
    conflict_noun = "topic request"
    conflict_user_fields = ("requested_by",)
    objects = ScopedQuerySet.as_manager()

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """A buyer never reads the previous household's topic requests (their
        titles, the board's answers, decline reasons); the seller keeps their
        own as history (CodeRabbit sweep templates-5; A4)."""
        from core.scoping import owner_era_q

        return queryset.filter(owner_era_q(roles))

    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    wants_to_speak = models.BooleanField(default=False)
    # The owner's own choice: about their own home or account, so private.
    about_own_home = models.BooleanField(default=False)
    state = models.CharField(
        max_length=12, choices=TopicRequestState.choices, default=TopicRequestState.SUBMITTED
    )
    decline_reason = models.CharField(max_length=500, blank=True)
    # The reply two board members agreed when it was closed offline.
    board_reply = models.TextField(blank=True)
    agenda_item = models.OneToOneField(
        AgendaItem, null=True, blank=True, on_delete=models.PROTECT, related_name="topic_request"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self) -> str:
        return f"topic request #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Topic requests are kept.")


class AgendaComment(AppendOnlyModel):
    """A board member's comment while an item is discussed offline. Board
    only: never shown to the owner who asked, nor to the manager."""

    item = models.ForeignKey(AgendaItem, on_delete=models.PROTECT, related_name="comments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    body = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self) -> str:
        return f"agenda comment #{self.pk}"


class AgendaReply(AppendOnlyModel):
    """A reply proposed to close an owner's topic offline; it closes the
    item only once a second board member agrees (``AgendaReplyAgreement``)."""

    item = models.ForeignKey(AgendaItem, on_delete=models.PROTECT, related_name="replies")
    text = models.TextField()
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self) -> str:
        return f"agenda reply #{self.pk}"


class AgendaReplyAgreement(AppendOnlyModel):
    reply = models.OneToOneField(AgendaReply, on_delete=models.PROTECT, related_name="agreement")
    agreed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    agreed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"agenda reply agreement #{self.pk}"


class GovernanceTopicCycle(models.Model):
    """One governance-calendar topic's cycle (a fiscal year, a renewal...)
    and the agenda item made for it: each cycle is added once."""

    topic = models.CharField(max_length=40)
    cycle = models.PositiveBigIntegerField()
    due_on = models.DateField()
    item = models.ForeignKey(AgendaItem, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["topic", "cycle"], name="governance_topic_cycle_once")
        ]

    def __str__(self) -> str:
        return f"governance topic cycle #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Governance calendar cycles are kept.")


class BoardDecisionRecord(AppendOnlyModel):
    """The PDF record of a board decision (D-VOTE-RECORD, owner 2026-12-22):
    the motion, the outcome and who voted how and when, made the first time
    someone downloads it (never when the vote closes: owner "I don't want to
    fill up the server with PDFs that might not be read") and then kept, so
    every later download is the same file and Verify can match it by its
    SHA-256 or by ``ref`` (``R-`` and 10 random letters and digits, printed
    on every page). Filed in the board's "Board vote records" folder."""

    result = models.OneToOneField(
        BoardDecisionResult, on_delete=models.PROTECT, related_name="record"
    )
    ref = models.CharField(max_length=12, unique=True)
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64, db_index=True)
    made_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    made_at = models.DateTimeField(default=timezone.now)
    # When the decision's meeting was held, as the file states it (SIR-508); blank
    # for a written consent and in the records made before it was kept.
    meeting_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"board decision record #{self.pk}"
