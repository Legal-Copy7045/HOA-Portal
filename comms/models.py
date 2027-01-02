from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class Audience(models.TextChoices):
    MEMBERS = "members", "All owners and board"
    BOARD = "board", "Board, manager and auditor only"
    COMMITTEE = "committee", "One committee (and the board)"


class AudienceQuerySet(models.QuerySet):
    def for_user(self, user):
        from core import policy

        if not policy.can(user, "announcement.view"):
            return self.none()
        if policy.can(user, "document.view_board"):
            return self
        committees = policy.roles_for(user).committee_ids
        if committees and self.model is Event:
            return self.filter(
                models.Q(audience=Audience.MEMBERS)
                | models.Q(audience=Audience.COMMITTEE, committee_id__in=committees)
            )
        return self.filter(audience=Audience.MEMBERS)


class AnnouncementQuerySet(AudienceQuerySet):
    """Announcements, with what the board did to them after publishing (AnnouncementChange):
    owners never see one that was taken down; the board does, marked."""

    def _noted(self):
        def down(of: str):
            newest = AnnouncementChange.objects.filter(
                announcement=models.OuterRef(of), correction__isnull=True
            ).order_by("-at", "-id")
            return models.functions.Coalesce(
                models.Subquery(newest.values("taken_down")[:1]), False
            )

        def corrections(of: str, further: int):
            """Those that count: a correction that was taken down only while one of its own
            does (``further`` steps along), else the old one stands uncorrected."""
            rows = AnnouncementChange.objects.filter(
                announcement=models.OuterRef(of), correction__isnull=False
            ).annotate(down=down("correction"))
            counts = models.Q(down=False)
            if further:
                counts |= models.Exists(corrections("correction", further - 1))
            return rows.filter(counts)

        return self.annotate(
            taken_down=down("pk"),
            corrected_by=models.Subquery(
                corrections("pk", 3).order_by("-at", "-id").values("correction_id")[:1]
            ),
        )

    def standing_correction(self, pk):
        """The correction to read instead: the first after ``pk`` that was not taken down."""
        found = self.filter(pk=pk).first()
        while found is not None and found.taken_down:
            found = self.filter(pk=found.corrected_by).first()
        return found

    def for_user(self, user):
        from core import policy

        found = super().for_user(user)._noted()
        if policy.can(user, "document.view_board"):
            return found
        return found.filter(taken_down=False)

    def uncorrected(self):
        return self._noted().filter(corrected_by__isnull=True)

    def not_taken_down(self):
        """What owners can open: also one that was corrected, which names its correction."""
        return self._noted().filter(taken_down=False)

    def current(self):
        """What a dashboard or a link shows: not taken down, and not replaced by a correction."""
        return self._noted().filter(taken_down=False, corrected_by__isnull=True)


class Announcement(models.Model):
    """Published announcements are never edited; post a correction instead."""

    title = models.CharField(max_length=200)
    body = models.TextField()
    audience = models.CharField(max_length=16, choices=Audience.choices, default=Audience.MEMBERS)
    urgent = models.BooleanField(default=False)
    published_at = models.DateTimeField(default=timezone.now, db_index=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    emailed_count = models.PositiveIntegerField(default=0)
    # Optional expiry (owner, 2026-12-02), chosen when publishing (never
    # edited later; a correction can carry its own): after it the
    # announcement leaves the dashboard and stays on Announcements, marked
    # expired.
    expires_at = models.DateTimeField(null=True, blank=True)
    # Social committee (0.72.0): an announcement a committee published itself
    # (no board sign-off), about one of its events; emailed under the
    # committee's sender name, replies going to the committee.
    from_committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    event = models.ForeignKey(
        "comms.Event", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # D-VOLUNTEER (owner 2026-12-18): an announcement may link to a volunteer
    # activity; its page and email carry a "Pick a turn" link.
    volunteer_activity = models.ForeignKey(
        "operations.VolunteerActivity",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # 0.83.0 (owner 2026-12-07): an announcement also mailed to the paper
    # homes is an owner communication: each home gets it by its chosen
    # method (the full text by email or by letter), and its page offers the
    # letter as a PDF.
    communication = models.OneToOneField(
        "comms.OwnerCommunication",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # A PDF that goes with its email and its letter, and is on its page (D-MAIL-ATTACH).
    attachment = models.ForeignKey(
        "documents.MailAttachment",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )

    objects = AnnouncementQuerySet.as_manager()

    class Meta:
        ordering = ["-published_at", "-id"]

    def __str__(self) -> str:
        return self.title

    def expired(self, now=None) -> bool:
        return self.expires_at is not None and self.expires_at <= (now or timezone.now())

    def delete(self, *args, **kwargs):
        raise PermissionError("Announcements are kept; publish a correction instead.")


class AnnouncementChange(AppendOnlyModel):
    """What the board did to a published announcement (issue 698), which itself never changes:
    posted a correction (``correction``, a new announcement the old one links to), or took it
    down or put it back (``taken_down``, the newest such row decides)."""

    announcement = models.ForeignKey(Announcement, on_delete=models.PROTECT, related_name="+")
    correction = models.OneToOneField(
        Announcement, null=True, blank=True, on_delete=models.PROTECT, related_name="corrects"
    )
    taken_down = models.BooleanField(default=False)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"announcement change #{self.pk}"


class AnnouncementRead(models.Model):
    announcement = models.ForeignKey(Announcement, on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    read_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["announcement", "user"], name="announcement_read_once")
        ]

    def __str__(self) -> str:
        return f"read #{self.pk}"


class AnnouncementDismissal(AppendOnlyModel):
    """One login hid an announcement from its own dashboard, or showed it
    again (owner, 2026-12-02): append-only, the newest row of a pair
    decides. Only that login's dashboard changes; co-owners and the
    Announcements page are untouched, and nothing is deleted."""

    announcement = models.ForeignKey(Announcement, on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    hidden = models.BooleanField(default=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["user", "announcement", "at"])]

    def __str__(self) -> str:
        return f"announcement dismissal #{self.pk}"


class EventCategory(models.TextChoices):
    GENERAL = "", "General"
    # Owner 2026-12-04 (0.72.0): events a social committee runs itself.
    SOCIAL = "social", "Social"


class Event(models.Model):
    title = models.CharField(max_length=200)
    starts_at = models.DateTimeField(db_index=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    location = models.CharField(max_length=200, blank=True)
    # Optional virtual join link (https only, comms.calendar_links.clean_join_url);
    # a meeting's event mirrors its meeting's link (D49).
    join_url = models.URLField(max_length=500, blank=True)
    description = models.TextField(blank=True)
    audience = models.CharField(max_length=16, choices=Audience.choices, default=Audience.MEMBERS)
    cancelled = models.BooleanField(default=False)
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    # RSVPs and volunteer sign-ups (comms/rsvp.py). Off until the board or
    # manager turns them on for this event.
    rsvp_enabled = models.BooleanField(default=False)
    rsvp_cap = models.PositiveIntegerField(
        null=True, blank=True, help_text="Most people (guests included) who can say Going."
    )
    rsvp_max_guests = models.PositiveSmallIntegerField(
        default=0, help_text="Guests each person may bring (0: no guests)."
    )
    rsvp_deadline = models.DateTimeField(
        null=True, blank=True, help_text="Answers and sign-ups close; empty: when it starts."
    )
    rsvp_remind = models.BooleanField(default=False)
    rsvp_reminded_at = models.DateTimeField(null=True, blank=True)
    # Social committee (0.72.0): the category on the calendar, and the
    # committee that runs a community-wide event (its members change and
    # cancel it, take RSVPs and keep its bring list; comms.social). Unlike
    # ``committee`` (a committee-only event), the audience stays everyone.
    category = models.CharField(
        max_length=12, choices=EventCategory.choices, default="", blank=True
    )
    hosted_by = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # D-ACORN-LOOKS (owner 2026-12-18, "Make community event ones"): the look Acorn wears on
    # the day of a community event the board picked one for (community.acorn_looks.EVENT_LOOKS).
    acorn_look = models.CharField(max_length=12, blank=True, default="")

    objects = AudienceQuerySet.as_manager()

    class Meta:
        ordering = ["starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__isnull=True)
                | models.Q(ends_at__gte=models.F("starts_at")),
                name="event_ends_after_start",
            ),
            models.CheckConstraint(
                condition=(models.Q(audience="committee") & models.Q(committee__isnull=False))
                | (~models.Q(audience="committee") & models.Q(committee__isnull=True)),
                name="event_committee_matches_audience",
            ),
        ]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Events are canceled, not deleted.")

    @property
    def answers_close_at(self):
        """When RSVPs and volunteer sign-ups close."""
        return self.rsvp_deadline or self.starts_at


# --- Message threads (Milestone 3) ----------------------------------------------------


class ThreadMessage(AppendOnlyModel):
    """One message on the thread of a request, ARC request, violation or work
    order. Append-only: a correction is a new message. ``internal`` messages
    are for the board, manager and reviewers only (never the owner side);
    who may read a thread is decided by comms.threads, through the subject's
    own scoping."""

    subject_kind = models.CharField(max_length=24)
    subject_id = models.PositiveBigIntegerField()
    # Empty only for a reply from an outside address (0.73.0, D-MULTI-REPLY):
    # ``outside_code`` then names who wrote it ("from outside").
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    body = models.TextField()
    internal = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    outside_code = models.ForeignKey(
        "comms.ThreadOutsideCode",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # The association inbox (0.70.0): a message that came by email names its
    # inbound email ("sent by email"; the board side also sees the sender's
    # address and "Email checked" or "Email not checked"). ``added_by``: who
    # added it from the Inbox (empty when it landed on its own after the
    # three-part match), e.g. "Sender not confirmed by the mail server ·
    # added by Jane Doe".
    inbound_email = models.ForeignKey(
        "comms.InboundEmail", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # One board voice (0.70.0 part 2): True when written with the board's or
    # staff's powers on that thread. The owner side sees such a message as
    # "The board" (or the management company's name), never the writer; the
    # board side sees "Sent as the board · written by <name>". Empty on
    # messages written before 0.70.0 (decided from the writer's roles then).
    as_board = models.BooleanField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["subject_kind", "subject_id"])]

    def __str__(self) -> str:
        return f"message #{self.pk}"


class FaqEntry(models.Model):
    """A question and answer on the FAQ page (board and manager keep it)."""

    question = models.CharField(max_length=300)
    answer = models.TextField()
    category = models.CharField(max_length=80, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=100)
    published = models.BooleanField(default=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["category", "sort_order", "question"]

    def __str__(self) -> str:
        return self.question

    def delete(self, *args, **kwargs):
        raise PermissionError("FAQ entries are unpublished, not deleted.")


class DigestItem(models.Model):
    """A routine update held for someone's weekly digest. Only a subject line
    and a link - never the content (emails carry links only)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    subject = models.CharField(max_length=200)
    link = models.CharField(max_length=500)
    # A reminder's reference (core.reminders): asked again when the digest goes.
    reminder = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"digest item #{self.pk}"


class BoardDigestItem(models.Model):
    """A board or staff notification held for a board member's daily or weekly
    digest (D133): the area, the subject line and a link, never the content.
    Deleted once the digest email has gone out."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    area = models.CharField(max_length=60)
    subject = models.CharField(max_length=200)
    link = models.CharField(max_length=500)
    # A reminder's reference (core.reminders): asked again when the digest goes.
    reminder = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"board digest item #{self.pk}"


# --- Installable app and text alerts (Milestone 4) -------------------------------------

from core.scoping import ScopedModel, ScopedQuerySet  # noqa: E402


class OwnLoginQuerySet(ScopedQuerySet):
    """Rows that belong to one login. ``for_user`` returns only that login's
    rows, for everyone (the board included): nobody manages another person's
    devices or codes. Services that fan out use ``unscoped(reason)``."""

    def for_user(self, user):
        clone = self._clone()
        clone._scope_ok = True
        if not getattr(user, "is_authenticated", False):
            return clone.none()
        return clone.filter(user_id=user.pk)


class PushSubscription(models.Model):
    """One browser or installed app that asked for push notifications.
    Removed when the person turns it off, when the push service says it is
    gone (404/410) or cannot be found, or after several failures in a row
    (review R2-007). Holds only what the push service needs to reach the
    device."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    endpoint = models.URLField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    created_at = models.DateTimeField(default=timezone.now)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    # Failed sends since the last success; removed at push.MAX_FAILURES.
    failures = models.PositiveSmallIntegerField(default=0)

    objects = OwnLoginQuerySet.as_manager()

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"push subscription #{self.pk}"


class SmsVerification(models.Model):
    """A 6-digit code texted to confirm a mobile number. Only a keyed hash of
    the code is stored; it expires after ten minutes and allows a few tries."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    number = models.CharField(max_length=20)
    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    objects = OwnLoginQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"sms verification #{self.pk}"


class UrgentNotice(models.Model):
    """An urgent text the board sent to owners who opted in. Kept as a record
    (never deleted); holds the short text and link, and counts only - never
    who received it or their numbers."""

    message = models.CharField(max_length=300)
    link_path = models.CharField(max_length=200)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    recipients = models.PositiveIntegerField(default=0)
    sent_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"urgent notice #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Urgent notices are kept as a record.")


class TextState(models.TextChoices):
    QUEUED = "queued", "Waiting"
    SENDING = "sending", "Being sent"
    SENT = "sent", "Sent"
    FAILED = "failed", "Not sent"
    SKIPPED = "skipped", "No longer needed"


class TextMessage(models.Model):
    """A dues reminder or payment text for one login (D-TEXT-CHOICES,
    ``comms.texts``). Holds what it is about, never the number or the words;
    one per login and ``key``, sent at most once."""

    # Its own login only (``OwnLoginQuerySet``), also when it is about an account.
    scope_lot_path, scope_person_path = None, "user__person"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=20)
    about = models.CharField(max_length=40)
    key = models.CharField(max_length=80)
    # The ownership account a payment text is about.
    account = models.ForeignKey(
        "community.Account", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    due_on = models.DateField(null=True, blank=True)
    state = models.CharField(
        max_length=10, choices=TextState.choices, default=TextState.QUEUED, db_index=True
    )
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    objects = OwnLoginQuerySet.as_manager()

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["user", "key"], name="one_text_per_login_and_event")
        ]

    def __str__(self) -> str:
        return f"text message #{self.pk}"


class HelperTextState(models.TextChoices):
    NEW = "new", "Not answered yet"
    REPLYING = "replying", "Being answered"
    ANSWERED = "answered", "Answered"
    IGNORED = "ignored", "No answer needed"
    FAILED = "failed", "The answer didn't go out"


class HelperTextWhy(models.TextChoices):
    """Why a text got no answer, or not the usual one: shown to the board and sysadmins."""

    STOP = "stop", "No answer: it asked to stop the texts"
    KEYWORD = "keyword", "No answer: one word the text service answers itself, such as HELP"
    THANKS = "thanks", "No answer: only thanks, or a photo"
    TEST_PHONE = "test_phone", "No answer: this test system answers only its testers' phones"
    BEFORE_LAUNCH = "launch", "No answer: before the launch only the board is answered"
    DAY_LIMIT = "day_limit", "No answer: that person's answers for the day were used up"
    UNKNOWN = "unknown", "From a number nobody confirmed here: told how to confirm it"
    UNKNOWN_AGAIN = "unknown_2", "No answer: from a number nobody confirmed here, told before"
    REFUSED = "refused", "The answer was refused by the text service"
    NO_ANSWER = "no_answer", "The text service didn't respond, so the answer may not have arrived"
    UNREGISTERED = "unregister", "The phone companies blocked the answer: number not registered"
    OPTED_OUT = "opted_out", "The answer was blocked: that phone replied STOP before"
    NO_TEST_PHONE = "no_phone", "The answer had no tester's phone to go to"


class HelperText(models.Model):
    """A text someone sent to the portal's number (D-SMS-HELPER, ``comms.sms_helper``): which
    login, when and what became of it. Never the number or the words; deleted after 90 days."""

    # Its own login only (``OwnLoginQuerySet``).
    scope_lot_path, scope_person_path = None, "user__person"

    ref = models.CharField(max_length=64, unique=True)  # the text service's id
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    state = models.CharField(
        max_length=10, choices=HelperTextState.choices, default=HelperTextState.NEW
    )
    tries = models.PositiveSmallIntegerField(default=1)
    # The request it became, when the helper had no answer.
    request = models.ForeignKey(
        "operations.OwnerRequest", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    # Never the number or the words, only the kind of reason.
    why = models.CharField(max_length=10, choices=HelperTextWhy.choices, blank=True, default="")
    received_at = models.DateTimeField(db_index=True)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)

    objects = OwnLoginQuerySet.as_manager()

    class Meta:
        ordering = ["received_at", "id"]

    def __str__(self) -> str:
        return f"helper text #{self.pk}"


# --- Event RSVPs and volunteer sign-ups -------------------------------------------------

from simple_history.models import HistoricalRecords  # noqa: E402


class RsvpAnswer(models.TextChoices):
    GOING = "going", "Going"
    MAYBE = "maybe", "Maybe"
    NOT_GOING = "not_going", "Not going"


class EventRsvp(ScopedModel):
    """One person's answer to one event. Not a legal record: changed in place
    (with history) until the event's answers close. Change only through
    comms.rsvp. Other owners see counts only; the board sees names."""

    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    answer = models.CharField(max_length=10, choices=RsvpAnswer.choices)
    # Guests (before 0.77.0); the household's counts replace them: the first
    # save of the household's RSVP moves them into "Adults and teens".
    guests = models.PositiveSmallIntegerField(default=0)
    updated_at = models.DateTimeField(default=timezone.now)
    # The household this answer was given with (0.77.0, owner 2026-12-05): the
    # home, and whether it is the tenants' household of that home. Empty for
    # answers given before 0.77.0 (each the person's own row).
    household_lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    household_tenant = models.BooleanField(default=False)
    # Who last changed this answer: the person, or another adult of the
    # household with a login ("Last changed by").
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    history = HistoricalRecords()

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["event", "id"]
        constraints = [
            models.UniqueConstraint(fields=["event", "person"], name="event_rsvp_once"),
            models.CheckConstraint(
                condition=models.Q(answer="going") | models.Q(guests=0),
                name="event_rsvp_guests_only_when_going",
            ),
        ]

    def __str__(self) -> str:
        return f"rsvp #{self.pk}"


RSVP_EXTRA_MAX = 20


class EventRsvpHousehold(ScopedModel):
    """The people coming with a household who are not in the portal (owner
    2026-12-05, 0.77.0): numbers only, never names or ages. One row per
    event and household (the home, owners' or tenants' side). Counted with
    the household's answer. Changed only through comms.rsvp."""

    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    tenant = models.BooleanField(default=False)
    adults = models.PositiveSmallIntegerField(default=0)  # adults and teens
    kids = models.PositiveSmallIntegerField(default=0)  # 5 to 12
    under5 = models.PositiveSmallIntegerField(default=0)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    objects = ScopedQuerySet.as_manager()
    scope_lot_path = "lot"

    class Meta:
        ordering = ["event", "lot", "tenant"]
        constraints = [
            models.UniqueConstraint(
                fields=["event", "lot", "tenant"], name="event_rsvp_household_once"
            ),
            models.CheckConstraint(
                condition=models.Q(adults__lte=RSVP_EXTRA_MAX)
                & models.Q(kids__lte=RSVP_EXTRA_MAX)
                & models.Q(under5__lte=RSVP_EXTRA_MAX),
                name="event_rsvp_household_counts_limited",
            ),
        ]

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """The owners' side of a home its account's people see (from when
        their time on it began); the tenants' side only that home's tenants."""
        condition = models.Q(pk__in=[])
        from core.scoping import owned_since_q

        for lot_id, since in roles.lot_since.items():
            # From the moment a sale was recorded, as every record of a home.
            condition |= models.Q(tenant=False) & owned_since_q(roles, lot_id, since)
        if roles.tenant_lot_ids:
            condition |= models.Q(lot_id__in=roles.tenant_lot_ids, tenant=True)
        return queryset.filter(condition)

    def __str__(self) -> str:
        return f"rsvp household #{self.pk}"

    @property
    def people(self) -> int:
        return self.adults + self.kids + self.under5


class VolunteerSlot(models.Model):
    """Something people can sign up to do at an event ("Bring a dessert").
    Removed slots stay as a record, hidden from the event page."""

    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="volunteer_slots")
    title = models.CharField(max_length=200)
    capacity = models.PositiveSmallIntegerField()
    removed = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["event", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(capacity__gte=1), name="volunteer_slot_capacity_positive"
            )
        ]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("Volunteer slots are removed, not deleted.")


class VolunteerSignup(ScopedModel):
    """One person signed up for one slot. Leaving deletes the row (history
    keeps it). Change only through comms.rsvp, which locks the slot so it is
    never overfilled."""

    slot = models.ForeignKey(VolunteerSlot, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["slot", "id"]
        constraints = [
            models.UniqueConstraint(fields=["slot", "person"], name="volunteer_signup_once")
        ]

    def __str__(self) -> str:
        return f"signup #{self.pk}"


class BringWant(models.Model):
    """An item a committee wants brought to its event ("Chairs", 10 needed),
    owner 2026-12-04. Residents sign up for it from the event page
    (``BringItem.want``); removed lines stay as a record. Changed only
    through comms.social."""

    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="+")
    item = models.CharField(max_length=80)
    needed = models.PositiveSmallIntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    removed = models.BooleanField(default=False)

    class Meta:
        ordering = ["event", "created_at", "id"]
        indexes = [models.Index(fields=["event", "removed"])]

    def __str__(self) -> str:
        return f"bring want #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Wanted items are removed, not deleted.")


class BringAssignment(models.TextChoices):
    """A line the committee asked a home to bring (owner 2026-12-07)."""

    NONE = "", "Not asked"
    ASKED = "asked", "Asked, waiting for an answer"
    ACCEPTED = "accepted", "Accepted"
    DECLINED = "declined", "Declined"


class BringItem(ScopedModel):
    """One line of an event's bring list ("Bob: beer, 2 cases"), owner
    2026-12-04 (0.72.0). ``person`` brings it; ``added_by`` is the login that
    wrote the line: the person themselves, or a member of the committee
    running the event who heard it by word of mouth (shown as "added by").
    Changed only through comms.social (with history); removed lines stay as
    a record."""

    event = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    item = models.CharField(max_length=80)
    note = models.CharField(max_length=200, blank=True)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # A line that answers an item the committee asked for (BringWant), and
    # how many of it this person brings.
    want = models.ForeignKey(
        BringWant, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    quantity = models.PositiveSmallIntegerField(default=1)
    # Who last changed the line, when a member of the committee changed it
    # rather than the person named (shown as "changed by", never as the
    # person's own words; review CI-014). Null: unchanged, or changed by the
    # person.
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)
    removed = models.BooleanField(default=False)
    # Owner 2026-12-07: a member of the committee running the event asked
    # this home to bring it. ``assigned_lot`` is the home (its owners and
    # authorized contacts answer: accept, change or decline); ``assignment``
    # where the answer stands. A declined line is removed (it stays as a
    # record) and the committee is told.
    assignment = models.CharField(
        max_length=10, choices=BringAssignment.choices, blank=True, default=""
    )
    assigned_lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    history = HistoricalRecords()

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["event", "created_at", "id"]
        indexes = [models.Index(fields=["event", "removed"])]

    def __str__(self) -> str:
        return f"bring item #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Bring list lines are removed, not deleted.")


# --- Paper mail (D55) ----------------------------------------------------------------

from core.append_only import ScopedAppendOnlyModel  # noqa: E402


class WindowStyle(models.TextChoices):
    SINGLE = "single", "Single window (recipient only)"
    DOUBLE = "double", "Double window (our return address and the recipient)"


class PaperMailSettings(models.Model):
    """Where the address block sits on a letter for a #10 window envelope,
    small shifts for the envelope and label printer, and the USPS
    Intelligent Mail barcode settings. One row; inches, two decimals."""

    window = models.CharField(max_length=8, choices=WindowStyle.choices, default="single")
    address_left_in = models.DecimalField(max_digits=4, decimal_places=2, default="1.00")
    address_top_in = models.DecimalField(max_digits=4, decimal_places=2, default="2.13")
    return_left_in = models.DecimalField(max_digits=4, decimal_places=2, default="0.50")
    return_top_in = models.DecimalField(max_digits=4, decimal_places=2, default="0.63")
    envelope_shift_x_in = models.DecimalField(max_digits=4, decimal_places=2, default="0.00")
    envelope_shift_y_in = models.DecimalField(max_digits=4, decimal_places=2, default="0.00")
    label_shift_x_in = models.DecimalField(max_digits=4, decimal_places=2, default="0.00")
    label_shift_y_in = models.DecimalField(max_digits=4, decimal_places=2, default="0.00")
    # Print on both sides (D180: on by default, it saves paper): a letter
    # printed here starts on a front side; a service prints both sides.
    duplex = models.BooleanField(default=True)
    # The usual expense line of each type of mailing (``print_mail.MAIL_TYPES``):
    # {type: ExpenseCategory pk}. Chosen on the send form unless changed there.
    expense_lines = models.JSONField(default=dict, blank=True, db_default={})
    # Intelligent Mail barcode (USPS-B-3200): off until a Mailer ID is entered.
    imb_enabled = models.BooleanField(default=False)
    mailer_id = models.CharField(max_length=9, blank=True)
    barcode_id = models.CharField(max_length=2, default="00")
    service_type = models.CharField(max_length=3, default="310")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)
    history = HistoricalRecords()

    def __str__(self) -> str:
        return "Paper mail settings"

    @classmethod
    def get(cls) -> "PaperMailSettings":
        found, _ = cls.objects.get_or_create(pk=1)
        return found

    def delete(self, *args, **kwargs):
        raise PermissionError("Paper mail settings are changed, not deleted.")

    @property
    def barcode_on(self) -> bool:
        return bool(self.imb_enabled and len(self.mailer_id) in (6, 9) and self.mailer_id.isdigit())


class MailingKind(models.TextChoices):
    MEETING = "meeting", "Meeting notice"
    BUDGET = "budget", "Budget notice"
    LETTER = "letter", "Letter"
    TEMPLATE = "template", "Letter from Letters and certificates"
    STATEMENT = "statement", "Paper statements"
    VOTING = "voting", "Voting notice"
    # Several prepared mailings in one envelope per home (owner 2026-12-12,
    # D-COMBINE, comms/combine.py).
    COMBINED = "combined", "Combined mailing"


class MailingAudience(models.TextChoices):
    PAPER = "paper", "Owners who get paper"
    ALL = "all", "Every owner"


class Mailing(ScopedAppendOnlyModel):
    """One paper mailing: the wording with its {placeholders}, who it goes
    to (homes and the owners named on each letter, by id), and what it was
    made from. Append-only; the letters, envelopes and labels are made from
    it on demand and never stored."""

    kind = models.CharField(max_length=10, choices=MailingKind.choices)
    subject = models.CharField(max_length=200)
    body = models.TextField()
    audience = models.CharField(max_length=8, choices=MailingAudience.choices)
    only_lot_id = models.PositiveBigIntegerField(null=True, blank=True)
    meeting_id = models.PositiveBigIntegerField(null=True, blank=True)
    budget_id = models.PositiveBigIntegerField(null=True, blank=True)
    budget_stage = models.CharField(max_length=10, blank=True)
    template_kind = models.CharField(max_length=10, blank=True)
    # Paper statements (0.55): the statement period, "2026-11" or "2026-Q4".
    statement_period = models.CharField(max_length=7, blank=True, default="", db_default="")
    # Meeting or budget facts as they were when the mailing was made.
    shared_values = models.JSONField(default=dict, blank=True)
    # [{"lot": id, "people": [person ids]}], one entry per letter.
    groups = models.JSONField(default=list)
    homes_count = models.PositiveIntegerField()
    letters_count = models.PositiveIntegerField()
    consent_version = models.CharField(max_length=20, blank=True)
    letter_date = models.DateField()
    # None: made by the portal itself (owner 2026-12-07: the monthly paper
    # statements, and an owner notice's paper copy after a bounced email).
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["meeting_id"])]

    def __str__(self) -> str:
        return f"Mailing #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Board and manager pages only (mail.print); never owners' rows.
        return queryset.none()


class MailingEventKind(models.TextChoices):
    MAILED = "mailed", "Mailed"
    DISCARDED = "discarded", "Not sent"


class MailingEvent(ScopedAppendOnlyModel):
    """Mailed on a date, or not sent after all: once per mailing."""

    mailing = models.ForeignKey(Mailing, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=MailingEventKind.choices)
    mailed_on = models.DateField(null=True, blank=True)
    # None: the portal sent it by itself (D-STATEMENT-AUTO).
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)
    # D-COMBINE: closed together with this combined mailing (its envelopes
    # carried this mailing's letters).
    combined = models.ForeignKey(
        Mailing, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["recorded_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["mailing"], name="mailing_event_once"),
            models.CheckConstraint(
                condition=models.Q(kind="discarded") | models.Q(mailed_on__isnull=False),
                name="mailing_event_mailed_has_date",
            ),
        ]

    def __str__(self) -> str:
        return f"Mailing event #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class PaperMailFee(ScopedAppendOnlyModel):
    """The board's paper mail fee charged for one letter of an optional
    document (owner 2026-12-17, D-PAPERFEE, comms/paper_fee.py): once per
    mailing and letter, posted when the letter was recorded mailed. The
    charge itself is the ledger entry; reversing it is the board's, like any
    owner charge."""

    scope_lot_path = "entry__lot"
    conflict_noun = "account"

    mailing = models.ForeignKey(Mailing, on_delete=models.PROTECT, related_name="+")
    letter = models.PositiveIntegerField()  # the letter's index in mailing.groups
    lot_id = models.PositiveBigIntegerField()
    entry = models.OneToOneField("ledger.LedgerEntry", on_delete=models.PROTECT, related_name="+")
    amount_cents = models.PositiveIntegerField()
    document = models.CharField(max_length=20)
    citation = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["mailing", "letter"], name="paper_fee_once_per_letter")
        ]

    def __str__(self) -> str:
        return f"Paper mail fee #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        # Owners see the charge on their account, not this record.
        return queryset.none()


class CombinedPart(ScopedAppendOnlyModel):
    """A prepared mailing carried in a combined mailing's envelopes (owner
    2026-12-12, D-COMBINE): one row per mailing, in envelope order. While the
    combined mailing is open or mailed, the part is sent, printed and marked
    only through it; a combined mailing marked not sent by hand lets its
    parts go again (comms/combine.py)."""

    combined = models.ForeignKey(Mailing, on_delete=models.PROTECT, related_name="+")
    part = models.ForeignKey(Mailing, on_delete=models.PROTECT, related_name="+")
    position = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["combined", "position"]
        constraints = [
            models.UniqueConstraint(fields=["combined", "part"], name="combined_part_once")
        ]

    def __str__(self) -> str:
        return f"Combined part #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class ImbSerial(models.Model):
    """The next Intelligent Mail serial number for one Mailer ID. Taken
    under select_for_update, so no two mailpieces share a number."""

    mailer_id = models.CharField(max_length=9, unique=True)
    next_serial = models.PositiveBigIntegerField(default=1)

    def __str__(self) -> str:
        return "Intelligent Mail serial counter"

    def delete(self, *args, **kwargs):
        raise PermissionError("Serial counters are kept.")


class MailPiece(ScopedAppendOnlyModel):
    """One barcoded mailpiece of a mailing (one per letter): its serial
    number and the ZIP routing used, so a USPS scan can be matched to the
    home. Reprints reuse the same numbers."""

    mailing = models.ForeignKey(Mailing, on_delete=models.PROTECT, related_name="+")
    group = models.PositiveIntegerField()  # index into Mailing.groups
    lot_id = models.PositiveBigIntegerField()
    mailer_id = models.CharField(max_length=9)
    serial = models.PositiveBigIntegerField()
    tracking = models.CharField(max_length=20)
    routing = models.CharField(max_length=11, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["mailing", "group"]
        constraints = [
            models.UniqueConstraint(fields=["mailer_id", "serial"], name="mailpiece_serial_unique"),
            models.UniqueConstraint(fields=["mailing", "group"], name="mailpiece_once_per_letter"),
        ]

    def __str__(self) -> str:
        return f"Mailpiece #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


# --- USPS tracking: Informed Visibility scans (D60) -----------------------------------


class MailPieceScan(ScopedAppendOnlyModel):
    """One USPS scan of a barcoded mailpiece, as Informed Visibility reported
    it. Append-only; the same scan (piece, time, operation code) is stored
    once however often it is read. Facility place and the mail phase only:
    nothing about the recipient."""

    piece = models.ForeignKey(MailPiece, on_delete=models.PROTECT, related_name="+")
    scanned_at = models.DateTimeField()
    opcode = models.CharField(max_length=4)
    facility_city = models.CharField(max_length=60, blank=True)
    facility_state = models.CharField(max_length=2, blank=True)
    facility_zip = models.CharField(max_length=10, blank=True)
    handling_event_type = models.CharField(max_length=4, blank=True)
    mail_phase = models.CharField(max_length=80, blank=True)
    imported_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["piece", "scanned_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["piece", "scanned_at", "opcode"], name="mailpiece_scan_once"
            )
        ]

    def __str__(self) -> str:
        return f"Mailpiece scan #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class MailPieceOutcomeKind(models.TextChoices):
    NOT_OURS = "not_ours", "USPS would not show it (not our Mailer ID)"
    CHECKED = "checked", "Board checked the address"


class MailPieceOutcome(ScopedAppendOnlyModel):
    """Something settled about one mailpiece, once each: USPS refused to
    show it (HTTP 403, so it is not asked again), or the board checked the
    address after no scan came (the My items reminder ends)."""

    piece = models.ForeignKey(MailPiece, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=MailPieceOutcomeKind.choices)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["recorded_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["piece", "kind"], name="mailpiece_outcome_once")
        ]

    def __str__(self) -> str:
        return f"Mailpiece outcome #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class UspsPollState(models.Model):
    """How the last reading of USPS scans went (one row; operational status
    for the health check and Paper mail settings, no personal data)."""

    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    # auth, network, rate_limited, server, refused (every piece refused)
    last_failure = models.CharField(max_length=20, blank=True)
    last_queried = models.PositiveIntegerField(default=0)
    last_new_scans = models.PositiveIntegerField(default=0)
    # The day the sysadmins were last emailed about a refused sign-in.
    auth_alerted_on = models.DateField(null=True, blank=True)

    def __str__(self) -> str:
        return "USPS tracking status"

    @classmethod
    def get(cls) -> "UspsPollState":
        found, _ = cls.objects.get_or_create(pk=1)
        return found

    def delete(self, *args, **kwargs):
        raise PermissionError("The USPS tracking status is kept.")


# --- Bounced email (D74) ----------------------------------------------------------------


class BounceKind(models.TextChoices):
    HARD = "hard", "Hard bounce (the address does not accept mail)"
    SOFT = "soft", "Soft bounce (temporary: mailbox full, server busy)"
    # From SMTP2Go's activity (comms/delivery.py): the relay then stops
    # sending to the address, so it counts like a hard bounce.
    SPAM = "spam", "Marked as spam (the email provider no longer sends to it)"
    UNSUB = "unsub", "Unsubscribed at the email provider (it no longer sends to it)"


# Kinds after which mail to the address no longer arrives (bouncing addresses,
# paper copies of official notices).
BLOCKING_BOUNCES = (BounceKind.HARD, BounceKind.SPAM, BounceKind.UNSUB)


class MailKind(models.TextChoices):
    """What an outgoing email was, as tagged when it was sent (core.email)."""

    NOTICE = "notice", "Official notice"
    STATEMENT = "statement", "Monthly statement"
    DIGEST = "digest", "Weekly summary"
    BOARD = "board", "Board notification"
    ACCOUNT = "account", "Sign-in or account email"
    OTHER = "other", "Other email"


class EmailBounce(ScopedAppendOnlyModel):
    """One bounce read from the bounce mailbox (comms/bounces.py): whose
    address (by a keyed hash, and the person when it matched one), hard or
    soft, the delivery status code and what kind of email it was. Never the
    address itself, the bounce's text or the original message. First and
    last seen for an address are the earliest and latest of its rows."""

    scope_person_path = "person"

    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    address_hash = models.CharField(max_length=64)
    kind = models.CharField(max_length=5, choices=BounceKind.choices)
    mail_kind = models.CharField(max_length=10, choices=MailKind.choices)
    status = models.CharField(max_length=12, blank=True)  # e.g. "5.1.1"
    sent_at = models.DateTimeField(null=True, blank=True)  # from the message's token
    received_at = models.DateTimeField(default=timezone.now)
    dedupe = models.CharField(max_length=64, unique=True)

    class Meta:
        ordering = ["-received_at", "-id"]
        indexes = [models.Index(fields=["address_hash", "received_at"])]

    def __str__(self) -> str:
        return f"Email bounce #{self.pk} ({self.kind})"


class EmailBounceClear(ScopedAppendOnlyModel):
    """The board marked a bouncing address as fixed (or the person changed
    it): bounces before this no longer count for that address."""

    scope_person_path = "person"

    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    address_hash = models.CharField(max_length=64)
    cleared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    cleared_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-cleared_at", "-id"]

    def __str__(self) -> str:
        return f"Bounce cleared #{self.pk}"


class BounceFollowUp(ScopedAppendOnlyModel):
    """The board says the paper copy of a bounced official notice went to
    this home another way (a mailing prepared on Paper mail closes it by
    itself). One row per bounce and home."""

    scope_lot_path = "lot"

    bounce = models.ForeignKey(EmailBounce, on_delete=models.PROTECT, related_name="+")
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    done_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-done_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["bounce", "lot"], name="bounce_follow_up_once")
        ]

    def __str__(self) -> str:
        return f"Bounce follow-up #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()  # board and manager pages only (mail.print)


class BouncePollState(models.Model):
    """How the last reading of the bounce mailbox went (one row; operations
    status for the health check and the set-up wizard, no personal data)."""

    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    # auth, connect, tls, protocol, folder
    last_failure = models.CharField(max_length=20, blank=True)
    last_read = models.PositiveIntegerField(default=0)
    last_recorded = models.PositiveIntegerField(default=0)
    last_unmatched = models.PositiveIntegerField(default=0)

    def __str__(self) -> str:
        return "Bounce mailbox status"

    @classmethod
    def get(cls) -> "BouncePollState":
        found, _ = cls.objects.get_or_create(pk=1)
        return found

    def delete(self, *args, **kwargs):
        raise PermissionError("The bounce mailbox status is kept.")


# --- Outgoing email and its delivery (0.43.0, SMTP2Go) -----------------------------------


class OutgoingEmail(ScopedAppendOnlyModel):
    """One email the portal handed to its relay (core.email): the bounce
    token, the relay and the relay's own message id (SMTP2Go's email_id), the
    kind of email, what it was about (e.g. ``arc_decision:12``) and its one
    recipient by a keyed hash (and the person when it matched one). Never
    the address, subject or text. Delivery reports are matched to it by the
    relay's message id (``EmailDelivery``)."""

    scope_person_path = "person"

    ref = models.CharField(max_length=64, unique=True)
    provider = models.CharField(max_length=10)  # smtp / smtp2go / ses / other
    provider_message_id = models.CharField(max_length=100, blank=True, db_index=True)
    mail_kind = models.CharField(max_length=10, choices=MailKind.choices)
    about = models.CharField(max_length=40, blank=True, db_index=True)
    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    address_hash = models.CharField(max_length=64, blank=True)  # one recipient only
    # Every recipient's keyed hash, space-separated (at most 50): a bounce or
    # delivery report counts only for an address the message went to (BUG-002).
    address_hashes = models.TextField(blank=True)
    recipients = models.PositiveSmallIntegerField(default=1)
    sent_at = models.DateTimeField(default=timezone.now)
    # Who caused the send (0.109.0, D-SENDS): the signed-in person whose page
    # sent it; empty for the portal's own background tasks.
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-sent_at", "-id"]

    def __str__(self) -> str:
        return f"Outgoing email #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()  # shown through comms.delivery only


class EmailSendFailure(ScopedAppendOnlyModel):
    """An email the relay did not take (0.109.0, D-SENDS, owner 2026-12-14:
    "I've no idea if that actually happened"): before, a failed send was only
    the relay's last failure on System status. What it was about, the kind,
    the recipients by keyed hash, why (a short code) and who caused it.
    Never the address, subject or text."""

    scope_person_path = "person"

    ref = models.CharField(max_length=64, db_index=True)
    provider = models.CharField(max_length=10)
    mail_kind = models.CharField(max_length=10, choices=MailKind.choices)
    about = models.CharField(max_length=40, blank=True, db_index=True)
    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    address_hashes = models.TextField(blank=True)
    recipients = models.PositiveSmallIntegerField(default=1)
    reason = models.CharField(max_length=40, blank=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    failed_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-failed_at", "-id"]

    def __str__(self) -> str:
        return f"Email send failure #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class SentEmailDetail(ScopedModel):
    """What the board's list of sent email shows about one email besides its
    delivery record (D-SENT-LIST, owner 2026-12-22: "can I see ... the emails
    send and who they went to?"): the subject, and who it went to (the person,
    with a shortened address such as "j•••@example.com", never the whole one).
    Kept apart from the append-only ``OutgoingEmail`` / ``EmailSendFailure``
    (matched by ``ref``) so it can be removed after ``sent_detail.KEEP_DAYS``.
    Never the text. A private email (sign-in mail, a notice about someone's
    own login) has no subject here."""

    ref = models.CharField(max_length=64, unique=True)
    subject = models.CharField(max_length=200, blank=True)
    private = models.BooleanField(default=False)
    # [[person id or null, shortened address], ...], at most 50.
    recipients = models.JSONField(default=list)
    # A board or staff notification: its subject shows only to those it was
    # meant for (keyed hashes of their addresses, space-separated).
    board = models.BooleanField(default=False)
    audience = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Sent email detail #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()  # shown through comms.sends only


class DeliveryEventKind(models.TextChoices):
    DELIVERED = "delivered", "Delivered"
    HARD = "hard", "Bounced (the address does not accept mail)"
    SOFT = "soft", "Bounced for now (temporary)"
    SPAM = "spam", "Marked as spam by the recipient"
    UNSUB = "unsub", "Unsubscribed"
    # Amazon SES refused the whole message (0.87.0): nobody's address is at fault.
    REJECTED = "rejected", "Refused by the email provider"


class EmailDelivery(ScopedAppendOnlyModel):
    """One delivery report read from the relay (SMTP2Go activity, pull only):
    which outgoing email (by the relay's message id), the recipient by a
    keyed hash, what happened and when. Each report is stored once
    (``dedupe``), so reading the same report again changes nothing."""

    scope_person_path = "outgoing__person"

    outgoing = models.ForeignKey(
        OutgoingEmail, null=True, blank=True, on_delete=models.PROTECT, related_name="deliveries"
    )
    provider_message_id = models.CharField(max_length=100, db_index=True)
    address_hash = models.CharField(max_length=64, blank=True)
    kind = models.CharField(max_length=9, choices=DeliveryEventKind.choices)
    status = models.CharField(max_length=12, blank=True)
    occurred_at = models.DateTimeField()
    received_at = models.DateTimeField(default=timezone.now)
    dedupe = models.CharField(max_length=64, unique=True)

    class Meta:
        ordering = ["-occurred_at", "-id"]

    def __str__(self) -> str:
        return f"Email delivery #{self.pk} ({self.kind})"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class EmailProviderState(models.Model):
    """How sending and the last read of delivery reports went (one row;
    operations status for System status, the health check and the set-up
    wizard; no personal data). ``cursor_at`` is where the next activity
    read starts."""

    last_send_at = models.DateTimeField(null=True, blank=True)
    last_send_provider = models.CharField(max_length=10, blank=True)
    last_send_failure_at = models.DateTimeField(null=True, blank=True)
    last_send_failure = models.CharField(max_length=20, blank=True)
    last_pull_attempt_at = models.DateTimeField(null=True, blank=True)
    last_pull_success_at = models.DateTimeField(null=True, blank=True)
    last_pull_failure_at = models.DateTimeField(null=True, blank=True)
    last_pull_failure = models.CharField(max_length=20, blank=True)
    last_pulled = models.PositiveIntegerField(default=0)
    # Where the next read of SMTP2Go's reports starts (0.43.0). Amazon SES's
    # reports come from a queue and need no cursor (0.87.0).
    cursor_at = models.DateTimeField(null=True, blank=True)
    # Amazon SES's account as GetAccount last reported it (System status:
    # sandbox or production, SES's own 24-hour quota). Counts only.
    ses_production = models.BooleanField(null=True, blank=True)
    ses_sending = models.BooleanField(null=True, blank=True)
    ses_daily_quota = models.PositiveIntegerField(null=True, blank=True)
    ses_account_at = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return "Email provider status"

    @classmethod
    def get(cls) -> "EmailProviderState":
        found, _ = cls.objects.get_or_create(pk=1)
        return found

    def delete(self, *args, **kwargs):
        raise PermissionError("The email provider status is kept.")


class EmailUsageNotice(models.Model):
    """The board was told the portal's email use reached ``percent`` (80 or
    100) of a daily or monthly limit (0.87.0, comms/usage.py): once per
    period and threshold, never again for the same one (the unique
    constraint). Counts only, no addresses. Never stops or delays email."""

    class Period(models.TextChoices):
        DAY = "day", "Day"
        MONTH = "month", "Month"

    period = models.CharField(max_length=5, choices=Period.choices)
    period_start = models.DateField()  # the day, or the 1st of the month (community time)
    percent = models.PositiveSmallIntegerField()
    count = models.PositiveIntegerField()
    limit = models.PositiveIntegerField()
    provider = models.CharField(max_length=10, blank=True)
    told_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["period", "period_start", "percent"], name="email_usage_notice_once"
            )
        ]

    def __str__(self) -> str:
        return f"Email use {self.percent}% of the {self.period} limit"


# --- Print and mail service: PostGrid (D155) ---------------------------------


class ProviderMailing(ScopedAppendOnlyModel):
    """A paper mailing sent through the print-and-mail service instead of
    being printed here: once per mailing, append-only. ``live`` is False for
    a test key (nothing is mailed). The estimated cost is the board's price
    rules applied to each piece; ``invoice`` is the vendor invoice entered
    for it, which goes through the normal invoice approval."""

    mailing = models.OneToOneField(Mailing, on_delete=models.PROTECT, related_name="+")
    provider = models.CharField(max_length=20, default="postgrid")
    live = models.BooleanField(default=False)
    certified_receipt = models.BooleanField(default=True)
    double_sided = models.BooleanField(default=False)
    pieces_count = models.PositiveIntegerField(default=0)
    estimated_cents = models.PositiveBigIntegerField(default=0)
    # How many of each price its pieces hold (``comms.mail_prices.parts``).
    priced = models.JSONField(default=dict, blank=True, db_default={})
    category = models.ForeignKey(
        "operations.ExpenseCategory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    invoice = models.ForeignKey(
        "operations.Invoice", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # None: the portal sent it under the board's standing approval (the send's ``standing``).
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    sent_at = models.DateTimeField(default=timezone.now)
    # DocuPost (owner 2026-11-30): ``estimated_cents`` holds DocuPost's exact
    # quote; the actual cost is known only once DocuPost accepts each letter
    # (``ProviderSettlement``). ``charge_on_accept``: a collection notice's
    # cost goes on the owner's account then, because the person who clicked
    # Send did so with the board's rule set.
    charge_on_accept = models.BooleanField(default=False)

    class Meta:
        ordering = ["-sent_at", "-id"]

    def __str__(self) -> str:
        return f"Service mailing #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class MailPrice(AppendOnlyModel):
    """One of the print-and-mail service's prices from a moment on (D-MAIL-PRICES), in
    tenths of a cent: worked out from a bank charge, or set by a person."""

    key = models.CharField(max_length=20)
    tenths = models.PositiveIntegerField()
    charge = models.ForeignKey(
        "operations.VendorCharge",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    person = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(charge__isnull=False, person__isnull=True)
                | models.Q(charge__isnull=True, person__isnull=False),
                name="mail_price_one_basis",
            ),
            models.UniqueConstraint(fields=["charge", "key"], name="mail_price_once_a_charge"),
        ]

    def __str__(self) -> str:
        return f"Mailing price #{self.pk}"


class ProviderPiece(ScopedAppendOnlyModel):
    """One letter of a service mailing as the service holds it: one order
    (a certified notice is two: certified and regular). The idempotency key
    makes a retried send return the first order, never a second letter."""

    REGULAR, CERTIFIED = "regular", "certified"

    provider_mailing = models.ForeignKey(
        ProviderMailing, on_delete=models.PROTECT, related_name="+"
    )
    group = models.PositiveIntegerField()  # index into Mailing.groups
    lot_id = models.PositiveBigIntegerField()
    copy = models.CharField(max_length=10, default=REGULAR)
    mailing_class = models.CharField(max_length=30)
    idempotency_key = models.CharField(max_length=64, unique=True)
    order_id = models.CharField(max_length=90, unique=True)
    pages = models.PositiveSmallIntegerField(default=1)
    cost_cents = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["provider_mailing", "group", "copy"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider_mailing", "group", "copy"], name="provider_piece_once"
            )
        ]

    def __str__(self) -> str:
        return f"Service piece #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class ProviderPieceEvent(ScopedAppendOnlyModel):
    """A status the service reported for a piece (order status, USPS
    Intelligent Mail status, carrier status for certified mail), stored once
    each: reading the same status again adds nothing."""

    STATUS, IMB, CARRIER, CHECKED = "status", "imb", "carrier", "checked"
    # DocuPost: the actual cost in cents and the Sandbox Mode flag of an
    # accepted letter, and the reason a letter failed.
    COST, SANDBOX, ERROR = "cost", "sandbox", "error"

    piece = models.ForeignKey(ProviderPiece, on_delete=models.PROTECT, related_name="+")
    field = models.CharField(max_length=10)
    value = models.CharField(max_length=40)
    tracking_number = models.CharField(max_length=40, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["recorded_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["piece", "field", "value"], name="provider_piece_event_once"
            )
        ]

    def __str__(self) -> str:
        return f"{self.field}: {self.value}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class HeldStatement(ScopedAppendOnlyModel):
    """A paper statement the portal did not send with its batch: the check of
    the finished PDF found something wrong with it (D-ONE-SHEET). ``reason``
    says what, without names or amounts."""

    provider_mailing = models.ForeignKey(
        ProviderMailing, on_delete=models.PROTECT, related_name="+"
    )
    group = models.PositiveIntegerField()
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=200)
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["recorded_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider_mailing", "group"], name="held_statement_once"
            )
        ]

    def __str__(self) -> str:
        return f"Held statement #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class HeldStatementMark(ScopedAppendOnlyModel):
    """Somebody printed a held statement and mailed it, or looked at it and
    decided none goes (``not_needed``): it leaves My items."""

    held = models.OneToOneField(HeldStatement, on_delete=models.PROTECT, related_name="+")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    not_needed = models.BooleanField(default=False)
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["recorded_at", "id"]

    def __str__(self) -> str:
        done = "not needed" if self.not_needed else "mailed by hand"
        return f"Held statement #{self.held_id} {done}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class ServiceSend(ScopedAppendOnlyModel):
    """Send pressed on a mailing (owner 2026-12-04): the send waits for the
    background worker, which sends the letters one by one and records each as
    a ``ServiceSendStep``. Append-only; once per press. While a send has no
    finishing step it is the mailing's only one (a second press or a reload
    follows it instead of sending twice). ``token`` makes each letter's
    idempotency key, so a resumed send asks the service for the same letters,
    never new ones."""

    mailing = models.ForeignKey(Mailing, on_delete=models.PROTECT, related_name="+")
    provider = models.CharField(max_length=20)
    token = models.CharField(max_length=32, unique=True)
    category = models.ForeignKey(
        "operations.ExpenseCategory",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    receipt = models.BooleanField(default=True)
    double_sided = models.BooleanField(default=False)
    quoted_cents = models.PositiveBigIntegerField(null=True, blank=True)
    # The estimate when Send was pressed: what the send authorizes (D-SEND-AUTHORIZES).
    shown_cents = models.PositiveBigIntegerField(null=True, blank=True)
    letters_total = models.PositiveIntegerField(default=0)
    pieces_total = models.PositiveIntegerField(default=0)
    # Who authorized it: a person, or the board's standing approval (D-STATEMENT-AUTO).
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    standing = models.ForeignKey(
        "operations.StandingApproval",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    requested_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-requested_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(requested_by__isnull=False, standing__isnull=True)
                | models.Q(requested_by__isnull=True, standing__isnull=False),
                name="service_send_authorized_once",
            )
        ]

    def __str__(self) -> str:
        return f"Service send #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class ServiceSendStep(ScopedAppendOnlyModel):
    """What the worker did for a ``ServiceSend``: a letter piece started and
    accepted by the service (its order id and idempotency key, so a resumed
    send skips it), a pause while the service could not be reached, and one
    finishing step (finished or failed, with the result or the reason; a
    failed one lists what the service may still mail, and "checked" says
    someone then looked at the service's dashboard)."""

    STARTED, ACCEPTED, PAUSED, FINISHED, FAILED, CHECKED = (
        "started",
        "accepted",
        "paused",
        "finished",
        "failed",
        "checked",
    )
    ENDS = (FINISHED, FAILED)

    send = models.ForeignKey(ServiceSend, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10)
    group = models.PositiveIntegerField(null=True, blank=True)
    copy = models.CharField(max_length=10, blank=True)
    idempotency_key = models.CharField(max_length=64, blank=True)
    order_id = models.CharField(max_length=90, blank=True)
    pages = models.PositiveSmallIntegerField(default=0)
    cost_cents = models.PositiveIntegerField(default=0)
    message = models.TextField(blank=True)
    result = models.JSONField(default=dict, blank=True)
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["recorded_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["send", "kind", "group", "copy"],
                condition=models.Q(kind__in=["started", "accepted"]),
                name="service_send_piece_once",
            ),
            models.UniqueConstraint(
                fields=["send"],
                condition=models.Q(kind__in=["finished", "failed"]),
                name="service_send_ends_once",
            ),
        ]

    def __str__(self) -> str:
        return f"Service send step #{self.pk} ({self.kind})"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class StatementRun(ScopedAppendOnlyModel):
    """What the portal did with one period's paper statements under the board's
    standing approval (D-STATEMENT-AUTO): sent the batch, or stopped for a person.
    Once a period, so it never tries twice."""

    QUEUED, STOPPED = "queued", "stopped"

    period = models.CharField(max_length=12, unique=True)
    standing = models.ForeignKey(
        "operations.StandingApproval", on_delete=models.PROTECT, related_name="+"
    )
    mailing = models.OneToOneField(Mailing, on_delete=models.PROTECT, related_name="+")
    outcome = models.CharField(max_length=8)
    reason = models.CharField(max_length=300, blank=True)  # no names, no homes
    letters = models.PositiveIntegerField(default=0)
    held = models.PositiveIntegerField(default=0)
    estimated_cents = models.PositiveBigIntegerField(default=0)
    send = models.OneToOneField(
        ServiceSend, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at", "-id"]

    def __str__(self) -> str:
        return f"Paper statements {self.period}: {self.outcome}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class ProviderSettlement(ScopedAppendOnlyModel):
    """When every letter of a DocuPost mailing is accepted, failed or
    cancelled (owner 2026-11-30): what was really mailed and what it cost, from
    DocuPost's own figures. Once per mailing, append-only. ``invoice`` is
    DocuPost's invoice for the actual cost of the letters mailed outside
    Sandbox Mode, entered for the normal approval; ``charge_problem`` says why
    a collection notice's cost could not go on the owner's account."""

    provider_mailing = models.OneToOneField(
        ProviderMailing, on_delete=models.PROTECT, related_name="+"
    )
    live_pieces = models.PositiveIntegerField(default=0)
    sandbox_pieces = models.PositiveIntegerField(default=0)
    failed_pieces = models.PositiveIntegerField(default=0)
    actual_cents = models.PositiveBigIntegerField(default=0)
    invoice = models.ForeignKey(
        "operations.Invoice", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    charged_cents = models.PositiveIntegerField(default=0)
    charge_problem = models.CharField(max_length=300, blank=True)
    settled_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-settled_at", "-id"]

    def __str__(self) -> str:
        return f"Service settlement #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class CaseLetterCopy(ScopedAppendOnlyModel):
    """Which paper mailing carries which collection-case letter (the copy
    "Prepare the letter" makes), so its mailing cost can follow the case."""

    letter = models.ForeignKey(
        "ledger.CollectionLetter", on_delete=models.PROTECT, related_name="+"
    )
    mailing = models.OneToOneField(Mailing, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"Case letter copy #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class PrintMailState(models.Model):
    """How the last status read went (one row; no personal data), for
    System status and the health check."""

    last_poll_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    last_failure = models.CharField(max_length=20, blank=True)
    last_checked = models.PositiveIntegerField(default=0)
    # DocuPost's prepaid balance as last read (cents; None = not read or not
    # reported), for System status, Paper mail and the low-balance reminder.
    docupost_balance_cents = models.BigIntegerField(null=True, blank=True)
    docupost_balance_at = models.DateTimeField(null=True, blank=True)
    # The newest accepted DocuPost letter was sent in Sandbox Mode.
    docupost_sandbox = models.BooleanField(null=True, blank=True)

    def __str__(self) -> str:
        return "Print and mail status"

    @classmethod
    def get(cls) -> "PrintMailState":
        found, _ = cls.objects.get_or_create(pk=1)
        return found

    def delete(self, *args, **kwargs):
        raise PermissionError("The print and mail status is kept.")


class PostGridTrueUp(ScopedAppendOnlyModel):
    """PostGrid's monthly bill against the portal's estimates (owner
    2026-11-30): PostGrid's orders carry no price, so each mailing's invoice is
    an estimate from the price rules; once a month the board or the manager
    enters PostGrid's bill total and the difference is entered as one more
    PostGrid invoice (when the bill is higher) for the normal approval, or an
    adjusting journal entry is prepared for it (when the bill is lower),
    waiting for a second board member.
    PostGrid may send several bills a month (D-POSTGRID-BILLS): each has its
    own number and dates, and ``PostGridBillPiece`` says which mailings it
    covers, each mailing on one bill in force at most.
    Append-only: a mistake is put right by a new row that ``reverses`` it (its
    amounts negated), after which the bill may be entered again. Owners'
    collection charges are never re-adjusted (they paid the estimate shown
    when the notice was sent)."""

    month = models.DateField()  # the first day of the month the bill ends in
    # The bill's own dates and number. No dates: a whole month, entered before
    # 0.184.0, covering what was mailed in it until it was entered.
    starts_on = models.DateField(null=True, blank=True)
    ends_on = models.DateField(null=True, blank=True)
    bill_number = models.CharField(max_length=40, blank=True)
    bill_cents = models.BigIntegerField()
    estimated_cents = models.BigIntegerField()
    difference_cents = models.BigIntegerField()  # bill - estimated
    invoice = models.ForeignKey(
        "operations.Invoice", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversed_by"
    )
    # A lower bill (owner 2026-11-30): the adjusting journal entry prepared
    # for the difference, waiting for a second board member; or why none was.
    journal_entry = models.ForeignKey(
        "ledger.JournalEntry", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    journal_problem = models.CharField(max_length=300, blank=True)
    reason = models.CharField(max_length=300, blank=True)
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    entered_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-month", "-entered_at", "-id"]

    def __str__(self) -> str:
        return f"PostGrid bill {self.month:%B %Y}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class PostGridBillPiece(ScopedAppendOnlyModel):
    """A live mailing or board letter a PostGrid bill covers, at the estimate
    its invoice was entered at. A corrected bill's pieces are free again."""

    bill = models.ForeignKey(PostGridTrueUp, on_delete=models.PROTECT, related_name="pieces")
    mailing = models.ForeignKey(
        ProviderMailing, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    letter_event = models.ForeignKey(
        "documents.BoardLetterEvent",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    estimated_cents = models.BigIntegerField()

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(mailing__isnull=False, letter_event__isnull=True)
                | models.Q(mailing__isnull=True, letter_event__isnull=False),
                name="postgrid_bill_piece_one_source",
            )
        ]

    def __str__(self) -> str:
        return f"Piece #{self.pk} of PostGrid bill #{self.bill_id}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class Tester(ScopedModel):
    """A tester on a test system (D163, owner 2026-12-01): the only
    addresses the portal's email, push and texts may reach there
    (``comms/testmail.py``). Kept by a sysadmin on Server tasks -> Testers;
    never used, nor shown, in production. A list setting, not a record:
    removing a tester deletes the row (audited by count)."""

    scope_person_path = "person"
    objects = ScopedQuerySet.as_manager()

    email = models.EmailField(max_length=254, unique=True)
    label = models.CharField(max_length=80, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    added_at = models.DateTimeField(default=timezone.now)
    # Added by the board from People (Add as tester): the Testers page
    # (sysadmin) shows such a row without its address and number (EXP-002,
    # 0.63.0 review); the person it was added for.
    from_people = models.BooleanField(default=False)
    person = models.ForeignKey(
        "community.Person", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    __test__ = False  # not a pytest test class, whatever its name

    class Meta:
        ordering = ["email"]

    def __str__(self) -> str:  # never the address
        return f"tester #{self.pk}"


class TestPhone(models.Model):
    """The catch-all test phone of a test system (owner 2026-12-08, b085):
    texts and sign-in codes nobody on the Testers list should get go here.
    Set by a sysadmin on Server tasks -> Testers; the server's
    ``TEST_SMS_NUMBER`` stays the fallback. One row per environment
    (``core.environment.current()``), read only for this server's own, so a
    database copied from another environment never brings its number along;
    the test box carries its row through "Refresh the test copy"
    (``core.testcopy_credentials``). Never read on the live portal
    (``comms/testphone.py``). A setting, not a record."""

    environment = models.CharField(max_length=20, unique=True)
    number = models.CharField(max_length=20)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    set_at = models.DateTimeField(default=timezone.now)

    __test__ = False  # not a pytest test class, whatever its name

    def __str__(self) -> str:  # never the number
        return f"test phone ({self.environment})"


# --- Association inbox (0.70.0, docs/claude/inbox.md) ------------------------------------
#
# The portal reads the association's one IMAP mailbox (comms/inbox_reader.py):
# replies land on their thread after the three-part match (comms/inbox.py),
# everything else waits in the Inbox for the board and the manager. Every
# inbound email and every Inbox action is append-only; the current state of
# an email is its newest ``InboxAction`` (or its ``state`` at import when it
# has none). The full original message lives in the private file store
# (``original``): a purge deletes the file and never touches a record.


class InboxState(models.TextChoices):
    ON_THREAD = "on_thread", "Added to its thread"
    INBOX = "inbox", "Waiting in the Inbox"
    FILED = "filed", "Filed"
    JUNK_DELETED = "junk_deleted", "Deleted (junk)"


class InboxAuth(models.TextChoices):
    CHECKED = "checked", "Email checked"
    NOT_CHECKED = "not_checked", "Email not checked"


class InboxTopicKind(models.TextChoices):
    """What a topic address is tagged as (a tag, never a decision)."""

    ARC = "arc", "Home change request (ARC)"
    FINANCE = "finance", "Account or payment question"
    RECORDS = "records", "Records request"
    GENERAL = "general", "General"
    # D-EMAIL-DOC: where vendors, and the board forwarding them, send bills.
    # Never in the list of addresses owners are given.
    BILLS = "bills", "Vendor bills"


class InboxHold(models.TextChoices):
    """Why an email waits in the Inbox instead of landing on a thread."""

    NONE = "", "Not held"
    NO_MATCH = "no_match", "No reply code or message ID matched a thread"
    UNKNOWN_SENDER = "unknown_sender", "The sender is not an address known for that person"
    NOT_CHECKED = "not_checked", "The mail server could not confirm the sender"
    CANNOT_POST = "cannot_post", "The sender cannot post on that thread"
    VOTE_REPLY = "vote_reply", "Replies cannot vote or answer"
    RATE_LIMIT = "rate_limit", "More than 20 emails in an hour from this sender"
    TOPIC = "topic", "New email to a topic address"
    OTHER = "other", "Other email"
    # D185 (0.86.0): a staff member's emailed reply that did not pass every
    # check waits for that staff member to confirm it in the portal.
    STAFF_CONFIRM = "staff_confirm", "A staff member's emailed reply waits for them to confirm"


class InboxNoise(models.TextChoices):
    NONE = "", "Ordinary email"
    AUTO_REPLY = "auto_reply", "Automatic reply or out-of-office"
    BOUNCE = "bounce", "Bounce (delivery failure)"


def _inbox_scope(queryset, roles, path: str = ""):
    """Inbox rows for someone without ``lot.view_all`` (board, manager and
    auditor see every row): an ARC reviewer sees the ARC topic's email only;
    everyone else, owners included, nothing (docs/claude/inbox.md)."""
    from core import policy

    if roles.has(policy.ARC_REVIEWER):
        # The ARC topic's tab only: never "Other email" (unknown senders),
        # unless the board or the manager moved it to an ARC topic address
        # (D186, owner 2026-12-08): then exactly as if it had arrived there.
        from django.db.models import Exists, OuterRef, Q

        kind_key = f"{path}topic_kind" if path else "topic_kind"
        hold_key = f"{path}hold" if path else "hold"
        moved_to_arc = InboxAction.objects.unscoped("inbox scope: moved to ARC").filter(
            email_id=OuterRef(f"{path}pk" if path else "pk"),
            kind=InboxActionKind.MOVE_TOPIC,
            topic__kind=InboxTopicKind.ARC,
        )
        # The same as the board side (release review C1): a held staff reply
        # waiting for its staff member, and email that became an internal
        # note the reviewer may not read, stay hidden.
        return queryset.filter(
            (Q(**{kind_key: InboxTopicKind.ARC}) & ~Q(**{hold_key: InboxHold.OTHER}))
            | Exists(moved_to_arc)
        ).exclude(_staff_hidden(roles, _login_of(roles), path))
    return queryset.none()


def _login_of(roles):
    """The login these roles belong to: whose own private matters are closed (#616)."""
    from django.contrib.auth import get_user_model

    from core import request_cache

    if roles.user_id is None:
        return None
    return request_cache.remember(
        f"inbox-login:{roles.user_id}",
        lambda: get_user_model().objects.filter(pk=roles.user_id).first(),
    )


class InboxTopicAddress(models.Model):
    """One topic address the board publishes (``arc@``, ``finance@``...): the
    local part of an address at the reply address's domain, the kind of item
    it is tagged as, and who sees its tab. A list setting kept in Community
    settings; switching one off keeps the row (mail to it is then "Other
    email"). Mail to a topic address only decides where it waits."""

    local_part = models.CharField(max_length=64, unique=True)  # lower case, no "+"
    kind = models.CharField(max_length=10, choices=InboxTopicKind.choices)
    label = models.CharField(max_length=80, blank=True)
    # ARC topic: ARC reviewers see this tab too (owner, Dec 3).
    arc_reviewers_see = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    # Health: the last time the connection test's message to it arrived.
    last_seen_at = models.DateTimeField(null=True, blank=True)
    # D-EMAIL-DOC: mail that arrives after this is read by the AI service, so
    # its form opens filled in (comms.inbox_documents). Empty: never by itself.
    read_since = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["local_part"]

    def __str__(self) -> str:
        return f"{self.local_part}@ ({self.kind})"

    def delete(self, *args, **kwargs):
        raise PermissionError("A topic address is switched off, never removed.")


class InboxReplyCode(ScopedAppendOnlyModel):
    """The code in a reply address (``board+<code>@``): random, 12 characters,
    issued once per person per thread and valid for that person only. Means
    nothing without this table. Append-only."""

    code = models.CharField(max_length=12, unique=True)
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    subject_kind = models.CharField(max_length=24)
    subject_id = models.PositiveBigIntegerField()
    issued_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-issued_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["person", "subject_kind", "subject_id"], name="inbox_reply_code_once"
            )
        ]

    def __str__(self) -> str:  # never the code
        return f"reply code #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()  # board and manager pages only (comms.inbox)


class InboxBlockedSender(models.Model):
    """An address or a whole domain whose mail is never imported (it stays in
    the mailbox). A list setting: unblocking sets ``unblocked_at``; the row
    is kept. Blocking and unblocking are audited with a keyed hash only."""

    # "someone@spam.example" or "@spam.example" (a whole domain), lower case.
    value = models.CharField(max_length=254)
    value_hash = models.CharField(max_length=64, db_index=True)
    is_domain = models.BooleanField(default=False)
    blocked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    blocked_at = models.DateTimeField(default=timezone.now)
    unblocked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    unblocked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-blocked_at", "-id"]

    def __str__(self) -> str:  # never the address
        return f"blocked sender #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("A block is lifted (unblocked), never removed.")


def _inbox_original_key(instance, filename):
    import uuid

    return f"inbox/originals/{uuid.uuid4().hex}"


def _inbox_attachment_key(instance, filename):
    import uuid

    return f"inbox/attachments/{uuid.uuid4().hex}"


class InboundEmail(ScopedAppendOnlyModel):
    """One email read from the association inbox (append-only). The sender's
    address is kept here to show it to the board; logs and audit only ever
    carry ``sender_hash`` (the keyed hash of comms.bounces.address_hash).
    ``state`` is the state at import; the current state is the newest
    ``InboxAction`` that sets one (``comms.inbox.current_state``)."""

    # Deduplication: the keyed hash of the Message-ID (or of the raw bytes when
    # there is none); the same email read twice is kept once.
    dedupe = models.CharField(max_length=64, unique=True)
    message_id = models.CharField(max_length=255, blank=True, db_index=True)
    in_reply_to = models.TextField(blank=True)  # In-Reply-To and References, trimmed
    sender_address = models.CharField(max_length=254, blank=True)
    sender_name = models.CharField(max_length=200, blank=True)
    sender_hash = models.CharField(max_length=64, db_index=True)
    to_address = models.CharField(max_length=254, blank=True)  # the address it matched
    topic = models.ForeignKey(
        InboxTopicAddress, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    topic_kind = models.CharField(max_length=10, choices=InboxTopicKind.choices, blank=True)
    subject = models.CharField(max_length=300, blank=True)
    text = models.TextField(blank=True)  # plain text, quotes and signature trimmed
    attachments_only = models.BooleanField(default=False)
    encrypted = models.BooleanField(default=False)  # S/MIME or PGP: not opened
    received_at = models.DateTimeField()  # the mail server's time (or import time)
    imported_at = models.DateTimeField(default=timezone.now)
    auth = models.CharField(max_length=12, choices=InboxAuth.choices)
    # What the receiving server said, e.g. "spf=pass dkim=pass dmarc=pass".
    auth_detail = models.CharField(max_length=120, blank=True)
    state = models.CharField(max_length=14, choices=InboxState.choices)
    hold = models.CharField(max_length=16, choices=InboxHold.choices, blank=True)
    noise = models.CharField(max_length=12, choices=InboxNoise.choices, blank=True)
    # How it matched a thread, if it did: the reply code or the outgoing email.
    reply_code = models.ForeignKey(
        InboxReplyCode, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    outgoing = models.ForeignKey(
        "comms.OutgoingEmail", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # 0.73.0 (D-MULTI-REPLY): the outside address's own reply code it came to.
    outside_code = models.ForeignKey(
        "comms.ThreadOutsideCode",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    subject_kind = models.CharField(max_length=24, blank=True)  # the thread pointed to
    subject_id = models.PositiveBigIntegerField(null=True, blank=True)
    thread_message = models.ForeignKey(
        ThreadMessage, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    after_closed = models.BooleanField(default=False)  # "Reply after the item closed"
    # The full original (RFC 822 bytes) in the private file store; emptied
    # only by deleting the file (purge, retention, junk delete), never the row.
    original = models.FileField(upload_to=_inbox_original_key, max_length=200, blank=True)
    original_size = models.PositiveIntegerField(default=0)
    # The mailbox's UID validity and UID when it was read (to move it later).
    mailbox_uid = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["-received_at", "-id"]
        indexes = [
            models.Index(fields=["state", "received_at"]),
            models.Index(fields=["subject_kind", "subject_id"]),
            models.Index(fields=["sender_hash", "imported_at"]),
        ]

    @property
    def auth_reason(self) -> str:
        """Why it was not checked, in plain words (from ``auth_detail``)."""
        from comms.inbox_parse import auth_reason

        return auth_reason(self.auth_detail)

    def __str__(self) -> str:  # never the address or subject
        return f"inbound email #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return _inbox_scope(queryset, roles, "")

    @classmethod
    def scope_for_staff(cls, queryset, roles, user=None):
        return _inbox_staff_scope(queryset, roles, user)


def _inbox_staff_scope(queryset, roles, user):
    """The board side (``lot.view_all``: board, manager, auditor) of the Inbox,
    narrowed for one viewer (0.86.0 security review, M1):

    * a staff member's emailed reply held for them to confirm (D185) is
      theirs alone while it waits: nobody else (the auditor included) sees
      it, its text or its files until they confirm it or say "Not from me",
      or it is released (three days, or they can no longer post there:
      ``inbox_staff_reply.still_waiting_ids``, release review B3);
    * an email whose words became an internal note on a thread is hidden
      from anyone who may not read that thread's internal notes (the
      auditor never sees internal notes, nobody those of their own matter)."""
    return queryset.exclude(_staff_hidden(roles, user, ""))


def _staff_hidden(roles, user, path: str = ""):
    """What a viewer never sees of the Inbox (see ``_inbox_staff_scope``), as a
    filter on rows reached through ``path`` (e.g. ``"email__"``); used for the
    board side and for ARC reviewers alike (release review C1)."""
    from django.db.models import Exists, OuterRef, Q

    from comms import threads
    from comms.inbox_staff_reply import still_waiting_ids
    from core import policy

    person_id = roles.person_id
    mine = (
        Q(**{f"{path}reply_code__person_id": person_id})
        | Q(**{f"{path}reply_code__isnull": True, f"{path}outgoing__person_id": person_id})
        if person_id
        else Q(pk__in=[])
    )
    hidden = (
        Q(**{f"{path}hold": InboxHold.STAFF_CONFIRM, f"{path}pk__in": still_waiting_ids()}) & ~mine
    )
    for kind, (read_internal, _post) in threads.STAFF.items():
        if user is not None:
            if policy.can(user, read_internal):
                continue
        elif policy.PERMISSIONS[read_internal] & roles.groups:
            continue
        noted = ThreadMessage.objects.filter(
            inbound_email_id=OuterRef(f"{path}pk"), internal=True, subject_kind=kind
        )
        hidden |= Exists(noted)
    # A note on a thread about the reader's own matter, such as a neighbor's email about their
    # home: the thread keeps it from them, so the Inbox does too (#703).
    own = own_noted_emails(user) if user is not None else ()
    if own:
        hidden |= Q(**{f"{path}pk__in": own})
    # A signed amendment ballot matched by its reference or QR code
    # (2026-12-18, D-AMEND-PAPER): only the ballot's independent teller reads
    # it, on the ballot, so nobody sees it in the Inbox, its text or its files;
    # one the teller found is not a ballot goes back to the Inbox like any email.
    from governance.models_amendment_paper import AmendmentPaperCheck, AmendmentPaperScan

    returned = AmendmentPaperCheck.objects.filter(scan_id=OuterRef("pk"), outcome="returned")
    ballot = (
        AmendmentPaperScan.objects.unscoped("inbox: paper ballots hidden")
        .filter(email_id=OuterRef(f"{path}pk"))
        .exclude(Exists(returned))
    )
    hidden |= Exists(ballot)
    # D-EMAIL-DOC with #606: a file of the email was filed in the library, where it is
    # now a paper of a private agenda item about this member's own matter. The library
    # closes it to them, so the email it came in is closed too, words and files, and
    # any email with the same file, whatever form it was filed with. The auditor reads
    # no paper of an executive session, so no email with one either.
    papers = own_paper_email(user, OuterRef(f"{path}pk")) if user is not None else None
    return hidden if papers is None else hidden | papers


def own_noted_emails(user) -> tuple[int, ...]:
    """The emails that became an internal note on a request, ARC request or violation that is
    ``user``'s own matter, by the test the thread itself uses (``threads.access``)."""
    from core import request_cache

    return request_cache.remember(f"inbox-own-notes:{user.pk}", lambda: _find_own_noted(user))


def _find_own_noted(user) -> tuple[int, ...]:
    from comms import threads
    from core.scoping import system_access

    with system_access("inbox: notes that came by email about the reader's own matter"):
        emails: dict[tuple[str, int], list[int]] = {}
        for kind, subject, email in ThreadMessage.objects.filter(
            inbound_email__isnull=False, internal=True, subject_kind__in=threads.OWN_MATTER_KINDS
        ).values_list("subject_kind", "subject_id", "inbound_email_id"):
            emails.setdefault((kind, subject), []).append(email)
        own: list[int] = []
        for kind in {kind for kind, _pk in emails}:
            ids = [pk for found, pk in emails if found == kind]
            for obj in threads._model(kind).objects.filter(pk__in=ids):
                if threads._recused(kind, obj, user):
                    own += emails[kind, obj.pk]
    return tuple(own)


def closed_paper_ids(user) -> set[int]:
    """The papers the library keeps from ``user``: of a private agenda item about their
    own matter, or of any executive session when they read none."""
    from core import policy
    from documents.models import executive_session_document_ids, own_item_document_ids

    closed = set(own_item_document_ids(user))
    if not policy.can(user, "meeting.view_executive"):
        closed |= set(executive_session_document_ids())
    return closed


def own_paper_email(user, email_id):
    """A filter: the email ``email_id`` (a reference, or a number) brought one of those
    papers, as a file or as its own words filed as a contract. None when there is none."""
    from django.db.models import Exists, Q

    from documents.models import Attachment, DocumentVersion
    from operations.models import Contract

    own = closed_paper_ids(user)
    if not own:
        return None
    why = "inbox: papers of one's own private matter"
    shas = DocumentVersion.objects.filter(document_id__in=own).values("sha256")
    contracts = [
        int(pk)
        for pk in Attachment.objects.filter(
            owner_type=Contract._meta.label_lower, sha256__in=shas
        ).values_list("owner_id", flat=True)
    ]
    filed = InboxAction.objects.unscoped(why).filter(
        Q(subject_kind="document", subject_id__in=own)
        | Q(subject_kind="contract", subject_id__in=contracts),
        email_id=email_id,
    )
    same = InboundAttachment.objects.unscoped(why).filter(
        email_id=email_id,
        sha256__in=shas,
    )
    return Exists(filed) | Exists(same)


class InboundEmailPerson(ScopedAppendOnlyModel):
    """A person the email's sender address matched (the email on their login
    or contact record). Co-owners who share an address both match; the board
    picks one. ``linked_by`` is set when a person was linked by hand."""

    email = models.ForeignKey(InboundEmail, on_delete=models.PROTECT, related_name="people")
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    linked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    linked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["linked_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["email", "person"], name="inbound_email_person_once")
        ]

    def __str__(self) -> str:
        return f"inbound email person #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return _inbox_scope(queryset, roles, "email__")


class InboundAttachment(ScopedAppendOnlyModel):
    """A file that came with an inbound email: type and size checked, scanned
    by ClamAV before anyone can open it, stored privately. A file that fails
    the scan (or is not an allowed type) is held in quarantine and never
    served ("Blocked: failed the safety scan"). A later scan is a new
    ``InboundAttachmentScan``; the newest result wins."""

    email = models.ForeignKey(InboundEmail, on_delete=models.PROTECT, related_name="attachments")
    file = models.FileField(upload_to=_inbox_attachment_key, max_length=200, blank=True)
    original_filename = models.CharField(max_length=200)
    content_type = models.CharField(max_length=100)
    size = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    scan_result = models.CharField(max_length=16)  # documents.models.ScanResult
    scan_detail = models.CharField(max_length=20, blank=True)
    # Held, never served: infected, a type not allowed, or over the size limit.
    quarantined = models.BooleanField(default=False)
    quarantine_reason = models.CharField(max_length=20, blank=True)  # UploadRejected.reason
    stored_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["stored_at", "id"]

    def __str__(self) -> str:
        return f"inbound attachment #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return _inbox_scope(queryset, roles, "email__")


class InboundAttachmentScan(ScopedAppendOnlyModel):
    """A later scan of an inbound attachment (the scanner was down at import)."""

    attachment = models.ForeignKey(
        InboundAttachment, on_delete=models.PROTECT, related_name="scans"
    )
    result = models.CharField(max_length=16)
    scanner = models.CharField(max_length=50)
    detail = models.CharField(max_length=20, blank=True)
    scanned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-scanned_at", "-id"]

    def __str__(self) -> str:
        return f"inbound attachment scan #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return _inbox_scope(queryset, roles, "attachment__email__")


class InboxPhishingCheck(ScopedAppendOnlyModel):
    """The phishing check of one inbound email (0.77.0, comms.inbox_phishing):
    a warning only, kept as it was when the email arrived. ``codes``: the
    reason codes (comma-separated); ``reasons``: the plain words shown, one a
    line; ``links_read``: whether the email's HTML links were checked (false
    for an email read before 0.77.0 whose original was no longer kept)."""

    email = models.OneToOneField(
        InboundEmail, on_delete=models.PROTECT, related_name="phishing_check"
    )
    codes = models.CharField(max_length=200, blank=True)
    reasons = models.TextField(blank=True)
    links_read = models.BooleanField(default=True)
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-checked_at", "-id"]

    def __str__(self) -> str:
        return f"inbox phishing check #{self.pk}"

    @property
    def reason_list(self) -> list[str]:
        return [line for line in (self.reasons or "").split("\n") if line.strip()]

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return _inbox_scope(queryset, roles, "email__")


class InboundReading(ScopedAppendOnlyModel):
    """What the AI service read in one file of an email, or in its text when
    ``attachment`` is empty (D-EMAIL-DOC, comms.inbox_documents): the kind of
    document and a few checked values, only ever a suggestion. The newest row
    counts. ``note``: why nothing was read, in the portal's own words."""

    email = models.ForeignKey(InboundEmail, on_delete=models.PROTECT, related_name="readings")
    attachment = models.ForeignKey(
        InboundAttachment, null=True, blank=True, on_delete=models.PROTECT, related_name="readings"
    )
    kind = models.CharField(max_length=24, blank=True)  # core.ai.SORT_KINDS; "" when unsure
    details = models.JSONField(default=dict, blank=True)  # documents.add_document.clean
    note = models.CharField(max_length=300, blank=True)
    model_name = models.CharField(max_length=64, blank=True)
    # Who pressed "Read it"; empty when the address is read by itself.
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["email", "at"], name="inbound_reading_email")]

    def __str__(self) -> str:
        return f"inbound reading #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return _inbox_scope(queryset, roles, "email__")


class InboxActionKind(models.TextChoices):
    ADD_TO_ITEM = "add_to_item", "Added to an item"
    CONFIRM_ADD = "confirm_add", "Confirmed and added to the thread"
    NEW_ITEM = "new_item", "Made into a new item"
    LINK_PERSON = "link_person", "Linked to a person"
    SAVE_ADDRESS_PROPOSE = "save_address_propose", "Proposed saving the address"
    SAVE_ADDRESS_APPROVE = "save_address_approve", "Approved saving the address"
    SAVE_ADDRESS_REFUSE = "save_address_refuse", "Refused saving the address"
    SAVE_ADDRESS = "save_address", "Saved the address (fresh check)"
    FILE = "file", "Filed"
    BLOCK = "block", "Blocked the sender"
    UNBLOCK = "unblock", "Unblocked a sender"
    DELETE_JUNK = "delete_junk", "Deleted as junk"
    PURGE_ORIGINALS = "purge_originals", "Purged stored originals"
    PURGE_PROPOSE = "purge_propose", "Proposed a purge of stored originals"
    RETENTION = "retention", "Originals past the keeping period removed"
    # 0.71.0: a paper ARC form matched by its reference, waiting on the request.
    ARC_PAPER = "arc_paper", "Filed on an ARC request as a paper form"
    ARC_PAPER_RETURNED = "arc_paper_returned", "Paper form returned to the Inbox"
    # 2026-12-18: a signed amendment ballot matched by its reference, waiting
    # for the ballot's independent teller (the email leaves the Inbox).
    AMENDMENT_PAPER = "amendment_paper", "Filed on an amendment ballot for the teller"
    AMENDMENT_PAPER_RETURNED = "amendment_paper_returned", "Not a ballot: back to the Inbox"
    # 0.73.0: filed under an item without a thread (an event, a meeting, a
    # vendor...): the item's "Related emails" list, board side only.
    FILE_UNDER = "file_under", "Filed under an item"
    # 0.73.0: the tags changed on a sorted email (the new set on this action).
    RETAG = "retag", "Tags changed"
    # 0.74.0 (owner 2026-12-04): who is handling an email ("Jane is handling
    # this"), snoozes and follow-up reminders. None changes the state.
    CLAIM = "claim", "Handling it"
    TAKE_OVER = "take_over", "Took over handling it"
    RELEASE = "release", "Stopped handling it"
    SNOOZE = "snooze", "Snoozed"
    SNOOZE_END = "snooze_end", "Back from snooze"
    FOLLOW_UP = "follow_up", "Follow-up reminder set"
    FOLLOW_UP_DONE = "follow_up_done", "Follow-up done"
    # 0.86.0 (D185): a staff member's held emailed reply, confirmed in the
    # portal by that staff member (posted), or "Not from me" (left in the
    # Inbox for others to sort; never posted in their name).
    STAFF_REPLY = "staff_reply", "Confirmed by its staff member and posted"
    STAFF_NOT_MINE = "staff_not_mine", "Not sent by the staff member it was for"
    # 0.86.0 (D186): Other email moved to the topic address in its To or Cc.
    MOVE_TOPIC = "move_topic", "Moved to a topic address"


class InboxAction(ScopedAppendOnlyModel):
    """Who did what in the Inbox, and when (append-only). An action on one
    email names it; a purge or retention run names none and carries the
    count and the date range. ``state`` is the email's state after the
    action, when the action changes it."""

    email = models.ForeignKey(
        InboundEmail, null=True, blank=True, on_delete=models.PROTECT, related_name="actions"
    )
    kind = models.CharField(max_length=24, choices=InboxActionKind.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    state = models.CharField(max_length=14, choices=InboxState.choices, blank=True)
    # The item it went to (add to an item, new item) or the person linked.
    subject_kind = models.CharField(max_length=24, blank=True)
    subject_id = models.PositiveBigIntegerField(null=True, blank=True)
    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    thread_message = models.ForeignKey(
        ThreadMessage, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # 0.86.0 (D186): the topic address an Other email was moved to.
    topic = models.ForeignKey(
        "comms.InboxTopicAddress",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # The action this one answers (a save-address or purge approval).
    answers = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    count = models.PositiveIntegerField(default=0)
    range_from = models.DateTimeField(null=True, blank=True)
    range_to = models.DateTimeField(null=True, blank=True)
    months = models.PositiveSmallIntegerField(null=True, blank=True)
    # 0.74.0: the date a snooze or follow-up reminder is for, and the short
    # note a take-over (or a reminder) carries. Staff words, board side only.
    until = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["email", "at"])]

    def __str__(self) -> str:
        return f"inbox action #{self.pk} ({self.kind})"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return _inbox_scope(queryset, roles, "email__")


class InboxPollState(models.Model):
    """How the last reading of the association inbox went (one row; status
    for the health check and Keys and connections, no personal data)."""

    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_failure_at = models.DateTimeField(null=True, blank=True)
    last_failure = models.CharField(max_length=20, blank=True)  # as BouncePollState
    last_read = models.PositiveIntegerField(default=0)
    last_imported = models.PositiveIntegerField(default=0)
    last_skipped = models.PositiveIntegerField(default=0)
    # The connection test: when its messages were sent, the code it used, and
    # the topic addresses whose test message has not come back.
    test_sent_at = models.DateTimeField(null=True, blank=True)
    test_token = models.CharField(max_length=40, blank=True)
    test_arrived_at = models.DateTimeField(null=True, blank=True)
    test_missing = models.TextField(blank=True)  # space-separated local parts
    # Whether the test email came back checked by the mail provider (0.71.0):
    # "checked" / "not_checked" ("" until one arrives) and the provider's words
    # or the reason code (``inbox_parse.auth_reason``); no personal data.
    test_auth = models.CharField(max_length=14, blank=True)
    test_auth_detail = models.CharField(max_length=120, blank=True)
    last_board_alert_at = models.DateTimeField(null=True, blank=True)
    # How far the reader got in the folder (UIDs), so mail it leaves in the
    # mailbox (not addressed to the portal, blocked) is not read again; and
    # the last junk delete already moved to the mailbox's Trash.
    uid_validity = models.CharField(max_length=20, blank=True)
    last_uid = models.PositiveBigIntegerField(default=0)
    trash_through = models.PositiveBigIntegerField(default=0)

    def __str__(self) -> str:
        return "Association inbox status"

    @classmethod
    def get(cls) -> "InboxPollState":
        found, _ = cls.objects.get_or_create(pk=1)
        return found

    def delete(self, *args, **kwargs):
        raise PermissionError("The inbox status is kept.")


class InboxTag(models.Model):
    """A category the board files Inbox email under (0.73.0, owner
    2026-12-04): "Maintenance", "Snow removal"... A list setting kept by the
    board (``inbox.configure``) in Community settings or created while filing;
    never deleted, only archived (an archived tag is not offered any more but
    still shows on email filed with it). Names are unique ignoring case."""

    name = models.CharField(max_length=40)
    name_key = models.CharField(max_length=40, unique=True)  # lower case, single spaces
    description = models.CharField(max_length=200, blank=True)
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name_key"]

    def __str__(self) -> str:
        return self.name

    def delete(self, *args, **kwargs):
        raise PermissionError("A tag is archived, never deleted.")


class InboxActionTag(AppendOnlyModel):
    """One tag on one Inbox action (file, file under, add to an item or
    retag). Append-only: changing an email's tags is a new action with the
    new set; an email's current tags are those of its newest tagged action."""

    action = models.ForeignKey(InboxAction, on_delete=models.PROTECT, related_name="tag_links")
    tag = models.ForeignKey(InboxTag, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["action", "tag"], name="inbox_action_tag_once")
        ]

    def __str__(self) -> str:
        return f"inbox action tag #{self.pk}"


# --- Inbox speed (0.74.0, owner 2026-12-04) ---------------------------------------------


class InboxRuleMatch(models.TextChoices):
    SENDER = "sender", "Sender's address is"
    DOMAIN = "domain", "Sender's domain is"
    SUBJECT = "subject", "Subject has the words"


class InboxFilingRule(models.Model):
    """A board filing rule (0.74.0): mail from an address or domain, or with
    words in its subject, has a tag suggested (or ticked in advance) and an
    item suggested. A rule never files anything: a person still presses the
    button. A list setting kept by the board (``inbox.configure``); never
    deleted, switched off (audited by id)."""

    name = models.CharField(max_length=80)
    match = models.CharField(max_length=10, choices=InboxRuleMatch.choices)
    value = models.CharField(max_length=200)  # lower case, single spaces
    tag = models.ForeignKey(
        InboxTag, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # True: the tag is ticked in advance in "File it"; False: only suggested.
    precheck = models.BooleanField(default=True)
    item_kind = models.CharField(max_length=24, blank=True)
    item_id = models.PositiveBigIntegerField(null=True, blank=True)
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-active", "name", "id"]

    def __str__(self) -> str:
        return f"inbox filing rule #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("A filing rule is switched off, never deleted.")


class InboxSavedReply(models.Model):
    """A saved reply (0.74.0): the board's text for a common answer, with
    ``{name}``, ``{home}`` and ``{board}`` filled in when it is put in a
    thread's message box. It is always edited and sent by a person; nothing
    is ever sent from it by itself. Board-kept (``inbox.configure``); never
    deleted, archived."""

    title = models.CharField(max_length=80)
    title_key = models.CharField(max_length=80, unique=True)
    body = models.TextField()
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    changed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-active", "title_key"]

    def __str__(self) -> str:
        return self.title

    def delete(self, *args, **kwargs):
        raise PermissionError("A saved reply is archived, never deleted.")


class InboxDigestChoice(models.Model):
    """A board member's own choice about the daily Inbox email (0.74.0):
    on unless they turned it off for their login. One row per login."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    daily = models.BooleanField(default=True)
    changed_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"inbox digest choice #{self.pk}"


# --- Pre-launch message hold (D173, owner 2026-12-07) -------------------------


class MailHold(models.Model):
    """The pre-launch message hold on the production stage (one row,
    ``comms/mailhold.py``). While ``on``, only logins holding a board seat
    and sysadmins receive email, texts and push; everything else is held and
    never sent, and live paper mail is refused. On for a fresh install and
    on upgrade (migration 0040) until a board member opens mail to the
    community. A setting, not a record: each change is audited by name."""

    on = models.BooleanField(default=True)
    # When it was last switched on (or created): what the banner counts from.
    since = models.DateTimeField(default=timezone.now)
    changed_at = models.DateTimeField(null=True, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    # G1/G2 (go-live plan, owner 2026-12-21): sign-ups open while the hold is
    # on. Account mail (sign-in codes, invitations, "your account was
    # activated", "this wasn't me") and the home invitation letters pass the hold;
    # everything else stays held. Opened by a board member with a second
    # board member's agreement (approval rule ``mail_hold.signups_open``).
    signups_open = models.BooleanField(default=False)
    signups_changed_at = models.DateTimeField(null=True, blank=True)
    signups_changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    def __str__(self) -> str:
        return "Pre-launch message hold"

    @classmethod
    def get(cls) -> "MailHold":
        found, _ = cls.objects.get_or_create(pk=1, defaults={"on": True})
        return found

    def delete(self, *args, **kwargs):
        raise PermissionError("The message hold setting is kept.")


class HeldMessage(models.Model):
    """One message the pre-launch message hold kept back: the channel, the
    kind and the area only. No address, number, name, subject or text
    (``comms/mailhold.py``). Since D178 its content waits, sealed, in a
    ``HeldPayload`` until the board decides (``HeldOutcome``)."""

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        TEXT = "text", "Text"
        PUSH = "push", "Push"
        PAPER = "paper", "Paper mail"
        CODE = "code", "Sign-in code by phone"

    channel = models.CharField(max_length=8, choices=Channel.choices)
    kind = models.CharField(max_length=20, blank=True)
    area = models.CharField(max_length=40, blank=True)
    held_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-held_at", "-id"]

    def __str__(self) -> str:
        return f"Held message #{self.pk}"


class HeldPayload(ScopedModel):
    """What a held message needs to be released later (D178, owner
    2026-12-08: "give options to not send any/all/some items waiting to be
    sent"). One per ``HeldMessage`` (one recipient): the full message sealed
    to the background worker (``body``: web can seal but never open it, the
    worker sends it), and the subject or summary sealed under web's key
    (``summary``) for the board's review page. Both use the portal's own
    sealing for stored sensitive values (``core.credentials``, D-KEYS).

    Sign-in mail and phone sign-in codes are never kept (``kept`` false,
    ``reason`` "signin"): they expire. Cleared (deleted) once the board has
    decided and the message was sent, skipped or discarded; the count row
    and its ``HeldOutcome`` stay (``comms/mailhold_release.py``)."""

    scope_person_path = "person"
    objects = ScopedQuerySet.as_manager()

    held = models.OneToOneField(HeldMessage, on_delete=models.CASCADE, related_name="payload")
    kept = models.BooleanField(default=True)
    # Why it was not kept: "signin" (sign-in mail, a phone code), "keys"
    # (the server's sealing keys were missing), "large" (over MAX_BYTES).
    reason = models.CharField(max_length=12, blank=True)
    person = models.ForeignKey(
        "community.Person", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # The record it is about (core.email.mail_about: "area:pk"), for the
    # review's "changed since" warning; never a name or address.
    source = models.CharField(max_length=40, blank=True)
    summary = models.BinaryField(blank=True, default=b"")
    body = models.BinaryField(blank=True, default=b"")
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"Held payload #{self.pk}"


class HeldRelease(AppendOnlyModel):
    """The board's decision on the messages held while the message hold was on
    (D178): opening mail to the community with none, all or some of them
    sent. Append-only; what became of each message is its ``HeldOutcome``,
    and the sending (a background job) is followed by counting those."""

    class Choice(models.TextChoices):
        NONE = "none", "Send none"
        ALL = "all", "Send all"
        SELECTED = "selected", "Send selected"

    choice = models.CharField(max_length=10, choices=Choice.choices)
    chosen = models.PositiveIntegerField(default=0)  # to send (re-checked first)
    # The held messages chosen to send (``HeldMessage`` ids): what the
    # background job works through.
    chosen_ids = models.JSONField(default=list, blank=True)
    discarded = models.PositiveIntegerField(default=0)  # not chosen, or not kept
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-decided_at", "-id"]

    def __str__(self) -> str:
        return f"Held mail decision #{self.pk}"


class HeldOutcome(AppendOnlyModel):
    """What became of one held message (D178), once: released (sent
    through its normal channel), discarded (not chosen, or never kept),
    skipped (chosen, but the recipient re-check refused it; ``reason`` is a
    code, never an address) or expired (held over 60 days, discarded by the
    maintenance job with no release and no person deciding; owner
    2026-12-08, review 0.85.0 L3). Append-only."""

    class Outcome(models.TextChoices):
        RELEASED = "released", "Sent"
        DISCARDED = "discarded", "Not sent"
        SKIPPED = "skipped", "Skipped"
        EXPIRED = "expired", "Expired"

    held = models.OneToOneField(HeldMessage, on_delete=models.PROTECT, related_name="outcome")
    # Empty for "expired": no board decision (the maintenance job).
    release = models.ForeignKey(
        HeldRelease, on_delete=models.PROTECT, related_name="outcomes", null=True, blank=True
    )
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    reason = models.CharField(max_length=20, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"Held outcome #{self.pk}"


# Replies to several people on a thread (0.73.0, D-MULTI-REPLY).
# Owner communications: one record, one approval, email and paper as
# delivery channels (owner 2026-12-07, comms/owner_comms.py).
from comms.models_owner_comms import (  # noqa: E402,F401
    CommunicationDecision,
    CommunicationDecisionKind,
    CommunicationDelivery,
    CommunicationKind,
    CommunicationRelease,
    CommunicationReminder,
    DeliveryChannel,
    DeliveryReason,
    NoticeAutoRun,
    OwnerCommunication,
)
from comms.models_threads import (  # noqa: E402,F401
    DiscardWhy,
    RevokeWhy,
    ThreadAnonymity,
    ThreadDelivery,
    ThreadDeliveryHow,
    ThreadDeliveryOutcome,
    ThreadMessageDiscard,
    ThreadOutsideCode,
    ThreadOutsideCodeRevoke,
    ThreadParticipant,
    ThreadParticipantEnd,
)


class AfterCommitSend(AppendOnlyModel):
    """A send that happens after a transaction commits, kept until it is done
    (D-SENDREC, Aikido PR 224: a worker that died between the commit and the
    send left a home with neither the email nor its letter). Made in the same
    transaction as what it follows; tried right after the commit and again by
    ``comms.tasks.after_commit_sends`` until an attempt succeeds, at most
    ``comms.after_commit.MAX_TRIES`` times (``comms/after_commit.py``). Ids
    only: no address, name or text."""

    VOTE_NOTICE = "vote_notice"
    VOTE_LETTERS = "vote_letters"
    STATEMENT_MAIL = "statement_mail"
    VOTE_EXTENSION = "vote_extension"
    RECOVERY_STARTED = "recovery_started"
    VOTE_LINKS = "vote_links"
    ARC_CHANGES = "arc_changes"
    ARC_PERMIT = "arc_permit"
    MINUTES = "minutes"
    KINDS = [
        (VOTE_NOTICE, "Voting notice email to owners without a login"),
        (VOTE_LETTERS, "Voting notice letters for homes its email did not reach"),
        (STATEMENT_MAIL, "Statement mailed after its email failed"),
        (VOTE_EXTENSION, "Voting extension email to owners without a login"),
        (RECOVERY_STARTED, "Account recovery alert to the person and the board"),
        (VOTE_LINKS, "Personal voting links to owners with a login"),
        (ARC_CHANGES, "Changes requested on an architectural request"),
        (ARC_PERMIT, "Township permit needed for an architectural request"),
        (MINUTES, "Approved minutes of a live meeting to every owner"),
    ]

    kind = models.CharField(max_length=24, choices=KINDS)
    # What it is for: "governance.vote", "governance.election",
    # "community.account", "accounts.accountrecovery", "arc.arcrequest"
    # or "governance.liveminutes".
    target_type = models.CharField(max_length=64)
    target_id = models.PositiveBigIntegerField()
    lot_ids = models.JSONField(default=list, blank=True)  # the homes it is for (lot ids)
    period = models.CharField(max_length=16, blank=True)  # a statement's "YYYY-MM"
    # A voting extension's earlier deadline (catch-up #283): the email says what it was.
    earlier_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [models.Index(fields=["kind", "target_type", "target_id"])]

    def __str__(self) -> str:
        return f"After-commit send #{self.pk} ({self.kind})"

    @property
    def target(self):
        """The record the send is about (None once it is gone), so a list of
        emails can check who may see it (``comms.sends``)."""
        from django.apps import apps

        return apps.get_model(self.target_type)._base_manager.filter(pk=self.target_id).first()


class BoardNotice(models.Model):
    """A board email kept until it has gone (catch-up #290, CodeRabbit on PR 286):
    ``core.delayed.tell_board`` used to send at commit and only log a failure. Made in the
    caller's transaction, tried right after the commit and again by
    ``comms.tasks.after_commit_sends`` until it goes or ``comms.board_notice.MAX_TRIES``
    tries have failed (``comms/board_notice.py``). An outbox, not a record: the words and
    addresses are cleared once it has gone or been given up on, and the row deleted 30 days
    later (like ``BoardDigestItem``, deleted once its
    digest has gone); what the notice is about stays in its own records and the audit log."""

    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField(blank=True)
    link = models.CharField(max_length=500, blank=True)
    area = models.CharField(max_length=60, blank=True)
    due_on = models.DateField(null=True, blank=True)  # within two days: never held for a digest
    reminder = models.TextField(blank=True, default="")  # core.reminders: asked before each try
    created_at = models.DateTimeField(default=timezone.now)
    tries = models.PositiveSmallIntegerField(default=0)
    # The board addresses still to send to once the first try has held the digest copies
    # (null: not started); a retry sends only to these (review SIR-001).
    pending_to = models.JSONField(null=True, blank=True)
    # When that list was made: the notice is for whoever was on the board then (#543).
    addressed_at = models.DateTimeField(null=True, blank=True)
    next_try_at = models.DateTimeField(default=timezone.now)
    claimed_until = models.DateTimeField(null=True, blank=True)  # a try in progress
    sent_at = models.DateTimeField(null=True, blank=True)
    given_up_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        indexes = [models.Index(fields=["sent_at", "given_up_at", "next_try_at"])]

    def __str__(self) -> str:
        return f"Board notice #{self.pk}"


class AfterCommitSendAttempt(AppendOnlyModel):
    """One try of an ``AfterCommitSend``: done, or failed (tried again later)."""

    send = models.ForeignKey(AfterCommitSend, on_delete=models.PROTECT, related_name="attempts")
    done = models.BooleanField()
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "pk"]

    def __str__(self) -> str:
        return f"Attempt #{self.pk} ({'done' if self.done else 'failed'})"


from comms.models_drafts import *  # noqa: E402,F403
