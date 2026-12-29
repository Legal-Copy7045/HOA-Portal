"""Electronic signatures in the portal (D121). Imported by documents.models.

An envelope (``SignatureEnvelope``) is one document version sent to a list
of signers (``SignerSlot``). What happens to it is a list of events
(``SignatureEvent``: sent, signed, declined, signer replaced, reminded,
cancelled, completed). The signed PDF (the original, a certificate of
completion page and a footer on every page, sealed when the portal has a
signing certificate) is filed in the library and recorded once in
``SignedDocument`` with its SHA-256.

All four are append-only (model, database trigger, runtime grants): a slot is
replaced by a new slot that points at it, a decision is a new event, and a
changed document is a new envelope that names the one it supersedes. The
envelope's state is read from its events, never stored.

``AdoptedSignature`` (D-ESIGN-ART) is a signer's signature picture: a
handwriting style of their name or drawn on the pad, append-only like the
rest; a signature event names the one it was given with.

``StandingAcknowledgement`` is configuration (with its change history): the
documents every newly seated board member is sent to sign.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone
from simple_history.models import HistoricalRecords

from core.append_only import AppendOnlyModel, ScopedAppendOnlyModel
from core.capacity import SigningCapacityFields


class EnvelopeKind(models.TextChoices):
    GENERAL = "general", "Document to sign"
    CONFLICT_OF_INTEREST = "coi", "Annual conflict-of-interest disclosure"
    CODE_OF_CONDUCT = "conduct", "Code of conduct"
    CONFIDENTIALITY = "confidentiality", "Confidentiality agreement"
    POLICY = "policy", "Acknowledgment of an adopted policy or resolution"
    MINUTES = "minutes", "Minutes sign-off"


class SigningOrder(models.TextChoices):
    ANY = "any", "Any order"
    SEQUENTIAL = "sequential", "One after another, in the order listed"


class ChosenAs(models.TextChoices):
    PERSON = "person", "By name"
    OFFICE = "office", "By office"
    BOARD = "board", "All board members"
    COMMITTEE = "committee", "All members of a committee"
    REPLACEMENT = "replacement", "Replacement signer"


class SignatureEnvelope(AppendOnlyModel):
    ref = models.CharField(max_length=16, unique=True)
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=16, choices=EnvelopeKind.choices)
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    # The exact bytes every signer is shown, and how many pages they have.
    original_sha256 = models.CharField(max_length=64)
    original_pages = models.PositiveIntegerField()
    order = models.CharField(max_length=12, choices=SigningOrder.choices)
    due_on = models.DateField(null=True, blank=True)
    # Shown to the signers on the signing page; never in the audit log.
    message = models.TextField(blank=True, max_length=2000)
    share_with_owners = models.BooleanField(default=False)
    # How the signatures' places were chosen, for a changed document: one of
    # esign.SPOT_PRESETS, or esign_place.PLACE when clicked on the pages.
    spot_choice = models.CharField(max_length=12, blank=True)
    # A changed document is a new envelope; the earlier one is cancelled and
    # its signatures do not carry over.
    supersedes = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="superseded_by"
    )
    # Standing acknowledgements sent to a newly seated board member.
    seat = models.ForeignKey(
        "community.BoardSeat", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    standing = models.ForeignKey(
        "documents.StandingAcknowledgement",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="envelopes",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["seat", "standing"],
                condition=models.Q(seat__isnull=False, standing__isnull=False),
                name="esign_one_standing_envelope_per_seat",
            ),
            models.CheckConstraint(
                condition=models.Q(original_pages__gt=0), name="esign_original_has_pages"
            ),
        ]

    def __str__(self) -> str:
        return f"Signing {self.ref}"


class SignerSlot(ScopedAppendOnlyModel):
    scope_person_path = "person"

    envelope = models.ForeignKey(SignatureEnvelope, on_delete=models.PROTECT, related_name="slots")
    position = models.PositiveSmallIntegerField()
    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    # The login that must sign (nobody signs for someone else).
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    chosen_as = models.CharField(max_length=12, choices=ChosenAs.choices)
    # Chosen by office: the office it was resolved from on the send date.
    office = models.CharField(max_length=16, blank=True)
    committee = models.ForeignKey(
        "governance.Committee", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # A replacement points at the slot it replaces; each slot is replaced at
    # most once (a later replacement replaces the replacement).
    replaces = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="replaced_by"
    )
    reason = models.CharField(max_length=300, blank=True)
    # D-ESIGN-ART: where this signer's signature picture is stamped on the
    # original (page from 1; a box in points from the page's bottom-left
    # corner), fixed when sent. None: on the certificate page only.
    spot_page = models.PositiveIntegerField(null=True, blank=True)
    spot_x = models.FloatField(null=True, blank=True)
    spot_y = models.FloatField(null=True, blank=True)
    spot_w = models.FloatField(null=True, blank=True)
    spot_h = models.FloatField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(spot_page__isnull=True)
                | (
                    models.Q(spot_page__gte=1)
                    & models.Q(spot_x__gte=0)
                    & models.Q(spot_y__gte=0)
                    & models.Q(spot_w__gt=0)
                    & models.Q(spot_h__gt=0)
                ),
                name="esign_slot_spot_complete",
            ),
        ]

    def __str__(self) -> str:
        return f"Signer slot #{self.pk}"

    @property
    def spot(self):
        if self.spot_page is None:
            return None
        return (self.spot_page, self.spot_x, self.spot_y, self.spot_w, self.spot_h)


class SignatureStyle(models.TextChoices):
    DANCING = "dancing", "Flowing script"
    VIBES = "vibes", "Formal script"
    ALLURA = "allura", "Elegant script"
    CAVEAT = "caveat", "Everyday handwriting"
    DRAWN = "drawn", "Drawn by hand"
    REMOVED = "removed", "No saved signature"


class AdoptedSignature(ScopedAppendOnlyModel):
    """A signer's signature picture (D-ESIGN-ART): their name in a bundled
    handwriting style, or drawn on the signing pad, drawn by the portal
    (``documents.signature_art``) and kept as a PNG. Append-only: changing
    it on My profile adds a row (the newest is the one in use, "removed"
    clears it), so a signature already given keeps the exact picture it was
    given with."""

    scope_person_path = "person"

    person = models.ForeignKey("community.Person", on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    style = models.CharField(max_length=10, choices=SignatureStyle.choices)
    # The name written, for a style (the name the portal had then).
    name_text = models.CharField(max_length=80, blank=True)
    png = models.BinaryField(max_length=400_000, blank=True)
    width_px = models.PositiveIntegerField(default=0)
    height_px = models.PositiveIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    # Kept as the person's saved signature (My profile), or made for one
    # signature only ("use just this once").
    saved = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(style="removed") | ~models.Q(sha256=""),
                name="esign_adopted_has_picture",
            ),
        ]

    def __str__(self) -> str:
        return f"Adopted signature #{self.pk}"


class EventKind(models.TextChoices):
    SENT = "sent", "Sent for signature"
    SIGNED = "signed", "Signed"
    DECLINED = "declined", "Declined"
    REPLACED = "replaced", "Signer replaced"
    REMINDED = "reminded", "Reminder sent"
    CANCELLED = "cancelled", "Canceled"
    COMPLETED = "completed", "Completed"


class SignMethod(models.TextChoices):
    PASSKEY = "passkey", "Passkey"
    AUTHENTICATOR = "authenticator", "Authenticator app"
    # D168 (owner, 2026-12-01): signing needs only the signed-in session
    # (sign-in itself is always strong); a fresh check, when there was one,
    # is still recorded as the method above.
    SESSION = "session", "Signed-in session (strong sign-in)"


class SignatureEvent(AppendOnlyModel, SigningCapacityFields):
    """D142: a signature also keeps the capacity it was given in ("signing
    as": the office held that day with the association's name, "Director",
    or the committee), fixed at signing; blank on signatures made before."""

    envelope = models.ForeignKey(SignatureEnvelope, on_delete=models.PROTECT, related_name="events")
    slot = models.ForeignKey(
        SignerSlot, null=True, blank=True, on_delete=models.PROTECT, related_name="events"
    )
    kind = models.CharField(max_length=12, choices=EventKind.choices)
    # None: the portal itself (an automatic reminder, the completion).
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    at = models.DateTimeField(default=timezone.now)
    # A signature: the full name typed, the consent wording's version, the
    # second factor confirmed just before, the office held that day, and the
    # SHA-256 of the exact bytes shown. No IP address is kept.
    typed_name = models.CharField(max_length=150, blank=True)
    consent_version = models.CharField(max_length=20, blank=True)
    method = models.CharField(max_length=16, choices=SignMethod.choices, blank=True)
    office_label = models.CharField(max_length=60, blank=True)
    original_sha256 = models.CharField(max_length=64, blank=True)
    # D-ESIGN-ART: the signature picture given with it (None: typed name only,
    # as every signature before it).
    adopted = models.ForeignKey(
        AdoptedSignature, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # A decline, replacement or cancellation: why.
    reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            # One outcome per slot, and one end per envelope.
            models.UniqueConstraint(
                fields=["slot"],
                condition=models.Q(kind__in=["signed", "declined"]),
                name="esign_one_outcome_per_slot",
            ),
            models.UniqueConstraint(
                fields=["envelope"],
                condition=models.Q(kind__in=["completed", "cancelled"]),
                name="esign_one_end_per_envelope",
            ),
            models.CheckConstraint(
                condition=~models.Q(kind="signed")
                | (
                    models.Q(slot__isnull=False)
                    & ~models.Q(typed_name="")
                    & ~models.Q(method="")
                    & ~models.Q(original_sha256="")
                ),
                name="esign_signature_complete",
            ),
        ]

    def __str__(self) -> str:
        return f"Signature event #{self.pk}"


class SignedDocument(AppendOnlyModel):
    envelope = models.OneToOneField(
        SignatureEnvelope, on_delete=models.PROTECT, related_name="signed"
    )
    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64, db_index=True)
    pages = models.PositiveIntegerField()
    sealed = models.BooleanField(default=False)
    # SHA-256 of the sealing certificate (DER), when sealed.
    seal_certificate_sha256 = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"Signed document #{self.pk}"


class SignedCopy(AppendOnlyModel):
    """The one copy of a completed signing made later without its certificate
    page (D-ONE-SHEET-UPLOADS), from the same original and signatures. The first
    signed file stays as it was filed; Verify knows both."""

    signed = models.OneToOneField(SignedDocument, on_delete=models.PROTECT, related_name="short")
    version = models.ForeignKey(
        "documents.DocumentVersion", on_delete=models.PROTECT, related_name="+"
    )
    sha256 = models.CharField(max_length=64, db_index=True)
    pages = models.PositiveIntegerField()
    sealed = models.BooleanField(default=False)
    seal_certificate_sha256 = models.CharField(max_length=64, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"Signed copy #{self.pk}"


class StandingAcknowledgement(models.Model):
    """A library document every newly seated board member is asked to sign
    (code of conduct, confidentiality agreement, ...). Switched off, not
    deleted; its change history is kept."""

    document = models.ForeignKey("documents.Document", on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=16, choices=EnvelopeKind.choices)
    active = models.BooleanField(default=True)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    added_at = models.DateTimeField(default=timezone.now)
    history = HistoricalRecords()

    class Meta:
        ordering = ["kind", "id"]

    def __str__(self) -> str:
        return f"Standing acknowledgment #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Standing acknowledgments are switched off, never deleted.")
