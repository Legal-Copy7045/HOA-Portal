"""The bank feed (D123, D148): linking a bank connection's accounts to the
association's bank accounts, the daily sync, and what System status shows.

* Several bank connections at once (``FeedConnection``, D148): SimpleFIN
  Bridge logins and Stripe financial accounts, each with its own credential
  on Keys and connections (read with ``credentials.get``). Each association
  bank account (``BankConnection``) is linked to one account of one
  connection by the provider's own id, or to statement import only; the
  board chooses by name and last four digits. Functions taking ``source``
  act on that connection; without one, on the first SimpleFIN connection
  (as before 0.55) or, for a sync, on every connection.
* SimpleFIN Bridge allows only a few requests a day per login: at most
  ``REQUESTS_PER_DAY`` per connection
  (every request counts, tests and account lists included, recorded as
  ``BankFeedFetch``); one sync fetches every mapped account in one request,
  over at most 90 days; the daily task skips when a sync already succeeded
  in the last day (community time).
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
from ledger.bankfeeds import simplefin, stripe_fa
from ledger.bankfeeds.base import BalanceInfo, BankFeedError, clean_description, clean_text
from ledger.bankfeeds.models import (
    BankFeedFetch,
    FeedConnection,
    FeedProvider,
    FetchKind,
    SimpleFINAccount,
)
from ledger.bankfeeds.simplefin import SimpleFINError
from ledger.bankfeeds.stripe_fa import StripeFAError
from ledger.models import (
    FEED_PROVIDERS,
    BankBalance,
    BankConnection,
    BankConnectionStatus,
    BankProvider,
    BankTransaction,
    BankTransactionSource,
)

# The errors a connection's provider raises: a code, a status, needs_reauth.
FEED_ERRORS = (SimpleFINError, StripeFAError)
# The sources of lines a connection brings (never a file's).
FEED_SOURCES = (BankTransactionSource.SIMPLEFIN, BankTransactionSource.STRIPE_FA)

REQUESTS_PER_DAY = 4
SYNC_OVERLAP_DAYS = 10
STALE_DAYS = 3


def _user(actor):
    return None if actor is SYSTEM else actor


def _services():
    from ledger.bankfeeds import services

    return services


def _connections():
    from ledger.bankfeeds import connections

    return connections


def default_source() -> FeedConnection | None:
    """The first SimpleFIN connection (the one feed before 0.55)."""
    return _connections().ensure_first_simplefin()


def _source(source) -> FeedConnection | None:
    return source if source is not None else default_source()


def access_url(source: FeedConnection | None = None) -> str:
    source = _source(source)
    if source is None:
        from core import credentials

        return credentials.get("SIMPLEFIN_ACCESS_URL") or ""
    return _connections().secret(source)


def configured(source: FeedConnection | None = None) -> bool:
    """A usable credential is saved: for ``source``, or for any connection."""
    if source is not None:
        return _connections().configured(source)
    _connections().ensure_first_simplefin()
    return any(_connections().configured(c) for c in _connections().live())


def mapped(source: FeedConnection | None = None):
    """Association accounts fed by ``source`` (by any connection when None)."""
    fed = _services().connections().filter(provider__in=FEED_PROVIDERS, feed__isnull=False)
    return fed.filter(feed=source) if source is not None else fed


def _day_start():
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _fetches(source: FeedConnection | None):
    rows = BankFeedFetch.objects.all()
    if source is None:
        return rows
    if source.credential == _connections().FIRST_SIMPLEFIN:
        # Rows from before 0.55 have no connection: they were this one's.
        return rows.filter(_legacy_or_own(source))
    return rows.filter(feed=source)


def _legacy_or_own(source):
    from django.db.models import Q

    return Q(feed=source) | Q(feed__isnull=True)


def _counted(source):
    """The connection whose requests count; never made here (a key test runs
    on typed values): the first SimpleFIN connection when there is one."""
    if source is not None:
        return source
    return _connections().for_credential(_connections().FIRST_SIMPLEFIN)


def requests_today(source: FeedConnection | None = None) -> int:
    made = _fetches(_counted(source)).filter(at__gte=_day_start()).exclude(kind=FetchKind.CLAIM)
    return made.exclude(code="too_many").count()


def requests_left(source: FeedConnection | None = None) -> int:
    """SimpleFIN's daily budget for the connection (Stripe has none here)."""
    source = _counted(source)
    if source is not None and source.provider == FeedProvider.STRIPE_FA:
        return REQUESTS_PER_DAY
    return max(0, REQUESTS_PER_DAY - requests_today(source))


def note_request(kind: str, *, actor=None, source=None, **fields) -> BankFeedFetch:
    return BankFeedFetch.objects.create(kind=kind, by=_user(actor), feed=source, **fields)


def _budget(kind: str, actor, source) -> None:
    if source is not None and source.provider == FeedProvider.STRIPE_FA:
        return
    if requests_left(source) <= 0:
        note_request(kind, actor=actor, source=source, ok=False, code="too_many")
        raise SimpleFINError("too_many")


def _failed(kind, exc, actor, source, **fields) -> None:
    note_request(
        kind, actor=actor, source=source, ok=False, code=exc.code, http_status=exc.status, **fields
    )


def _not_configured(source):
    if source is not None and source.provider == FeedProvider.STRIPE_FA:
        return StripeFAError("not_configured")
    return SimpleFINError("not_configured")


DEMO_WORDS = (
    "This is a demo connection: it never reads a bank. To read a real account, add a bank "
    "connection and link the account on Bank connections."
)


def _refuse_demo(source) -> None:
    """A demo dataset's connection never calls a provider (D-RESEED)."""
    if source is not None and getattr(source, "demo", False):
        raise BankFeedError(DEMO_WORDS)


def _fetch(source, secret, **kw):
    """One read of the connection's provider, as a ``simplefin.Snapshot``."""
    _refuse_demo(source)
    if source is not None and source.provider == FeedProvider.STRIPE_FA:
        kw.pop("end", None)
        return stripe_fa.fetch(secret, **kw)
    return simplefin.fetch(secret, **kw)


def line_source(source) -> str:
    if source is not None and source.provider == FeedProvider.STRIPE_FA:
        return BankTransactionSource.STRIPE_FA
    return BankTransactionSource.SIMPLEFIN


# --- The account list and the mapping --------------------------------------------------------


def _mirror(snapshot, *, complete: bool, source=None) -> None:
    now = timezone.now()
    seen = set()
    for a in snapshot.accounts:
        seen.add(a.external_id)
        SimpleFINAccount.objects.update_or_create(
            feed=source,
            external_id=a.external_id,
            defaults={
                "note": getattr(a, "note", "")[:120],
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
        SimpleFINAccount.objects.filter(feed=source).exclude(external_id__in=seen).update(
            listed=False
        )


def refresh_accounts(source: FeedConnection | None = None, *, actor, request=None):
    """Ask the connection which accounts it holds (balances only, one request)."""
    require(actor, "bank_feed.connect")
    source = _source(source)
    _refuse_demo(source)
    url = access_url(source)
    if not url:
        raise _not_configured(source)
    _budget(FetchKind.ACCOUNTS, actor, source)
    try:
        snap = _fetch(source, url, balances_only=True)
    except FEED_ERRORS as exc:
        _failed(FetchKind.ACCOUNTS, exc, actor, source)
        raise
    _mirror(snap, complete=True, source=source)
    note_request(
        FetchKind.ACCOUNTS,
        actor=actor,
        source=source,
        ok=True,
        accounts=len(snap.accounts),
        bridge_errors=len(snap.errors),
        message=snap.errors[0] if snap.errors else "",
    )
    record_event(
        "bank_feed.accounts_listed",
        actor=_user(actor),
        request=request,
        metadata={
            "accounts": len(snap.accounts),
            "bridge_errors": len(snap.errors),
            "feed_id": getattr(source, "pk", None),
        },
    )
    return snap


def simplefin_accounts(source: FeedConnection | None = None):
    """The accounts the connections list (``source``'s only, when given)."""
    rows = SimpleFINAccount.objects.filter(listed=True, feed__removed_at__isnull=True)
    rows = rows.filter(feed__isnull=False)
    return list(rows.filter(feed=source) if source is not None else rows)


def mapping_of(sf: SimpleFINAccount) -> BankConnection | None:
    return mapped(sf.feed).filter(external_account_id=sf.external_id).first()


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
    source = sf.feed
    with transaction.atomic():
        # The lock a removal takes: an account is never linked to a connection
        # that is being removed.
        if source is not None:
            source = FeedConnection.objects.select_for_update(no_key=True).get(pk=source.pk)
        if source is None or source.removed_at is not None:
            raise BankFeedError("That account's bank connection was removed.")
        if mapped(source).filter(external_account_id=sf.external_id).exists():
            raise BankFeedError("That account already feeds an association account.")
        if connection is not None:
            conn = BankConnection.objects.select_for_update().get(pk=connection.pk)
            if conn.status == BankConnectionStatus.DISCONNECTED:
                raise BankFeedError("That account is closed in the portal.")
            if conn.provider in FEED_PROVIDERS:
                raise BankFeedError(
                    "That account is already fed by a bank connection: stop that first (an "
                    "account has one source)."
                )
            if conn.account_last_four and sf.last_four and conn.account_last_four != sf.last_four:
                raise BankFeedError(
                    f"The connection's account ends {sf.last_four}, not "
                    f"{conn.account_last_four}: choose the matching account."
                )
            conn.provider = source.provider
            conn.feed = source
            conn.external_account_id = sf.external_id
            conn.last_error_status = None
            if not conn.account_last_four and sf.last_four:
                conn.account_last_four = sf.last_four
            conn.save(
                update_fields=[
                    "provider",
                    "feed",
                    "external_account_id",
                    "last_error_status",
                    "account_last_four",
                ]
            )
        else:
            name = clean_text(display_name, 80) or sf.name
            conn = BankConnection.objects.create(
                provider=source.provider,
                feed=source,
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
        metadata={"connection_id": conn.pk, "provider": source.provider, "feed_id": source.pk},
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
        if conn.provider in FEED_PROVIDERS:
            conn.provider = BankProvider.FILE
            conn.feed = None
            conn.external_account_id = ""
            conn.status = BankConnectionStatus.ACTIVE
            conn.last_error_status = None
            fields = ["provider", "feed", "external_account_id", "status", "last_error_status"]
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
        newest = BankTransaction.objects.filter(connection=c, source__in=FEED_SOURCES).aggregate(
            m=Max("posted_on")
        )["m"]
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
        .exclude(source__in=FEED_SOURCES)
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


def sync(conn=None, *, actor, request=None, source: FeedConnection | None = None) -> dict:
    """Fetch the accounts fed by a connection and store new posted lines and
    the provider's balances: ``conn``'s connection (the per-account button),
    ``source``, or every connection in turn (the first failure is raised
    after the others were read). One request per SimpleFIN connection."""
    require(actor, "bank_feed.sync")
    if conn is not None and conn.feed_id:
        sources = [conn.feed]
    elif source is not None:
        sources = [source]
    else:
        _connections().ensure_first_simplefin()
        sources = [s for s in _connections().live().order_by("id") if mapped(s).exists()]
    if not sources or not any(mapped(s).exists() for s in sources):
        raise BankFeedError("No association account is fed by a bank connection yet.")
    total = dict.fromkeys(
        ("new", "seen", "pending", "skipped", "missing", "covered", "bridge_errors"), 0
    )
    failure = None
    for src in sources:
        try:
            result = _sync_one(src, actor=actor, request=request)
        except BankFeedError as exc:
            failure = failure or exc
            continue
        for k in total:
            total[k] += result[k]
    if failure is not None and len(sources) == 1:
        raise failure
    if failure is not None:
        total["failed"] = 1
        if not any(total[k] for k in ("new", "seen")):
            raise failure
    return total


def _still_fed(conns, source) -> list[BankConnection]:
    """The accounts still fed as they were when the bank was asked, locked and
    read again. The answer takes seconds: an account whose feed was stopped, or
    which was linked to another bank account meanwhile, gets none of it."""
    asked = {c.pk: c.external_account_id for c in conns}
    fed = mapped(source).filter(pk__in=asked).values("pk")
    rows = BankConnection.objects.select_for_update(of=("self",)).filter(pk__in=fed).order_by("pk")
    return [c for c in rows if c.external_account_id == asked[c.pk]]


def _sync_one(source: FeedConnection, *, actor, request=None) -> dict:
    _refuse_demo(source)
    conns = list(mapped(source))
    if not conns:
        raise BankFeedError("No association account is fed by this connection yet.")
    url = access_url(source)
    if not url:
        raise _not_configured(source)
    _budget(FetchKind.SYNC, actor, source)
    today = timezone.localdate()
    start, end = _window_start(conns, today), today + datetime.timedelta(days=1)
    asked_at = timezone.now()
    try:
        snap = _fetch(
            source,
            url,
            start=start,
            end=end,
            account_ids=tuple(c.external_account_id for c in conns),
        )
    except FEED_ERRORS as exc:
        _failed(FetchKind.SYNC, exc, actor, source, window_start=start, window_end=end)
        with transaction.atomic():
            conns = _still_fed(conns, source)
            for c in conns:
                c.last_error_status = exc.status
                if exc.needs_reauth:
                    c.status = BankConnectionStatus.NEEDS_REAUTH
                c.save(update_fields=["last_error_status", "status"])
        for c in conns:
            record_event(
                "bank_feed.sync_failed",
                actor=_user(actor),
                request=request,
                target=c,
                outcome="failure",
                metadata={"connection_id": c.pk, "status": exc.status},
            )
        raise
    kind = line_source(source)
    by_id = {a.external_id: a for a in snap.accounts}
    results, missing, new_total, pending, skipped, covered = {}, 0, 0, 0, 0, 0
    with transaction.atomic():
        conns = _still_fed(conns, source)
        for c in conns:
            account = by_id.get(c.external_account_id)
            if account is None:
                missing += 1
                c.last_error_status = 404
                c.save(update_fields=["last_error_status"])
                continue
            lines, dropped = _drop_file_duplicates(c, account.lines, start)
            new, seen = _services().store_lines(c, lines, source=kind, actor=actor)
            # One stored while the bank was answering stands: this one may be older, and
            # the lines just stored count on top of it (closing_cents).
            newer = BankBalance.objects.filter(
                connection=c,
                as_of=account.balance_on,
                source__in=FEED_SOURCES,
                recorded_at__gt=asked_at,
            )
            if (
                account.balance_cents is not None
                and account.balance_on is not None
                and not newer.exists()
            ):
                _services().store_balance(
                    c, BalanceInfo(account.balance_on, account.balance_cents), kind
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
        _mirror(snap, complete=False, source=source)
        note_request(
            FetchKind.SYNC,
            actor=actor,
            source=source,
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
    """The daily task: one sync per connection when the feature is on, the
    connection is set up, an account is fed by it and it has not synced
    successfully today (its time may move, core.job_times). Returns how many were synced."""
    if not _services().feature_on():
        return 0
    _connections().ensure_first_simplefin()
    done = 0
    since = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    for source in _connections().live().filter(demo=False).order_by("id"):
        if not configured(source) or not mapped(source).exists():
            continue
        if _fetches(source).filter(kind=FetchKind.SYNC, ok=True, at__gte=since).exists():
            continue
        try:
            _sync_one(source, actor=SYSTEM)
        except BankFeedError:
            continue
        done += 1
    return done


# --- Health and System status ----------------------------------------------------------------


def last_fetch(source: FeedConnection | None = None) -> BankFeedFetch | None:
    return _fetches(source).exclude(kind=FetchKind.CLAIM).first()


def last_sync(source: FeedConnection | None = None) -> BankFeedFetch | None:
    return _fetches(source).filter(kind=FetchKind.SYNC).first()


def needs_attention(conn: BankConnection) -> bool:
    """A fed account not synced lately or asking to be reconnected."""
    if conn.status == BankConnectionStatus.NEEDS_REAUTH:
        return True
    if conn.last_synced_at is None:
        return timezone.now() - conn.created_at > datetime.timedelta(days=STALE_DAYS)
    return timezone.now() - conn.last_synced_at > datetime.timedelta(days=STALE_DAYS)


def _reconnect_words(source) -> str:
    if source.provider == FeedProvider.STRIPE_FA:
        return "Stripe refused the key: enter a new read-only key"
    return "SimpleFIN refused the access: enter a new Setup Token"


def connection_health(source: FeedConnection) -> tuple[bool, str]:
    """One connection's state, in words (Keys and connections, System status)."""
    conns = list(mapped(source))
    who = source.get_provider_display()
    if not configured(source):
        return False, f"{who} is not set up on Keys and connections"
    if not conns:
        return True, "Set up; no bank account linked yet"
    if any(c.status == BankConnectionStatus.NEEDS_REAUTH for c in conns):
        return False, _reconnect_words(source)
    last = last_sync(source)
    if last is not None and not last.ok:
        if last.code == "account_missing":
            return False, f"A linked account is no longer listed by {who}"
        status = f" (HTTP {last.http_status})" if last.http_status else ""
        return False, f"The last {who} sync failed: {last.code}{status}"
    if any(needs_attention(c) for c in conns):
        return False, f"Not synced for more than {STALE_DAYS} days"
    if last is not None and last.bridge_errors:
        return False, f"{who} reports a problem with a bank connection"
    return True, f"Synced in the last {STALE_DAYS} days"


def health() -> tuple[bool, str] | None:
    """The System status row (core.health): None until an account is fed.
    With several connections, the first problem is named with its connection."""
    if not _services().feature_on():
        return None
    _connections().ensure_first_simplefin()
    sources = [s for s in _connections().live().order_by("id") if mapped(s).exists()]
    if not sources:
        return None
    several = len(sources) > 1
    for source in sources:
        ok, words = connection_health(source)
        if not ok:
            return False, f"{source.name}: {words}" if several else words
    return True, f"Synced in the last {STALE_DAYS} days"
