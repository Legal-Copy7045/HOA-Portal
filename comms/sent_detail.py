"""What the board's list of sent email shows besides the delivery record
(D-SENT-LIST, owner 2026-12-22): each email's subject and who it went to.

``record`` runs with the delivery record (``comms.delivery``), so every email
the relay took or refused has one; mail kept back by the pre-launch hold has
none (its subject waits, sealed, on Held messages). Addresses are shortened
before they are stored. ``comms.sends`` decides who may see what.
"""

from __future__ import annotations

import datetime
import logging

from django.db import transaction
from django.utils import timezone

from core.scoping import system_access

logger = logging.getLogger(__name__)

KEEP_DAYS = 2 * 365
MAX_RECIPIENTS = 50


def shorten(address: str) -> str:
    """``jordan@example.com`` -> ``j•••@example.com``: enough to tell two
    addresses of one person apart, never the whole address."""
    local, at, domain = (address or "").strip().rpartition("@")
    if not at or not local:
        return "•••"
    return f"{local[0]}•••@{domain}"[:120]


def record(message, intended, *, now=None, known=None) -> None:
    """Keep the subject and recipients of one sent or refused email. Never
    fails the send: without it the list shows the kind of email only."""
    from comms import bounces
    from comms.models import SentEmailDetail
    from comms.notify import BOARD_PREFIX
    from core.email import BOARD

    ref = getattr(message, "portal_ref", "")
    if not ref:
        return
    try:
        people = known if known is not None else bounces._known_addresses()
        recipients = []
        for address in [a for a in intended if a][:MAX_RECIPIENTS]:
            found = people.get(bounces.address_hash(address))
            recipients.append([found[0] if found else None, shorten(address)])
        subject = " ".join(str(getattr(message, "portal_subject", "") or "").split())
        # Unmarked means private: fail closed.
        private = bool(getattr(message, "portal_private", True))
        meant_for = set(getattr(message, "portal_audience", ()) or ())
        board = (
            bool(meant_for)
            or getattr(message, "portal_kind", "") == BOARD
            or subject.startswith(BOARD_PREFIX)
        )
        audience = meant_for | set(intended)
        with transaction.atomic(), system_access("sent email detail"):
            SentEmailDetail.objects.get_or_create(
                ref=ref[:64],
                defaults={
                    "subject": "" if private else subject[:200],
                    "private": private,
                    "recipients": recipients,
                    "board": board,
                    "audience": " ".join(sorted(bounces.address_hash(a) for a in audience if a))
                    if board
                    else "",
                    "created_at": now or timezone.now(),
                },
            )
    except Exception as exc:
        logger.warning("email.detail_not_recorded", extra={"exc_type": type(exc).__name__})


def by_ref(refs) -> dict:
    from comms.models import SentEmailDetail

    with system_access("sends: subjects and recipients"):
        return {d.ref: d for d in SentEmailDetail.objects.filter(ref__in=list(refs))}


def purge(now=None) -> int:
    """Remove the subjects and recipients older than ``KEEP_DAYS``; the
    append-only delivery records stay."""
    from comms.models import SentEmailDetail

    cutoff = (now or timezone.now()) - datetime.timedelta(days=KEEP_DAYS)
    with system_access("sent email detail: kept long enough"):
        removed, _ = SentEmailDetail.objects.filter(created_at__lt=cutoff).delete()
    return removed
