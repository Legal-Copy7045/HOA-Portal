"""How recent the bank information is that shows owners' payments (D-COLLECT-AUTO):
nobody is asked for money, or charged a fee, on old news."""

from __future__ import annotations

import datetime

from django.db.models import Max
from django.utils import timezone

from core.dates import short_date


def _day(conn) -> datetime.date | None:
    """Up to which day the portal has seen this bank account."""
    from ledger.bankfeeds.models import StatementImport
    from ledger.models import BankConnectionStatus, BankTransaction

    days = [
        BankTransaction.objects.filter(connection=conn).aggregate(d=Max("posted_on"))["d"],
        *StatementImport.objects.filter(connection=conn, status="committed")
        .aggregate(a=Max("period_end"), b=Max("chosen_end"))
        .values(),
    ]
    if conn.status == BankConnectionStatus.ACTIVE and conn.last_synced_at:
        days.append(timezone.localdate(conn.last_synced_at))
    return min(max((d for d in days if d), default=None) or datetime.date.min, timezone.localdate())


def seen_until() -> datetime.date | None:
    """The day up to which the account that takes owners' payments was seen; with no
    main account chosen in the books, the one furthest behind. None: never."""
    from ledger.bankfeeds.services import connections

    conns = list(connections().select_related("books"))
    main = [c for c in conns if getattr(getattr(c, "books", None), "is_primary", False)]
    day = min((_day(c) for c in main or conns), default=datetime.date.min)
    return None if day == datetime.date.min else day


def problem(most_days: int) -> str:
    """Why the bank information is too old to act on, or ""."""
    seen = seen_until()
    if seen is None:
        return "no bank information has come in yet"
    if (timezone.localdate() - seen).days > most_days:
        return f"the newest bank information is from {short_date(seen)}"
    return ""
