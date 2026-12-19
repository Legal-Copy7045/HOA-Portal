"""Signed copies of online amendment ballots (owner 2026-12-19, "a signed
form sent to the owner and kept as a copy").

Each time a home casts its ballot online, the portal fills in the same
ballot form as the paper ballot with that home's recorded answers, who
voted and when, seals it with the association's digital seal (D121) when
one is set up, keeps it here (the PDF is an attachment of the row) and
emails it to the owner who voted.

Rows are never changed. Only the home's own owners see them, never the
board side as such: until the teller certifies the count the board sees
turnout only, and a copy shows how the home voted.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import ScopedAppendOnlyModel


class AmendmentBallotCopy(ScopedAppendOnlyModel):
    scope_lot_path = "lot"

    ballot = models.ForeignKey(
        "governance.AmendmentBallot", on_delete=models.PROTECT, related_name="copies"
    )
    lot = models.ForeignKey("community.Lot", on_delete=models.PROTECT, related_name="+")
    # 1, 2, ... for this home on this ballot (a home may answer some
    # questions now and the rest later: each submission has its copy).
    number = models.PositiveIntegerField()
    cast_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    made_at = models.DateTimeField(default=timezone.now)
    # The home's ballot rows printed on this copy (ids of governance.Ballot).
    ballot_ids = models.JSONField(default=list)
    sealed = models.BooleanField(default=False)
    seal_certificate_sha256 = models.CharField(max_length=64, blank=True)
    sha256 = models.CharField(max_length=64)

    class Meta:
        ordering = ["ballot", "lot", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["ballot", "lot", "number"], name="amendment_copy_one_number"
            )
        ]

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        """The home's owners (and contacts) from their own time: a buyer never
        sees how the seller voted; a former owner keeps their own."""
        from core.scoping import owner_era_q

        return queryset.filter(owner_era_q(roles, created_field="made_at"))

    @classmethod
    def scope_for_staff(cls, queryset, roles, user=None):
        """The board side sees only its own homes' copies, as an owner: a copy
        shows how a home voted, which the board never sees (only turnout)."""
        return cls.scope_for_owner(queryset, roles)

    def __str__(self) -> str:
        return f"amendment ballot copy #{self.pk}"
