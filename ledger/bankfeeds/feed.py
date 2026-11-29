"""The SimpleFIN feed (D113): mapping SimpleFIN accounts to the association's
bank accounts, the daily sync, and what System status shows.

* One Access URL serves the association (Keys and connections,
  ``SIMPLEFIN_ACCESS_URL``, read with ``credentials.get``). Each association
  bank account (``BankConnection``) may be mapped to one SimpleFIN account
  by SimpleFIN's own id; the board chooses by name and last four digits.
* The bridge allows only a few requests a day: at most ``REQUESTS_PER_DAY``
  (every request counts, tests and account lists included, recorded as
  ``BankFeedFetch``); one sync fetches every mapped account in one request,
  over at most 90 days; the daily task skips when a sync already succeeded
  in the last ``RESYNC_HOURS``.
* Lines are stored once (by SimpleFIN's transaction id); pending lines are
  not stored until the bank posts them; a feed line that repeats a line
  already imported from a statement file (same account, date and amount)
  is skipped and counted.

Audit metadata carries ids and counts only. The Access URL never reaches a
log, an audit entry, a page or an error message.
"""

from __future__ import annotations

import datetime
from collections import Counter

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM, require
from ledger.bankfeeds import simplefin
from ledger.bankfeeds.base import BalanceInfo, BankFeedError, clean_description, clean_text
from ledger.bankfeeds.models import BankFeedFetch, FetchKind, SimpleFINAccount
from ledger.bankfeeds.simplefin import SimpleFINError
from ledger.models import (
    BankConnection,
    BankConnectionStatus,
    BankProvider,
    BankTransaction,
    BankTransactionSource,
)

REQUESTS_PER_DAY = 4
SYNC_OVERLAP_DAYS = 10
STALE_DAYS = 3
RESYNC_HOURS = 20


def _user(actor):
    return None if actor is SYSTEM else actor


def _services():
    from ledger.bankfeeds import services

    return services


def access_url() -> str:
    from core import credentials

    return credentials.get("SIMPLEFIN_ACCESS_URL") or ""


def configured() -> bool:
    """A usable Access URL is saved (Keys and connections or the server)."""
    try:
        simplefin.parse_access_url(access_url())
    except SimpleFINError:
        return False
    return True


def mapped():
    return _services().connections().filter(provider=BankProvider.SIMPLEFIN)


def _day_start():
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def requests_today() -> int:
    made = BankFeedFetch.objects.filter(at__gte=_day_start()).exclude(kind=FetchKind.CLAIM)
    return made.exclude(code="too_many").count()


def requests_left() -> int:
    return max(0, REQUESTS_PER_DAY - requests_today())


def note_request(kind: str, *, actor=None, **fields) -> BankFeedFetch:
    return BankFeedFetch.objects.create(kind=kind, by=_user(actor), **fields)


def _budget(kind: str, actor) -> None:
    if requests_left() <= 0:
        note_request(kind, actor=actor, ok=False, code="too_many")
        raise SimpleFINError("too_many")


def _failed(kind, exc: SimpleFINError, actor, **fields) -> None:
    note_request(kind, actor=actor, ok=False, code=exc.code, http_status=exc.status, **fields)


# --- The account list and the mapping --------------------------------------------------------


def _mirror(snapshot, *, complete: bool) -> None:
    now = timezone.now()
    seen = set()
    for a in snapshot.accounts:
        seen.add(a.external_id)
        SimpleFINAccount.objects.update_or_create(
            external_id=a.external_id,
            defaults={
                "name": a.name,
                "org_name": a.org_name,
                "last_four": a.last_four,
                "currency": a.currency,
                "balance_cents": a.balance_cents,
                "balance_on": a.balance_on,
                "last_seen_at": now,
                "listed": True,
            },
        )
    if complete:
        SimpleFINAccount.objects.exclude(external_id__in=seen).update(listed=False)


def refresh_accounts(*, actor, request=None):
    """Ask the bridge which accounts it holds (balances only, one request)."""
    require(actor, "bank_feed.connect")
    url = access_url()
    if not url:
        raise SimpleFINError("not_configured")
    _budget(FetchKind.ACCOUNTS, actor)
    try:
        snap = simplefin.fetch(url, balances_only=True)
    except SimpleFINError as exc:
        _failed(FetchKind.ACCOUNTS, exc, actor)
        raise
    _mirror(snap, complete=True)
    note_request(
        FetchKind.ACCOUNTS,
        actor=actor,
        ok=True,
        accounts=len(snap.accounts),
        bridge_errors=len(snap.errors),
        message=snap.errors[0] if snap.errors else "",
    )
    record_event(
        "bank_feed.accounts_listed",
        actor=_user(actor),
        request=request,
        metadata={"accounts": len(snap.accounts), "bridge_errors": len(snap.errors)},
    )
    return snap


def simplefin_accounts():
    return list(SimpleFINAccount.objects.filter(listed=True))


def mapping_of(sf: SimpleFINAccount) -> BankConnection | None:
    return mapped().filter(external_account_id=sf.external_id).first()


def map_account(
    sf: SimpleFINAccount,
    *,
    connection: BankConnection | None = None,
    display_name: str = "",
    actor,
    request=None,
) -> BankConnection:
    """Feed an association bank account from a SimpleFIN account: an
    existing one (its lines, books set-up and file imports stay), or a new
    one. One SimpleFIN account feeds at most one association account."""
    require(actor, "bank_feed.connect")
    with transaction.atomic():
        if mapped().filter(external_account_id=sf.external_id).exists():
            raise BankFeedError("That SimpleFIN account already feeds an association account.")
        if connection is not None:
            conn = BankConnection.objects.select_for_update().get(pk=connection.pk)
            if conn.status == BankConnectionStatus.DISCONNECTED:
                raise BankFeedError("That account is closed in the portal.")
            if conn.provider == BankProvider.SIMPLEFIN:
                raise BankFeedError("That account is already fed by SimpleFIN: stop that first.")
            if conn.account_last_four and sf.last_four and conn.account_last_four != sf.last_four:
                raise BankFeedError(
                    f"The SimpleFIN account ends {sf.last_four}, not {conn.account_last_four}: "
                    "choose the matching account."
                )
            conn.provider = BankProvider.SIMPLEFIN
            conn.external_account_id = sf.external_id
            conn.last_error_status = None
            if not conn.account_last_four and sf.last_four:
                conn.account_last_four = sf.last_four
            conn.save(
                update_fields=[
                    "provider",
                    "external_account_id",
                    "last_error_status",
                    "account_last_four",
                ]
            )
        else:
            name = clean_text(display_name, 80) or sf.name
            conn = BankConnection.objects.create(
                provider=BankProvider.SIMPLEFIN,
                display_name=clean_description(name, 80),
                institution_name=sf.org_name,
                account_last_four=sf.last_four,
                external_account_id=sf.external_id,
                created_by=actor,
            )
    record_event(
        "bank_feed.connected",
        actor=_user(actor),
        request=request,
        target=conn,
        metadata={"connection_id": conn.pk, "provider": "simplefin"},
    )
    return conn


def disconnect(conn: BankConnection, *, actor, request=None) -> BankConnection:
    """Stop the feed for an account (it becomes a statement-file account;
    its lines, matches and books set-up stay), or close a file account."""
    require(actor, "bank_feed.connect")
    with transaction.atomic():
        conn = BankConnection.objects.select_for_update().get(pk=conn.pk)
        if conn.status == BankConnectionStatus.DISCONNECTED:
            raise BankFeedError("This account is already disconnected.")
        if conn.provider == BankProvider.SIMPLEFIN:
            conn.provider = BankProvider.FILE
            conn.external_account_id = ""
            conn.status = BankConnectionStatus.ACTIVE
            conn.last_error_status = None
            fields = ["provider", "external_account_id", "status", "last_error_status"]
        else:
            conn.status = BankConnectionStatus.DISCONNECTED
            conn.disconnected_at = timezone.now()
            conn.disconnected_by = _user(actor)
            fields = ["status", "disconnected_at", "disconnected_by"]
        conn.save(update_fields=fields)
    record_event(
        "bank_feed.disconnected",
        actor=_user(actor),
        request=request,
        target=conn,
        metadata={"connection_id": conn.pk},
    )
    return conn


# --- Syncing ---------------------------------------------------------------------------------


def _window_start(conns, today: datetime.date) -> datetime.date:
    oldest = today - datetime.timedelta(days=simplefin.WINDOW_DAYS - 1)
    starts = []
    for c in conns:
        newest = BankTransaction.objects.filter(
            connection=c, source=BankTransactionSource.SIMPLEFIN
        ).aggregate(m=Max("posted_on"))["m"]
        starts.append(oldest if newest is None else newest - datetime.timedelta(SYNC_OVERLAP_DAYS))
    return max(oldest, min(starts)) if starts else oldest


def _drop_file_duplicates(conn, lines, start) -> tuple[list, int]:
    """Feed lines that repeat a line already imported from a statement file
    into this account (same date and amount, as many times as the file has
    it) are left out: the file's line is the one in the books."""
    existing = set(
        BankTransaction.objects.filter(
            connection=conn, bank_id__in=[x.bank_id for x in lines]
        ).values_list("bank_id", flat=True)
    )
    from_files = Counter(
        BankTransaction.objects.filter(connection=conn, posted_on__gte=start, void__isnull=True)
        .exclude(source=BankTransactionSource.SIMPLEFIN)
        .exclude(source=BankTransactionSource.ENTERED)
        .values_list("posted_on", "amount_cents")
    )
    kept, dropped = [], 0
    for line in lines:
        key = (line.posted_on, line.amount_cents)
        if line.bank_id not in existing and from_files[key] > 0:
            from_files[key] -= 1
            dropped += 1
            continue
        kept.append(line)
    return kept, dropped


def sync(conn=None, *, actor, request=None) -> dict:
    """Fetch every mapped account in one request and store new posted lines
    and the bridge's balances. ``conn`` is accepted for the per-account
    button; the request covers every mapped account either way."""
    require(actor, "bank_feed.sync")
    conns = list(mapped())
    if not conns:
        raise BankFeedError("No association account is fed by SimpleFIN yet.")
    url = access_url()
    if not url:
        raise SimpleFINError("not_configured")
    _budget(FetchKind.SYNC, actor)
    today = timezone.localdate()
    start, end = _window_start(conns, today), today + datetime.timedelta(days=1)
    try:
        snap = simplefin.fetch(
            url, start=start, end=end, account_ids=tuple(c.external_account_id for c in conns)
        )
    except SimpleFINError as exc:
        _failed(FetchKind.SYNC, exc, actor, window_start=start, window_end=end)
        for c in conns:
            c.last_error_status = exc.status
            if exc.needs_reauth:
                c.status = BankConnectionStatus.NEEDS_REAUTH
            c.save(update_fields=["last_error_status", "status"])
            record_event(
                "bank_feed.sync_failed",
                actor=_user(actor),
                request=request,
                target=c,
                outcome="failure",
                metadata={"connection_id": c.pk, "status": exc.status},
            )
        raise
    by_id = {a.external_id: a for a in snap.accounts}
    results, missing, new_total, pending, skipped, covered = {}, 0, 0, 0, 0, 0
    with transaction.atomic():
        for c in conns:
            account = by_id.get(c.external_account_id)
            if account is None:
                missing += 1
                c.last_error_status = 404
                c.save(update_fields=["last_error_status"])
                continue
            lines, dropped = _drop_file_duplicates(c, account.lines, start)
            new, seen = _services().store_lines(
                c, lines, source=BankTransactionSource.SIMPLEFIN, actor=actor
            )
            if account.balance_cents is not None and account.balance_on is not None:
                _services().store_balance(
                    c,
                    BalanceInfo(account.balance_on, account.balance_cents),
                    BankTransactionSource.SIMPLEFIN,
                )
            c.last_synced_at = timezone.now()
            c.last_error_status = None
            c.status = BankConnectionStatus.ACTIVE
            c.save(update_fields=["last_synced_at", "last_error_status", "status"])
            results[c.pk] = {"new": new, "seen": seen + dropped}
            covered += dropped
            new_total += new
            pending += account.pending
            skipped += account.skipped
        _mirror(snap, complete=False)
        note_request(
            FetchKind.SYNC,
            actor=actor,
            ok=missing == 0,
            code="account_missing" if missing else "",
            window_start=start,
            window_end=end,
            accounts=len(snap.accounts),
            new_lines=new_total,
            pending_lines=pending,
            skipped_lines=skipped,
            covered_lines=covered,
            bridge_errors=len(snap.errors),
            message=snap.errors[0] if snap.errors else "",
        )
    if new_total:
        _services()._apply_coding_rules()
    for c in conns:
        if c.pk in results:
            record_event(
                "bank_feed.synced",
                actor=_user(actor),
                request=request,
                target=c,
                metadata={"connection_id": c.pk, **results[c.pk]},
            )
    return {
        "new": new_total,
        "seen": sum(r["seen"] for r in results.values()),
        "pending": pending,
        "skipped": skipped,
        "missing": missing,
        "covered": covered,
        "bridge_errors": len(snap.errors),
    }


def sync_all() -> int:
    """The daily task: one sync when the feature is on, SimpleFIN is set up,
    an account is mapped and no sync succeeded in the last RESYNC_HOURS."""
    if not _services().feature_on() or not configured() or not mapped().exists():
        return 0
    recent = BankFeedFetch.objects.filter(
        kind=FetchKind.SYNC,
        ok=True,
        at__gte=timezone.now() - datetime.timedelta(hours=RESYNC_HOURS),
    )
    if recent.exists():
        return 0
    try:
        sync(actor=SYSTEM)
    except BankFeedError:
        return 0
    return 1


# --- Health and System status ----------------------------------------------------------------


def last_fetch() -> BankFeedFetch | None:
    return BankFeedFetch.objects.exclude(kind=FetchKind.CLAIM).first()


def last_sync() -> BankFeedFetch | None:
    return BankFeedFetch.objects.filter(kind=FetchKind.SYNC).first()


def needs_attention(conn: BankConnection) -> bool:
    """A SimpleFIN account not synced lately or asking to be reconnected."""
    if conn.status == BankConnectionStatus.NEEDS_REAUTH:
        return True
    if conn.last_synced_at is None:
        return timezone.now() - conn.created_at > datetime.timedelta(days=STALE_DAYS)
    return timezone.now() - conn.last_synced_at > datetime.timedelta(days=STALE_DAYS)


def health() -> tuple[bool, str] | None:
    """The System status row (core.health): None until an account is fed."""
    conns = list(mapped())
    if not conns or not _services().feature_on():
        return None
    if not configured():
        return False, "SimpleFIN is not set up on Keys and connections"
    if any(c.status == BankConnectionStatus.NEEDS_REAUTH for c in conns):
        return False, "SimpleFIN refused the access: enter a new Setup Token"
    last = last_sync()
    if last is not None and not last.ok:
        if last.code == "account_missing":
            return False, "A mapped account is no longer listed by SimpleFIN"
        status = f" (HTTP {last.http_status})" if last.http_status else ""
        return False, f"The last SimpleFIN sync failed: {last.code}{status}"
    if any(needs_attention(c) for c in conns):
        return False, f"Not synced for more than {STALE_DAYS} days"
    if last is not None and last.bridge_errors:
        return False, "SimpleFIN Bridge reports a problem with a bank connection"
    return True, f"Synced in the last {STALE_DAYS} days"
