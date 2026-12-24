"""Owner communications (owner decisions 2026-12-07: "one notice, one
approval, and consistent information through both methods"; "methodology
just a delivery mechanism"). Imported into ``comms.models``; the service is
``comms.owner_comms``.

One ``OwnerCommunication`` holds the content (subject, body, the facts and
the notice date). Email and paper are delivery channels of that one record,
both rendered from it. Every row here is append-only (model, DB trigger,
runtime-role grants): an approval withdrawn or a draft cancelled is a new
decision row, a release and each home's delivery are recorded once, a
reminder is a new row. Board-side records only: owners reach none of them
(``scope_for_owner`` is empty).
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import ScopedAppendOnlyModel


class _BoardSideOnly(ScopedAppendOnlyModel):
    class Meta:
        abstract = True

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()


class CommunicationKind(models.TextChoices):
    SPECIAL_ASSESSMENT = "special_assessment", "Special assessment notice"
    MEETING = "meeting", "Meeting notice"
    BUDGET_PROPOSED = "budget_proposed", "Proposed budget notice"
    BUDGET_ADOPTED = "budget_adopted", "Adopted budget notice"
    ANNOUNCEMENT = "announcement", "Announcement by mail"
    STATEMENT = "statement", "Monthly statements"


class OwnerCommunication(_BoardSideOnly):
    """The content of one communication to owners, written once. ``facts``
    are the dates and amounts it states (shown beside it, compared in
    tests); ``options`` what the source needs back on release (never
    content). ``matter_lot_ids`` the homes whose own matter it is (empty for
    a communication to the whole community, D65)."""

    kind = models.CharField(max_length=20, choices=CommunicationKind.choices)
    source_id = models.PositiveBigIntegerField(null=True, blank=True)
    source_key = models.CharField(max_length=40, blank=True)
    subject = models.CharField(max_length=200)
    body = models.TextField()
    facts = models.JSONField(default=dict, blank=True)
    options = models.JSONField(default=dict, blank=True)
    notice_date = models.DateField()
    approval_required = models.BooleanField(default=True)
    matter_lot_ids = models.JSONField(default=list, blank=True)
    replaces = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    drafted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    drafted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-drafted_at", "-id"]
        indexes = [models.Index(fields=["kind", "source_id"])]

    def __str__(self) -> str:
        return f"Owner communication #{self.pk}"

    def conflict_of_interest(self, user) -> bool:
        """Own matter (core.conflicts): it concerns the approver's own home
        (a communication to only some homes)."""
        from core import conflicts

        return conflicts.party_to_lots(user, self.matter_lot_ids or [])


class CommunicationDecisionKind(models.TextChoices):
    APPROVE = "approve", "Approved"
    WITHDRAW = "withdraw", "Approval withdrawn"
    CANCEL = "cancel", "Canceled before sending"


class CommunicationDecision(_BoardSideOnly):
    """A board member's approval, the withdrawal of the approvals so far, or
    the cancelling of a draft before it goes out. ``alone``: completed by
    one board member in initial setup mode (D112)."""

    communication = models.ForeignKey(
        OwnerCommunication, on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=10, choices=CommunicationDecisionKind.choices)
    note = models.CharField(max_length=500, blank=True)
    alone = models.BooleanField(default=False)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["decided_at", "id"]

    def __str__(self) -> str:
        return f"Communication decision #{self.pk}"


class CommunicationRelease(_BoardSideOnly):
    """The communication going out, once: who gets it by email and on paper
    as of that moment (counts), and the paper mailing queued for the paper
    homes. ``released_by`` None for routine releases by the system (the
    monthly statements) and for a standard notice the portal sent under the
    board's standing approval (``standing``, D-NOTICE-AUTO)."""

    communication = models.OneToOneField(
        OwnerCommunication, on_delete=models.PROTECT, related_name="+"
    )
    released_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    standing = models.ForeignKey(
        "operations.StandingApproval",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    released_at = models.DateTimeField(default=timezone.now)
    email_people = models.PositiveIntegerField(default=0)
    email_addresses = models.PositiveIntegerField(default=0)
    paper_people = models.PositiveIntegerField(default=0)
    paper_letters = models.PositiveIntegerField(default=0)
    mailing = models.ForeignKey(
        "comms.Mailing", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Owner 2026-12-07: "A notice emailed to one owner of a home counts for
    # every owner of that home" was on at release, with this citation
    # (empty: the rule was off; each owner got their own notice).
    one_owner_rule = models.BooleanField(default=False)
    one_owner_citation = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-released_at", "-id"]

    def __str__(self) -> str:
        return f"Communication release #{self.pk}"


class DeliveryChannel(models.TextChoices):
    EMAIL = "email", "Email"
    PAPER = "paper", "Paper letter"
    # Another owner of the home got it by email and the rule "one owner by
    # email is enough" was on (owner 2026-12-07): no letter for this owner.
    NONE = "none", "No letter"


class DeliveryReason(models.TextChoices):
    CONSENT = "consent", "Chose email notices"
    NO_CONSENT = "no_consent", "Has not chosen email notices"
    NO_EMAIL = "no_email", "Chose email, but no address on file"
    BOUNCED = "bounced", "Email bounced: paper copy"
    STATEMENT_PAPER = "statement", "Gets statements on paper"
    FORMER_OWNER = "former", "Former owner who still owes"
    ONE_OWNER = "one_owner", "Emailed to one owner of the home"
    # A pre-launch send (D-PRELAUNCH, owner 2026-12-18): emailed to the
    # address on file, consent or not.
    ON_FILE = "on_file", "Pre-launch: emailed to the address on file"


class CommunicationDelivery(_BoardSideOnly):
    """How one owner of one home gets the communication, decided once at
    release from their own choice (email under electronic-notice consent,
    otherwise paper), plus a paper copy when the email bounced (D74). Ids
    only: no addresses."""

    communication = models.ForeignKey(
        OwnerCommunication, on_delete=models.PROTECT, related_name="+"
    )
    lot_id = models.PositiveBigIntegerField()
    person_id = models.PositiveBigIntegerField()
    channel = models.CharField(max_length=5, choices=DeliveryChannel.choices)
    reason = models.CharField(max_length=10, choices=DeliveryReason.choices)
    mailing = models.ForeignKey(
        "comms.Mailing", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["communication", "lot_id", "person_id", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["communication", "lot_id", "person_id", "channel"],
                name="communication_delivery_once",
            ),
        ]

    def __str__(self) -> str:
        return f"Communication delivery #{self.pk}"


class CommunicationReminder(_BoardSideOnly):
    """A reminder emailed to the board that the paper letters are not marked
    mailed: day 3 after release, then every 3 days, at most 3 (numbers 1-3);
    number 0 is a meeting notice's warning that mailing later would miss the
    notice rule (``meeting.owner_notice_days``)."""

    communication = models.ForeignKey(
        OwnerCommunication, on_delete=models.PROTECT, related_name="+"
    )
    number = models.PositiveSmallIntegerField()
    recipients = models.PositiveIntegerField(default=0)
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["communication", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["communication", "number"], name="communication_reminder_once"
            ),
        ]

    def __str__(self) -> str:
        return f"Communication reminder #{self.pk}"


class NoticeAutoRun(_BoardSideOnly):
    """What the portal did with one standard notice under the board's standing
    approval (D-NOTICE-AUTO): sent it, or left it to a person. One left for the
    same reason is not recorded again."""

    SENT, HELD = "sent", "held"

    standing = models.ForeignKey(
        "operations.StandingApproval", on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=20, choices=CommunicationKind.choices)
    source_id = models.PositiveBigIntegerField()
    outcome = models.CharField(max_length=4)
    reason = models.CharField(max_length=300, blank=True)
    communication = models.OneToOneField(
        OwnerCommunication, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    estimated_cents = models.PositiveIntegerField(default=0)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["kind", "source_id"])]

    def __str__(self) -> str:
        return f"Automatic notice #{self.pk}"
