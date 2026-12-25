"""Refresh and Sync as background worker jobs (D-KEYS, owner decision 2026-12-02).

Every bank connection's secret (a SimpleFIN Access URL, a Stripe financial
account key) is opened by the background worker alone: the internet-facing
web process holds no key that opens it. So the board's "Read the account
list" (Refresh) and "Sync now" buttons no longer call the provider while the
page waits: web checks the request (the right, the connection is set up, an
account is fed by it, SimpleFIN's daily budget), remembers that it was asked
and queues ``ledger.tasks.bank_feed_run``, whose arguments are ids and a word
only (never a secret). The worker does the work exactly as the button did
(the same audit entries: ids and counts only) and leaves its result, in
words, for the page: "Syncing... refresh in a minute" until then.
"""

from __future__ import annotations

import datetime

from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import require
from ledger.bankfeeds.base import BankFeedError
from ledger.bankfeeds.models import FeedConnection, FeedProvider

REFRESH, SYNC = "refresh", "sync"
ACTIONS = (REFRESH, SYNC)
VERBS = {REFRESH: "Reading the account list", SYNC: "Syncing"}
LABELS = {REFRESH: "Account list read", SYNC: "Sync"}
RESULT_MINUTES = 60  # how long the page shows a finished job's result
STALE_MINUTES = 10  # asked this long ago and not done: the worker may be stopped
_KEY = "bank_feed:job:{feed}:{action}"


def _key(feed_id: int, action: str) -> str:
    return _KEY.format(feed=int(feed_id), action=action)


def _feed():
    from ledger.bankfeeds import feed

    return feed


def _held(feed_id: int, action: str) -> dict | None:
    """What is remembered of this action's last request, one per action."""
    return cache.get(_key(feed_id, action))


def _stale(found: dict) -> bool:
    age = timezone.now() - found["at"]
    return bool(found.get("waiting")) and age > datetime.timedelta(minutes=STALE_MINUTES)


def ask(
    action: str,
    *,
    actor,
    source: FeedConnection | None = None,
    conn=None,
    request=None,
) -> FeedConnection:
    """Queue a Refresh (``source``, or the first SimpleFIN connection) or a
    Sync (``conn``'s connection, else ``source``). Raises BankFeedError
    (shown to the person) or PermissionDenied; returns the connection."""
    feed = _feed()
    if action not in ACTIONS:
        raise BankFeedError("Unknown action.")
    require(actor, "bank_feed.connect" if action == REFRESH else "bank_feed.sync")
    if action == SYNC and conn is not None:
        if not conn.feed_id:
            raise BankFeedError("This account is not fed by a bank connection.")
        source = conn.feed
    if source is None:
        source = feed.default_source()
    if source is None or source.removed_at is not None:
        raise feed._not_configured(None)
    if not feed.configured(source):
        raise feed._not_configured(source)
    if action == SYNC and not feed.mapped(source).exists():
        raise BankFeedError("No association account is fed by this connection yet.")
    if source.provider == FeedProvider.SIMPLEFIN and feed.requests_left(source) <= 0:
        from ledger.bankfeeds.simplefin import SimpleFINError

        raise SimpleFINError("too_many")
    found = _held(source.pk, action)
    if found and found["waiting"] and not _stale(found):
        return source  # already asked; the worker is on it
    cache.set(
        _key(source.pk, action),
        {"waiting": True, "action": action, "at": timezone.now(), "feed_id": source.pk},
        RESULT_MINUTES * 60,
    )
    record_event(
        "bank_feed.sync_requested",
        actor=actor,
        request=request,
        target=source,
        metadata={
            "feed_id": source.pk,
            "action": action,
            "connection_id": getattr(conn, "pk", None),
        },
    )
    feed_id, actor_id, conn_id = source.pk, actor.pk, getattr(conn, "pk", None)

    def queue():
        from ledger.tasks import bank_feed_run

        try:
            bank_feed_run.defer(
                action=action, actor_id=actor_id, feed_id=feed_id, connection_id=conn_id
            )
        except Exception:
            cache.delete(_key(feed_id, action))  # nothing is queued: the next press asks again
            raise

    transaction.on_commit(queue)
    return source


def run(action: str, actor_id: int, feed_id: int, connection_id: int | None = None) -> bool:
    """The worker's side: the Refresh or Sync the person asked for, with
    their rights checked again; its result is kept for the page."""
    from django.contrib.auth import get_user_model

    from core import credentials
    from ledger.bankfeeds import connections, services

    feed = _feed()
    credentials.forget()  # the keys as saved now, not this process's copy
    actor = get_user_model().objects.filter(pk=actor_id, is_active=True).first()
    source = connections.live().filter(pk=feed_id).first()
    ok, words = False, ""
    try:
        if actor is None or source is None or action not in ACTIONS:
            raise BankFeedError("Nothing was done: the connection or the person is gone.")
        if action == REFRESH:
            snap = feed.refresh_accounts(source, actor=actor)
            words = f"The connection lists {len(snap.accounts)} account(s)."
        else:
            conn = None
            if connection_id is not None:
                conn = services.connections().filter(pk=connection_id, feed=source).first()
                if conn is None:
                    raise BankFeedError("That account is no longer fed by this connection.")
            result = feed.sync(conn, actor=actor, source=None if conn else source)
            extra = (
                f"; {result['pending']} pending (stored once posted)" if result["pending"] else ""
            )
            words = f"{result['new']} new line(s), {result['seen']} already here{extra}."
        ok = True
    except BankFeedError as exc:
        words = str(exc)
    except PermissionDenied:
        words = "Nothing was done: you no longer have the right to do this."
    cache.set(
        _key(feed_id, action),
        {
            "waiting": False,
            "action": action,
            "at": timezone.now(),
            "feed_id": feed_id,
            "ok": ok,
            "words": words[:300],
        },
        RESULT_MINUTES * 60,
    )
    return ok


def shown(source: FeedConnection | None) -> dict | None:
    """The connection's Refresh or Sync for the page: the newest one still
    waiting, else the newest (stale when the worker has not answered in
    STALE_MINUTES, or its result)."""
    if source is None:
        return None
    held = [h for a in ACTIONS if (h := _held(source.pk, a))]
    if not held:
        return None
    found = max(held, key=lambda h: (bool(h.get("waiting")) and not _stale(h), h["at"]))
    stale = _stale(found)
    action = found.get("action", SYNC)
    return {
        **found,
        "waiting": bool(found.get("waiting")),
        "stale": stale,
        "verb": VERBS.get(action, VERBS[SYNC]),
        "label": LABELS.get(action, LABELS[SYNC]),
    }
