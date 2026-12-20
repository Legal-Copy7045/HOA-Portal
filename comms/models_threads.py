"""Replies to several people on a thread (0.73.0, D-MULTI-REPLY, owner
2026-12-04). Imported into ``comms.models``; the services are
``comms.thread_people`` and ``comms.thread_anonymity``.

Every row here is append-only (model, DB trigger): a person or outside
address taken off a thread, a revoked reply code and anonymous mode switched
off are new rows, never edits. All rows are board-side records: owners reach
none of them through a scoped queryset (``scope_for_owner`` is empty); the
services read them with ``system_access`` after their own checks.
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


class ThreadParticipant(_BoardSideOnly):
    """A portal member (a person with a login) the board added to a thread's
    conversation who would not otherwise reach it (e.g. a neighbor on
    another home's request). They read the thread's public messages and
    post on it from the conversation page, never the item itself; internal
    notes never reach them. Ended by a ``ThreadParticipantEnd``."""

    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    subject_kind = models.CharField(max_length=24)
    subject_id = models.PositiveBigIntegerField()
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["added_at", "id"]
        indexes = [models.Index(fields=["subject_kind", "subject_id"])]

    def __str__(self) -> str:
        return f"thread participant #{self.pk}"


class ThreadParticipantEnd(_BoardSideOnly):
    """A participant taken off the thread (append-only)."""

    participant = models.OneToOneField(
        ThreadParticipant, on_delete=models.PROTECT, related_name="ended"
    )
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    ended_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"thread participant end #{self.pk}"


class ThreadOutsideCode(_BoardSideOnly):
    """An outside address on a thread and its own reply code (owner
    2026-12-04: "Their own reply code"): random, 12 characters from
    ``comms.inbox.CODE_ALPHABET`` (the same strength as a person's code),
    valid only for mail from ``address`` and only for this thread; revoked
    by a ``ThreadOutsideCodeRevoke``; it lapses ``OUTSIDE_CODE_DAYS`` after
    the last email the portal sent to it (``comms.thread_people``).
    ``person``: a person in People without a login (not a portal member);
    empty for a typed address. ``name``: how the board named the address
    (optional; shown to the owner side in place of the address, which the
    owner side never sees)."""

    code = models.CharField(max_length=12, unique=True)
    address = models.CharField(max_length=254)  # lower case
    address_hash = models.CharField(max_length=64, db_index=True)
    name = models.CharField(max_length=100, blank=True)
    person = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    subject_kind = models.CharField(max_length=24)
    subject_id = models.PositiveBigIntegerField()
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    issued_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["issued_at", "id"]
        indexes = [models.Index(fields=["subject_kind", "subject_id"])]

    def __str__(self) -> str:  # never the code or the address
        return f"outside reply code #{self.pk}"


class RevokeWhy(models.TextChoices):
    BOARD = "board", "Taken off by the board"
    STOP = "stop", "The address asked to stop"
    DISCARD = "discard", "A message from it was discarded as spam or phishing"


class ThreadOutsideCodeRevoke(_BoardSideOnly):
    """An outside reply code revoked (append-only): mail to it no longer
    lands, and nothing more is sent to the address from this thread.
    ``revoked_by`` is empty when the address itself asked to stop."""

    outside_code = models.OneToOneField(
        ThreadOutsideCode, on_delete=models.PROTECT, related_name="revoked"
    )
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    why = models.CharField(max_length=8, choices=RevokeWhy.choices, default=RevokeWhy.BOARD)
    revoked_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"outside reply code revoke #{self.pk}"


class ThreadDeliveryHow(models.TextChoices):
    PORTAL_NOTICE = "portal_notice", "Notice pointing to the portal"
    EMAIL_TEXT = "email_text", "Plain email with the message text"


class ThreadDeliveryOutcome(models.TextChoices):
    SENT = "sent", "Handed to the mail relay"
    REDIRECTED = "redirected", "Sent to testers only (test system)"
    FAILED = "failed", "Could not be sent"
    BOUNCING = "bouncing", "Not sent: the address bounces"


class ThreadDelivery(_BoardSideOnly):
    """One message sent to one recipient the board added to the thread
    (append-only): a participant (a portal notice, never the text) or an
    outside address (plain email with the text). Each recipient gets an
    email of their own, never a shared To or Cc list."""

    message = models.ForeignKey("comms.ThreadMessage", on_delete=models.PROTECT, related_name="+")
    participant = models.ForeignKey(
        ThreadParticipant, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    outside_code = models.ForeignKey(
        ThreadOutsideCode, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    how = models.CharField(max_length=16, choices=ThreadDeliveryHow.choices)
    # What became of it (recorded after the send); only ``sent`` renews an
    # outside code's lapse.
    outcome = models.CharField(
        max_length=10, choices=ThreadDeliveryOutcome.choices, default=ThreadDeliveryOutcome.SENT
    )
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["sent_at", "id"]
        indexes = [models.Index(fields=["outside_code", "sent_at"])]

    def __str__(self) -> str:
        return f"thread delivery #{self.pk}"


class ThreadAnonymity(_BoardSideOnly):
    """Anonymous mode on a thread switched on or off (append-only; the
    newest row wins). While on, and for every message written while it was
    on, the owner side and outside recipients see "Another Homeowner" in
    place of other homeowners' names; the board side still sees names.
    ``agreed_by``: the second board member when switching off needed one
    (High security level); ``alone``: completed alone in initial setup mode."""

    subject_kind = models.CharField(max_length=24)
    subject_id = models.PositiveBigIntegerField()
    on = models.BooleanField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    agreed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    alone = models.BooleanField(default=False)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "id"]
        indexes = [models.Index(fields=["subject_kind", "subject_id"])]

    def __str__(self) -> str:
        return f"thread anonymity #{self.pk} ({'on' if self.on else 'off'})"


class DiscardWhy(models.TextChoices):
    SPAM = "spam", "Spam"
    PHISHING = "phishing", "Phishing"


class ThreadMessageDiscard(_BoardSideOnly):
    """A message from an outside address or a participant discarded as spam
    or phishing by the board side (owner 2026-12-04): hidden from everyone
    off the board side, never deleted; the sender's outside code is
    revoked; ``blocked``: the sender's address was also blocked in the
    inbox (the inbox's own block rules)."""

    message = models.OneToOneField(
        "comms.ThreadMessage", on_delete=models.PROTECT, related_name="discarded"
    )
    why = models.CharField(max_length=8, choices=DiscardWhy.choices)
    blocked = models.BooleanField(default=False)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"thread message discard #{self.pk}"
