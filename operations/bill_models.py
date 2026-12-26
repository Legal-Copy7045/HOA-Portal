"""A bill uploaded to be entered as an invoice (D-BILL-READ).

One row per upload on Invoices. The file is an ``Attachment`` of this row:
checked, scanned and stored privately like every upload. The checked values
the reader found are a proposal only; the invoice exists once a person has
confirmed them (``operations.bills.confirm``), and ``flags`` then keeps which
warnings that person confirmed, for the board members who approve it.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class BillState(models.TextChoices):
    READ = "read", "Read"
    AI_OFF = "ai_off", "AI reading off"
    NOT_SCANNED = "not_scanned", "Waiting for the malware scan"
    FAILED = "failed", "Could not be read"


class BillReading(models.Model):
    state = models.CharField(max_length=12, choices=BillState.choices)
    # Checked values only (operations.bill_reader.BillRead.as_json); never an
    # account, card or tax ID number.
    proposal = models.JSONField(default=dict, blank=True)
    # Comma-separated names of the values found (never the values).
    fields_found = models.CharField(max_length=300, blank=True)
    model_name = models.CharField(max_length=64, blank=True)
    # The one line shown when the bill was not read (the portal's own words).
    message = models.CharField(max_length=200, blank=True)
    # The draft invoice a person confirmed from it.
    invoice = models.OneToOneField(
        "operations.Invoice",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="bill_reading",
    )
    # Why the portal left it for a person, when it enters clear bills itself
    # (D-BILL-AUTO): its own words, "" for one it was never asked to enter.
    held = models.CharField(max_length=200, blank=True)
    # Comma-separated keys of the warnings confirmed with it (operations.bills).
    flags = models.CharField(max_length=200, blank=True)
    # Empty with ``confirmed_at`` set: the portal entered it (D-BILL-AUTO).
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)
    # Set aside without an invoice (a duplicate, not a bill); the file is kept.
    set_aside_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    set_aside_at = models.DateTimeField(null=True, blank=True)
    # PostGrid's bill, entered with its month instead of as an invoice (#616).
    filed_with_month = models.BooleanField(default=False)
    # D-EMAIL-DOC: the Inbox email it came in (a comms id), whose warnings follow it.
    email_id = models.PositiveBigIntegerField(null=True, blank=True)
    # The board or the manager sent it on: their address isn't the vendor's.
    email_sent_on = models.BooleanField(default=False)
    # Empty: the portal took it from an email no member sent on.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(invoice__isnull=True) | models.Q(set_aside_at__isnull=True),
                name="bill_reading_entered_or_set_aside",
            ),
        ]

    def __str__(self) -> str:
        return f"bill #{self.pk}"

    def delete(self, *args, **kwargs):
        raise PermissionError("Uploaded bills are kept with their file.")
