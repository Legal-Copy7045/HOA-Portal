"""Recording passed amendments (release 3 of amendment voting, owner 2026-12-18).

Once the teller certifies the count, the amendments that passed are put in
one instrument that the President (or the officer the board names) signs
before a notary, and the board records it in the county's Recorder of Deeds
office. 68 Pa.C.S. § 5219: an amendment takes effect only once recorded (c),
the officer named for it executes it (e), and no action to challenge it may
be brought more than one year after it is recorded (b).

Each step is an ``AmendmentRecord`` row: signed (the date the officer
signed) and recorded (the date, the recorder's instrument number and the
recorded copy filed in the document library). Rows are never changed; a
wrong date is corrected by a newer row of the same step with a note, and the
newest row of each step counts.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import AppendOnlyModel


class RecordStep(models.TextChoices):
    SIGNED = "signed", "Signed by the officer"
    RECORDED = "recorded", "Recorded in the county"


class AmendmentRecord(AppendOnlyModel):
    ballot = models.ForeignKey(
        "governance.AmendmentBallot", on_delete=models.PROTECT, related_name="records"
    )
    step = models.CharField(max_length=8, choices=RecordStep.choices)
    on = models.DateField()
    # Who signed (the officer's office, e.g. "President"): never a name.
    office = models.CharField(max_length=60, blank=True)
    # The recorder's instrument number (and book and page, if given).
    instrument = models.CharField(max_length=80, blank=True)
    # The recorded copy, filed in the document library's Governing documents.
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Why a newer row replaces an earlier one of the same step.
    note = models.CharField(max_length=300, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["ballot", "step", "-at", "-id"]

    def __str__(self) -> str:
        return f"amendment record #{self.pk} ({self.step})"
