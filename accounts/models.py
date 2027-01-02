"""Login accounts.

A ``User`` is only a login. Community identity (name, ownerships, seats,
roles) lives on ``community.Person``, linked one-to-one (decision D1). Users
are never deleted; deactivate them instead, so audit history stays intact.
"""

from datetime import timedelta

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel, ScopedAppendOnlyQuerySet
from core.scoping import ScopedModel, ScopedQuerySet


def normalize_email_address(email: str) -> str:
    return (email or "").strip().lower()


class UserManager(BaseUserManager["User"]):
    use_in_migrations = True

    def create_user(self, email: str, password: str | None = None, **extra) -> "User":
        if not email:
            raise ValueError("An email address is required")
        user = self.model(email=normalize_email_address(email), **extra)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, email: str, password: str | None = None, **extra) -> "User":
        """Local development only: Django admin is disabled in production (D9)."""
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        return self.create_user(email, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField(max_length=254, unique=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now)
    # Bumping this signs the user out of every session (assisted reset, D5).
    session_generation = models.PositiveIntegerField(default=0)
    # "Explain finance words" (owner 2026-12-02, D-TERMS): a display choice
    # of this login, remembered on every device; never a permission.
    explain_finance_terms = models.BooleanField(default=True, db_default=True)
    # Appearance (D182): this login's light / dark / system mode and colour
    # scheme, remembered on every device; never a permission. An empty scheme
    # means the community default (Settings -> Look and features).
    theme_mode = models.CharField(max_length=6, default="system", db_default="system")
    color_scheme = models.CharField(max_length=20, blank=True, default="", db_default="")
    # The help assistant's helper (D-HELPERS): this login's own pick (a key of
    # community.helpers.HELPERS), empty for the community's default; and whether
    # the first-use question ("pick a different friend?") has been answered.
    # A display choice, never a permission.
    helper = models.CharField(max_length=20, blank=True, default="", db_default="")
    helper_asked = models.BooleanField(default=False, db_default=False)
    # Units for the weather (D-WEATHER-WIDGET, owner 2026-12-19: "give options in my profile
    # for units of measure", "Make them independent, C shouldn't mean kph"): temperature and
    # wind speed chosen separately; US units by default. A display choice, never a permission.
    temp_unit = models.CharField(max_length=2, default="f", db_default="f")
    wind_unit = models.CharField(max_length=4, default="mph", db_default="mph")
    # The Inbox's sort this login chose last (D-INBOX-SORT, a key of comms.inbox_list.SORTS);
    # empty until they choose one: each view's own order. A display choice, never a permission.
    inbox_sort = models.CharField(max_length=6, blank=True, default="", db_default="")

    objects = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("email"), name="accounts_user_email_ci_unique"),
        ]

    def __str__(self) -> str:
        return f"User #{self.pk}"

    def save(self, *args, **kwargs) -> None:
        self.email = normalize_email_address(self.email)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Users are never deleted; set is_active=False instead.")

    def _get_session_auth_hash(self, secret=None):
        # Django checks this on every request; any change ends existing sessions.
        from django.utils.crypto import salted_hmac

        return salted_hmac(
            "accounts.User.session",
            f"{self.password}:{self.session_generation}",
            secret=secret,
            algorithm="sha256",
        ).hexdigest()


class InvitationQuerySet(ScopedQuerySet):
    def pending(self):
        now = timezone.now()
        return self.filter(accepted_at__isnull=True, revoked_at__isnull=True, expires_at__gt=now)


class InvitationChannel(models.TextChoices):
    EMAIL = "email", "Email"
    PAPER = "paper", "Printed letter"
    # D-OWNER-SETUP (owner 2026-12-19): an owner who just signed up invites a
    # co-owner on record who has no email on file, typing the address; the
    # invitee proves the mailbox by opening the emailed link.
    COOWNER = "coowner", "Email from a co-owner"


class Invitation(ScopedModel):
    """An invitation for an existing Person to create their login (D4: grants nothing).

    The link token is generated when the email is sent; only its SHA-256 hash
    is stored. Re-sending generates a new token, invalidating the old link.
    """

    person = models.ForeignKey(
        "community.Person", on_delete=models.PROTECT, related_name="invitations"
    )
    email = models.EmailField(max_length=254)
    token_hash = models.CharField(max_length=64, blank=True, db_index=True)
    created_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    sent_at = models.DateTimeField(null=True, blank=True)
    send_count = models.PositiveSmallIntegerField(default=0)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_user = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Roll-out (0.55): how the invitation travels, when its link was first
    # opened, the last gentle reminder and, for a printed letter, when the
    # board recorded it as mailed.
    channel = models.CharField(
        max_length=8, choices=InvitationChannel.choices, default=InvitationChannel.EMAIL
    )
    opened_at = models.DateTimeField(null=True, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True)
    mailed_at = models.DateTimeField(null=True, blank=True)
    mailed_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # D-OWNER-SETUP (owner 2026-12-19): one printed letter and code per home.
    # Every owner of the home the letter covers has an invitation with the
    # same code; the owner who signs up picks their name and the others' close.
    letter_lot = models.ForeignKey(
        "community.Lot", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # The co-owner who sent a COOWNER invitation (their login).
    invited_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    # Hashes of this invitation's earlier links and codes (D-INVITE-WHY): someone who
    # opens one is told what happened to it (used, replaced, expired). They open nothing.
    past_hashes = models.JSONField(default=list, blank=True)
    PAST_HASHES_KEPT = 30

    objects = InvitationQuerySet.as_manager()
    scope_person_path = "person"

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Invitation #{self.pk}"

    def set_token_hash(self, new: str) -> None:
        """Change the link or code this invitation answers to ("" closes it), keeping
        the old one's hash to explain itself. Save ``token_hash`` and ``past_hashes``."""
        old = self.token_hash
        if old and old != new and old not in self.past_hashes:
            self.past_hashes = [*self.past_hashes, old][-self.PAST_HASHES_KEPT :]
        self.token_hash = new

    @property
    def status(self) -> str:
        if self.accepted_at:
            return "accepted"
        if self.revoked_at:
            return "revoked"
        if self.expires_at <= timezone.now():
            return "expired"
        return "pending" if self.sent_at else "queued"

    def delete(self, *args, **kwargs):
        raise PermissionError("Invitations are revoked, never deleted.")


class VerificationMethod(models.TextChoices):
    IN_PERSON = "in_person", "In person"
    PHONE_KNOWN_NUMBER = "phone_known_number", "Phone call to a number on file"
    VIDEO_CALL = "video_call", "Video call"
    OTHER = "other", "Other (explain to the approving board member)"


class MfaReset(ScopedModel):
    """Assisted reset after losing every authenticator (decision D5).

    Board member A starts it, a different board member B approves it. Approval
    removes the authenticators, signs the user out everywhere and produces a
    single-use enrollment code that B hands over out of band.
    """

    MAX_CODE_ATTEMPTS = 5

    subject = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    verification_method = models.CharField(max_length=24, choices=VerificationMethod.choices)
    started_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    started_at = models.DateTimeField(default=timezone.now)
    request_expires_at = models.DateTimeField()
    approved_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    code_hash = models.CharField(max_length=64, blank=True)
    code_expires_at = models.DateTimeField(null=True, blank=True)
    code_used_at = models.DateTimeField(null=True, blank=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "subject__person"

    class Meta:
        ordering = ["-started_at", "-id"]

    def __str__(self) -> str:
        return f"MFA reset #{self.pk}"

    @property
    def status(self) -> str:
        now = timezone.now()
        if self.cancelled_at:
            return "cancelled"
        if self.code_used_at:
            return "completed"
        if self.approved_at:
            if self.failed_attempts >= self.MAX_CODE_ATTEMPTS:
                return "code_locked"
            return "awaiting_code" if self.code_expires_at > now else "code_expired"
        return "awaiting_approval" if self.request_expires_at > now else "expired"

    def delete(self, *args, **kwargs):
        raise PermissionError("Resets are canceled, never deleted.")


class AccessReview(AppendOnlyModel):
    """A board member confirmed they reviewed every login and its access
    (quarterly access review, Milestone 4). Counts only, no names.
    Append-only: a later review is a new row."""

    reviewed_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, related_name="+")
    reviewed_at = models.DateTimeField(default=timezone.now)
    logins = models.PositiveIntegerField(default=0)
    flagged = models.PositiveIntegerField(default=0)
    inactive = models.PositiveIntegerField(default=0, help_text="No sign-in for 90+ days.")
    without_mfa = models.PositiveIntegerField(default=0)
    sysadmins = models.PositiveIntegerField(default=0)
    managers = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-reviewed_at", "-id"]

    def __str__(self) -> str:
        return f"Access review #{self.pk}"


class RecoveryCancelledBy(models.TextChoices):
    PERSON = "person", "The person, on the recovery page"
    BOARD = "board", "A board member"
    SIGNED_IN = "signed_in", "The person signed in with their passkey or app"


class AccountRecovery(ScopedModel):
    """Self-service recovery of a lost authenticator, with a waiting period (D58).

    Only for ordinary logins (owners, account contacts, tenants, former
    owners); staff roles use the two-board-member reset (MfaReset). The wait
    and the post-recovery lock in effect when the request starts are stored
    on it, so a later change of the board's settings applies to new requests
    only. Never deleted: cancelled or completed.
    """

    subject = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    started_at = models.DateTimeField(default=timezone.now)
    wait_hours = models.PositiveSmallIntegerField()
    lock_hours = models.PositiveSmallIntegerField()
    ready_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    cancel_reason = models.CharField(max_length=12, choices=RecoveryCancelledBy.choices, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    # D104: set once, in the same transaction as the second board member's
    # approval (RecoveryShorteningDecision, append-only, the record of it).
    # Never earlier than the start plus the floor, never later than ready_at
    # (database check constraints); ready_at itself keeps the original wait.
    shortened_ready_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "subject__person"
    # Own matters (D65, D104): the subject, and anyone on their home or deed.
    conflict_user_fields = ("subject",)
    conflict_noun = "account recovery"

    class Meta:
        ordering = ["-started_at", "-id"]
        indexes = [models.Index(fields=["subject", "started_at"])]
        constraints = [
            models.CheckConstraint(
                name="accountrecovery_shortened_floor",
                condition=models.Q(shortened_ready_at__isnull=True)
                | models.Q(shortened_ready_at__gte=models.F("started_at") + timedelta(hours=1)),
            ),
            models.CheckConstraint(
                name="accountrecovery_shortened_earlier",
                condition=models.Q(shortened_ready_at__isnull=True)
                | models.Q(shortened_ready_at__lt=models.F("ready_at")),
            ),
        ]

    def __str__(self) -> str:
        return f"Account recovery #{self.pk}"

    @property
    def effective_ready_at(self):
        """When it can be finished: the original wait, or the shorter one two
        board members approved (D104)."""
        if self.shortened_ready_at and self.shortened_ready_at < self.ready_at:
            return self.shortened_ready_at
        return self.ready_at

    @property
    def shortened(self) -> bool:
        return self.effective_ready_at != self.ready_at

    @property
    def status(self) -> str:
        now = timezone.now()
        if self.cancelled_at:
            return "cancelled"
        if self.completed_at:
            return "completed"
        if now < self.effective_ready_at:
            return "waiting"
        return "ready" if now < self.expires_at else "expired"

    def conflict_of_interest(self, user) -> bool:
        """A household member: anyone who is today an owner, account contact
        or tenant of a home the subject is on, or was ever on a deed account
        with them (D104: nobody shortens a recovery in their own household)."""
        from core import conflicts, policy

        if self.subject_id is None:
            return False
        subject = policy.roles_for(self.subject)
        lots = subject.owned_lot_ids | subject.account_lot_ids | subject.tenant_lot_ids
        if conflicts.party_to_lots(user, lots):
            return True
        return bool(conflicts.deed_account_ids(user) & conflicts.deed_account_ids(self.subject))

    def conflict_message(self, actor) -> str:
        if actor is not None and actor.pk == self.subject_id:
            return "This is your own account: another board member handles it."
        return "This account recovery is in your own household: another board member handles it."

    @property
    def is_open(self) -> bool:
        return self.status in ("waiting", "ready")

    @property
    def lock_until(self):
        if not self.completed_at:
            return None
        from datetime import timedelta

        return self.completed_at + timedelta(hours=self.lock_hours)

    def delete(self, *args, **kwargs):
        raise PermissionError("Recoveries are canceled, never deleted.")


class IdentityCheck(models.TextChoices):
    """How a board member confirmed it is really the person (D104). A choice
    and a short note; never an ID number."""

    IN_PERSON = "in_person_photo_id", "In person, with photo ID"
    VIDEO_CALL = "video_call", "Video call, and I recognized them"
    PHONE_ON_FILE = "phone_on_file", "Phone call I placed to the number on file before the request"


class ShorteningDecisionKind(models.TextChoices):
    APPROVED = "approved", "Approved by a second board member"
    DECLINED = "declined", "Declined by a board member"
    WITHDRAWN = "withdrawn", "Withdrawn by the proposer"


class RecoveryShortening(ScopedAppendOnlyModel):
    """A board member's proposal to shorten a recovery's wait (D104).
    Append-only: its outcome is a RecoveryShorteningDecision."""

    recovery = models.ForeignKey(
        AccountRecovery, on_delete=models.PROTECT, related_name="shortenings"
    )
    proposed_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    proposed_at = models.DateTimeField(default=timezone.now)
    reason = models.CharField(max_length=300)
    identity_check = models.CharField(max_length=24, choices=IdentityCheck.choices)
    identity_note = models.CharField(max_length=200)
    expires_at = models.DateTimeField()

    scope_person_path = "recovery__subject__person"

    class Meta:
        ordering = ["-proposed_at", "-id"]

    def __str__(self) -> str:
        return f"Shorten the wait #{self.pk}"


class RecoveryShorteningDecision(ScopedAppendOnlyModel):
    """The one outcome of a proposal (D104): approved (with the new time),
    declined or withdrawn. Append-only."""

    shortening = models.OneToOneField(
        RecoveryShortening, on_delete=models.PROTECT, related_name="decision"
    )
    decision = models.CharField(max_length=10, choices=ShorteningDecisionKind.choices)
    decided_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    decided_at = models.DateTimeField(default=timezone.now)
    # Approved only: the minimum in effect and the new time it can be finished.
    min_hours = models.PositiveSmallIntegerField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)

    scope_person_path = "shortening__recovery__subject__person"

    class Meta:
        ordering = ["-decided_at", "-id"]
        constraints = [
            models.CheckConstraint(
                name="shorteningdecision_approved_has_time",
                condition=~models.Q(decision="approved")
                | models.Q(ready_at__isnull=False, min_hours__gte=1),
            ),
        ]

    def __str__(self) -> str:
        return f"Shorten the wait decision #{self.pk}"


class RecoveryLinkPurpose(models.TextChoices):
    START = "start", "Start a recovery"
    FINISH = "finish", "Finish a recovery"


class RecoveryLink(ScopedModel):
    """A single-use emailed link for account recovery. Only the SHA-256 of the
    token is stored; the token itself exists only in the email."""

    subject = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    purpose = models.CharField(max_length=8, choices=RecoveryLinkPurpose.choices)
    recovery = models.ForeignKey(
        AccountRecovery, null=True, blank=True, on_delete=models.PROTECT, related_name="links"
    )
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "subject__person"

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Recovery link #{self.pk}"

    @property
    def usable(self) -> bool:
        return self.used_at is None and self.expires_at > timezone.now()

    def delete(self, *args, **kwargs):
        raise PermissionError("Recovery links expire, never deleted.")


# --- Phone sign-in codes (D164, owner 2026-12-01) -----------------------------------


class PhoneSignIn(ScopedModel):
    """A one-time code by text or voice call (Twilio Verify) as the second
    factor, an owner-approved exception to "strong authentication for
    everyone": only for logins whose only roles are homeowner-side
    (``accounts.phone_signin.eligible``), only while the board has the
    ``phone_signin`` feature on, and only while the login has no passkey or
    authenticator app. Board members and staff never enrol one.

    ``number`` is E.164. A number added or changed by a login that already had
    a way to sign in becomes usable only at ``usable_from`` (24 hours later);
    meanwhile ``previous_number`` (if any) keeps working. No code is ever
    stored: Twilio Verify makes and checks it."""

    user = models.OneToOneField(User, on_delete=models.PROTECT, related_name="phone_signin")
    number = models.CharField(max_length=16)
    usable_from = models.DateTimeField()
    previous_number = models.CharField(max_length=16, blank=True)
    # The last time a code to this number was approved (Lookup's
    # number-reassignment check asks "reassigned since?").
    last_verified_at = models.DateTimeField(null=True, blank=True)
    # The same for ``previous_number`` while the new one waits (Aikido #0):
    # each number's own date, so a code to one never moves the other's.
    previous_verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "user__person"

    def __str__(self) -> str:
        return f"Phone sign-in #{self.pk}"

    def usable_number(self, now=None) -> str:
        """The number codes go to now: the new one once its wait is over,
        else the previous one (or none while a first number waits)."""
        now = now or timezone.now()
        if self.usable_from <= now:
            return self.number
        return self.previous_number

    def verified_field(self, number: str) -> str:
        """The field holding when a code to ``number`` was last approved."""
        if number and number == self.previous_number and number != self.number:
            return "previous_verified_at"
        return "last_verified_at"


class PhoneCodeEventKind(models.TextChoices):
    SENT = "sent", "Code sent"
    CHECK_FAILED = "check_failed", "Wrong code"
    CHECK_OK = "check_ok", "Code accepted"
    REFUSED = "refused", "Number refused by the line check"
    # The daily "work waiting for your new role" notice (core/elevation.py).
    ROLE_NOTICE = "role_notice", "Role mail notice sent"


class PhoneCodeEvent(ScopedModel):
    """The counters behind the send and retry limits (per person and per
    client address). Never a number or a code; the client address only as a
    keyed hash. Rows older than two days are deleted (they are counters, not
    the audit, which records every send and sign-in separately)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=16, choices=PhoneCodeEventKind.choices)
    ip_hash = models.CharField(max_length=64, blank=True)
    at = models.DateTimeField(default=timezone.now, db_index=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "user__person"

    class Meta:
        indexes = [models.Index(fields=["ip_hash", "at"], name="accounts_phone_ip_at")]

    def __str__(self) -> str:
        return f"Phone code event #{self.pk}"


class AuthenticatorHold(ScopedModel):
    """A passkey or authenticator app added from a session whose second
    factor was a phone code (BUG-001/BUG-002, owner 2026-12-01; D164
    addendum). It does nothing for ``active_from`` (24 hours): it cannot be
    used to sign in, never counts as a second factor or for fresh checks, and
    never lifts the elevation guard; the person is told at once by email and
    text and may cancel it (which deletes the authenticator). For anyone
    holding (or held back from) a privileged role it lifts the elevation
    guard only once a second board member has confirmed it
    (``confirmed_by``). Never a secret: the authenticator holds those."""

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    authenticator = models.OneToOneField(
        "mfa.Authenticator", on_delete=models.CASCADE, related_name="phone_hold"
    )
    kind = models.CharField(max_length=20)
    created_at = models.DateTimeField(default=timezone.now)
    active_from = models.DateTimeField()
    confirmed_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "user__person"
    conflict_user_fields = ("user",)

    def __str__(self) -> str:
        return f"New sign-in method #{self.pk}"

    def conflict_of_interest(self, actor) -> bool:
        """Own matters (D65): a board member on the deed or account of the
        person's home never confirms their new sign-in method."""
        from core import conflicts, policy

        lots = conflicts._roles_lots(policy.held_roles(self.user))
        return bool(lots) and conflicts.party_to_lots(actor, lots)


class ReminderDismissal(models.Model):
    """One login's own "Don't remind me" for a reminder (backup sign-in
    method, 0.60.0): the reminder stays hidden from My items, the dashboard
    and the getting-started checklist for that login only. Keys come from the
    fixed list in ``accounts.reminders``; a row is deleted when the person
    turns the reminder back on. Read and written only for the signed-in login
    (never shown to anyone else); holds no content."""

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    key = models.CharField(max_length=40)
    dismissed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "key"], name="reminder_dismissal_once"),
        ]

    def __str__(self) -> str:
        return f"reminder dismissal #{self.pk}"


class LoginEventKind(models.TextChoices):
    """Suspend and remove a login (D-SUSPEND, owner 2026-12-03)."""

    SUSPENDED = "suspended", "Suspended"
    CONFIRMED = "confirmed", "Emergency suspension confirmed"
    LIFTED = "lifted", "Suspension lifted"
    AUTO_LIFTED = "auto_lifted", "Lifted automatically (not confirmed within 24 hours)"
    REMOVAL_PROPOSED = "removal_proposed", "Removal proposed"
    REMOVAL_APPROVED = "removal_approved", "Removed"
    REMOVAL_DECLINED = "removal_declined", "Removal declined"
    REMOVAL_LAPSED = "removal_lapsed", "Removal proposal lapsed (not approved within 7 days)"
    # One board member's agreement to lift a carried-over suspension whose
    # suspender is not known: a second board member lifts it (BUG-004).
    LIFT_AGREED = "lift_agreed", "Lift agreed (a second board member lifts it)"


class LoginReason(models.TextChoices):
    """Why a login is suspended or removed: a category, so emails and the
    audit never carry free text (the optional note stays on the page)."""

    COMPROMISED = "compromised", "It may be compromised (someone else may be using it)"
    MISUSE = "misuse", "It was misused"
    LEFT = "left", "They left the community or their role"
    ASKED = "asked", "They asked for it"
    DECEASED = "deceased", "They passed away"
    DUPLICATE = "duplicate", "It is a duplicate or a mistake"
    OTHER = "other", "Another reason (see the note)"


class LoginStatusEvent(ScopedAppendOnlyModel):
    """One step in a login's suspension or removal (D-SUSPEND): append-only
    (model, database trigger, runtime-role grants). A login's state is read
    from these rows (``accounts.suspension.state_of``); ``User.is_active`` is
    the switch the sign-in and every session check, kept in step with them
    in the same transaction.

    ``refers_to`` ties a confirmation, a lift or an automatic lift to the
    suspension, and a decision or a lapse to the removal proposal."""

    subject = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=20, choices=LoginEventKind.choices)
    reason = models.CharField(max_length=12, choices=LoginReason.choices, blank=True)
    note = models.CharField(max_length=300, blank=True)
    # An emergency suspension of a board or staff login lifts by itself at
    # ``expires_at`` unless a second board member confirms it.
    emergency = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True, blank=True)
    refers_to = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # None for the worker (automatic lift, lapse).
    by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # Completed alone in initial setup mode (D112; also a SoloApproval row).
    alone = models.BooleanField(default=False)
    # A suspension: whether it switched the login off. Lifting (by a person
    # or the worker) switches on only a login this suspension switched off,
    # never one that was already off (the break-glass lock, BUG-001).
    switched_off = models.BooleanField(default=False)
    # A suspension carried over a demo reseed whose suspender is not a kept
    # login: nobody counts as "not the suspender", so confirming it (and, at
    # the High level, lifting it) takes two board members (BUG-004).
    suspender_unknown = models.BooleanField(default=False)
    at = models.DateTimeField(default=timezone.now)

    objects = ScopedAppendOnlyQuerySet.as_manager()
    scope_person_path = "subject__person"

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["subject", "at"], name="login_event_subject_at")]

    def __str__(self) -> str:
        return f"Login event #{self.pk}"


from accounts.models_connector import *  # noqa: E402, F403  (D-CONNECTOR)
