"""Reading the association inbox (part 1, 0.70.0; docs/claude/inbox.md).

Every 2 minutes the worker signs in to the mailbox over IMAP over TLS (port
993, certificates and host name verified, the host pinned to the public
address it resolves to, as the bounce mailbox), reads each message it has
not read yet once, and moves each imported message to the folder
``Portal imported``. Nothing is ever deleted from the mailbox: mail that is
not imported (not to the reply address or a topic address, from a blocked
sender, marked as spam by the provider) is left where it is, and the reader
remembers how far it got by the folder's UIDs. Junk a person deletes in the
Inbox is moved to the mailbox's Trash, which the provider empties.

The connection test sends one email to a fresh ``board+<code>@`` and one to
each topic address; the reader recognizes them by their test header and
records which arrived. The health check turns red after 30 minutes without a
successful read, and names the topic addresses whose test did not arrive.
"""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import imaplib
import logging
import re
import secrets
import ssl
from dataclasses import dataclass

from django.conf import settings
from django.db import InterfaceError, OperationalError, transaction
from django.utils import timezone

from comms import inbox, inbox_match, inbox_parse, inbox_receive
from comms.bounces import FAILURE_WORDS, MailboxError, tls_context
from comms.models import InboxHold
from core.scoping import system_access

logger = logging.getLogger(__name__)

IMPORTED_FOLDER = "Portal imported"
TRASH_NAMES = ("Trash", "INBOX.Trash", "Deleted Items", "Deleted Messages", "[Gmail]/Trash")
BATCH = 100  # messages per read
TIMEOUT_SECONDS = 30
MAX_MESSAGE_BYTES = 20 * 1024 * 1024  # larger: only its header is imported
HEADER_BYTES = 256 * 1024
STALE_MINUTES = 30  # no successful read for this long: the health check is red
TEST_WAIT_MINUTES = 30  # a test email not back after this long: its address fails
TEST_HEADER = "X-Portal-Inbox-Test"
# The connection test's fixed text: on a test system the testers-only backend
# lets the test through to the inbox addresses only with exactly this text
# (D-TESTMAIL-INBOX, comms/testmail.py).
TEST_SUBJECT = "Association inbox test"
TEST_BODY = (
    "The portal sent this to check that mail to this address reaches the "
    "association inbox. It is moved to Portal imported and never shown in the Inbox."
)
ALERT_HOURS = 24  # the board is told once a day while the inbox is failing

_SIZE_RE = re.compile(rb"RFC822\.SIZE (\d+)")
_UIDVALIDITY_RE = re.compile(rb"UIDVALIDITY (\d+)")
_COPYUID_RE = re.compile(rb"COPYUID \d+ \S+ (\S+)")


# --- Configuration ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    user: str
    password: str
    folder: str
    reply_address: str
    authserv_id: str
    configured: bool
    problem: str = ""


_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_HOST_RE = re.compile(rf"^{_LABEL}(\.{_LABEL})+$")


def config() -> Config:
    from core import credentials

    host = (credentials.get("INBOX_IMAP_HOST") or "").strip().lower()
    user = credentials.get("INBOX_IMAP_USER") or ""
    password = credentials.get("INBOX_IMAP_PASSWORD") or ""
    folder = (credentials.get("INBOX_IMAP_FOLDER") or "INBOX").strip()
    reply = inbox.configured_reply_address()
    authserv = (credentials.get("INBOX_AUTHSERV_ID") or "").strip().lower()
    try:
        port = int(credentials.get("INBOX_IMAP_PORT") or 993)
    except (TypeError, ValueError):
        port = 0

    def no(problem):
        return Config(host, port, "", "", folder, reply, authserv, False, problem)

    if not host:
        return no("The inbox's IMAP server is not set.")
    if not _HOST_RE.match(host):
        return no("The inbox's IMAP server is not a host name.")
    if port != 993:
        return no("The inbox is read over TLS on port 993 only.")
    if "@" not in reply:
        return no("The reply address is not set.")
    password_set = bool(password) or credentials.is_set("INBOX_IMAP_PASSWORD")
    if not (user and password_set):
        return no("The inbox's user name and password are not set.")
    return Config(
        host, port, user, password, folder, reply, inbox_parse.authserv_for(host, authserv), True
    )


def active() -> bool:
    return inbox.feature_on() and config().configured


# --- The mailbox -----------------------------------------------------------------------------


def _quoted(folder: str) -> str:
    clean = "".join(ch for ch in folder if ch.isprintable() and ch not in '"\\')[:100]
    return f'"{clean or "INBOX"}"'


class Mailbox:
    """A short IMAP session. ``factory`` is imaplib.IMAP4_SSL (tests pass a
    fake). Never deletes a message: imported mail is moved (MOVE, or COPY
    where MOVE is missing, the original then only marked as read)."""

    def __init__(self, cfg: Config, factory=None):
        self.cfg = cfg
        self.factory = factory
        self.conn = None
        self.uidvalidity = ""
        self._caps: set[str] = set()

    def _real_factory(self):
        from core import credential_checks
        from core.email import pin_wanted

        if not pin_wanted(self.cfg.host):
            return imaplib.IMAP4_SSL
        addresses = credential_checks.public_addresses(self.cfg.host)
        if not addresses:
            raise MailboxError("not_public")
        return credential_checks.pinned_imap(addresses)

    def __enter__(self):
        if self.factory is None:
            self.factory = self._real_factory()
        try:
            self.conn = self.factory(
                self.cfg.host, self.cfg.port, ssl_context=tls_context(), timeout=TIMEOUT_SECONDS
            )
        except (ssl.SSLError, ssl.CertificateError) as exc:
            raise MailboxError("tls") from exc
        except (OSError, imaplib.IMAP4.error) as exc:
            raise MailboxError("connect") from exc
        try:
            self.conn.login(self.cfg.user, self.cfg.password)
        except imaplib.IMAP4.error as exc:
            self._close()
            raise MailboxError("auth") from exc
        except OSError as exc:
            self._close()
            raise MailboxError("connect") from exc
        self._caps = {str(c).upper() for c in getattr(self.conn, "capabilities", ()) or ()}
        self.select(self.cfg.folder)
        return self

    def select(self, folder: str) -> None:
        try:
            typ, _ = self.conn.select(_quoted(folder))
        except (imaplib.IMAP4.error, OSError) as exc:
            self._close()
            raise MailboxError("protocol") from exc
        if typ != "OK":
            self._close()
            raise MailboxError("folder")
        try:
            _typ, data = self.conn.response("UIDVALIDITY")
            value = (data or [b""])[0] or b""
            self.uidvalidity = (value.decode() if isinstance(value, bytes) else str(value))[:20]
        except (imaplib.IMAP4.error, OSError, AttributeError):
            self.uidvalidity = ""

    def _close(self):
        with contextlib.suppress(Exception):
            self.conn.logout()

    def __exit__(self, *exc):
        self._close()
        return False

    def _ok(self, typ):
        if typ != "OK":
            raise MailboxError("protocol")

    def new_uids(self, after: int, limit: int = BATCH) -> list[int]:
        try:
            typ, data = self.conn.uid("SEARCH", None, f"UID {after + 1}:*")
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailboxError("protocol") from exc
        self._ok(typ)
        uids = sorted(int(u) for u in (data[0] or b"").split() if u.isdigit() and int(u) > after)
        return uids[:limit]

    def size(self, uid: int) -> int:
        try:
            typ, data = self.conn.uid("FETCH", str(uid), "(RFC822.SIZE)")
            self._ok(typ)
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailboxError("protocol") from exc
        head = b" ".join((d[0] if isinstance(d, tuple) else d) for d in data or [] if d is not None)
        found = _SIZE_RE.search(head if isinstance(head, bytes) else b"")
        return int(found.group(1)) if found else 0

    def fetch(self, uid: int, *, headers_only: bool = False) -> bytes:
        part = f"(BODY.PEEK[HEADER]<0.{HEADER_BYTES}>)" if headers_only else "(BODY.PEEK[])"
        try:
            typ, data = self.conn.uid("FETCH", str(uid), part)
            self._ok(typ)
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailboxError("protocol") from exc
        for item in data or []:
            if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], bytes):
                return item[1][:MAX_MESSAGE_BYTES]
        return b""

    def ensure_folder(self, folder: str) -> None:
        with contextlib.suppress(imaplib.IMAP4.error, OSError):
            self.conn.create(_quoted(folder))  # "already exists" is fine

    def move(self, uid: int, folder: str) -> None:
        """Move one message (never a delete: without MOVE it is copied and
        the original only marked as read)."""
        try:
            if "MOVE" in self._caps:
                typ, _ = self.conn.uid("MOVE", str(uid), _quoted(folder))
                self._ok(typ)
                return
            typ, _ = self.conn.uid("COPY", str(uid), _quoted(folder))
            self._ok(typ)
            typ, _ = self.conn.uid("STORE", str(uid), "+FLAGS", "(\\Seen)")
            self._ok(typ)
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailboxError("protocol") from exc

    def find_by_message_id(self, message_id: str) -> list[int]:
        clean = "".join(ch for ch in message_id if ch.isprintable() and ch not in '"\\<>')
        if not clean:
            return []
        try:
            typ, data = self.conn.uid("SEARCH", None, "HEADER", "Message-ID", f'"{clean}"')
            self._ok(typ)
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailboxError("protocol") from exc
        return [int(u) for u in (data[0] or b"").split() if u.isdigit()]

    def trash_folder(self) -> str:
        """The folder marked \\Trash (RFC 6154), else a usual name."""
        try:
            typ, data = self.conn.list()
            self._ok(typ)
        except (imaplib.IMAP4.error, OSError, MailboxError):
            data = []
        names = []
        for line in data or []:
            text = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
            found = re.match(r'^\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) "?(?P<name>.*?)"?$', text)
            if not found:
                continue
            names.append(found.group("name"))
            if "\\trash" in found.group("flags").lower():
                return found.group("name")
        for name in TRASH_NAMES:
            if name in names:
                return name
        return ""


# --- Reading ---------------------------------------------------------------------------------


def _spam(raw: bytes) -> bool:
    """Mail the provider marked as spam is not read."""
    head = raw[:HEADER_BYTES].split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0].lower()
    return b"\nx-spam-flag: yes" in b"\n" + head or b"\nx-spam-status: yes" in b"\n" + head


def _place(cfg: Config, uidvalidity: str) -> str:
    """Which folder of which mailbox ``last_uid`` counts in: two mailboxes can
    have the same UIDVALIDITY (#688), so the server, account and folder are
    part of it, as a short hash."""
    if not uidvalidity:
        return ""
    where = "\n".join((cfg.host, cfg.user.strip().lower(), cfg.folder))
    return f"{uidvalidity[:11]}.{hashlib.sha256(where.encode()).hexdigest()[:8]}"


# What a read of the mailbox writes. The connection test's fields are written
# only when its email arrives: a test sent during a read is not lost (#688).
READ_FIELDS = (
    "last_attempt_at",
    "last_success_at",
    "last_failure_at",
    "last_failure",
    "last_read",
    "last_imported",
    "last_skipped",
    "uid_validity",
    "last_uid",
    "trash_through",
)
TEST_FIELDS = ("test_token", "test_sent_at", "test_arrived_at", "test_missing", "test_auth")
TEST_FIELDS += ("test_auth_detail",)


def poll(*, factory=None, now=None) -> dict:
    """One read of the mailbox (the periodic task). Returns counts only."""
    from comms.inbox_receive import StorageDown
    from comms.models import InboxPollState

    cfg = config()
    if not cfg.configured:
        return {"state": "not_configured"}
    now = now or timezone.now()
    state = InboxPollState.get()
    state.last_attempt_at = now
    counts = dict.fromkeys(
        ("read", "imported", "landed", "held", "filed", "skipped", "duplicates", "failed"), 0
    )
    try:
        with Mailbox(cfg, factory) as box:
            place = _place(cfg, box.uidvalidity)
            if place and state.uid_validity == box.uidvalidity:
                state.uid_validity = place  # kept before the mailbox was part of it
            elif place and state.uid_validity != place:
                state.uid_validity, state.last_uid = place, 0
            topics = None
            to_move: list[int] = []
            stopped = ""
            converted = inbox_receive.Converted()
            for uid in box.new_uids(state.last_uid):
                counts["read"] += 1
                size = box.size(uid)
                large = size > MAX_MESSAGE_BYTES
                raw = box.fetch(uid, headers_only=large)
                try:
                    outcome = _one(
                        raw,
                        uid,
                        cfg,
                        large=large,
                        now=now,
                        topics=topics,
                        state=state,
                        converted=converted,
                    )
                except (StorageDown, OperationalError, InterfaceError) as exc:
                    # The portal's own storage or database, not the message:
                    # stop here, so the next read starts with this one.
                    logger.warning("inbox.store_failed", extra={"exc_type": type(exc).__name__})
                    stopped = "storage"
                    counts["read"] -= 1
                    break
                except Exception as exc:
                    # One bad message never stops the inbox: it is left in the
                    # mailbox (never moved, never deleted), the read goes on
                    # and last_uid passes it, so it is not read again. Only
                    # the error's type is logged (no address, subject or text).
                    logger.warning("inbox.message_failed", extra={"exc_type": type(exc).__name__})
                    outcome = {"count": "failed"}
                if outcome["count"] == "later":  # the next read starts with this one
                    counts["read"] -= 1
                    break
                topics = outcome.get("topics", topics)
                counts[outcome["count"]] += 1
                counts["imported"] += 1 if outcome.get("imported") else 0
                if outcome.get("move"):
                    to_move.append(uid)
                state.last_uid = max(state.last_uid, uid)
            if to_move:
                box.ensure_folder(IMPORTED_FOLDER)
                for uid in to_move:
                    box.move(uid, IMPORTED_FOLDER)
            _trash_junk(box, state)
    except MailboxError as exc:
        state.last_failure_at = now
        state.last_failure = exc.code[:20]
        state.save(update_fields=READ_FIELDS)
        logger.warning("inbox.poll_failed", extra={"code": exc.code})
        return {"state": "failed", "code": exc.code, **counts}
    if stopped:
        state.last_failure_at, state.last_failure = now, stopped
        state.save(update_fields=READ_FIELDS)
        return {"state": "failed", "code": stopped, **counts}
    state.last_success_at = now
    state.last_failure = ""
    state.last_read = counts["read"]
    state.last_imported = counts["imported"]
    state.last_skipped = counts["skipped"]
    state.save(update_fields=READ_FIELDS)
    inbox_receive.rescan_waiting()
    if counts["read"]:
        from audit.models import Channel
        from audit.services import record_event

        record_event("inbox.read", actor=None, channel=Channel.WORKER, metadata=counts)
    return {"state": "ok", **counts}


def _one(
    raw: bytes, uid: int, cfg: Config, *, large: bool, now, topics, state, converted=None
) -> dict:
    """What to do with one message: (count key, whether to move it)."""
    if not raw or _spam(raw):
        return {"count": "skipped"}
    parsed = inbox_parse.parse(
        raw,
        trusted_authserv_id=cfg.authserv_id,
        headers_only=large,
        provider_stamps=provider_stamps(state),
    )
    if parsed.test_token:
        _latest_test(state)
        if state.test_token and secrets.compare_digest(parsed.test_token, state.test_token):
            _test_arrived(parsed, state, now)
            type(state).objects.filter(pk=state.pk, test_token=state.test_token).update(
                **{name: getattr(state, name) for name in TEST_FIELDS}
            )
            return {"count": "skipped", "move": True}
        return {"count": "skipped"}
    with system_access("inbox topics"):
        if topics is None:
            topics = inbox_match._topics()
        route = inbox_match.classify(parsed, topics=topics)
    if route.skip:
        return {"count": "skipped", "topics": topics}
    if converted is not None and converted.must_wait(parsed):
        return {"count": "later"}
    match = inbox_match.match(parsed, route, now=now)
    if parsed.forwarded and match.hold in (InboxHold.TOPIC, InboxHold.OTHER):
        # D-EMAIL-DOC: new mail that sends another email on is kept whole, so
        # the board, and the phishing check, see what was forwarded. A reply
        # to a thread is still cut to its new words.
        parsed.text = parsed.forwarded
    email, new = inbox_receive.store(
        parsed,
        raw,
        route,
        match,
        mailbox_uid=f"{state.uid_validity}:{uid}",
        now=now,
        converted=converted,
    )
    if not new:
        return {"count": "duplicates", "move": True, "topics": topics}
    # 0.77.0: the phishing check (a warning only; never raises, never stops the read).
    from comms import inbox_phishing

    inbox_phishing.record(email, parsed)
    if email.thread_message_id:
        key = "landed"
    elif email.state == "filed":
        key = "filed"
    else:
        key = "held"
        _paper_form(email)
    return {"count": key, "move": True, "topics": topics, "imported": True}


def _latest_test(state) -> None:
    """The connection test as it is now: one may have been sent since this
    read began."""
    now = type(state).objects.filter(pk=state.pk).values(*TEST_FIELDS).first() or {}
    for name, value in now.items():
        setattr(state, name, value)


def _paper_form(email) -> None:
    """A held email may be a paper ARC form by its printed reference (0.71.0):
    filed on the request for a reviewer's check, or a signed amendment
    ballot (filed for the teller), or left in the Inbox. Any
    problem leaves it in the Inbox; the read goes on (only the error's type is
    logged)."""
    from arc import services as arc_services

    try:
        if arc_services.paper_form_from_inbox(email) is not None:
            return
    except Exception as exc:
        logger.warning("inbox.paper_form_failed", extra={"exc_type": type(exc).__name__})
    # 2026-12-18: or a signed amendment ballot, by its AMD- reference or QR
    # code, filed on the ballot for its independent teller.
    from governance import amendment_paper

    try:
        amendment_paper.from_inbox(email)
    except Exception as exc:
        logger.warning("inbox.paper_ballot_failed", extra={"exc_type": type(exc).__name__})


def _trash_junk(box: Mailbox, state) -> int:
    """Move to the mailbox's Trash the junk deleted in the Inbox since the
    last read (found in Portal imported by its Message-ID)."""
    from comms.models import InboxAction, InboxActionKind

    with system_access("inbox trash"):
        pending = list(
            InboxAction.objects.filter(kind=InboxActionKind.DELETE_JUNK, pk__gt=state.trash_through)
            .select_related("email")
            .order_by("pk")[:50]
        )
    if not pending:
        return 0
    trash = box.trash_folder()
    moved = 0
    if trash:
        box.select(IMPORTED_FOLDER)
        for action in pending:
            message_id = action.email.message_id if action.email else ""
            for uid in box.find_by_message_id(message_id) if message_id else []:
                box.move(uid, trash)
                moved += 1
    state.trash_through = pending[-1].pk
    if moved:
        from audit.models import Channel
        from audit.services import record_event

        record_event(
            "inbox.trash_moved", actor=None, channel=Channel.WORKER, metadata={"count": moved}
        )
    return moved


# --- The connection test ---------------------------------------------------------------------


def provider_stamps(state) -> bool:
    """The last connection test's email came back carrying the mail
    provider's own Authentication-Results (trusted, whatever its verdict):
    evidence that the provider stamps inbound mail, so its header may sit
    below its own Received lines (``inbox_parse.auth_result``)."""
    return bool(state.test_auth) and (state.test_auth_detail or "").strip().lower() not in (
        "",
        inbox_parse.NO_RESULT,
        inbox_parse.NOT_PROVIDER,
    )


def _test_arrived(parsed, state, now) -> None:
    missing = set(state.test_missing.split())
    for addr in parsed.recipients:
        local, _, _domain = addr.partition("@")
        _head, plus, _code = local.partition("+")
        missing.discard("+" if plus else local)
        if plus:
            state.test_arrived_at = now
    if parsed.recipients:
        # The latest test email's result replaces the last one (it is kept
        # while a new test is on its way, so mail read meanwhile is judged as
        # before: owner 2026-12-04, every email showed Not checked).
        state.test_auth = "checked" if parsed.auth.checked else "not_checked"
        state.test_auth_detail = parsed.auth.detail[:120]
    state.test_missing = " ".join(sorted(missing))
    if missing:
        return
    from comms.models import InboxTopicAddress

    InboxTopicAddress.objects.filter(active=True).update(last_seen_at=now)


def send_connection_test(actor=None, *, now=None, keep_evidence: bool = False) -> dict:
    """Send one email to a fresh ``board+<code>@`` and one to each active
    topic address; the next reads record which came back.

    ``keep_evidence`` (the daily test only): the last test's result is kept
    until this test's own email comes back, so ``provider_stamps`` does not
    lapse meanwhile. Any other test (a check of the connection, which runs
    when it is saved) clears it, so evidence about one mail provider never
    carries over to another (security review IA-1)."""
    from django.core.mail import EmailMessage

    from comms.models import InboxPollState, InboxTopicAddress

    cfg = config()
    if not cfg.configured:
        return {"ok": False, "sent": 0}
    now = now or timezone.now()
    local, _, domain = cfg.reply_address.partition("@")
    token = secrets.token_hex(16)
    targets = {"+": f"{local}+{inbox.new_code()}@{domain}"}
    for topic in InboxTopicAddress.objects.filter(active=True):
        if topic.local_part != local:
            targets[topic.local_part] = f"{topic.local_part}@{domain}"
    with transaction.atomic():
        state = InboxPollState.objects.select_for_update().get(pk=InboxPollState.get().pk)
        state.test_token = token
        state.test_sent_at = now
        state.test_arrived_at = None
        if not keep_evidence:
            state.test_auth = ""
            state.test_auth_detail = ""
        state.test_missing = " ".join(sorted(targets))
        state.save()
    from comms import testmail

    sent = 0
    for address in targets.values():
        message = EmailMessage(
            TEST_SUBJECT, TEST_BODY, None, [address], headers={TEST_HEADER: token}
        )
        try:
            # Marks these sends as the connection test's own: on a test system
            # only they may reach the inbox addresses (D-TESTMAIL-INBOX).
            with testmail.inbox_connection_test():
                sent += message.send()
        except Exception as exc:  # reported by the health check (not back in time)
            logger.warning("inbox.test_send_failed", extra={"exc_type": type(exc).__name__})
    from audit.models import Channel
    from audit.services import record_event

    record_event(
        "inbox.connection_tested",
        actor=actor,
        channel=Channel.WORKER if actor is None else None,
        metadata={"topics": len(targets) - 1, "ok": sent == len(targets)},
    )
    return {"ok": sent == len(targets), "sent": sent}


def check_login(factory=None) -> None:
    """Sign in and select the folder only (the Keys and connections test)."""
    cfg = config()
    if not cfg.configured:
        raise MailboxError("not_configured")
    with Mailbox(cfg, factory):
        pass


# --- Health ----------------------------------------------------------------------------------


def _ago(at, now) -> str:
    minutes = int((now - at).total_seconds() // 60)
    return f"{minutes} min ago" if minutes < 120 else f"{minutes // 60} h ago"


def failing_topics(now=None) -> list[str]:
    """The addresses whose test email did not come back within
    TEST_WAIT_MINUTES (local parts; "+" is the board+code@ reply address)."""
    from comms.models import InboxPollState

    now = now or timezone.now()
    state = InboxPollState.objects.filter(pk=1).first()
    if state is None or state.test_sent_at is None or not state.test_missing:
        return []
    if state.test_sent_at > now - datetime.timedelta(minutes=TEST_WAIT_MINUTES):
        return []
    return state.test_missing.split()


def health(now=None):
    """core.health "Association inbox": hidden while not set up and off."""
    from comms.models import InboxPollState

    cfg = config()
    on = inbox.feature_on()
    if not cfg.configured:
        if on:
            return False, (
                "The association inbox is switched on but not connected: a sysadmin enters it "
                "on Keys and connections (Association inbox)"
            )
        return None
    if not on:
        return True, "Connected; the association inbox is switched off (Settings → Features)"
    now = now or timezone.now()
    state = InboxPollState.objects.filter(pk=1).first()
    if state is None or state.last_attempt_at is None:
        return True, "Connected; the first read runs within 2 minutes"
    stale = state.last_success_at is None or state.last_success_at < now - datetime.timedelta(
        minutes=STALE_MINUTES
    )
    if stale:
        words = FAILURE_WORDS.get(state.last_failure, "reading the inbox failed")
        fix = (
            "re-enter the password on Keys and connections (Association inbox)"
            if state.last_failure == "auth"
            else "test the connection again on Keys and connections (Association inbox)"
        )
        since = state.last_success_at
        return False, (
            f"The association inbox is not being read: {words} (last read "
            f"{_ago(since, now) if since else 'never'}). A sysadmin should {fix}. Outgoing "
            "email keeps working; replies wait safely in the mailbox"
        )
    failing = failing_topics(now)
    if failing:
        domain = cfg.reply_address.partition("@")[2]
        local = cfg.reply_address.partition("@")[0]
        names = ", ".join(
            f"{local}+code@{domain}" if f == "+" else f"{f}@{domain}" for f in failing
        )
        return False, (
            f"Test emails did not reach the association inbox: {names}. Mail to "
            "these addresses is not arriving (the mailbox's catch-all or plus addressing may be "
            "off). Test the connection again on Keys and connections (Association inbox)"
        )
    words = f"Last read {_ago(state.last_success_at, now)}"
    if state.test_auth == "checked":
        return True, f"{words}; the test email came back checked by the mail provider"
    if state.test_auth == "not_checked":
        reason = inbox_parse.auth_reason(state.test_auth_detail)
        return True, (
            f"{words}. The test email came back Not checked ({reason}), so genuine replies "
            "may also show Not checked: a sysadmin should enter the mail server's name in "
            "Authentication-Results on Keys and connections (Association inbox)"
        )
    return True, words


def daily(now=None) -> dict:
    """Once a day: send the connection test, and tell the board (once a day)
    while the inbox is failing."""
    from comms.models import InboxPollState

    if not active():
        return {"state": "off"}
    now = now or timezone.now()
    result = health(now)
    alerted = False
    if result and not result[0]:
        state = InboxPollState.get()
        if state.last_board_alert_at is None or state.last_board_alert_at < now - (
            datetime.timedelta(hours=ALERT_HOURS) - datetime.timedelta(minutes=30)
        ):
            alerted = _tell_board(result[1])
            if alerted:
                state.last_board_alert_at = now
                state.save(update_fields=["last_board_alert_at"])
    sent = send_connection_test(now=now, keep_evidence=True)
    return {"state": "ok", "alerted": alerted, "sent": sent["sent"]}


def _tell_board(words: str) -> bool:
    from django.core.mail import send_mail
    from django.urls import reverse

    from community.services import board_emails
    from core.site_name import short_name

    recipients = board_emails()
    if not recipients:
        return False
    link = settings.PORTAL_BASE_URL + reverse("sysadmin_home")
    body = (
        f"The association inbox needs attention: {words}.\n\n"
        "Nothing is lost. New mail waits in the mailbox until the inbox is working again.\n\n"
        f"What to do: ask a sysadmin to check System administration:\n{link}\n"
    )
    try:
        from core.email import mail_audience

        with mail_audience(recipients):  # D-SENT-LIST
            send_mail(f"[{short_name()}] Association inbox not working", body, None, recipients)
    except Exception as exc:
        logger.warning("inbox.board_alert_failed", extra={"exc_type": type(exc).__name__})
        return False
    return True
