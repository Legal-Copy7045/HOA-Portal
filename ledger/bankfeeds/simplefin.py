"""SimpleFIN Bridge client (https://www.simplefin.org/protocol.html), D123.

The protocol, in the three steps the portal uses:

1. A person creates a *Setup Token* at SimpleFIN Bridge. It is base64 of a
   claim URL (``https://<bridge>/simplefin/claim/<token>``).
2. The portal POSTs to the claim URL once (it works only once) and gets the
   *Access URL* back: ``https://<user>:<password>@<bridge>/simplefin``. The
   Access URL is the secret: it is kept only on Keys and connections (sealed
   with ``CREDENTIALS_KEK``), never shown, logged or audited.
3. ``GET <access>/accounts?start-date=...&end-date=...`` returns JSON: every
   account with its balance, balance date and transactions (id, posted,
   amount as a decimal string, description, payee, memo, pending).

Rules kept here: only the bridge hosts in ``SIMPLEFIN_HOSTS`` are ever
called (HTTPS, port 443, no redirects, timeouts, a size cap); amounts are
parsed as decimals to exact cents (never through a float; JSON numbers are
read as decimals too); a window is at most 90 days; failures are reported by
a short code and the HTTP status only. Text from the bridge is hostile: it
is cleaned and long digit runs are masked before anything stores or shows it.

Standard library only. ``transport`` is the one function that touches the
network; tests and the simulation replace it with a fake bridge.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import datetime
import http.client
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.outbound import http_request
from ledger.bankfeeds.base import (
    BANK_ID_MAX,
    BankFeedError,
    TransactionInfo,
    clean_description,
    clean_text,
    exact_cents,
)

logger = logging.getLogger(__name__)

DEFAULT_HOSTS = ("beta-bridge.simplefin.org", "bridge.simplefin.org")
TIMEOUT_SECONDS = 30
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_TOKEN_CHARS = 2000
MAX_ACCOUNTS = 50
MAX_TRANSACTIONS = 20_000
WINDOW_DAYS = 90  # the bridge serves at most 90 days in one request
REAUTH_STATUSES = {401, 403}

WORDS = {
    "not_configured": "SimpleFIN is not set up (Keys and connections).",
    "bad_token": "That is not a SimpleFIN Setup Token.",  # nosec B105 - an error message
    "bad_access": "The saved SimpleFIN access is not usable; enter a new Setup Token.",
    "host": "SimpleFIN may only be reached at the SimpleFIN Bridge host.",
    "claimed": "SimpleFIN refused the Setup Token: it was already used or has been revoked. "
    "Create a new one at SimpleFIN Bridge.",
    "auth": "SimpleFIN refused the access (revoked or expired): enter a new Setup Token on "
    "Keys and connections.",
    "payment": "SimpleFIN says the Bridge subscription needs attention (HTTP 402).",
    "network": "SimpleFIN Bridge could not be reached; the next sync tries again.",
    "http": "SimpleFIN Bridge answered with an error; the next sync tries again.",
    "bad_response": "SimpleFIN Bridge answered with something the portal cannot read.",
    "too_many": "Too many requests to SimpleFIN today; the daily sync tries again tomorrow.",
    "incomplete": "SimpleFIN listed more than the portal reads at once, so nothing was stored.",
    "bad_amount": "An amount from SimpleFIN is not an exact number of cents.",
}


class SimpleFINError(BankFeedError):
    """A refusal or failure: a short code, the HTTP status (0 when none)."""

    def __init__(self, code: str, status: int = 0):
        self.code = code
        self.status = status
        self.needs_reauth = code == "auth"
        words = WORDS.get(code, WORDS["http"])
        if status and code in ("http", "auth", "payment"):
            words = f"{words} (HTTP {status})"
        super().__init__(words)


def allowed_hosts() -> tuple[str, ...]:
    hosts = getattr(settings, "SIMPLEFIN_HOSTS", None) or DEFAULT_HOSTS
    if isinstance(hosts, str):
        hosts = [h for h in hosts.split(",") if h.strip()]
    from core import environment

    # The test box (D132): only the SimpleFIN demo bridge, which holds no
    # real account.
    return tuple(
        h.strip().lower() for h in hosts if environment.bank_environment_allowed(h.strip().lower())
    )


def _host_ok(parts: urllib.parse.SplitResult) -> bool:
    try:
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and (parts.hostname or "") in allowed_hosts()
        and port in (None, 443)
        and not parts.query
        and not parts.fragment
    )


# --- Setup token and Access URL ------------------------------------------------------------


@sensitive_variables("token", "raw", "url")
def decode_setup_token(token: str) -> str:
    """The claim URL inside a Setup Token. Raises SimpleFINError("bad_token"
    or "host"). Nothing is sent anywhere."""
    raw = "".join((token or "").split())
    if not raw or len(raw) > MAX_TOKEN_CHARS:
        raise SimpleFINError("bad_token")
    raw += "=" * (-len(raw) % 4)
    try:
        url = base64.b64decode(raw, altchars=b"-_" if ("-" in raw or "_" in raw) else None)
        url = url.decode("ascii")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise SimpleFINError("bad_token") from None
    if not url.isprintable() or " " in url:
        raise SimpleFINError("bad_token")
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:  # e.g. an unclosed bracket in the host
        raise SimpleFINError("bad_token") from None
    if parts.username or parts.password or "/claim/" not in parts.path:
        raise SimpleFINError("bad_token")
    if not _host_ok(parts):
        raise SimpleFINError("host")
    return url


@dataclass(frozen=True)
class Access:
    """A parsed Access URL. Its repr never shows the credentials."""

    host: str
    path: str
    username: str = field(repr=False)
    password: str = field(repr=False)

    def __repr__(self) -> str:
        return f"<SimpleFIN access {self.host}>"

    @property
    def base(self) -> str:
        return f"https://{self.host}{self.path}"

    def authorization(self) -> str:
        pair = f"{self.username}:{self.password}".encode()
        return "Basic " + base64.b64encode(pair).decode()


@sensitive_variables("text", "parts")
def parse_access_url(text: str) -> Access:
    """An Access URL as the bridge returns it. Raises SimpleFINError."""
    text = (text or "").strip()
    if not text or len(text) > MAX_TOKEN_CHARS or not text.isprintable() or " " in text:
        raise SimpleFINError("bad_access")
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        raise SimpleFINError("bad_access") from None
    if not (parts.username and parts.password):
        raise SimpleFINError("bad_access")
    if not _host_ok(parts):
        raise SimpleFINError("host")
    path = parts.path.rstrip("/")
    if not re.fullmatch(r"(/[A-Za-z0-9._~-]+)*", path):
        raise SimpleFINError("bad_access")
    return Access(
        host=parts.hostname,
        path=path,
        username=urllib.parse.unquote(parts.username),
        password=urllib.parse.unquote(parts.password),
    )


def looks_like_access_url(text: str) -> bool:
    return (text or "").strip().lower().startswith("https://")


def host_of(value: str) -> str:
    """The bridge host of a Setup Token or Access URL ("" when unreadable)."""
    try:
        if looks_like_access_url(value):
            return parse_access_url(value).host
        return urllib.parse.urlsplit(decode_setup_token(value)).hostname or ""
    except SimpleFINError:
        return ""


# --- The network -------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_opener = urllib.request.build_opener(_NoRedirect())


def _transport(method: str, url: str, headers: dict, data: bytes | None) -> tuple[int, bytes]:
    """(HTTP status, body). Status 0 when the bridge could not be reached."""
    request = http_request(url, data=data, method=method, headers=headers)
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:  # nosec B310
            return getattr(response, "status", 200), response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = exc.code
        with contextlib.suppress(Exception):
            exc.close()
        return status, b""
    except (OSError, http.client.HTTPException):
        return 0, b""


transport = _transport  # replaced in tests and the simulation


def _call(method: str, url: str, headers: dict, data: bytes | None = None) -> bytes:
    parts = urllib.parse.urlsplit(url.split("?", 1)[0])
    if not _host_ok(parts) or parts.username or parts.password:
        raise SimpleFINError("host")
    status, body = transport(method, url, {"Accept": "application/json", **headers}, data)
    if status == 0:
        logger.warning("bank_feed.simplefin_unreachable", extra={"status": 0})
        raise SimpleFINError("network")
    if status in REAUTH_STATUSES:
        logger.warning("bank_feed.simplefin_refused", extra={"status": status})
        raise SimpleFINError("auth", status)
    if status == 402:
        raise SimpleFINError("payment", status)
    if status == 429:
        raise SimpleFINError("too_many", status)
    if not 200 <= status < 300:
        logger.warning("bank_feed.simplefin_error", extra={"status": status})
        raise SimpleFINError("http", status)
    if len(body) > MAX_RESPONSE_BYTES:
        raise SimpleFINError("bad_response", status)
    return body


@sensitive_variables("token", "claim_url", "body", "access")
def claim(token: str) -> str:
    """Claim a Setup Token (once: the bridge refuses it afterwards) and
    return the Access URL, checked. Raises SimpleFINError."""
    claim_url = decode_setup_token(token)
    try:
        body = _call("POST", claim_url, {"Content-Length": "0"}, b"")
    except SimpleFINError as exc:
        if exc.code == "auth":  # 403: already claimed, or revoked
            raise SimpleFINError("claimed", exc.status) from None
        raise
    try:
        access = body.decode("ascii").strip()
    except UnicodeDecodeError:
        raise SimpleFINError("bad_response") from None
    parse_access_url(access)  # the same host rules as the claim URL
    if urllib.parse.urlsplit(access).hostname != urllib.parse.urlsplit(claim_url).hostname:
        raise SimpleFINError("host")
    return access


# --- Amounts and dates -----------------------------------------------------------------------


def to_cents_exact(value) -> int:
    """A SimpleFIN amount ("-33293.43", "100", "1.50") as integer cents,
    exactly (``base.exact_cents``): never through a float (a float in the
    JSON is refused; the decoder reads numbers as decimals), and a fraction
    of a cent ("1.005") is refused rather than rounded."""
    if isinstance(value, str) and not re.fullmatch(r"\s*[+-]?\d{1,15}(\.\d{1,12})?\s*", value):
        raise SimpleFINError("bad_amount")
    try:
        return exact_cents(value)
    except BankFeedError:
        raise SimpleFINError("bad_amount") from None


def _date(epoch) -> datetime.date | None:
    """The bank's date for a SimpleFIN timestamp (None if unusable).

    SimpleFIN sends ``posted`` (and ``balance-date``) as UNIX epoch seconds
    in UTC. A bank that knows only the posting *date* sends midnight UTC of
    that date: that is the date, and turning it into US local time would put
    it on the evening before, often in the previous (closed) month (BUG-014).
    So a timestamp exactly at midnight UTC is read as its UTC date; any other
    timestamp is a real moment and is read as the association's local date."""
    if isinstance(epoch, bool) or not isinstance(epoch, int | Decimal | str):
        return None
    try:
        seconds = int(Decimal(str(epoch)))
    except (InvalidOperation, ValueError):
        return None
    if seconds <= 0 or seconds > 4_102_444_800:  # after 2100
        return None
    moment = datetime.datetime.fromtimestamp(seconds, tz=datetime.UTC)
    if seconds % 86_400 == 0:  # date-only: midnight UTC of the posting date
        return moment.date()
    return timezone.localtime(moment).date()


def _first_epoch(day: datetime.date) -> int:
    """The start of ``day`` for a question to the bridge: its local or its UTC
    midnight, whichever comes first. A bank that knows only the date sends
    midnight UTC (``_date``), hours before the day begins here."""
    utc = datetime.datetime.combine(day, datetime.time(), tzinfo=datetime.UTC)
    return min(_epoch(day), int(utc.timestamp()))


def _epoch(day: datetime.date) -> int:
    local = timezone.make_aware(datetime.datetime.combine(day, datetime.time()))
    return int(local.timestamp())


# --- Reading accounts ---------------------------------------------------------------------


# A posted line, as every source gives one.
Line = TransactionInfo


@dataclass
class Account:
    external_id: str
    name: str
    org_name: str
    last_four: str
    currency: str
    balance_cents: int | None
    balance_on: datetime.date | None
    lines: list[Line] = field(default_factory=list)
    pending: int = 0
    skipped: int = 0
    note: str = ""  # e.g. a Stripe financial account's deposit insurance (D148)


@dataclass
class Snapshot:
    accounts: list[Account] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # the bridge's messages, cleaned

    @property
    def lines(self) -> int:
        return sum(len(a.lines) for a in self.accounts)


_TAIL_DIGITS = re.compile(r"(\d{4})\D*$")


def _last_four_of(name: str) -> str:
    """Banks often end an account's name with its last digits ("Checking
    (1234)", "x5678"). Only the last four are kept; the name is masked."""
    match = _TAIL_DIGITS.search(name or "")
    return match.group(1) if match else ""


def _text(row: dict) -> str:
    parts = []
    for key in ("payee", "description", "memo"):
        value = clean_text(row.get(key), 400)
        if value and all(value.casefold() not in p.casefold() for p in parts):
            parts.append(value)
    return clean_description(" - ".join(parts))


def _account(row: dict) -> Account | None:
    external = clean_text(row.get("id"), 255)
    if not external:
        return None
    raw_name = clean_text(row.get("name"), 400)
    org = row.get("org") if isinstance(row.get("org"), dict) else {}
    balance = row.get("balance")
    try:
        balance_cents = None if balance in (None, "") else to_cents_exact(balance)
    except SimpleFINError:
        balance_cents = None
    account = Account(
        external_id=external,
        name=clean_description(raw_name, 80) or "Bank account",
        org_name=clean_description(org.get("name") or org.get("domain"), 80),
        last_four=_last_four_of(raw_name),
        currency=clean_text(row.get("currency"), 10),
        balance_cents=balance_cents,
        balance_on=_date(row.get("balance-date")),
    )
    rows = row.get("transactions") or []
    if not isinstance(rows, list):
        rows = []
    if len(rows) > MAX_TRANSACTIONS:
        raise SimpleFINError("incomplete")  # never a part of the list as if it were all
    for txn in rows:
        if not isinstance(txn, dict):
            account.skipped += 1
            continue
        posted = _date(txn.get("posted"))
        if txn.get("pending") is True or posted is None:
            account.pending += 1  # stored once the bank posts it
            continue
        bank_id = clean_text(txn.get("id"), BANK_ID_MAX - 5)
        try:
            cents = to_cents_exact(txn.get("amount"))
        except SimpleFINError:
            account.skipped += 1
            continue
        if not bank_id:
            account.skipped += 1
            continue
        account.lines.append(Line(f"sfin:{bank_id}", posted, cents, _text(txn)))
    return account


def login_ref(host: str, accounts) -> str:
    """What the Keys and connections pin holds for SimpleFIN (EXP-004): the
    bridge host and a fingerprint of the bank login behind the Access URL,
    the set of its accounts (SimpleFIN account id and institution). The
    Access URL's own user name is new with every Setup Token, so it cannot be
    the pin; the accounts are the same for a reconnect of the same bank login
    and differ for anyone else's. "" when no account was listed."""
    import hashlib

    rows = sorted({f"{a.org_name}|{a.external_id}" for a in accounts if a.external_id})
    if not host or not rows:
        return ""
    return f"{host}#{hashlib.sha256(chr(10).join(rows).encode()).hexdigest()[:16]}"


def parse_accounts(body: bytes) -> Snapshot:
    try:
        data = json.loads(body, parse_float=Decimal)
    except (ValueError, RecursionError):
        raise SimpleFINError("bad_response") from None
    if not isinstance(data, dict) or not isinstance(data.get("accounts", []), list):
        raise SimpleFINError("bad_response")
    snap = Snapshot()
    for message in (data.get("errors") or [])[:10]:
        text = clean_description(message, 200) if isinstance(message, str) else ""
        if text:
            snap.errors.append(text)
    if len(data.get("accounts", [])) > MAX_ACCOUNTS:
        raise SimpleFINError("incomplete")
    for row in data.get("accounts", []):
        if isinstance(row, dict):
            account = _account(row)
            if account is not None:
                snap.accounts.append(account)
    return snap


@sensitive_variables("access_url", "access")
def fetch(
    access_url: str,
    *,
    start: datetime.date | None = None,
    end: datetime.date | None = None,
    balances_only: bool = False,
    account_ids: tuple[str, ...] = (),
) -> Snapshot:
    """One GET of /accounts. ``start``..``end`` is capped at 90 days."""
    access = parse_access_url(access_url)
    params: list[tuple[str, str]] = []
    if balances_only:
        params.append(("balances-only", "1"))
    else:
        end = end or timezone.localdate() + datetime.timedelta(days=1)
        start = start or end - datetime.timedelta(days=WINDOW_DAYS)
        # A day less than the bridge allows: the first day starts at UTC midnight.
        start = max(start, end - datetime.timedelta(days=WINDOW_DAYS - 1))
        params += [("start-date", str(_first_epoch(start))), ("end-date", str(_epoch(end)))]
    params += [("account", a) for a in account_ids]
    url = access.base + "/accounts" + ("?" + urllib.parse.urlencode(params) if params else "")
    body = _call("GET", url, {"Authorization": access.authorization()})
    snap = parse_accounts(body)
    if not balances_only:  # the evening before, which UTC midnight lets in
        for account in snap.accounts:
            account.lines = [line for line in account.lines if line.posted_on >= start]
    return snap
