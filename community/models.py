"""Lots, people, ownership and the board (decisions D1, D4).

Access rules derive from these records, never from flags on the login:

* an owner's access comes from an *active* ``Ownership``;
* board membership comes from an *active* ``BoardSeat``;
* an office comes from an *active* ``OfficeHolding``.

"Active on day D" always means ``start <= D < end`` (end date exclusive), so
ending a record with today's date removes access immediately.

Nothing here is ever deleted: records are ended, and django-simple-history
keeps every change. Change these models only through community.services.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateRangeField, DateTimeRangeField, RangeOperators
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Func, Q
from django.utils import timezone
from simple_history.models import HistoricalRecords

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from core.scoping import ScopedModel, ScopedQuerySet


def today() -> datetime.date:
    return timezone.localdate()


class NeverDeleteMixin:
    def delete(self, *args, **kwargs):
        raise PermissionError(f"{type(self).__name__} records are never deleted; end them.")


class DateRange(Func):
    """Postgres daterange(start, end, '[)') - used by exclusion constraints."""

    function = "DATERANGE"
    output_field = DateRangeField()


def _active_q(start: str, end: str, on: datetime.date) -> Q:
    return Q(**{f"{start}__lte": on}) & (Q(**{f"{end}__isnull": True}) | Q(**{f"{end}__gt": on}))


class Lot(NeverDeleteMixin, ScopedModel):
    number = models.PositiveSmallIntegerField(unique=True)
    street_address = models.CharField(max_length=200)
    # Times when others were the owners on record than today's dates say, left by a sale
    # that was moved or called off (``community.sale_change``, D-SALE-CHANGED-ERA):
    # [{"account": id, "from": moment, "until": moment}], never overlapping. What was
    # filed or sent then stays with that account's owners (``core.scoping``).
    record_spans = models.JSONField(default=list, blank=True, editable=False)
    history = HistoricalRecords()

    objects = ScopedQuerySet.as_manager()
    scope_lot_path = ""  # the lot itself
    conflict_noun = "account"  # own matters (D65)

    class Meta:
        ordering = ["number"]

    def __str__(self) -> str:
        return self.label

    # D40: people know a home by its address, not its plat lot number.
    # `label` is what every page, email and list shows; `legal_label` adds
    # the lot number in brackets for formal documents a title company, court
    # or owner keeps (resale certificate, letters, statements, decisions).

    @property
    def label(self) -> str:
        """The address on one line, e.g. "165 Imaginary Orchard Way"."""
        first = (self.street_address or "").strip().splitlines()
        line = " ".join(first[0].split()) if first else ""
        return line or f"Lot {self.number} (no address yet)"

    @property
    def lot_ref(self) -> str:
        """The plat reference shown only as a muted subtitle or in brackets."""
        return f"Lot {self.number}"

    @property
    def legal_label(self) -> str:
        """For formal documents: "165 Imaginary Orchard Way (Lot 30)"."""
        return f"{self.label} ({self.lot_ref})"

    @property
    def has_address(self) -> bool:
        return bool((self.street_address or "").strip())

    @property
    def sort_key(self) -> tuple:
        """Lists are in address order: street name, then house number."""
        return home_sort_key(self)


def home_sort_key(lot) -> tuple:
    """(street, house number, lot number) so "98 Elm" comes before "102 Elm"."""
    label = lot.label if lot.has_address else ""
    head, _, rest = label.partition(" ")
    if head.isdigit():
        return (rest.lower(), int(head), lot.number)
    return (label.lower(), 0, lot.number)


def sorted_homes(lots) -> list:
    """Lots (or anything with a ``.lot``-free Lot interface) in address order."""
    return sorted(lots, key=home_sort_key)


class Person(NeverDeleteMixin, ScopedModel):
    """A member of the community. May exist before (or without) a login."""

    display_name = models.CharField(max_length=150)
    # The full legal name, when it differs from the name shown (owner,
    # 2026-12-02: "Change name"); blank means the display name. Changed only
    # through community.name_changes, which keeps the old one in
    # PersonNameChange.
    legal_name = models.CharField(max_length=200, blank=True)
    email = models.EmailField(max_length=254, blank=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="person",
    )
    created_at = models.DateTimeField(default=timezone.now)
    # Merged into another record (D-MERGE, owner 2026-12-02): set and
    # cleared only by community.merges. A merged record is hidden from lists
    # and pickers, its page opens the keeper's, and its append-only history
    # (ledger, votes, signatures, letters, audit) stays on it.
    merged_into = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="merged_duplicates",
    )
    merged_at = models.DateTimeField(null=True, blank=True)
    history = HistoricalRecords()

    objects = ScopedQuerySet.as_manager()

    class Meta:
        ordering = ["display_name", "id"]

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Owners see themselves and their current co-owners - not past owners."""
        co_owners = Ownership.objects.unscoped("co-owner lookup").active()
        co_owners = co_owners.filter(lot_id__in=roles.account_lot_ids).values("person_id")
        return queryset.filter(models.Q(pk=roles.person_id) | models.Q(pk__in=co_owners))

    def __str__(self) -> str:
        return f"Person #{self.pk}"


class OwnershipType(models.TextChoices):
    SOLE = "sole", "Sole owner"
    JOINT = "joint", "Joint owner"
    TRUST = "trust", "Trust"
    ENTITY = "entity", "Entity (company, estate)"


def open_account_q(prefix: str = "account__", on: datetime.date | None = None) -> Q:
    """The rows whose account is the home's on that day (today when not given). "No closing
    date" is not the same: a sale recorded for a later day gives the seller's account one
    at once, and the buyer's, not begun yet, has none (catch-up #468)."""
    return _active_q(f"{prefix}opened_on", f"{prefix}closed_on", on or today())


class AccountQuerySet(ScopedQuerySet):
    def active(self, on: datetime.date | None = None) -> AccountQuerySet:
        return self.filter(_active_q("opened_on", "closed_on", on or today()))


class Account(ScopedModel):
    """One ownership period of one lot: the owners on the deed share it,
    with its account number and balance. It goes dormant when the lot is
    sold; the lot keeps its history and a new account starts."""

    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="accounts")
    number = models.CharField(max_length=40, unique=True)
    opened_on = models.DateField()
    closed_on = models.DateField(
        null=True, blank=True, help_text="Exclusive: the last day is the day before."
    )
    # When the closing was recorded (fixres BUG-001): an entry posted while
    # the account was still open, dated after a closing recorded later with
    # an earlier date, was put here by the date rule, not chosen by hand.
    closed_recorded_at = models.DateTimeField(null=True, blank=True)
    # Its sale was called off (D-SALE-MOVED): these owners never held the home. Told
    # apart from a home sold twice in one day, whose dates look the same.
    called_off_at = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    objects = AccountQuerySet.as_manager()
    scope_lot_path = "lot"
    conflict_noun = "account"  # own matters (D65)

    class Meta:
        ordering = ["lot__number", "-opened_on", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(closed_on__isnull=True) | Q(closed_on__gte=F("opened_on")),
                name="account_close_not_before_open",
            ),
            models.UniqueConstraint(
                fields=["lot"],
                condition=Q(closed_on__isnull=True),
                name="account_one_active_per_lot",
            ),
        ]

    def __str__(self) -> str:
        return f"Account {self.number}"

    @property
    def is_active(self) -> bool:
        return self.closed_on is None or self.closed_on > today()

    @property
    def status_label(self) -> str:
        if self.called_off_at is not None:
            return "Sale called off"
        return "Active" if self.is_active else "Dormant"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Current account(s) of the lots this person can see, plus the
        dormant accounts they were an owner on (read-only history)."""
        own = Q(lot_id__in=roles.account_lot_ids)
        past = Q(pk__in=list(roles.former_account_ids))
        return queryset.filter(own | past)


class OwnershipQuerySet(ScopedQuerySet):
    def active(self, on: datetime.date | None = None) -> OwnershipQuerySet:
        return self.filter(_active_q("start_date", "end_date", on or today()))


class Ownership(NeverDeleteMixin, ScopedModel):
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="ownerships")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="ownerships")
    account = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.PROTECT, related_name="ownerships"
    )
    ownership_type = models.CharField(max_length=16, choices=OwnershipType.choices)
    start_date = models.DateField()
    end_date = models.DateField(
        null=True, blank=True, help_text="Exclusive: last day is the day before."
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    objects = OwnershipQuerySet.as_manager()
    scope_lot_path = "lot"
    conflict_noun = "account"  # own matters (D65)

    class Meta:
        ordering = ["lot__number", "start_date", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")),
                name="ownership_end_not_before_start",
            ),
            # The same person cannot hold two overlapping ownerships of one lot.
            ExclusionConstraint(
                name="ownership_no_overlap_per_person_lot",
                expressions=[
                    (F("person"), RangeOperators.EQUAL),
                    (F("lot"), RangeOperators.EQUAL),
                    (DateRange("start_date", "end_date"), RangeOperators.OVERLAPS),
                ],
            ),
        ]

    def __str__(self) -> str:
        return f"Ownership #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Owners and account contacts see the current owners of their lots,
        not the lot's past owners."""
        return queryset.filter(lot_id__in=roles.account_lot_ids).active()

    def is_active(self, on: datetime.date | None = None) -> bool:
        on = on or today()
        return self.start_date <= on and (self.end_date is None or self.end_date > on)


class SeatType(models.TextChoices):
    DECLARANT_APPOINTED = "declarant_appointed", "Declarant-appointed"
    OWNER_ELECTED = "owner_elected", "Owner-elected"


class SeatEndReason(models.TextChoices):
    TERM_EXPIRED = "term_expired", "Term expired"
    RESIGNED = "resigned", "Resigned"
    REMOVED = "removed", "Removed"
    REPLACED = "replaced", "Replaced"
    MERGED = "merged", "Merged into another record"
    OTHER = "other", "Other"


class BoardSeatQuerySet(ScopedQuerySet):
    def active(self, on: datetime.date | None = None) -> BoardSeatQuerySet:
        return self.filter(_active_q("term_start", "ended_on", on or today()))

    def past_term_end(self, on: datetime.date | None = None) -> BoardSeatQuerySet:
        """Active seats whose scheduled term has passed (board-page warning, D1)."""
        on = on or today()
        return self.active(on).filter(term_end__isnull=False, term_end__lt=on)


class BoardSeat(NeverDeleteMixin, ScopedModel):
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="board_seats")
    seat_type = models.CharField(max_length=24, choices=SeatType.choices)
    term_start = models.DateField()
    term_end = models.DateField(
        null=True, blank=True, help_text="Scheduled end. Membership continues until ended_on."
    )
    ended_on = models.DateField(null=True, blank=True, help_text="Actual end (exclusive).")
    end_reason = models.CharField(max_length=16, choices=SeatEndReason.choices, blank=True)
    citation = models.CharField(max_length=200, blank=True, help_text='e.g. "Bylaws §3.2"')
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    objects = BoardSeatQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["term_start", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(ended_on__isnull=True) | Q(ended_on__gte=F("term_start")),
                name="seat_end_not_before_start",
            ),
            models.CheckConstraint(
                condition=Q(ended_on__isnull=True, end_reason="")
                | (Q(ended_on__isnull=False) & ~Q(end_reason="")),
                name="seat_end_reason_with_end",
            ),
            ExclusionConstraint(
                name="seat_no_overlap_per_person",
                expressions=[
                    (F("person"), RangeOperators.EQUAL),
                    (DateRange("term_start", "ended_on"), RangeOperators.OVERLAPS),
                ],
            ),
        ]

    def __str__(self) -> str:
        return f"Board seat #{self.pk}"


class Office(models.TextChoices):
    PRESIDENT = "president", "President"
    VICE_PRESIDENT = "vice_president", "Vice president"
    TREASURER = "treasurer", "Treasurer"
    SECRETARY = "secretary", "Secretary"


class OfficeHoldingQuerySet(ScopedQuerySet):
    def active(self, on: datetime.date | None = None) -> OfficeHoldingQuerySet:
        return self.filter(_active_q("start_date", "end_date", on or today()))


class OfficeHolding(NeverDeleteMixin, ScopedModel):
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="offices")
    office = models.CharField(max_length=16, choices=Office.choices)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True, help_text="Exclusive.")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    objects = OfficeHoldingQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["office", "start_date", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")),
                name="office_end_not_before_start",
            ),
            # One holder per office at any time.
            ExclusionConstraint(
                name="office_single_holder",
                expressions=[
                    (F("office"), RangeOperators.EQUAL),
                    (DateRange("start_date", "end_date"), RangeOperators.OVERLAPS),
                ],
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_office_display()} holding #{self.pk}"


class Role(models.TextChoices):
    ARC_REVIEWER = "arc_reviewer", "ARC reviewer"
    AUDITOR = "auditor", "Auditor (read-only)"
    SYSADMIN = "sysadmin", "System administrator"
    MANAGER = "manager", "Community manager (management company)"


class AppointedBy(models.TextChoices):
    BOARD = "board", "Board"
    DECLARANT = "declarant", "Declarant"


class RoleAssignmentQuerySet(ScopedQuerySet):
    def active(self, on: datetime.date | None = None) -> RoleAssignmentQuerySet:
        return self.filter(_active_q("start_date", "end_date", on or today()))


class RoleAssignment(NeverDeleteMixin, ScopedModel):
    """ARC reviewer, auditor and sysadmin roles (decision D1). Ended, never deleted."""

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="roles")
    role = models.CharField(max_length=16, choices=Role.choices)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True, help_text="Exclusive.")
    appointed_by = models.CharField(
        max_length=16, choices=AppointedBy.choices, blank=True, help_text="Required for ARC."
    )
    citation = models.CharField(max_length=200, blank=True, help_text='e.g. "Declaration §9.1"')
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    objects = RoleAssignmentQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["role", "start_date", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")),
                name="role_end_not_before_start",
            ),
            models.CheckConstraint(
                condition=~Q(role="arc_reviewer") | ~Q(appointed_by=""),
                name="role_arc_records_appointer",
            ),
            ExclusionConstraint(
                name="role_no_overlap_per_person",
                expressions=[
                    (F("person"), RangeOperators.EQUAL),
                    (F("role"), RangeOperators.EQUAL),
                    (DateRange("start_date", "end_date"), RangeOperators.OVERLAPS),
                ],
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_role_display()} assignment #{self.pk}"


class NominationOutcome(models.TextChoices):
    APPROVED = "approved", "Approved"
    DECLINED = "declined", "Declined or withdrawn"


class SysadminNomination(NeverDeleteMixin, ScopedModel):
    """Granting sysadmin needs two different board members (decision D4)."""

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    nominated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    nominated_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(max_length=16, choices=NominationOutcome.choices, blank=True)
    assignment = models.OneToOneField(
        "RoleAssignment", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["-nominated_at", "-id"]

    def __str__(self) -> str:
        return f"Sysadmin nomination #{self.pk}"

    @property
    def is_open(self) -> bool:
        return not self.outcome and self.expires_at > timezone.now()


# --- Community definition (rules as data, CLAUDE.md rule 6) ---------------------


class CommunityProfile(models.Model):
    """The single row describing the association itself."""

    legal_name = models.CharField(max_length=200, default="Oak Creek Farms Homeowners Association")
    fiscal_year_start_month = models.PositiveSmallIntegerField(default=1)
    # Shown at the top of everyone's dashboard (Milestone 3); plain text.
    welcome_message = models.TextField(blank=True)
    # The printable alteration request form (Milestone 4): where to return it
    # and the conditions owners agree to. Set by the board; not hard-coded.
    arc_form_return_to = models.CharField(max_length=300, blank=True)
    arc_form_conditions = models.TextField(blank=True)
    # Who owners contact about sign-in trouble (UX review): shown on the
    # sign-in help page, which anyone can open, so association contacts only.
    signin_help_contact = models.CharField(max_length=200, blank=True)
    # The association's IANA time zone (D125); blank follows the server's
    # TIME_ZONE setting. Everything that computes "today" runs in it.
    time_zone = models.CharField(max_length=64, blank=True)
    # A short name for the menu brand, the phone logo label, tab titles and email subject
    # prefixes (owner request 2026-11-29). Blank means SITE_NAME; the legal name stays in documents.
    short_name = models.CharField(max_length=24, blank=True)
    # Letters and statements (Milestone 4): set by the board, never hard-coded.
    letterhead = models.TextField(
        blank=True, help_text="Lines at the top of letters, e.g. name, c/o manager, address, email."
    )
    remit_to = models.TextField(blank=True, help_text="Where owners mail checks.")
    letter_contact = models.CharField(
        max_length=200, blank=True, help_text="How owners reach accounting, e.g. email and phone."
    )
    letter_signature = models.TextField(
        blank=True, help_text="Signature block on letters, e.g. association, by its agent."
    )
    # The town, state and ZIP every home shares (0.64.1): a home's street
    # address is one line, so letters mailed to the home add this line.
    home_town_line = models.CharField(
        max_length=80,
        blank=True,
        help_text='Town, state and ZIP shared by every home, e.g. "Anytown, PA 17000".',
    )
    # Resale certificate facts that are the same for every lot (Milestone 4).
    # Empty means "none" on the certificate; the board keeps them current.
    resale_restraints = models.TextField(blank=True)
    resale_other_fees = models.TextField(blank=True)
    resale_capital_expenditures = models.TextField(blank=True)
    resale_reserves_cents = models.BigIntegerField(null=True, blank=True)
    resale_reserve_designations = models.TextField(
        blank=True, help_text="One per line: amount | project"
    )
    resale_judgments = models.TextField(blank=True)
    resale_insurance_cents = models.BigIntegerField(null=True, blank=True)
    resale_insurance_company = models.CharField(max_length=200, blank=True)
    # D147: § 5407(a)(11) and (12). Empty means "none" on the certificate.
    resale_code_notices = models.TextField(
        blank=True,
        help_text="Uncorrected notices from a government agency of environmental, health or "
        "building code violations.",
    )
    resale_leaseholds = models.TextField(
        blank=True,
        help_text="Any leasehold estate affecting the community: remaining term and renewal.",
    )
    # The association inbox (0.70.0, docs/claude/inbox.md). The name homeowners
    # see on board replies, in the portal and in email: the management
    # company's name when set, otherwise "the board".
    management_company_name = models.CharField(
        max_length=120,
        blank=True,
        help_text='e.g. "Brightside Community Management". Blank: owners see "the board".',
    )
    # "Keep full original emails for" (months, 6-84): the retention job
    # removes stored originals older than this; what the portal shows stays.
    inbox_keep_originals_months = models.PositiveSmallIntegerField(
        default=24,
        validators=[MinValueValidator(6), MaxValueValidator(84)],
        help_text="Months to keep the full original of each inbound email (6 to 84).",
    )
    # Microsoft Clarity (owner 2026-12-05, Monday list item 15; community/clarity.py):
    # off by default; the project ID is not a secret (it is in the page's script tag).
    clarity_enabled = models.BooleanField(default=False)
    clarity_project_id = models.CharField(max_length=16, blank=True)
    # 0.79.0 (owner 2026-12-05): "strict" masks everything; "wording" shows the
    # portal's fixed wording (allow-listed elements only, community/clarity.py).
    clarity_masking = models.CharField(
        max_length=16,
        choices=[("strict", "Strict"), ("wording", "Show the portal's own wording")],
        default="strict",
    )
    updated_at = models.DateTimeField(auto_now=True)
    history = HistoricalRecords()

    def __str__(self) -> str:
        return self.legal_name

    @classmethod
    def get(cls) -> CommunityProfile:
        profile, _ = cls.objects.get_or_create(pk=1)
        return profile

    def delete(self, *args, **kwargs):
        raise PermissionError("The community profile cannot be deleted.")


class GoverningRule(models.Model):
    """A value that comes from the Declaration, bylaws or a board decision.

    Keys are fixed in community.rules.REGISTRY; each value carries a citation.
    """

    key = models.CharField(max_length=64, unique=True)
    value = models.CharField(max_length=200, blank=True)
    citation = models.CharField(max_length=200, blank=True, help_text='e.g. "Declaration §9.3"')
    notes = models.TextField(blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["key"]

    def __str__(self) -> str:
        return self.key

    def delete(self, *args, **kwargs):
        raise PermissionError("Rules are changed, never deleted (history is kept).")


class CommonAreaKind(models.TextChoices):
    STORMWATER = "stormwater", "Stormwater / ponds"
    LANDSCAPING = "landscaping", "Entrance and landscaping"
    ROADS = "roads", "Roads and lighting"
    AMENITY = "amenity", "Amenity"
    OTHER = "other", "Other"


class CommonArea(NeverDeleteMixin, models.Model):
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=16, choices=CommonAreaKind.choices)
    notes = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


def _photo_key(instance, filename):
    import uuid

    return f"photos/{uuid.uuid4().hex}"


class ContactProfile(ScopedModel):
    """An owner's own contact details, notice consent and directory choices."""

    person = models.OneToOneField(Person, on_delete=models.PROTECT, related_name="contact")
    phone = models.CharField(max_length=40, blank=True)
    # The old free-text mailing address (before D44). Kept and still read as a
    # fallback, never written by the portal any more: people re-enter it in
    # the structured fields below ("Address on file (please check)").
    mailing_address = models.TextField(
        blank=True, help_text="Old free-text mailing address (read only since D44)."
    )
    electronic_notice_consent = models.BooleanField(
        default=False,
        help_text="The one delivery choice (0.86.0): notices, statements and letters by email.",
    )
    # When the person last answered (on My profile or the sign-up step); null
    # means they have never chosen, so the portal still asks (D44).
    consent_changed_at = models.DateTimeField(null=True, blank=True)
    # Which wording they agreed to (community.notices.CONSENT_VERSION).
    notice_consent_version = models.CharField(max_length=20, blank=True)
    # When an answer given before owning a home was reset because they became
    # an owner (D183, owner 2026-12-08); cleared once they answer again. They
    # are asked at their next sign-in.
    delivery_reset_at = models.DateTimeField(null=True, blank=True)
    # Mailing address for post (D44): None = never chosen, True = the home's
    # address, False = the structured address below.
    mail_to_home = models.BooleanField(null=True, blank=True)
    # Which of their current homes "Same as my home's address" means
    # (0.86.0, owner 2026-12-08): null = each letter goes to the home it is
    # about (an owner of one home, and every choice saved before 0.86.0).
    mail_lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    mail_street = models.CharField(max_length=200, blank=True)
    mail_unit = models.CharField(max_length=60, blank=True)
    mail_city = models.CharField(max_length=80, blank=True)
    mail_state = models.CharField(max_length=2, blank=True)
    mail_zip = models.CharField(max_length=10, blank=True)
    # Directory (0.108, owner 2026-12-14, replacing decision 5's opt-in):
    # name and address listed unless the owner ticks "Hide my details";
    # email, phone and photo stay opt-in, field by field.
    in_directory = models.BooleanField(default=True)
    # Residents who are not on the deed (household members, tenants; owner
    # 2026-12-14): never listed unless they choose to show on their home's card.
    resident_in_directory = models.BooleanField(default=False)
    # D-PAPERFEE (owner 2026-12-17): an owner on paper asks for a paper statement
    # every month, even with nothing owed (each one carries the paper fee).
    statement_every_month = models.BooleanField(default=False)
    directory_show_email = models.BooleanField(default=False)
    directory_show_phone = models.BooleanField(default=False)
    # Profile photo (owner 2026-12-08, 0.88.0): the person's own picture,
    # scanned and re-encoded on upload (no EXIF or GPS), private, served only
    # to the person and, when they are listed and tick "Also show my photo"
    # (off by default), to those who may see the owner directory. Replacing or
    # removing it deletes the stored file. Never in emails, exports or the
    # test box (core.maskcopy_fields: CLEAR).
    photo = models.FileField(upload_to=_photo_key, max_length=200, blank=True)
    photo_updated_at = models.DateTimeField(null=True, blank=True)
    directory_show_photo = models.BooleanField(default=False)
    # Routine updates (replies, discussions, sign-off requests): at once or in
    # a weekly digest (Milestone 4). Legal notices are always sent at once.
    weekly_digest = models.BooleanField(default=False)
    # Board and staff notification emails (D133): at once, a daily digest in
    # the morning, or a weekly one on Monday. Urgent mail always comes at once.
    board_email_mode = models.CharField(
        max_length=10,
        choices=[("now", "Immediately"), ("daily", "Daily digest"), ("weekly", "Weekly digest")],
        default="now",
        db_default="now",
    )
    # The monthly statement follows the one delivery choice above (0.86.0,
    # owner 2026-12-08: "if they select email, they get email for
    # everything"): ``electronic_notice_consent`` with ``consent_changed_at``
    # (community.services.delivery_choice). The separate statement_emails and
    # statement_paper choices were folded into it (migration 0046).
    # Urgent text messages (Milestone 4): opt-in, and only to a number the
    # owner proved by entering a texted code. Never shown in the directory.
    sms_number = models.CharField(max_length=20, blank=True)
    sms_verified_at = models.DateTimeField(null=True, blank=True)
    # ``sms_opt_in`` is the urgent notices alone; dues reminders and payment
    # messages are their own choices (D-TEXT-CHOICES), each off until chosen.
    sms_opt_in = models.BooleanField(default=False)
    sms_dues = models.BooleanField(default=False, db_default=False)
    sms_payments = models.BooleanField(default=False, db_default=False)
    updated_at = models.DateTimeField(auto_now=True)
    history = HistoricalRecords()

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    def __str__(self) -> str:
        return f"Contact profile #{self.pk}"

    @property
    def wants_texts(self) -> bool:
        """A proved number with at least one kind of text switched on."""
        return bool(
            self.sms_number
            and self.sms_verified_at
            and (self.sms_opt_in or self.sms_dues or self.sms_payments)
        )

    def delete(self, *args, **kwargs):
        raise PermissionError("Profiles are edited, not deleted.")


def _branding_key(instance, filename):
    import uuid

    return f"branding/{uuid.uuid4().hex}"


class LoginBackground(models.Model):
    """The picture behind the sign-in page. Uploaded by the board (or a
    sysadmin), re-encoded on upload so no hidden data (GPS, camera details)
    or crafted content survives. The newest row is the one shown; removing
    the picture adds a row with no file, so the history is kept."""

    class Variant(models.TextChoices):
        DESKTOP = "desktop", "Desktop and tablet"
        PHONE = "phone", "Phone"

    variant = models.CharField(max_length=8, choices=Variant.choices, default=Variant.DESKTOP)
    file = models.FileField(upload_to=_branding_key, max_length=200, blank=True)
    content_type = models.CharField(max_length=40, blank=True)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    # 0.90.x: the widths that also have smaller AVIF and WebP copies, stored
    # beside ``file`` as "<file>-<width>.avif" / ".webp" (community.branding).
    # Empty: only the JPEG is served (an older picture until the hourly job
    # makes them, or a test box, where the copies are not carried over).
    renditions = models.JSONField(default=list, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-uploaded_at", "-id"]

    def __str__(self) -> str:
        return f"login background #{self.pk}"


class BrandLogo(models.Model):
    """The association's logo (D126). The newest row is the one used;
    removing it ("use the default") adds a row with no file, so the history is
    kept. ``file`` is a sanitised SVG or a re-encoded PNG (never the original
    bytes); ``raster`` is the PNG that letters, PDFs, emails and app icons use
    (the same file for a PNG or JPEG upload, an optional second upload for an
    SVG, since the portal ships no SVG renderer)."""

    file = models.FileField(upload_to=_branding_key, max_length=200, blank=True)
    content_type = models.CharField(max_length=40, blank=True)
    raster = models.FileField(upload_to=_branding_key, max_length=200, blank=True)
    # The picture already contains the association's name, so none is printed beside it.
    includes_name = models.BooleanField(default=False)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    uploaded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-uploaded_at", "-id"]

    def __str__(self) -> str:
        return f"logo #{self.pk}"


class ContactKind(models.TextChoices):
    AUTHORIZED = "authorized", "Household member"
    VIEW_ONLY = "view_only", "View-only contact"
    TENANT = "tenant", "Tenant"


CONTACT_KIND_HELP = {
    ContactKind.AUTHORIZED: (
        "Someone who lives at the home but isn't on the deed, such as a partner. They can "
        "see and pay the account, raise requests and use the community pages; they don't "
        "vote or apply to the ARC."
    ),
    ContactKind.VIEW_ONLY: "Sees the account and notices; cannot act.",
    ContactKind.TENANT: (
        "Lives there: community documents, news and their own requests; no balance."
    ),
}


class AccountContactQuerySet(ScopedQuerySet):
    def active(self, on: datetime.date | None = None) -> AccountContactQuerySet:
        return self.filter(_active_q("start_date", "end_date", on or today()))


class AccountContact(NeverDeleteMixin, ScopedModel):
    """Someone on an account who is not on the deed: what they may do comes
    from their kind. Ends when the account goes dormant or the board ends it."""

    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="contacts")
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="account_contacts")
    kind = models.CharField(max_length=12, choices=ContactKind.choices)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    objects = AccountContactQuerySet.as_manager()
    scope_lot_path = "account__lot"
    conflict_noun = "account"  # own matters (D65)

    class Meta:
        ordering = ["account", "kind", "start_date"]
        constraints = [
            ExclusionConstraint(
                name="account_contact_no_overlap",
                expressions=[
                    (F("person"), RangeOperators.EQUAL),
                    (F("account"), RangeOperators.EQUAL),
                    (DateRange("start_date", "end_date"), RangeOperators.OVERLAPS),
                ],
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} #{self.pk}"

    def is_active(self, on: datetime.date | None = None) -> bool:
        on = on or today()
        return self.start_date <= on and (self.end_date is None or self.end_date > on)

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.filter(account__lot_id__in=roles.account_lot_ids).active()


class ContactMethodKind(models.TextChoices):
    EMAIL = "email", "Email"
    PHONE = "phone", "Phone"
    # Old entries only (D44): the one postal address now lives on ContactProfile.
    ADDRESS = "address", "Mailing address"


class PhoneType(models.TextChoices):
    MOBILE = "mobile", "Cell"
    HOME = "home", "Home"
    WORK = "work", "Work"


class ContactMethod(ScopedModel):
    """An extra way to reach a person (a second email, a mobile, an
    absentee owner's mailing address), each with its own notice consent."""

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="contact_methods")
    kind = models.CharField(max_length=8, choices=ContactMethodKind.choices)
    label = models.CharField(max_length=60, blank=True, help_text='e.g. "Work", "Spouse"')
    value = models.CharField(max_length=300)
    phone_type = models.CharField(max_length=8, choices=PhoneType.choices, blank=True)
    notices = models.BooleanField(
        default=False, help_text="Send association notices here too (email) / by mail (address)."
    )
    created_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()  # D44: removed details stay in the history

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["person", "kind", "id"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} for person #{self.person_id}"


class AccountChangeAction(models.TextChoices):
    ADD = "add", "Add someone"
    REMOVE = "remove", "Remove someone"
    # Owners on the deed (D41): only with the recorded deed attached.
    ADD_OWNER = "add_owner", "Add an owner on the deed"
    REMOVE_OWNER = "remove_owner", "Remove an owner from the deed"
    # An owner's name (owner, 2026-12-02): a marriage, a correction. No deed.
    # Since 0.88.0 (owner 2026-12-08) only the owner themselves asks, from
    # My profile ("Change my name"); a board member approves.
    RENAME_OWNER = "rename_owner", "Change an owner's name"
    # A sale (owner 2026-12-08, 0.88.0): the owners tell the board the home
    # is being sold; the board records it with Transfer to new owner, which
    # closes this request. Never a deed change by the owners themselves.
    TRANSFER = "transfer", "Sale to a new owner"


OWNER_CHANGE_ACTIONS = frozenset({AccountChangeAction.ADD_OWNER, AccountChangeAction.REMOVE_OWNER})
# A deed adds a co-owner as joint owner, a trust or an entity; "sole" is a sale.
ADDED_OWNER_TYPES = (OwnershipType.JOINT, OwnershipType.TRUST, OwnershipType.ENTITY)
DEED_FILE_LABEL = "Recorded deed"


class AccountChangeState(models.TextChoices):
    PENDING = "pending", "Waiting for the board"
    APPROVED = "approved", "Approved"
    DECLINED = "declined", "Declined"
    WITHDRAWN = "withdrawn", "Withdrawn"


class AccountChangeRequest(NeverDeleteMixin, ScopedModel):
    """An owner asks to add or remove a contact on their account, or (with
    the recorded deed attached) an owner on the deed; a board member (not
    the requester, nor the person added or removed) approves or declines.
    Approval makes the change through the normal services, so it is audited
    the same way, and invites an added person who has an email (D41)."""

    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="change_requests")
    action = models.CharField(max_length=12, choices=AccountChangeAction.choices)
    kind = models.CharField(max_length=12, choices=ContactKind.choices, blank=True)
    # For "add" / "add_owner": who to add (a new person record is created on approval).
    # For "rename_owner": the new name shown (``legal_name``: the new legal name).
    name = models.CharField(max_length=200, blank=True)
    legal_name = models.CharField(max_length=200, blank=True)
    email = models.EmailField(blank=True)
    # They don't use email: kept on the account as a record, without a sign-in.
    no_login = models.BooleanField(default=False)
    # For "remove": which contact.
    contact = models.ForeignKey(
        AccountContact, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # For "transfer" (0.88.0): the expected closing (settlement) date; the
    # buyers' names, when known, are in ``name``.
    settlement_date = models.DateField(null=True, blank=True)
    # For "add_owner": joint / trust / entity. For both owner actions: the
    # date on the recorded deed (the deed itself is an attachment).
    ownership_type = models.CharField(max_length=16, choices=OwnershipType.choices, blank=True)
    deed_date = models.DateField(null=True, blank=True)
    # For "remove_owner": which ownership ends; for "rename_owner": whose name.
    ownership = models.ForeignKey(
        Ownership, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Set on approval: the person added, and whether their invitation went out
    # (None: no invitation was due).
    person = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    invitation_sent = models.BooleanField(null=True, blank=True)
    reason = models.TextField(blank=True)
    # For "rename_owner" (owner 2026-12-08): the new name looks like a
    # different person (community.name_changes.looks_like_another_person);
    # the owner said it is the same person. Shown to the board on the card.
    name_looks_different = models.BooleanField(default=False)
    state = models.CharField(
        max_length=10, choices=AccountChangeState.choices, default=AccountChangeState.PENDING
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_lot_path = "account__lot"
    # Own matters (D65): the requester and whoever it removes.
    conflict_user_fields = ("requested_by",)
    conflict_person_fields = ("contact__person", "ownership__person")
    conflict_noun = "account change"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Owners of the account's lot see its change requests."""
        return queryset.filter(open_account_q(), account__lot_id__in=roles.owned_lot_ids)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Account change #{self.pk}"

    @property
    def is_owner_change(self) -> bool:
        return self.action in OWNER_CHANGE_ACTIONS

    @property
    def adds_person(self) -> bool:
        return self.action in (AccountChangeAction.ADD, AccountChangeAction.ADD_OWNER)

    @property
    def will_invite(self) -> bool:
        """Approval sends a sign-in invitation (an added person with an email
        who uses it)."""
        return self.adds_person and bool(self.email) and not self.no_login


class NameChangeHow(models.TextChoices):
    SELF = "self", "By the person"
    REQUEST = "request", "A co-owner's request, approved by the board"
    BOARD = "board", "By the board"


class PersonNameChange(ScopedAppendOnlyModel):
    """One change of a person's name (owner, 2026-12-02): the names before
    and after, the reason and when, append-only (model, trigger, grants).
    Letters, statements and the directory read the person's current name;
    records already made keep what they showed. Made only by
    community.name_changes."""

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="name_changes")
    old_display_name = models.CharField(max_length=150)
    old_legal_name = models.CharField(max_length=200, blank=True)
    new_display_name = models.CharField(max_length=150)
    new_legal_name = models.CharField(max_length=200, blank=True)
    reason = models.CharField(max_length=300)
    how = models.CharField(max_length=10, choices=NameChangeHow.choices)
    change_request = models.ForeignKey(
        AccountChangeRequest, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    changed_at = models.DateTimeField(default=timezone.now)

    scope_person_path = "person"

    class Meta:
        ordering = ["-changed_at", "-id"]

    def __str__(self) -> str:
        return f"Name change #{self.pk}"


class DeliveryAskHow(models.TextChoices):
    LETTER = "letter", "In writing (letter or form)"
    EMAIL = "email", "By email"
    PHONE = "phone", "By phone"
    IN_PERSON = "in_person", "In person"
    MEETING = "meeting", "At a meeting"
    OTHER = "other", "Other"


class DeliveryChoice(models.TextChoices):
    EMAIL = "email", "Email"
    POST = "post", "Mail"


class DeliveryRequest(ScopedAppendOnlyModel):
    """An owner without a login asked the board for notices, statements and
    letters by email, or by mail again (D-NOLOGIN, owner 2026-12-17: "the
    board should be able to elect to move them to email if they ask the
    board, but don't want an account"). Email notice needs the owner's
    consent (68 Pa.C.S. § 5308), so the request is kept: when and how they
    asked, the board's note, who recorded it. Append-only (model, trigger,
    grants); its outcome is a ``DeliveryRequestDecision``. Made only by
    community.delivery_requests."""

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="delivery_requests")
    choice = models.CharField(max_length=5, choices=DeliveryChoice.choices)
    # The email on record when it was recorded (where the email goes).
    email = models.EmailField(blank=True)
    asked_on = models.DateField()
    how = models.CharField(max_length=10, choices=DeliveryAskHow.choices)
    note = models.CharField(max_length=500)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    scope_person_path = "person"

    class Meta:
        ordering = ["-recorded_at", "-id"]

    def __str__(self) -> str:
        return f"Delivery request #{self.pk}"


class DeliveryOutcome(models.TextChoices):
    APPROVED = "approved", "Approved"
    REFUSED = "refused", "Refused"
    WITHDRAWN = "withdrawn", "Withdrawn"


class DeliveryRequestDecision(ScopedAppendOnlyModel):
    """The outcome of a ``DeliveryRequest`` (append-only): approved (the
    choice applied), refused with a reason, or withdrawn by whoever
    recorded it. ``alone``: the basis when one board member completed it
    (the approval rule's "one board member", setup mode, sole board member)."""

    request = models.OneToOneField(
        DeliveryRequest, on_delete=models.PROTECT, related_name="decision"
    )
    outcome = models.CharField(max_length=10, choices=DeliveryOutcome.choices)
    note = models.CharField(max_length=500, blank=True)
    alone = models.CharField(max_length=12, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(default=timezone.now)

    scope_person_path = "request__person"

    class Meta:
        ordering = ["-decided_at", "-id"]

    def __str__(self) -> str:
        return f"Delivery request decision #{self.pk}"


class BoardSeatNomination(NeverDeleteMixin, ScopedModel):
    """A proposed board seat waiting for a second board member (decision D21).
    On approval the seat is recorded by the approver."""

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    seat_type = models.CharField(max_length=24, choices=SeatType.choices)
    term_start = models.DateField()
    term_end = models.DateField(null=True, blank=True)
    citation = models.CharField(max_length=200, blank=True)
    nominated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    nominated_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(max_length=16, choices=NominationOutcome.choices, blank=True)
    seat = models.OneToOneField(
        BoardSeat, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["-nominated_at", "-id"]

    def __str__(self) -> str:
        return f"Board seat nomination #{self.pk}"

    @property
    def is_open(self) -> bool:
        return not self.outcome


# --- Common-area reservations (Milestone 4, optional feature "reservations") ---------


class TimeRange(Func):
    """Postgres tstzrange(start, end, '[)') - for the no-double-booking constraint."""

    function = "TSTZRANGE"
    output_field = DateTimeRangeField()


class ReservationSettings(models.Model):
    """Booking rules for one common area, set by the board. Where a rule comes
    from the Declaration or the Rules and Regulations, ``citation`` says where.
    Fees and deposits are shown to owners as text only: nothing is charged
    here."""

    area = models.OneToOneField(
        CommonArea, on_delete=models.PROTECT, related_name="reservation_settings"
    )
    bookable = models.BooleanField(default=False)
    needs_approval = models.BooleanField(
        default=True, help_text="A board member or the manager confirms each booking."
    )
    max_hours = models.PositiveSmallIntegerField(null=True, blank=True)
    advance_days = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="How far ahead a booking may be made."
    )
    monthly_limit_per_lot = models.PositiveSmallIntegerField(null=True, blank=True)
    fee_cents = models.BigIntegerField(null=True, blank=True)
    deposit_cents = models.BigIntegerField(null=True, blank=True)
    allow_authorized = models.BooleanField(
        default=False, help_text="Household members on an account may book."
    )
    allow_tenants = models.BooleanField(default=False, help_text="Tenants may book.")
    terms = models.TextField(blank=True, help_text="Rules owners agree to, shown when booking.")
    citation = models.CharField(max_length=200, blank=True, help_text='e.g. "Rules §4.2"')
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)
    history = HistoricalRecords()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(fee_cents__isnull=True) | Q(fee_cents__gte=0))
                & (Q(deposit_cents__isnull=True) | Q(deposit_cents__gte=0)),
                name="reservation_settings_money_not_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"Booking rules for area #{self.area_id}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Booking rules are changed, never deleted (history is kept).")


class ReservationState(models.TextChoices):
    PENDING = "pending", "Waiting for approval"
    CONFIRMED = "confirmed", "Confirmed"
    DECLINED = "declined", "Declined"
    CANCELLED = "cancelled", "Canceled"


OPEN_RESERVATION_STATES = (ReservationState.PENDING, ReservationState.CONFIRMED)


class Reservation(NeverDeleteMixin, ScopedModel):
    """One booking of a common area for one lot. Change only through
    community.reservations. Two confirmed bookings of one area can never
    overlap: the database refuses it."""

    area = models.ForeignKey(CommonArea, on_delete=models.PROTECT, related_name="reservations")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="reservations")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    purpose = models.CharField(max_length=200, blank=True)
    state = models.CharField(
        max_length=10, choices=ReservationState.choices, default=ReservationState.PENDING
    )
    created_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    note = models.TextField(blank=True, help_text="Reason for declining or canceling.")
    # Owner 2026-12-04 (0.72.0): booked by a committee member for that
    # committee's event. The member's home is still recorded (who to contact)
    # but the booking never counts against that home's monthly limit.
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Owner 2026-12-04 (0.72.0): a committee booking names one of the
    # committee's own upcoming Social events (bookings made before this stay
    # without one). When the event is canceled the booking is flagged for the
    # board (``event_cancelled_at``), never removed; the board cancels it or
    # keeps it (which clears the flag).
    event = models.ForeignKey(
        "comms.Event", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    event_cancelled_at = models.DateTimeField(null=True, blank=True)
    history = HistoricalRecords()

    objects = ScopedQuerySet.as_manager()
    scope_lot_path = "lot"
    # Own matters (D65)
    conflict_user_fields = ("requested_by",)
    conflict_noun = "booking"

    class Meta:
        ordering = ["starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(ends_at__gt=F("starts_at")), name="reservation_ends_after_start"
            ),
            ExclusionConstraint(
                name="reservation_no_double_booking",
                expressions=[
                    (F("area"), RangeOperators.EQUAL),
                    (TimeRange("starts_at", "ends_at"), RangeOperators.OVERLAPS),
                ],
                condition=Q(state="confirmed"),
            ),
        ]

    def __str__(self) -> str:
        return f"Booking #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """Owners and household members see their lot's bookings from their own
        time there; anyone sees the bookings they made themselves."""
        from core.scoping import owner_era_q

        condition = owner_era_q(roles)
        if roles.filer_user_id is not None:
            condition |= Q(requested_by_id=roles.filer_user_id)
        return queryset.filter(condition)

    @property
    def is_open(self) -> bool:
        return self.state in OPEN_RESERVATION_STATES


# --- Retention of former owners' contact details (Milestone 4) -----------------------


class RetentionRun(AppendOnlyModel):
    """One run of the contact-details retention rule: counts only, never
    names. Append-only (see migration)."""

    ran_at = models.DateTimeField(default=timezone.now)
    ran_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    days = models.PositiveIntegerField()
    people = models.PositiveIntegerField(default=0)
    profiles_cleared = models.PositiveIntegerField(default=0)
    methods_removed = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-ran_at", "-id"]

    def __str__(self) -> str:
        return f"Retention run #{self.pk}"


class SetupStepRecord(AppendOnlyModel):
    """Community setup wizard progress (D51): a run started, a step completed
    or skipped, a run finished. Append-only; the latest row per step of a run
    is its state. Run numbers count up from 1 ("Run setup again" starts the
    next one). Holds no setting values: those stay in their own records."""

    class Action(models.TextChoices):
        STARTED = "started", "Run started"
        COMPLETED = "completed", "Step completed"
        SKIPPED = "skipped", "Step skipped"
        FINISHED = "finished", "Run finished"

    run = models.PositiveIntegerField()
    step = models.CharField(max_length=40, blank=True)
    action = models.CharField(max_length=10, choices=Action.choices)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["run", "at", "id"]
        constraints = [
            # Two board members pressing "Run setup again" at once get one run.
            models.UniqueConstraint(
                fields=["run"], condition=Q(action="started"), name="setup_run_started_once"
            ),
            models.UniqueConstraint(
                fields=["run"], condition=Q(action="finished"), name="setup_run_finished_once"
            ),
        ]

    def __str__(self) -> str:
        return f"Setup run {self.run}: {self.action} {self.step}".strip()


def _register_key(instance, filename):
    import uuid

    return f"register-imports/{uuid.uuid4().hex}"


class RegisterImport(NeverDeleteMixin, models.Model):
    """A home and owner register uploaded in the portal (D54). The file is
    private (random key, board only, streamed after a permission and scan
    check) and is removed by the board after the import, or automatically
    after ``REGISTER_IMPORT_FILE_DAYS``; this record of who, when and how
    many stays. Holds counts only, never names, emails or addresses."""

    class Kind(models.TextChoices):
        CSV = "csv", "CSV"
        XLSX = "xlsx", "Excel workbook"

    file = models.FileField(upload_to=_register_key, max_length=200, blank=True)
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
    # Numbers only: rows, lots_created, lots_filled, lots_left_alone, owners,
    # people_created, people_matched.
    counts = models.JSONField(default=dict, blank=True)
    file_removed_at = models.DateTimeField(null=True, blank=True)
    file_removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-uploaded_at", "-id"]

    def __str__(self) -> str:
        return f"Register import #{self.pk}"

    @property
    def has_file(self) -> bool:
        return bool(self.file) and self.file_removed_at is None


class RegisterImportScan(AppendOnlyModel):
    """A later malware scan of a register file ("Check again" after the
    scanner was unavailable). The newest row wins over the first result."""

    register_import = models.ForeignKey(
        RegisterImport, on_delete=models.PROTECT, related_name="scans"
    )
    result = models.CharField(max_length=16)
    scanner = models.CharField(max_length=50)
    scanned_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-scanned_at", "-id"]

    def __str__(self) -> str:
        return f"scan {self.result}"


# --- Owner help (D73) --------------------------------------------------------------------


class HelpText(AppendOnlyModel):
    """The board's own words added to a help page (D73). Every save is a new
    row; the newest row of a topic is shown, the rest are its history. Plain
    text with a little markdown, always escaped (community.help.render_text)."""

    topic = models.CharField(max_length=40)
    body = models.TextField(blank=True)
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    saved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["topic", "-saved_at", "-id"]
        indexes = [models.Index(fields=["topic", "-saved_at"], name="helptext_topic_newest")]

    def __str__(self) -> str:
        return f"help text #{self.pk}"


class HelpMark(AppendOnlyModel):
    """One login's own marks for the getting-started checklist (D73): the
    welcome page was shown, the governing documents were read, a page was
    opened from the checklist, a step (or the whole checklist) was hidden, the
    contact details were confirmed. Append-only and per login, like
    AnnouncementRead: read and written only for the signed-in user
    (community.checklist). Holds no content."""

    class Kind(models.TextChoices):
        WELCOME = "welcome", "Welcome page shown"
        DOCS_READ = "docs_read", "Governing documents read"
        OPENED = "opened", "Opened from the checklist"
        DISMISSED = "dismissed", "Hidden from the checklist"
        CONFIRMED = "confirmed", "Confirmed from the checklist"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    key = models.CharField(max_length=40, blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "kind", "key"], name="helpmark_once"),
        ]

    def __str__(self) -> str:
        return f"help mark #{self.pk}"


# --- Governing documents read into the setup wizard (D103) -------------------------------


class GoverningSource(AppendOnlyModel):
    """Which library document is the Declaration, the Bylaws, the Rules and
    Regulations or an amendment, for the setup wizard's "Governing
    documents" step (D103). Append-only: choosing another document is a new
    ADDED row (the newest one of a kind wins; amendments add up), taking one
    off the list is a REMOVED row. The file itself stays in the document
    library (its versions, scans and visibility)."""

    class Kind(models.TextChoices):
        DECLARATION = "declaration", "Declaration"
        BYLAWS = "bylaws", "Bylaws"
        RULES = "rules", "Rules and Regulations"
        AMENDMENT = "amendment", "Amendment"

    class Action(models.TextChoices):
        ADDED = "added", "Added"
        REMOVED = "removed", "Removed"

    kind = models.CharField(max_length=12, choices=Kind.choices)
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    action = models.CharField(max_length=8, choices=Action.choices, default=Action.ADDED)
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"governing source #{self.pk}"


class DocumentReading(models.Model):
    """One reading of the governing documents by Gemini (D103), a background
    job. Only its progress changes (queued, running, done, failed); what it
    proposed is in RuleProposal (append-only). Counts and a safe error only,
    never document text."""

    class State(models.TextChoices):
        QUEUED = "queued", "Waiting to start"
        RUNNING = "running", "Reading"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    state = models.CharField(max_length=8, choices=State.choices, default=State.QUEUED)
    error = models.CharField(max_length=200, blank=True)
    # What was read: [{"kind", "document_id", "version_id", "pages", "text", "sent"}]
    # (ids, counts and flags only).
    documents = models.JSONField(default=list, blank=True)
    proposed = models.PositiveIntegerField(default=0)
    dropped = models.PositiveIntegerField(default=0)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"document reading #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Readings are kept.")


class RuleProposal(AppendOnlyModel):
    """What a reading proposes for one governing rule, checked server side
    (D103): a known rule key, a value that passes the rule's own input rules
    and limits, the document, section and page it came from, a short quote
    and whether the quote was found in the document's text. Never applied on
    its own: a person confirms, edits or rejects it (RuleProposalDecision).
    Append-only: a proposal is never changed."""

    class QuoteCheck(models.TextChoices):
        FOUND = "found", "Quote found on that page"
        OTHER_PAGE = "other_page", "Quote found on another page"
        NOT_FOUND = "not_found", "Quote not found in the document"
        NO_TEXT = "no_text", "No text in the document to check the quote against"

    reading = models.ForeignKey(DocumentReading, on_delete=models.PROTECT, related_name="proposals")
    key = models.CharField(max_length=64)
    value = models.CharField(max_length=200)  # the stored form, already validated
    source_kind = models.CharField(max_length=12, choices=GoverningSource.Kind.choices)
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    section = models.CharField(max_length=80, blank=True)
    page = models.PositiveIntegerField(null=True, blank=True)
    quote = models.CharField(max_length=300, blank=True)
    quote_check = models.CharField(max_length=10, choices=QuoteCheck.choices)
    confidence = models.PositiveSmallIntegerField(default=0)  # 0-100
    citation = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["key", "-confidence", "id"]
        constraints = [
            models.UniqueConstraint(fields=["reading", "key"], name="ruleproposal_one_per_rule"),
            models.CheckConstraint(
                condition=Q(confidence__lte=100), name="ruleproposal_confidence_0_100"
            ),
        ]

    def __str__(self) -> str:
        return f"rule proposal #{self.pk}"

    @property
    def quote_verified(self) -> bool:
        return self.quote_check in (self.QuoteCheck.FOUND, self.QuoteCheck.OTHER_PAGE)


class RuleProposalDecision(AppendOnlyModel):
    """A person's decision on one proposal (D103): confirmed as proposed,
    edited then confirmed (the value and citation saved), or rejected. One
    per proposal (unique), append-only. The rule itself is saved through
    ``services.set_rule`` in the same transaction."""

    class Action(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        EDITED = "edited", "Edited, then confirmed"
        REJECTED = "rejected", "Rejected"

    proposal = models.OneToOneField(RuleProposal, on_delete=models.PROTECT, related_name="decision")
    action = models.CharField(max_length=10, choices=Action.choices)
    value = models.CharField(max_length=200, blank=True)
    citation = models.CharField(max_length=200, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]

    def __str__(self) -> str:
        return f"rule proposal decision #{self.pk}"


# --- Community vendor reviews (D140): community/models_vendor_reviews.py ----------------------
from community.models_vendor_reviews import *  # noqa: E402, F403


class WelcomeLetterVersion(AppendOnlyModel):
    """The board's wording of the formal welcome letter (owner 2026-12-01,
    D157). Every save is a new row; the newest is used, the rest are its
    history. Plain text with {placeholders} (community.welcome_letter), never
    interpreted otherwise."""

    class Kind(models.TextChoices):
        # B084 (owner 2026-12-08): owners of record get the owner letter;
        # household members and tenants at a home get their own wording.
        OWNER = "owner", "Welcome letter"
        HOUSEHOLD = "household", "Welcome letter for household members"
        # Owners who already lived here when the portal opened (catch-up #664).
        LAUNCH = "launch", "First letter for owners already here"

    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.OWNER)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField()
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    saved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-saved_at", "-id"]

    def __str__(self) -> str:
        return f"welcome letter version #{self.pk}"


class MergeHow(models.TextChoices):
    AT_ONCE = "at_once", "At once (no sign-in and no history)"
    SECOND = "second", "Approved by a second board member"
    ALONE = "alone", "Approved alone in initial setup mode"


class MergeAction(models.TextChoices):
    MERGE = "merge", "Merge"
    UNMERGE = "unmerge", "Undo a merge"


class PersonMerge(ScopedAppendOnlyModel):
    """One merge of a duplicate Person into a keeper, or its undo (D-MERGE,
    owner 2026-12-02). ``moved`` lists exactly what moved, by ids
    (``[{"kind": ..., "from": id, "to": id}, ...]``, plus contact details
    copied), so an undo moves back exactly that. Append-only (model,
    trigger, grants); made only by community.merges."""

    action = models.CharField(max_length=8, choices=MergeAction.choices)
    duplicate = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    keeper = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    undoes = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="undone_by"
    )
    how = models.CharField(max_length=8, choices=MergeHow.choices)
    # Whether the merge needed a second board member (its undo follows the
    # same rule).
    needs_second = models.BooleanField(default=True)
    moved = models.JSONField(default=list, blank=True)
    proposal = models.ForeignKey(
        "PersonMergeProposal", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    done_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-done_at", "-id"]

    def __str__(self) -> str:
        return f"Person merge #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()  # board pages only (person.merge)


class PersonMergeProposal(NeverDeleteMixin, ScopedModel):
    """A merge (or an undo) one board member proposed, waiting for a second
    board member (D-MERGE). Decided once: approved, declined or withdrawn."""

    action = models.CharField(max_length=8, choices=MergeAction.choices)
    duplicate = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    keeper = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    merge = models.ForeignKey(
        PersonMerge, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    proposed_at = models.DateTimeField(default=timezone.now)
    outcome = models.CharField(max_length=10, blank=True)  # approved, declined, withdrawn
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()

    class Meta:
        ordering = ["-proposed_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["duplicate"],
                condition=Q(outcome=""),
                name="person_merge_one_waiting_per_duplicate",
            ),
        ]

    def __str__(self) -> str:
        return f"Person merge proposal #{self.pk}"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()  # board pages only (person.merge)


class LotMapSettings(models.Model):
    """The lot map's street names (owner 2026-12-10). The lot shapes are the
    portal's own drawing (``community/lot_map_layout.json``); the board types
    the real street names here, so none are kept in the code. The newest row
    is used; each save adds a row, so the history is kept."""

    street_names = models.JSONField(default=dict, blank=True)
    saved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    saved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-saved_at", "-id"]

    def __str__(self) -> str:
        return f"lot map settings #{self.pk}"


# --- The help assistant (D-ASSISTANT): community/models_assistant.py ---------------------------
from community.models_assistant import *  # noqa: E402, F403

# --- The Community guide (D-COMMUNITY-GUIDE): community/models_guide.py -----------------------
from community.models_guide import *  # noqa: E402, F403

# --- Text read from scanned governing documents (D-SCAN-TEXT): community/models_scantext.py ---
from community.models_scantext import *  # noqa: E402, F403


class OwnerSetupProgress(ScopedModel):
    """The owner setup wizard (D-OWNER-SETUP, owner 2026-12-19): which steps a
    person has done, never what they chose (the choices live where they
    always do: notices, texts, autopay, the helper). The board's Owner setup
    table on Roll-out reads this; one reminder goes a week after stopping."""

    person = models.OneToOneField(Person, on_delete=models.PROTECT, related_name="owner_setup")
    started_at = models.DateTimeField(default=timezone.now)
    home_at = models.DateTimeField(null=True, blank=True)
    reach_at = models.DateTimeField(null=True, blank=True)
    pay_at = models.DateTimeField(null=True, blank=True)
    helper_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    last_step_at = models.DateTimeField(default=timezone.now)
    reminded_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["-last_step_at", "-id"]

    def __str__(self) -> str:
        return f"Owner setup #{self.pk}"
