"""Board letters (D-LETTERS, owner 2026-12-21: "write letter, select
signatories, send for signing, mail out (via postgrid or print and mail)";
"don't send it for signing until the wording is agreed"). Imported by
documents.models.

A letter from the board to one person or company (a vendor, a management
company, the builder, or one owner). ``BoardLetter`` is the letter;
``BoardLetterVersion`` each wording of it (editing adds a version, so the
text a board member agreed is never changed under them); ``BoardLetterEvent``
what happened (comments, the wording agreed, sent for signing, mailed by the
print-and-mail service or by hand, emailed by the portal or by a person, put
aside); ``BoardLetterTracking`` where PostGrid says a mailed piece is. All are append-only
(model, database trigger, runtime grants); the letter's state is read from
its events, never stored.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class BoardLetter(AppendOnlyModel):
    ref = models.CharField(max_length=16, unique=True)  # "L-2026-001"
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Board letter {self.ref}"


class BoardLetterVersion(AppendOnlyModel):
    """One wording of the letter, exactly as written. ``sha256`` is over the
    canonical text (``documents.board_letters.canonical``) so an agreement is
    bound to the words agreed."""

    letter = models.ForeignKey(BoardLetter, on_delete=models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    recipient_name = models.CharField(max_length=120)
    # Street lines, then "City, ST 12345": at most six lines.
    recipient_address = models.TextField(max_length=400)
    subject = models.CharField(max_length=200)
    salutation = models.CharField(max_length=120, blank=True)
    body = models.TextField(max_length=12000)
    closing = models.CharField(max_length=60, default="Sincerely,")
    # "CERTIFIED AND REGULAR MAIL" printed beside the address.
    certified_note = models.BooleanField(default=False)
    # The writer says it has to go by mail: it is never sent, or marked as sent,
    # by email (D-LETTER-WAYS). A certified letter always does (``by_mail_only``).
    mail_only = models.BooleanField(default=False)
    # The owner the letter is to, and their home: their own choice, email or
    # paper, is offered. Ids only (as ``comms.CommunicationDelivery``); empty for
    # anyone else. Read only behind ``letters.view``.
    owner_person_id = models.PositiveBigIntegerField(null=True, blank=True)
    owner_lot_id = models.PositiveBigIntegerField(null=True, blank=True)
    # A PDF that goes behind the letter, signed and sent with it (D-MAIL-ATTACH).
    attachment = models.ForeignKey(
        "documents.MailAttachment",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # A letter that came as a finished PDF (D-ONE-PATH): exactly the file the board agrees
    # and signs, in the library. ``body`` is empty then. An attachment stays a file of
    # its own beside it: it is not part of what is signed.
    uploaded = models.ForeignKey(
        "documents.DocumentVersion",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # Signer lines as the e-signature send form takes them ("office:president",
    # "person:12", "board"), in order.
    signers = models.JSONField(default=list)
    sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["letter", "-number"]
        constraints = [
            models.UniqueConstraint(fields=["letter", "number"], name="board_letter_version_once"),
        ]

    @property
    def by_mail_only(self) -> bool:
        return self.mail_only or self.certified_note

    @property
    def owner_key(self) -> str:
        """The owner as the form names them ("" for anyone else)."""
        return f"{self.owner_person_id}:{self.owner_lot_id}" if self.owner_person_id else ""

    def __str__(self) -> str:
        return f"Board letter version #{self.pk}"


class BoardLetterEventKind(models.TextChoices):
    COMMENT = "comment", "Comment"
    AGREED = "agreed", "Wording agreed"
    SENT = "sent", "Sent for signing"
    MAILED_SERVICE = "mailed_service", "Mailed by the print-and-mail service"
    MAILED_HAND = "mailed_hand", "Printed and mailed by hand"
    SET_ASIDE = "set_aside", "Put aside (not sent)"
    # A send that failed after PostGrid took a live piece: a piece it did not
    # confirm canceling (it may still be mailed), and later that it did.
    CANCEL_FAILED = "cancel_failed", "PostGrid did not confirm canceling a piece"
    CANCELED = "canceled", "Piece canceled at PostGrid"
    # A live send is recorded before PostGrid is asked. Until it is mailed, not
    # sent or checked, PostGrid may have taken a piece nothing here knows of.
    SENDING = "sending", "Sending through PostGrid"
    LOST = "lost", "The send ended without PostGrid's answer"
    NOT_SENT = "not_sent", "The send failed: PostGrid's answer is known"
    CHECKED = "checked", "PostGrid's dashboard checked: nothing left to mail"
    # D-LETTER-WAYS: the owner's own choice, or a person's own email program.
    EMAILED = "emailed", "Emailed to the owner by the portal"
    EMAILED_HAND = "emailed_hand", "Emailed by a person"
    # D-ONE-PATH: signed and kept in the library; it can still be sent later.
    FILED = "filed", "Filed: nothing sent"


# The events that end a letter. A PostGrid send in test mode mails nothing,
# so it is not one (the letter can still be mailed live or by hand). An emailed
# letter is done too, but may still be mailed (its email bounced, say), and so is
# one that was only filed: ``board_letters.ended_q`` adds them where a list asks
# what is finished.
BOARD_LETTER_END = models.Q(kind__in=["mailed_hand", "set_aside"]) | models.Q(
    kind="mailed_service", live=True
)


class BoardLetterEvent(AppendOnlyModel):
    letter = models.ForeignKey(BoardLetter, on_delete=models.PROTECT, related_name="events")
    version = models.ForeignKey(
        BoardLetterVersion, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=16, choices=BoardLetterEventKind.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)
    # A comment, or why it was put aside. Never in the audit log.
    text = models.TextField(blank=True, max_length=2000)
    # Agreed alone (setup mode, the sole board member or the rule's own
    # value): how, for the record (core.approval_rules basis).
    alone = models.CharField(max_length=12, blank=True)
    # Sent for signing: the envelope (its signed copy is what is mailed).
    envelope = models.ForeignKey(
        "documents.SignatureEnvelope",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    # Mailed or emailed: when. Mailed: how (first_class, certified, certified_receipt) and, by
    # the service, its order, whether it was live (test mode mails nothing),
    # the estimate and the service's invoice.
    mailed_on = models.DateField(null=True, blank=True)
    mail_class = models.CharField(max_length=20, blank=True)
    provider_orders = models.CharField(max_length=200, blank=True)
    live = models.BooleanField(null=True, blank=True)
    estimated_cents = models.PositiveIntegerField(default=0)
    invoice = models.ForeignKey(
        "operations.Invoice", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["letter"],
                condition=BOARD_LETTER_END,
                name="board_letter_one_end",
            ),
            models.CheckConstraint(
                condition=~models.Q(kind="sent") | models.Q(envelope__isnull=False),
                name="board_letter_sent_has_envelope",
            ),
        ]

    @property
    def mail_class_words(self) -> str:
        from documents.board_letters import MAIL_CLASSES

        return dict(MAIL_CLASSES).get(self.mail_class, self.mail_class)

    def __str__(self) -> str:
        return f"Board letter event #{self.pk}"


class BoardLetterTracking(AppendOnlyModel):
    """What PostGrid says of one piece of a letter it mailed (D-LETTER-TRACK), stored when
    it changes: reading the same status again adds nothing. ``order_id`` is one of the
    ``provider_orders`` of ``event``, so letters mailed earlier are followed too.
    ``checked``: a person dealt with a piece that came back or was not mailed;
    what happens to it afterward asks again."""

    STATUS, IMB, CARRIER, NUMBER, CHECKED = "status", "imb", "carrier", "number", "checked"

    event = models.ForeignKey(BoardLetterEvent, on_delete=models.PROTECT, related_name="tracking")
    order_id = models.CharField(max_length=90)
    field = models.CharField(max_length=10)
    value = models.CharField(max_length=40)
    tracking_number = models.CharField(max_length=40, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["recorded_at", "id"]
        indexes = [models.Index(fields=["order_id", "field"], name="board_letter_tracking_order")]

    def __str__(self) -> str:
        return f"Board letter tracking #{self.pk}"
