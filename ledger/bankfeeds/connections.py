"""Bank connections (D148): several at once, each named, each with its own
credential entry on Keys and connections.

A connection (``FeedConnection``) is one provider login: a SimpleFIN Bridge
login (one Setup Token, one bank login) or a Stripe account's read-only key
for its financial accounts. Its credential is one of the fixed entries in
``core.credentials.BANK_FEED_CREDENTIALS`` (``simplefin`` for the first
SimpleFIN connection, as before 0.55, then ``simplefin_2``... and
``stripe_fa_1``...), so every one follows the SimpleFIN rules: a second
board member approves each change, the provider login is pinned, moving the
pin takes two board members and 72 hours.

Adding, renaming and removing a connection is a sysadmin's (it sits next to
its key); the board is told. A connection whose key is still saved, or that
still feeds an association bank account, cannot be removed. An entry freed
by a removed connection is offered again only after the never-used ones; it
keeps its pin, so a different login there is a pin move.

An install with the single SimpleFIN feed set up only in the server's .env
gets its connection ("SimpleFIN", entry ``simplefin``) the first time the
feed is used (``ensure_first_simplefin``); one set up on Keys and connections
got it from migration 0101. Nothing is typed again either way.
"""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM, require
from ledger.bankfeeds.base import BankFeedError, clean_text
from ledger.bankfeeds.models import FeedConnection, FeedProvider, SimpleFINAccount

FIRST_SIMPLEFIN = "simplefin"
FIRST_SIMPLEFIN_NAME = "SimpleFIN"


def _user(actor):
    return None if actor is SYSTEM else actor


def live():
    return FeedConnection.objects.filter(removed_at__isnull=True)


def for_credential(service_key: str) -> FeedConnection | None:
    return live().filter(credential=service_key).first()


def credential_entries(provider: str) -> list[str]:
    from core import credentials

    return [k for k, (p, _) in credentials.BANK_FEED_CREDENTIALS.items() if p == provider]


def secret_name(conn: FeedConnection) -> str:
    from core import credentials

    return credentials.bank_feed_secret_name(conn.credential)


def secret(conn: FeedConnection) -> str:
    """The connection's credential (Access URL or Stripe key), never shown.
    Only the worker opens it (D-KEYS, 2026-12-02): in web it reads as ""."""
    from core import credentials

    name = secret_name(conn)
    return str(credentials.get(name) or "") if name else ""


def configured(conn: FeedConnection) -> bool:
    """A credential is set for the connection. Web cannot open it (D-KEYS):
    it asks only whether one is saved (its form was checked when it was
    saved); the worker also checks that it reads correctly."""
    from core import credentials

    name = secret_name(conn)
    if not name:
        return False
    if not credentials.opens_here(name):
        return credentials.is_set(name)
    if conn.provider == FeedProvider.SIMPLEFIN:
        from ledger.bankfeeds import simplefin

        try:
            simplefin.parse_access_url(secret(conn))
        except simplefin.SimpleFINError:
            return False
        return True
    from ledger.bankfeeds import stripe_fa

    return not stripe_fa.key_problem(secret(conn))


def ensure_first_simplefin() -> FeedConnection | None:
    """The first SimpleFIN connection, made when the feed is set up (Keys and
    connections or the server's .env) but no connection holds its entry
    yet. Mirrored accounts and fed bank accounts without a connection (from
    before 0.55) are linked to it. None when SimpleFIN is not set up."""
    conn = for_credential(FIRST_SIMPLEFIN)
    if conn is None:
        from core import credentials

        if not credentials.is_set("SIMPLEFIN_ACCESS_URL"):
            return None
        try:
            with transaction.atomic():
                conn = FeedConnection.objects.create(
                    name=FIRST_SIMPLEFIN_NAME,
                    provider=FeedProvider.SIMPLEFIN,
                    credential=FIRST_SIMPLEFIN,
                )
        except IntegrityError:  # made by another process just now
            conn = for_credential(FIRST_SIMPLEFIN)
            if conn is None:
                return None
    SimpleFINAccount.objects.filter(feed__isnull=True).update(feed=conn)
    return conn


def _free_entry(provider: str) -> str:
    """The first entry no live connection holds: never-used ones first."""
    from core.models import CredentialChange

    held = set(live().values_list("credential", flat=True))
    used = set(FeedConnection.objects.values_list("credential", flat=True)) | set(
        CredentialChange.objects.values_list("service", flat=True)
    )
    free = [k for k in credential_entries(provider) if k not in held]
    fresh = [k for k in free if k not in used]
    if fresh or free:
        return (fresh or free)[0]
    raise BankFeedError(
        "Every connection of this type is in use. Remove one you no longer need first."
    )


def _tell_board(subject: str, body: str) -> None:
    from comms.notify import mail_board
    from community.services import board_emails

    def send():
        try:
            mail_board(board_emails(), subject=subject, body=body, area="finance")
        except Exception:  # the change stands; only the notice failed
            return

    transaction.on_commit(send)


def add(*, name: str, provider: str, actor, request=None) -> FeedConnection:
    """A new named connection; its key is then entered on its own card on
    Keys and connections (a second board member approves it)."""
    require(actor, "bank_feed.manage_connections")
    name = clean_text(name, 80)
    if not name:
        raise BankFeedError("Give the connection a name, e.g. Operating bank or Stripe reserve.")
    if provider not in FeedProvider.values:
        raise BankFeedError("Choose SimpleFIN Bridge or Stripe financial account.")
    if live().filter(name__iexact=name).exists():
        raise BankFeedError("Another connection already has that name.")
    with transaction.atomic():
        conn = FeedConnection.objects.create(
            name=name,
            provider=provider,
            credential=_free_entry(provider),
            created_by=_user(actor),
        )
        record_event(
            "bank_feed.connection_added",
            actor=_user(actor),
            request=request,
            target=conn,
            metadata={"feed_id": conn.pk, "provider": provider, "credential": conn.credential},
        )
        _tell_board(
            f"Bank connection added: {conn.name}",
            f"A sysadmin added the bank connection {conn.label}. Its key is entered next on "
            "Keys and connections and takes effect only once another board member approves it.",
        )
    return conn


def rename(conn: FeedConnection, *, name: str, actor, request=None) -> FeedConnection:
    require(actor, "bank_feed.manage_connections")
    name = clean_text(name, 80)
    if not name:
        raise BankFeedError("Give the connection a name.")
    if live().filter(name__iexact=name).exclude(pk=conn.pk).exists():
        raise BankFeedError("Another connection already has that name.")
    conn = live().get(pk=conn.pk)
    conn.name = name
    conn.save(update_fields=["name"])
    record_event(
        "bank_feed.connection_renamed",
        actor=_user(actor),
        request=request,
        target=conn,
        metadata={"feed_id": conn.pk},
    )
    return conn


def remove(conn: FeedConnection, *, actor, request=None) -> FeedConnection:
    """Retire a connection no longer used: its key removed first (a board
    member approves that) and no association account fed by it."""
    from core import credentials
    from ledger.bankfeeds.services import connections

    require(actor, "bank_feed.manage_connections")
    with transaction.atomic():
        conn = FeedConnection.objects.select_for_update().get(pk=conn.pk, removed_at__isnull=True)
        if connections().filter(feed=conn).exists():
            raise BankFeedError(
                "This connection still feeds a bank account: stop that feed on the Bank feed "
                "page first."
            )
        if credentials.portal_names(conn.credential) or any(
            cs.state in credentials.OPEN_STATES
            for cs in credentials.state().changes
            if cs.change.service == conn.credential
        ):
            raise BankFeedError(
                "Remove this connection's key on its Keys and connections card first (a board "
                "member approves that), then remove the connection."
            )
        name = secret_name(conn)
        if name and credentials.is_set(name):
            # Nothing saved here, so the server's own settings hold it: the
            # connection would be made again at the next look.
            raise BankFeedError(
                "The server's own settings hold this connection's key, so the portal would add "
                "the connection again. Have it taken out of the server's settings first."
            )
        conn.removed_at = timezone.now()
        conn.removed_by = _user(actor)
        conn.save(update_fields=["removed_at", "removed_by"])
        SimpleFINAccount.objects.filter(feed=conn).update(listed=False)
        record_event(
            "bank_feed.connection_removed",
            actor=_user(actor),
            request=request,
            target=conn,
            metadata={"feed_id": conn.pk, "credential": conn.credential},
        )
        _tell_board(
            f"Bank connection removed: {conn.name}",
            f"A sysadmin removed the bank connection {conn.label}. Its lines and matches are kept.",
        )
    return conn


def overview() -> list[dict]:
    """Each live connection for Keys and connections and the Bank feed page:
    its key's state and its health, never a value."""
    from core import credentials
    from ledger.bankfeeds import feed

    ensure_first_simplefin()
    rows = []
    for conn in live().order_by("name", "id"):
        service = credentials.BY_KEY.get(conn.credential)
        ok, words = feed.connection_health(conn)
        rows.append(
            {
                "conn": conn,
                "service": service,
                "configured": configured(conn),
                "status": credentials.status(conn.credential) if service else {},
                "health_ok": ok,
                "health": words,
                "accounts": feed.mapped(conn).count(),
            }
        )
    return rows
