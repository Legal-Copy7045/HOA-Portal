"""Meetings, the resolution/policy register, records requests and votes."""

import datetime
import secrets
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from core.capacity import SigningCapacityFields
from core.scoping import ScopedModel, ScopedQuerySet

# --- Meetings -----------------------------------------------------------------------


class MeetingKind(models.TextChoices):
    BOARD = "board", "Board meeting"
    ANNUAL = "annual", "Annual owners' meeting"
    SPECIAL = "special", "Special owners' meeting"
    EXECUTIVE = "executive", "Executive session (board only)"
    COMMITTEE = "committee", "Committee meeting"


# Meetings where owners vote: only these take owner proxies and count an
# owners' quorum of homes (WT-002; 68 Pa.C.S. § 5310). Directors never act by
# proxy, so board, executive and committee meetings take none.
OWNER_MEETING_KINDS = (MeetingKind.ANNUAL, MeetingKind.SPECIAL)


class MeetingStatus(models.TextChoices):
    SCHEDULED = "scheduled", "Scheduled"
    HELD = "held", "Held"
    CANCELLED = "cancelled", "Canceled"


# How long a meeting without an end time is assumed to last (D49).
DEFAULT_MEETING_LENGTH = datetime.timedelta(hours=1)


class MeetingQuerySet(models.QuerySet):
    def for_user(self, user):
        from core import policy

        if not policy.can(user, "meeting.view"):
            return self.none()
        if policy.can(user, "meeting.view_executive"):
            return self
        # Owners, committees and the auditor (owner 2026-12-08) never see an
        # executive session.
        return self.exclude(kind=MeetingKind.EXECUTIVE)


class AttendMode(models.TextChoices):
    """How people attend a meeting (owner 2026-12-16): chosen when it is
    scheduled, so "virtual" is never typed in as a place. Older meetings
    have none and are read from their place and link."""

    IN_PERSON = "in_person", "In person"
    ONLINE = "online", "Online"
    BOTH = "both", "Both"


class MeetingPlace(models.Model):
    """A place the association meets (owner 2026-12-16: there is no
    clubhouse, and the common areas are stormwater land, so meeting places
    are their own short list). Entered once as a street address when a
    meeting is first scheduled there, then picked from the list. Reference
    data, not a record: it can be taken off the list, never deleted while a
    meeting uses it."""

    name = models.CharField(max_length=80, blank=True)
    street = models.CharField(max_length=120)
    town = models.CharField(max_length=80)
    zip_code = models.CharField(max_length=10)
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name", "street"]

    def __str__(self) -> str:
        return self.label

    @property
    def label(self) -> str:
        """One line: "Township building, 12 Example Road, Exampletown 19000"."""
        where = f"{self.street}, {self.town} {self.zip_code}".strip()
        return f"{self.name}, {where}" if self.name else where


class Meeting(models.Model):
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=16, choices=MeetingKind.choices)
    starts_at = models.DateTimeField()
    # Optional end; pages and calendar files assume one hour when empty (D49).
    ends_at = models.DateTimeField(null=True, blank=True)
    # Where: a place, a virtual join link (https only), or both. New meetings
    # need at least one (governance.services.create_meeting); older meetings
    # with neither stay valid. The join link is shown only to people who may
    # open the meeting and never goes into emails (D24, D49).
    location = models.CharField(max_length=200, blank=True)
    join_url = models.URLField(max_length=500, blank=True)
    # Owner 2026-12-16: in person, online or both, and the saved place
    # (``location`` keeps the place's one-line text for every page, notice
    # and PDF that prints it). Empty on older meetings.
    attend_mode = models.CharField(max_length=10, choices=AttendMode.choices, blank=True)
    place = models.ForeignKey(
        MeetingPlace, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    agenda = models.TextField(blank=True)
    status = models.CharField(
        max_length=16, choices=MeetingStatus.choices, default=MeetingStatus.SCHEDULED
    )
    notice_sent_at = models.DateTimeField(null=True, blank=True)
    # D197 (0.90.0): publish an owner-safe packet with each board packet of
    # this meeting (the board's choice per meeting), and when the board was
    # told its packet is ready (governance.packet_notice; once per meeting).
    owner_packet_with_board = models.BooleanField(default=False)
    packet_ready_notified_at = models.DateTimeField(null=True, blank=True)
    # 0.90.0 review C-4: the committee a committee meeting belongs to (its
    # chair runs the check-in code); empty for other kinds.
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    minutes_document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The meeting's entry on the community calendar, made and cancelled with
    # the meeting (governance.services). Executive sessions never get one.
    calendar_event = models.OneToOneField(
        "comms.Event", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    objects = MeetingQuerySet.as_manager()

    class Meta:
        ordering = ["-starts_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__isnull=True)
                | models.Q(ends_at__gte=models.F("starts_at")),
                name="meeting_ends_after_start",
            ),
        ]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Meetings are canceled, not deleted.")

    @property
    def has_place(self) -> bool:
        """People can be in the room: a place is given and the meeting is not
        online only (the form keeps an online meeting's place empty)."""
        return bool(self.location) and self.attend_mode != AttendMode.ONLINE

    @property
    def is_online(self) -> bool:
        """People can join online: an https link is set (the form keeps an
        in-person meeting's link empty)."""
        return self.join_url.startswith("https://")

    @property
    def ends_at_or_default(self):
        """The end, or one hour after the start when none was given."""
        return self.ends_at or self.starts_at + DEFAULT_MEETING_LENGTH


class Attendance(ScopedModel):
    scope_person_path = "person"
    objects = ScopedQuerySet.as_manager()

    meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT, related_name="attendance")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    present = models.BooleanField(default=True)
    by_proxy = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["meeting", "person"], name="attendance_once")
        ]

    def __str__(self) -> str:
        return f"attendance #{self.pk}"


# --- Resolutions and policies (append-only register) -----------------------------


class ResolutionKind(models.TextChoices):
    RESOLUTION = "resolution", "Board resolution"
    POLICY = "policy", "Policy or rule"


class Resolution(AppendOnlyModel):
    """Adopted resolutions and policies. Never edited: a change is a new
    resolution that ``supersedes`` the old one."""

    number = models.CharField(max_length=20, unique=True)
    kind = models.CharField(max_length=16, choices=ResolutionKind.choices)
    title = models.CharField(max_length=200)
    text = models.TextField()
    adopted_on = models.DateField()
    meeting = models.ForeignKey(
        Meeting, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    votes_for = models.PositiveSmallIntegerField(default=0)
    votes_against = models.PositiveSmallIntegerField(default=0)
    abstentions = models.PositiveSmallIntegerField(default=0)
    supersedes = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="superseded_by"
    )
    citation = models.CharField(max_length=200, blank=True, help_text="Authority, e.g. Bylaws §4.1")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-adopted_on", "-number"]
        constraints = [
            # A resolution is superseded at most once (review D10).
            models.UniqueConstraint(
                fields=["supersedes"],
                condition=models.Q(supersedes__isnull=False),
                name="resolution_superseded_once",
            )
        ]

    def __str__(self) -> str:
        return f"{self.number} {self.title}"


class ResolutionRead(AppendOnlyModel):
    """One login's "I have read this" for a resolution or policy (0.60.0),
    like comms.AnnouncementRead: per login, not per account, so co-owners
    each have their own. Append-only and never deleted; read and written
    only for the signed-in user (governance.services.unread_resolutions).
    Holds no content."""

    resolution = models.ForeignKey(Resolution, on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    read_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["resolution", "user"], name="resolution_read_once")
        ]

    def __str__(self) -> str:
        return f"read #{self.pk}"


class SummaryKind(models.TextChoices):
    """What a line of the owners' daily summary tells (0.60.0)."""

    RESOLUTION = "resolution", "Resolution or policy"
    MINUTES = "minutes", "Minutes published"
    PACKET = "packet", "Owner meeting packet"


class SummaryVia(models.TextChoices):
    EMAIL = "email", "Daily summary email"
    DIGEST = "digest", "Weekly digest"


class DailySummaryLine(AppendOnlyModel):
    """One item told to one login by the owners' daily summary (0.60.0): a
    resolution (``object_id`` its id), a meeting's minutes published or its
    owner packet (``object_id`` the meeting's id, told once per meeting).
    The send log: an item is never told to a login twice. Append-only,
    never deleted; holds no content."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=SummaryKind.choices)
    object_id = models.PositiveBigIntegerField()
    sent_on = models.DateField()
    via = models.CharField(max_length=8, choices=SummaryVia.choices)
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "kind", "object_id"], name="daily_summary_line_once"
            )
        ]
        indexes = [models.Index(fields=["kind", "object_id"], name="daily_summary_line_item")]

    def __str__(self) -> str:
        return f"summary line #{self.pk}"


class DailySummaryPaper(AppendOnlyModel):
    """An item put in the day's paper batch for owners without email (only
    with the optional feature ``summary_paper`` on): the Paper mail
    ``Mailing`` it went in and how many letters. Once per item."""

    kind = models.CharField(max_length=10, choices=SummaryKind.choices)
    object_id = models.PositiveBigIntegerField()
    mailing_id = models.PositiveBigIntegerField()
    letters = models.PositiveIntegerField()
    sent_on = models.DateField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "object_id"], name="daily_summary_paper_once")
        ]

    def __str__(self) -> str:
        return f"summary paper #{self.pk}"


class DailySummaryRun(AppendOnlyModel):
    """Each run of the owners' daily summary, with counts. The first row
    (``start``, written by the migration when the feature went live) is the
    recorded start: nothing older is ever sent, and everything since that
    was not sent yet still goes, however long the job did not run."""

    ran_at = models.DateTimeField(default=timezone.now)
    start = models.BooleanField(default=False)
    emails = models.PositiveIntegerField(default=0)
    digests = models.PositiveIntegerField(default=0)
    letters = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["ran_at", "id"]

    def __str__(self) -> str:
        return f"summary run #{self.pk}"


# --- Records requests (workflow) ------------------------------------------------------


class RecordsRequest(ScopedModel):
    requester = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    description = models.TextField()
    state = models.CharField(max_length=24, default="submitted")
    state_changed_at = models.DateTimeField(default=timezone.now)
    submitted_at = models.DateTimeField(default=timezone.now)
    due_on = models.DateField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "requester"
    conflict_noun = "records request"  # own matters (D65)

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """The requester's own (in "View as a person", the previewed
        person's, never the viewer's)."""
        filer = roles.filer_person_id
        return queryset.filter(requester_id=filer) if filer else queryset.none()

    class Meta:
        ordering = ["-submitted_at"]

    def __str__(self) -> str:
        return f"Records request #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Records requests are kept.")


# --- Votes ---------------------------------------------------------------------------


class VoteKind(models.TextChoices):
    # No new informal polls: they are surveys now (owner decision 2026-11-26).
    # Old informal rows stay readable.
    INFORMAL = "informal", "Informal poll (non-binding, one per owner)"
    FORMAL = "formal", "Formal vote (one per home)"


class VoteStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    OPEN = "open", "Open"
    CLOSED = "closed", "Closed"


class Vote(models.Model):
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    kind = models.CharField(max_length=16, choices=VoteKind.choices)
    secret = models.BooleanField(default=False, help_text="Hide who chose what (counts only).")
    status = models.CharField(max_length=16, choices=VoteStatus.choices, default=VoteStatus.DRAFT)
    # The voting window (D61): both are required to open a formal vote; the
    # vote closes by itself at ``closes_at`` (governance/window.py).
    opens_at = models.DateTimeField(null=True, blank=True)
    closes_at = models.DateTimeField(null=True, blank=True)
    # One extension of the deadline, before it passes, with a reason.
    extended_at = models.DateTimeField(null=True, blank=True)
    extension_reason = models.CharField(max_length=300, blank=True, default="")
    # Early close (only when the rule vote.allow_early_close is on).
    early_close_reason = models.CharField(max_length=300, blank=True, default="")
    closed_at_deadline = models.BooleanField(default=False, db_default=False)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    meeting = models.ForeignKey(
        Meeting,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        help_text="The owners' meeting this vote belongs to, if any.",
    )
    # 68 Pa.C.S. § 5306(a)(6)(ii) (Act 115 of 2022): a vote to amend the
    # Bylaws is taken only at a scheduled meeting noticed 14 days ahead;
    # absentee (online) ballots close when the meeting starts
    # (governance/statute_rules.py).
    amends_bylaws = models.BooleanField(default=False, db_default=False)
    # Formal votes: rule values and citations are frozen when the vote opens.
    quorum_percent = models.PositiveSmallIntegerField(null=True, blank=True)
    pass_percent = models.PositiveSmallIntegerField(null=True, blank=True)
    # G-02 (owner 2026-12-12): the type of vote picks its threshold
    # (governance/vote_types.py); the basis ("cast" or "all" homes) is frozen
    # with the share when the vote opens.
    vote_type = models.CharField(max_length=32, default="general", db_default="general")
    threshold_basis = models.CharField(max_length=8, default="cast", db_default="cast")
    # "Two-thirds" in the source, stored as 67%: counted as exactly 2/3
    # (vote_types.TWO_THIRDS); fixed with the share when the vote opens.
    pass_two_thirds = models.BooleanField(default=False, db_default=False)
    rules_citation = models.CharField(max_length=400, blank=True)
    eligible_lots = models.PositiveSmallIntegerField(null=True, blank=True)
    # D175 (owner 2026-12-07): homes with no owner when the vote opened, left
    # out of eligible_lots; fixed with it (shown as a count, never names).
    homes_not_counted = models.PositiveSmallIntegerField(null=True, blank=True)
    opened_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.title

    @property
    def type_label(self) -> str:
        from governance.vote_types import LABELS

        return LABELS.get(self.vote_type, "")

    def votes_needed(self, base: int) -> int:
        """The votes one choice needs out of ``base``, by the frozen share."""
        from governance.vote_types import needed

        return needed(self.pass_percent, base, two_thirds=self.pass_two_thirds)

    @property
    def rules_sentence(self) -> str:
        """The frozen quorum and pass rules in one plain sentence (b068,
        WD-HOME-008), worked out exactly as ``vote_results`` counts them:
        "At least 20% of homes must vote (9 of 44); it passes when one
        choice gets at least 51% of the ballots cast." "" before opening."""
        if self.quorum_percent is None or self.pass_percent is None:
            return ""
        from governance.services import homes_counted

        homes = homes_counted(self)  # as the result counts them (#765)
        quorum = f"At least {self.quorum_percent}% of homes must vote"
        if homes:
            # total * 100 >= quorum * eligible, so the smallest whole number.
            needed = -(-self.quorum_percent * homes // 100)
            quorum += f" ({needed} of {homes})"
        share = "two-thirds" if self.pass_two_thirds else f"{self.pass_percent}%"
        if self.threshold_basis == "all":
            # G-02: measured against every home that can vote.
            passing = f"at least {share} of all homes that can vote"
            if homes:
                passing += f" ({self.votes_needed(homes)})"
        elif self.pass_percent == 50:
            passing = "at least half of the ballots cast"
        elif self.pass_percent >= 100:
            passing = "every ballot cast"
        else:
            passing = f"at least {share} of the ballots cast"
        # A tie between the leading choices passes nothing (vote_results).
        return f"{quorum}; it passes when one choice gets {passing} and more than any other."

    @property
    def rules_source(self) -> str:
        """Where the rules come from, for the line under the sentence; the
        demo data's placeholder citation reads as what it is (b068)."""
        from community.rule_input import is_demo_citation

        parts = []
        for part in (self.rules_citation or "").split(";"):
            label, _sep, cite = part.strip().partition(": ")
            if is_demo_citation(cite):
                cite = "demo data, not a real document"
            parts.append(f"{label}: {cite}" if cite else label)
        return "; ".join(p for p in parts if p)

    def delete(self, *args, **kwargs):
        raise PermissionError("Votes are kept.")


class VoteOption(models.Model):
    vote = models.ForeignKey(Vote, on_delete=models.PROTECT, related_name="options")
    label = models.CharField(max_length=200)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return self.label


class Ballot(ScopedAppendOnlyModel):
    """One cast ballot. Never changed. Formal: one per lot; informal: one per person.

    On a secret vote the ballot records only that this person/lot voted
    (``option`` is empty); the choice is a separate, unlinkable
    ``SecretChoice`` row (decision D21)."""

    scope_lot_path = "lot"
    scope_person_path = "person"

    vote = models.ForeignKey(Vote, on_delete=models.PROTECT, related_name="ballots")
    option = models.ForeignKey(
        VoteOption, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    cast_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    cast_at = models.DateTimeField(default=timezone.now)
    # Cast by the holder of the home's proxy for the vote's meeting.
    by_proxy = models.BooleanField(default=False, db_default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["vote", "lot"],
                condition=models.Q(lot__isnull=False),
                name="ballot_one_per_lot",
            ),
            models.UniqueConstraint(
                fields=["vote", "person"],
                condition=models.Q(lot__isnull=True),
                name="ballot_one_per_person",
            ),
        ]

    def __str__(self) -> str:
        return f"ballot #{self.pk}"


class SecretChoice(AppendOnlyModel):
    """A secret ballot's choice, stored apart from who cast it: no voter, no
    lot, no timestamp, and a random id so the insertion order of rows cannot
    be read from their ids. Counted for results; never shown per voter."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    vote = models.ForeignKey(Vote, on_delete=models.PROTECT, related_name="+")
    option = models.ForeignKey(VoteOption, on_delete=models.PROTECT, related_name="+")

    def __str__(self) -> str:
        return "secret choice"


# --- Committees (Milestone 3) -----------------------------------------------------------

from community.models import NeverDeleteMixin  # noqa: E402


class CommitteeKind(models.TextChoices):
    GENERAL = "general", "General"
    # Social committee (owner 2026-12-04, 0.72.0): runs its own community
    # events (Social category), RSVPs, bring lists and event announcements
    # without board sign-off; never approves spending.
    SOCIAL = "social", "Social (runs its own community events)"
    # Facilities (owner 2026-12-18, D-INSPECT): its members record inspections
    # for the inspection plans that name the committee, and nothing more.
    FACILITIES = "facilities", "Facilities (records inspections)"


# Longest committee sender display name (owner 2026-12-04, decision 5).
SENDER_NAME_MAX = 60


class Committee(models.Model):
    """A board-created committee (social, landscaping, ARC...) with a space of
    its own: discussion topics, a document folder, tasks and events."""

    name = models.CharField(max_length=120, unique=True)
    purpose = models.TextField(blank=True)
    # The board resolution or Bylaws section that created it.
    citation = models.CharField(max_length=200, blank=True)
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    # 0.72.0 (owner 2026-12-04). Set by the board on the committee's
    # settings (governance.committee_settings), each change audited.
    kind = models.CharField(
        max_length=12, choices=CommitteeKind.choices, default=CommitteeKind.GENERAL
    )
    # The display name on the committee's emails ("Oak Creek Social
    # Committee"); the sending address stays the association's. Blank: the
    # association's own sender. Rules: committee_settings.check_sender_name.
    sender_name = models.CharField(max_length=SENDER_NAME_MAX, blank=True)
    # The expense category of its budget line (the spending view).
    budget_category = models.ForeignKey(
        "operations.ExpenseCategory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args, **kwargs):
        raise PermissionError("Committees are retired, not deleted.")

    @property
    def is_social(self) -> bool:
        return self.kind == CommitteeKind.SOCIAL


class CommitteeRole(models.TextChoices):
    CHAIR = "chair", "Chair"
    MEMBER = "member", "Member"


class CommitteeMembershipQuerySet(ScopedQuerySet):
    def active(self, on=None):
        on = on or timezone.localdate()
        return self.filter(start_date__lte=on).filter(
            models.Q(end_date__isnull=True) | models.Q(end_date__gt=on)
        )


class CommitteeMembership(NeverDeleteMixin, ScopedModel):
    committee = models.ForeignKey(Committee, on_delete=models.PROTECT, related_name="memberships")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    role = models.CharField(
        max_length=8, choices=CommitteeRole.choices, default=CommitteeRole.MEMBER
    )
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True)
    appointed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    objects = CommitteeMembershipQuerySet.as_manager()
    scope_person_path = "person"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Your own memberships and the members of your committees."""
        mine = models.Q(person_id=roles.person_id) if roles.person_id else models.Q(pk__in=[])
        return queryset.filter(mine | models.Q(committee_id__in=roles.committee_ids))

    class Meta:
        ordering = ["committee", "role", "start_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["committee", "person"],
                condition=models.Q(end_date__isnull=True),
                name="committee_one_open_membership",
            ),
            models.CheckConstraint(
                condition=models.Q(end_date__isnull=True)
                | models.Q(end_date__gte=models.F("start_date")),
                name="committee_membership_end_after_start",
            ),
        ]

    def __str__(self) -> str:
        return f"membership #{self.pk}"


class CommitteeTopic(models.Model):
    """A discussion in a committee's space; its messages are a thread."""

    committee = models.ForeignKey(Committee, on_delete=models.PROTECT, related_name="topics")
    title = models.CharField(max_length=200)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    closed = models.BooleanField(default=False)

    class Meta:
        ordering = ["closed", "-created_at"]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Topics are closed, not deleted.")


class CommitteeSenderProposal(models.Model):
    """A committee member proposes a sender name; the board decides
    (owner 2026-12-04, decision 5). Kept, never deleted; one waiting
    proposal per committee."""

    committee = models.ForeignKey(Committee, on_delete=models.PROTECT, related_name="+")
    name = models.CharField(max_length=SENDER_NAME_MAX)
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    accepted = models.BooleanField(null=True)

    class Meta:
        ordering = ["-proposed_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["committee"],
                condition=models.Q(decided_at__isnull=True),
                name="committee_one_waiting_sender_proposal",
            )
        ]

    def __str__(self) -> str:
        return f"sender name proposal #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Proposals are decided, not deleted.")


class CommitteeConversation(ScopedModel):
    """One person's email conversation with a committee (0.72.0): replies to
    the committee's emails land on its thread (``comms.threads`` kind
    ``committee_mail``), never on the board's. The person sees their own;
    the committee's members (and the board) see the committee's."""

    committee = models.ForeignKey(Committee, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Your own conversations and those of your committees."""
        mine = models.Q(person_id=roles.person_id) if roles.person_id else models.Q(pk__in=[])
        return queryset.filter(mine | models.Q(committee_id__in=roles.committee_ids))

    class Meta:
        ordering = ["committee", "-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["committee", "person"], name="committee_conversation_once"
            )
        ]

    def __str__(self) -> str:
        return f"committee conversation #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Conversations are kept.")


# --- Elections, proxies and written consent (Milestone 4) -------------------------------


class ElectionState(models.TextChoices):
    NOMINATIONS = "nominations", "Taking nominations"
    VOTING = "voting", "Voting open"
    CLOSED = "closed", "Voting closed"
    CERTIFIED = "certified", "Results certified"


class Election(models.Model):
    """Electing owners to the board, usually at the annual meeting. One ballot
    per lot, choosing up to ``seats`` candidates. Ballots are stored like
    secret votes: who voted apart from the choices (decision D21)."""

    title = models.CharField(max_length=200)
    meeting = models.ForeignKey(
        Meeting, null=True, blank=True, on_delete=models.PROTECT, related_name="elections"
    )
    seats = models.PositiveSmallIntegerField()
    term_years = models.PositiveSmallIntegerField(default=2)
    citation = models.CharField(max_length=200, blank=True)  # e.g. Bylaws §3.2
    state = models.CharField(
        max_length=12, choices=ElectionState.choices, default=ElectionState.NOMINATIONS
    )
    eligible_lots = models.PositiveSmallIntegerField(null=True, blank=True)
    # D175: homes with no owner when voting opened, left out of eligible_lots.
    homes_not_counted = models.PositiveSmallIntegerField(null=True, blank=True)
    # The quorum rule when voting opened, fixed with the homes counted (68
    # Pa.C.S. § 5309(a)(1)), and whether it was met when the count was certified
    # (without it nobody is elected). Both empty on older elections.
    quorum_percent = models.PositiveSmallIntegerField(null=True, blank=True)
    quorum_met = models.BooleanField(null=True, blank=True)
    # When nominations close (0.60.0): set by the board when creating the
    # election, only ever moved later; voting cannot open before it. Older
    # elections have none (nominations close when voting opens).
    nominations_close_at = models.DateTimeField(null=True, blank=True)
    nominations_extended_at = models.DateTimeField(null=True, blank=True)
    # The voting window (D61), set when voting opens; voting closes by
    # itself at ``voting_closes_at``.
    voting_opens_at = models.DateTimeField(null=True, blank=True)
    voting_closes_at = models.DateTimeField(null=True, blank=True)
    voting_closed_at = models.DateTimeField(null=True, blank=True)
    extended_at = models.DateTimeField(null=True, blank=True)
    extension_reason = models.CharField(max_length=300, blank=True, default="")
    early_close_reason = models.CharField(max_length=300, blank=True, default="")
    closed_at_deadline = models.BooleanField(default=False, db_default=False)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    certified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    certified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Elections are kept.")


class Candidate(ScopedModel):
    scope_person_path = "person"
    objects = ScopedQuerySet.as_manager()

    election = models.ForeignKey(Election, on_delete=models.PROTECT, related_name="candidates")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    statement = models.TextField(blank=True)
    nominated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    accepted = models.BooleanField(default=False)  # the nominee agreed to stand
    withdrawn = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    # The board's last reminder to a nominee who has not answered (at most
    # once a day, elections.remind_nominee).
    reminded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["person__display_name"]
        constraints = [
            models.UniqueConstraint(fields=["election", "person"], name="candidate_once")
        ]

    def __str__(self) -> str:
        return f"candidate #{self.pk}"


class ElectionParticipation(ScopedAppendOnlyModel):
    """That a lot voted (and who cast it, in person or by proxy). No choices."""

    scope_lot_path = "lot"

    election = models.ForeignKey(Election, on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    cast_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    by_proxy = models.BooleanField(default=False)
    cast_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["election", "lot"], name="election_one_ballot_per_lot")
        ]

    def __str__(self) -> str:
        return f"participation #{self.pk}"


class ElectionChoice(AppendOnlyModel):
    """One selected candidate on some ballot. No voter, lot, time or sequence."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    election = models.ForeignKey(Election, on_delete=models.PROTECT, related_name="+")
    candidate = models.ForeignKey(Candidate, on_delete=models.PROTECT, related_name="+")

    def __str__(self) -> str:
        return "election choice"


class ElectionResult(AppendOnlyModel):
    """The certified count for one candidate. Never changed."""

    election = models.ForeignKey(Election, on_delete=models.PROTECT, related_name="results")
    candidate = models.ForeignKey(Candidate, on_delete=models.PROTECT, related_name="+")
    votes = models.PositiveIntegerField()
    elected = models.BooleanField()
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-votes", "candidate__person__display_name"]

    def __str__(self) -> str:
        return f"result #{self.pk}"


class Proxy(ScopedModel):
    """An owner appoints someone to vote for their lot at a meeting (PA allows
    proxies; the Bylaws may set conditions). Revocable until it is used."""

    meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT, related_name="proxies")
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    grantor = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    holder = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_lot_path = "lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Proxies for my lots, and proxies naming me as holder."""
        mine = models.Q(lot_id__in=roles.owned_lot_ids)
        if roles.person_id:
            mine |= models.Q(holder_id=roles.person_id)
        return queryset.filter(mine)

    class Meta:
        ordering = ["meeting", "lot__number"]
        constraints = [
            models.UniqueConstraint(
                fields=["meeting", "lot"],
                condition=models.Q(revoked_at__isnull=True),
                name="proxy_one_live_per_lot_meeting",
            )
        ]

    def __str__(self) -> str:
        return f"proxy #{self.pk}"


class ConsentState(models.TextChoices):
    OPEN = "open", "Waiting for signatures"
    ADOPTED = "adopted", "Adopted"
    FAILED = "failed", "Not adopted"
    WITHDRAWN = "withdrawn", "Withdrawn"


class ConsentRequest(ScopedModel):
    """A board resolution by unanimous written consent, without a meeting.
    Every board member serving when it is proposed must approve."""

    scope_person_path = "signers"
    objects = ScopedQuerySet.as_manager()

    title = models.CharField(max_length=200)
    text = models.TextField()
    citation = models.CharField(max_length=200, blank=True)
    signers = models.ManyToManyField("community.Person", related_name="+")
    state = models.CharField(max_length=12, choices=ConsentState.choices, default=ConsentState.OPEN)
    resolution = models.OneToOneField(
        Resolution, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Consent requests are kept.")


class ConsentSignature(ScopedAppendOnlyModel, SigningCapacityFields):
    """D142: keeps the capacity the board member signed in (the office held
    that day, or "Director"), fixed at signing."""

    scope_person_path = "person"

    consent = models.ForeignKey(ConsentRequest, on_delete=models.PROTECT, related_name="signatures")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    approve = models.BooleanField()
    signed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["consent", "person"], name="consent_sign_once")
        ]

    def __str__(self) -> str:
        return f"signature #{self.pk}"


class BallotLink(ScopedModel):
    """A personal, single-use link to one vote or election, emailed to one
    owner (decision D24). Only the hash of the token is stored. The link needs
    sign-in, opens only for the person it was issued to, and stops working
    once opened or when voting closes, so a forwarded email is useless."""

    scope_person_path = "person"
    objects = ScopedQuerySet.as_manager()

    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    vote = models.ForeignKey(
        "Vote", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    election = models.ForeignKey(
        "Election", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    used_at = models.DateTimeField(null=True, blank=True)
    # The opening's send that emailed it (governance.ballot_links.deliver); empty for a
    # reminder's link, made before its email goes, so no proof that one did (#516, #597). A
    # plain number: the masked copy empties the sends but keeps the links.
    send_id = models.PositiveBigIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(vote__isnull=False) ^ models.Q(election__isnull=False),
                name="ballot_link_one_target",
            )
        ]

    def __str__(self) -> str:
        return f"ballot link #{self.pk}"


# --- Meeting packets (M5) -------------------------------------------------------------


class PacketVariant(models.TextChoices):
    BOARD = "board", "Board packet"
    OWNER = "owner", "Owner packet"
    # Built with a board packet that holds executive-session content (private
    # items' titles, attachments only on private items): the same packet
    # without it, for people without meeting.view_executive (the auditor,
    # owner 2026-12-08; 0.85.0 review). Never chosen on the builder.
    AUDITOR = "auditor", "Board packet (without the executive session)"
    # D197 (0.90.0, coordinator's decision): a board member recused from an
    # item (their own matter, D65) gets this copy, without that item's
    # details; the others read the full board packet. One per member.
    RECUSED = "recused", "Board packet (your copy, without your own matter)"


class MeetingPacket(AppendOnlyModel):
    """One build of a meeting packet. The PDF itself is a version of a library
    document (immutable, scanned and access-controlled like any document);
    this row records which version, who built it and what was attached."""

    meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT, related_name="packets")
    variant = models.CharField(max_length=8, choices=PacketVariant.choices)
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    built_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    built_at = models.DateTimeField(default=timezone.now)
    # D197: the recused member a RECUSED copy is for.
    member = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # D197: workflow files bundled in the .zip under their item's folder (an
    # ARC request's plans and photos, clean scan only): [{"item": number,
    # "attachment": id}]; checked again when downloaded.
    item_files = models.JSONField(default=list, blank=True)
    # The public agenda items this build shows (ids): one taken off the meeting and then
    # made private is still in it. None: built before they were kept.
    agenda_items = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["-built_at", "-id"]

    def __str__(self) -> str:
        return f"{self.get_variant_display()} for meeting {self.meeting_id}"


class MeetingPacketItem(AppendOnlyModel):
    """An attachment listed in a packet's index: the exact document version,
    and whether it passed the malware-scan rule when the packet was built."""

    packet = models.ForeignKey(MeetingPacket, on_delete=models.PROTECT, related_name="items")
    position = models.PositiveSmallIntegerField()
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    role = models.CharField(max_length=16, default="attachment")  # attachment | minutes
    included = models.BooleanField()
    skipped_reason = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["packet", "position"], name="packet_item_position")
        ]

    def __str__(self) -> str:
        return f"packet {self.packet_id} item {self.position}"


class MinutesApproval(AppendOnlyModel):
    """The board's record that a meeting's minutes were approved (SEC-003):
    the exact document version, the day of approval and who recorded it.
    Attaching minutes (manager or board) is only a draft; owner packets
    present minutes as approved only through this record. A corrected
    version needs its own approval."""

    meeting = models.ForeignKey(Meeting, on_delete=models.PROTECT, related_name="minutes_approvals")
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    approved_on = models.DateField()
    note = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-recorded_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["meeting", "version"], name="minutes_approval_once")
        ]

    def __str__(self) -> str:
        return f"minutes approval for meeting {self.meeting_id}"


# --- Surveys (informal, non-binding; M5) ------------------------------------------------

from core.append_only import ScopedAppendOnlyModel  # noqa: E402


class SurveyAudience(models.TextChoices):
    OWNERS = "owners", "Owners only"
    RESIDENTS = "residents", "Owners and account contacts, including tenants"
    # A committee's own survey (D114): only that committee's active members.
    COMMITTEE = "committee", "Committee members"


class SurveyStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    OPEN = "open", "Open"
    CLOSED = "closed", "Closed"


class Survey(models.Model):
    """A multi-question survey of opinion. Never binding. The questions can
    change only while it is a draft; once opened it is fixed (service, and a
    database trigger as the backstop)."""

    title = models.CharField(max_length=200)
    intro = models.TextField(blank=True)
    audience = models.CharField(
        max_length=12, choices=SurveyAudience.choices, default=SurveyAudience.OWNERS
    )
    opens_on = models.DateField()
    closes_on = models.DateField()
    # Anonymous: answers are stored with no link to the person (like secret
    # ballots, D21/D23); a separate row records only that they responded.
    anonymous = models.BooleanField(default=False)
    share_results = models.BooleanField(default=False)
    status = models.CharField(
        max_length=8, choices=SurveyStatus.choices, default=SurveyStatus.DRAFT
    )
    opened_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_at_deadline = models.BooleanField(default=False, db_default=False)
    # A committee's own survey (D114): set only with the "committee" audience.
    committee = models.ForeignKey(
        "Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="surveys"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-opens_on", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(closes_on__gte=models.F("opens_on")),
                name="survey_closes_after_opening",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(audience="committee", committee__isnull=False)
                    | (~models.Q(audience="committee") & models.Q(committee__isnull=True))
                ),
                name="survey_committee_iff_committee_audience",
            ),
        ]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Surveys are kept.")

    @property
    def phase(self) -> str:
        """draft, scheduled (opened, before its first day), open or closed."""
        if self.status == SurveyStatus.DRAFT:
            return "draft"
        today = timezone.localdate()
        if self.status == SurveyStatus.CLOSED or today > self.closes_on:
            return "closed"
        return "scheduled" if today < self.opens_on else "open"

    @property
    def phase_label(self) -> str:
        return {
            "draft": "Draft",
            "scheduled": "Opens soon",
            "open": "Open",
            "closed": "Closed",
        }[self.phase]


class QuestionKind(models.TextChoices):
    SINGLE = "single", "Single choice"
    MULTIPLE = "multiple", "Multiple choice"
    RATING = "rating", "Rating 1 to 5"
    TEXT = "text", "Short text"


TEXT_ANSWER_MAX = 1000


class SurveyQuestion(models.Model):
    survey = models.ForeignKey(Survey, on_delete=models.PROTECT, related_name="questions")
    position = models.PositiveSmallIntegerField(default=0)
    kind = models.CharField(max_length=8, choices=QuestionKind.choices)
    prompt = models.CharField(max_length=300)
    required = models.BooleanField(default=False)
    max_picks = models.PositiveSmallIntegerField(null=True, blank=True)  # multiple choice

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return self.prompt


class SurveyChoice(models.Model):
    question = models.ForeignKey(SurveyQuestion, on_delete=models.CASCADE, related_name="choices")
    label = models.CharField(max_length=200)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return self.label


class SurveyParticipation(ScopedAppendOnlyModel):
    """That a person responded (one per person), at day precision only. On an
    anonymous survey this is the only row that names them; their answers are
    stored apart with nothing that links them."""

    scope_person_path = "person"

    survey = models.ForeignKey(Survey, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    responded_on = models.DateField(default=timezone.localdate)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["survey", "person"], name="survey_respond_once")
        ]

    def __str__(self) -> str:
        return f"survey participation #{self.pk}"


class SurveyResponse(ScopedAppendOnlyModel):
    """One submitted set of answers. Named surveys record who and when;
    anonymous ones neither, and a random id keeps the insertion order out of
    the ids. The database refuses a named row on an anonymous survey."""

    scope_person_path = "person"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    survey = models.ForeignKey(Survey, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    submitted_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return "survey response"


class SurveyAnswer(AppendOnlyModel):
    """One answer (one row per pick on multiple choice). No person, no time."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    response = models.ForeignKey(SurveyResponse, on_delete=models.PROTECT, related_name="+")
    question = models.ForeignKey(SurveyQuestion, on_delete=models.PROTECT, related_name="+")
    choice = models.ForeignKey(
        SurveyChoice, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    rating = models.PositiveSmallIntegerField(null=True, blank=True)
    text = models.CharField(max_length=TEXT_ANSWER_MAX, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(rating__isnull=True) | models.Q(rating__gte=1, rating__lte=5),
                name="survey_rating_1_to_5",
            ),
        ]

    def __str__(self) -> str:
        return "survey answer"


# --- Mixing pool for secret choices (D56) ---------------------------------------------


def _mix_key() -> int:
    return secrets.randbits(62)


class PendingSecretChoice(models.Model):
    """A secret choice waiting to be written to its permanent table (D56, D68).

    Casting records who voted (append-only, as before) and, in the same
    transaction so one vote per home stays atomic, puts the choice here with
    nothing that names the voter: no person, lot, ballot or participation id
    and no timestamp; a random id and a random sort key. The choice itself is
    ``sealed`` (``governance.sealing``: AES-GCM under a key from the server's
    environment, padded to one size per vote, election or survey), so this
    row, which shares the casting transaction's id with the participation,
    holds nothing readable from the database, a dump or the write-ahead log.
    ``governance.mixing`` later opens pooled choices in memory and writes them
    to ``SecretChoice``, ``ElectionChoice`` or ``SurveyResponse``/
    ``SurveyAnswer`` in a separate transaction and in shuffled order. A
    staging area, not a record: rows are deleted when moved (the runtime role
    may INSERT, SELECT and DELETE here, never UPDATE)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    vote = models.ForeignKey(
        Vote, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    election = models.ForeignKey(
        Election, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    survey = models.ForeignKey(
        Survey, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Sealed (governance.sealing) JSON. vote: {"option": id}; election:
    # {"candidates": [ids]}; survey: {"answers": [{"question": id,
    # "choice": id|None, "rating": n|None, "text": ""}]}
    sealed = models.BinaryField()
    sort_key = models.BigIntegerField(default=_mix_key)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(vote__isnull=False, election__isnull=True, survey__isnull=True)
                    | models.Q(vote__isnull=True, election__isnull=False, survey__isnull=True)
                    | models.Q(vote__isnull=True, election__isnull=True, survey__isnull=False)
                ),
                name="pending_secret_choice_one_target",
            )
        ]

    def __str__(self) -> str:
        return "pending secret choice"


# --- Documents of a vote, election or survey (D120) ---------------------------------------


class VoteSubject(models.TextChoices):
    VOTE = "vote", "Vote"
    ELECTION = "election", "Election"
    SURVEY = "survey", "Survey"


class VoteDocument(models.Model):
    """A supporting document chosen while the vote, election or survey is a
    draft: a library document (its current version is pinned when voting
    opens) or a PDF uploaded for it (an ``Attachment`` on the subject). The
    working list until it opens; then ``FrozenVoteDocument`` is the record."""

    subject_kind = models.CharField(max_length=10, choices=VoteSubject.choices)
    subject_id = models.PositiveBigIntegerField()
    title = models.CharField(max_length=200)
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    attachment = models.ForeignKey(
        "documents.Attachment", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["added_at", "id"]
        indexes = [models.Index(fields=["subject_kind", "subject_id"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(document__isnull=False, attachment__isnull=True)
                | models.Q(document__isnull=True, attachment__isnull=False),
                name="vote_document_one_source",
            )
        ]

    def __str__(self) -> str:
        return f"vote document #{self.pk}"


class VoteDocumentFreeze(AppendOnlyModel):
    """The document set of a vote, election or survey as voters saw it,
    fixed when it opened (D120): how many and a SHA-256 over the files'
    checksums and versions. Part of the vote's permanent record."""

    subject_kind = models.CharField(max_length=10, choices=VoteSubject.choices)
    subject_id = models.PositiveBigIntegerField()
    frozen_at = models.DateTimeField(default=timezone.now)
    count = models.PositiveSmallIntegerField()
    manifest_sha256 = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["subject_kind", "subject_id"], name="vote_documents_frozen_once"
            )
        ]

    def __str__(self) -> str:
        return f"vote documents {self.subject_kind} #{self.subject_id}"


class FrozenVoteDocument(AppendOnlyModel):
    """One document of a frozen set: the exact library version (or uploaded
    file) voters were shown, with its checksum. A later version of the
    document changes nothing here."""

    freeze = models.ForeignKey(VoteDocumentFreeze, on_delete=models.PROTECT, related_name="items")
    position = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=200)
    version = models.ForeignKey(
        "documents.DocumentVersion",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    attachment = models.ForeignKey(
        "documents.Attachment", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64)
    size = models.PositiveBigIntegerField()

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return f"frozen vote document #{self.pk}"


# --- Board agenda and decisions (D124): governance/models_agenda.py -------------------------
from governance.models_agenda import *  # noqa: E402, F403
from governance.models_amendment_copy import AmendmentBallotCopy  # noqa: E402, F401
from governance.models_amendment_paper import (  # noqa: E402, F401
    AmendmentPaperCheck,
    AmendmentPaperCode,
    AmendmentPaperScan,
    PaperOutcome,
    PaperSource,
)
from governance.models_amendment_record import (  # noqa: E402, F401
    AmendmentRecord,
    RecordStep,
)

# Amendment ballots (owner 2026-12-18): governance/models_amendments.py.
from governance.models_amendments import (  # noqa: E402, F401
    AmendDocument,
    AmendKind,
    Amendment,
    AmendmentBallot,
    AmendmentBallotStatus,
)

# The Annual Board Letter (D128) lives in its own module; imported here so
# Django registers its models with the governance app.
from governance.models_letter import (  # noqa: E402, F401
    LetterSkip,
    PresidentsLetter,
    PresidentsLetterApproval,
    PublishedLetter,
    PublishedLetterDelivery,
)

# The guided meeting (0.71.0 part C, D-LIVE): governance/models_live.py.
# 0.90.0: the chair's live meeting, QR check-in and minutes (D195, D196).
from governance.models_live import (  # noqa: E402, F401  # noqa: E402, F401
    ActionItem,
    ArrivalHow,
    AttendanceDevice,
    AttendanceEvent,
    AttendanceHow,
    AttendanceKind,
    AttendancePing,
    AttendanceWhere,
    CertifiedMinutes,
    CheckInHow,
    DisputeOutcome,
    LiveBallot,
    LiveItemWork,
    LiveMeeting,
    LiveMinutes,
    LiveMinutesApproval,
    LiveOutcome,
    LivePhase,
    MeetingArrival,
    MeetingArrivalReversal,
    MeetingCheckIn,
    MeetingQR,
    MinutesMode,
    MinutesWithheld,
    PhoneVoteAnswer,
    PhoneVoteDisputeResolution,
)

# The base operational calendar (0.94.0): governance/models_opcal.py.
from governance.models_opcal import (  # noqa: E402, F401
    BaseCalendarEntry,
    BaseCalendarLineKind,
)
from governance.models_statute import (  # noqa: E402,F401
    AmendmentReviewCertificate,
    AmendmentReviewer,
    CandidateSession,
    CandidateSessionRequest,
    MeetingRecording,
    QuorumAdjournment,
)
