"""One home's statement sent now (owner 2026-12-02: "The board should be
able to send (mail / email) a statement to an individual house").

``StatementSend`` records each send from the board's home account page
(ledger/statement_send.py): who sent it, when, how (email, mail, or as each
owner chose), the statement's period (today, or a past month-end), how many
emails went and how many letters were prepared, and the Paper mail mailing
that carries the letters (its print-and-mail service record holds the
provider's ids and status). Append-only (model, trigger, runtime-role
grants): a send is never edited or deleted. Counts and ids only: never an
address or a name. Board and finance pages only; owners never see it.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.append_only import ScopedAppendOnlyModel

__all__ = ["StatementSend"]


class StatementSend(ScopedAppendOnlyModel):
    EMAIL, MAIL, CHOSEN = "email", "mail", "chosen"
    CHANNELS = (
        (CHOSEN, "As each owner chose"),
        (EMAIL, "Email"),
        (MAIL, "Mail"),
    )
    CURRENT = "current"

    scope_lot_path = "account__lot"

    @classmethod
    def scope_for_owner(cls, queryset, roles):
        return queryset.none()

    account = models.ForeignKey("community.Account", on_delete=models.PROTECT, related_name="+")
    channel = models.CharField(max_length=8, choices=CHANNELS)
    # "current" (as of ``as_of``, the day it was sent), a past month "YYYY-MM",
    # or a "Statement for..." period: "y2025", "f2025", "r20250101-20250630",
    # or a yearly summary (D202): "s2025".
    period = models.CharField(max_length=18)
    as_of = models.DateField()
    emailed = models.PositiveIntegerField(default=0)  # how many addresses, never which
    email_failed = models.PositiveIntegerField(default=0)
    letters = models.PositiveIntegerField(default=0)
    mailing = models.ForeignKey(
        "comms.Mailing", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    # Empty: the system sent it (the statement mailed after a failed email,
    # D-SENDREC; Aikido PR 233).
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-sent_at", "-id"]

    def __str__(self) -> str:
        return f"statement send #{self.pk}"
