"""Stripe financial accounts as a bank connection (D148): read-only.

A Stripe financial account (Stripe's money management: a ``storage``
financial account that holds the association's money) is read like a bank
account: its accounts, their balances, and their posted transactions. The
calls, all ``GET`` on ``https://api.stripe.com`` with the ``Stripe-Version``
header every v2 request must carry (``API_VERSION``). Checked against
Stripe's API reference (docs.stripe.com/api/v2/money-management, read
2026-11-30):

* ``/v2/money_management/financial_accounts?include[0]=storage.deposit_insurance_eligibility``:
  the accounts (``id`` ``fa_...``, ``display_name``, ``status`` one of
  ``open``/``pending``/``closed`` (closed ones are not listed unless asked),
  ``type`` ``storage``/``other``, ``storage.holds_currencies``,
  ``balance.available`` keyed by lowercase currency as ``{"value",
  "currency"}`` in minor units; ``storage.deposit_insurance_eligibility`` is
  an array of ``{bank_name, currencies, type}`` with ``type`` ``fdic`` or
  ``fdic_passthrough``, given only when included). ``limit`` is 1-20;
* ``/v2/money_management/financial_addresses?financial_account=fa_...``:
  the account's bank address (``finaddr_...``, ``status`` ``active`` /
  ``pending`` / ``archived`` / ``failed``); of
  ``bank_account.aba`` only ``bank_name`` and the LAST FOUR digits
  (``last4``, else the end of ``account_number``) are kept, never the full
  account or routing number;
* ``/v2/money_management/transactions?financial_account=fa_...&created[gte]=...``:
  transactions (``trxn_...``). ``status`` is ``pending`` (an inbound or
  outbound pending impact), ``posted`` (only ``balance_impact.available``
  moved) or ``void``. A posted line's amount is the signed
  ``balance_impact.available.value`` in minor units (Stripe's examples:
  ``-1000`` for an outbound transfer, ``1000`` for a received credit), dated
  ``status_transitions.posted_at``. Stripe's id is the bank id, so a line is
  stored once;
* ``/v1/account``: which Stripe account the key belongs to (the pin).

v2 lists page with ``next_page_url`` (null on the last page; followed on the
same host and path only, at most ``MAX_PAGES``); a 429 is retried a few
times after a short pause.

Never: a POST, a payment, a transfer, a payout or anything else that moves
money. This module has no function that sends anything but a GET (a test
reads this file to make sure), and the key is a restricted key with read
rights only (the manual lists them), its own entry on Keys and connections,
never the payments key. Test-mode keys only on the test server (and in
setup mode), live keys only in production and never in setup mode: the
payments rules (D135). Every object must carry the key's ``livemode``.

Standard library only; ``transport`` is replaced in tests (no network).
"""

from __future__ import annotations

import contextlib
import datetime
import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from django.conf import settings
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.outbound import http_request
from ledger.bankfeeds.base import (
    BANK_ID_MAX,
    MAX_ABS_CENTS,
    BankFeedError,
    TransactionInfo,
    clean_description,
    clean_text,
    last_four,
)
from ledger.bankfeeds.simplefin import Account, Snapshot

logger = logging.getLogger(__name__)

API_HOST = "api.stripe.com"
API_BASE = f"https://{API_HOST}"
# Every v2 request names its version (Stripe's v2 overview); the money
# management reference shows the current release, not a preview.
API_VERSION = "2026-11-18.endive"
V1_API_VERSION = "2026-08-26.dahlia"  # the payments client's version, for /v1/account
TIMEOUT_SECONDS = 15
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_PAGES = 50
PAGE_SIZE = 20  # the financial accounts list allows 1-20; the others name no range
MAX_ACCOUNTS = 50
RETRIES_429 = 2
RETRY_PAUSE_MAX = 5.0
WINDOW_DAYS = 90
CURRENCY = "usd"
KEY_RE = re.compile(r"^rk_(test|live)_[A-Za-z0-9]{10,247}$")
_ID = re.compile(r"^fa_[A-Za-z0-9_]{4,250}$")
_TXN_ID = re.compile(r"^trxn_[A-Za-z0-9_]{4,250}$")
INCLUDE_INSURANCE = "storage.deposit_insurance_eligibility"
_PATHS = (
    "/v1/account",
    "/v2/money_management/financial_accounts",
    "/v2/money_management/financial_addresses",
    "/v2/money_management/transactions",
)

WORDS = {
    "not_configured": "The Stripe financial account key is not set (Keys and connections).",
    "full_key": "That is a full secret key (sk_...). Only a restricted key (rk_...) with read "
    "rights is accepted.",
    "bad_key": "That is not a Stripe restricted key (rk_...).",
    "test_in_production": "Test-mode keys are refused in production.",
    "live_off_production": "This is not the production portal: use a test-mode key (rk_test_...).",
    "live_in_setup_mode": "Initial setup mode is on, so live Stripe keys are refused.",
    "auth": "Stripe refused the key (wrong or revoked): enter a new key on Keys and connections.",
    "permission": "The key lacks a read right (see the manual, Stripe financial account).",
    "network": "Stripe could not be reached; the next sync tries again.",
    "too_many": "Stripe asked the portal to slow down; the next sync tries again.",
    "http": "Stripe answered with an error; the next sync tries again.",
    "bad_response": "Stripe answered with something the portal cannot read.",
    "incomplete": "Stripe listed more than the portal reads at once, so nothing was stored.",
    "mode_mismatch": "Stripe answered with an object from the other mode (test or live).",
    "no_account": "Stripe did not say which account the key belongs to.",
}


class StripeFAError(BankFeedError):
    """A refusal or failure: a short code, the HTTP status (0 when none)."""

    def __init__(self, code: str, status: int = 0):
        self.code = code
        self.status = status
        self.needs_reauth = code == "auth"
        words = WORDS.get(code, WORDS["http"])
        if status and code in ("http", "auth", "permission"):
            words = f"{words} (HTTP {status})"
        super().__init__(words)


# --- The key and its mode ------------------------------------------------------------------


@sensitive_variables("key")
def key_problem(key: str) -> str:
    """The code of what is wrong with ``key`` here ("" when it may be used)."""
    from core import setup_mode

    key = (key or "").strip()
    if not key:
        return "not_configured"
    if key.startswith(("sk_test_", "sk_live_")):
        return "full_key"
    if not KEY_RE.match(key):
        return "bad_key"
    production = getattr(settings, "DEPLOYMENT_STAGE", "local") == "production"
    if key.startswith("rk_test_") and production:
        return "test_in_production"
    if key.startswith("rk_live_"):
        if not production:
            return "live_off_production"
        if setup_mode.on():
            return "live_in_setup_mode"
    return ""


def livemode_of(key: str) -> bool:
    return (key or "").startswith("rk_live_")


# --- The network (GET only) ----------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_opener = urllib.request.build_opener(_NoRedirect())


def _transport(url: str, headers: dict) -> tuple[int, bytes, dict]:
    """(HTTP status, body, response headers) of one GET. Status 0 when
    Stripe could not be reached."""
    request = http_request(url, method="GET", headers=headers)
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:  # nosec B310
            body = response.read(MAX_RESPONSE_BYTES + 1)
            return getattr(response, "status", 200), body, dict(response.headers or {})
    except urllib.error.HTTPError as exc:
        status, hdrs = exc.code, dict(exc.headers or {})
        with contextlib.suppress(Exception):
            exc.close()
        return status, b"", hdrs
    except (OSError, http.client.HTTPException):
        return 0, b"", {}


transport = _transport  # replaced in tests
sleep = time.sleep  # replaced in tests


def _url_ok(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname == API_HOST
        and port in (None, 443)
        and not parts.username
        and not parts.password
        and parts.path in _PATHS
        and not parts.fragment
    )


def _pause(headers: dict, attempt: int) -> float:
    raw = ""
    for k, v in (headers or {}).items():
        if str(k).lower() == "retry-after":
            raw = str(v)
    try:
        wait = float(raw)
    except ValueError:
        wait = 1.0 * (attempt + 1)
    return max(0.0, min(wait, RETRY_PAUSE_MAX))


@sensitive_variables("key", "headers")
def _get(key: str, url: str) -> dict:
    """One GET, JSON back. Raises StripeFAError by code and status only."""
    if not _url_ok(url):
        raise StripeFAError("http")
    v1 = urllib.parse.urlsplit(url).path.startswith("/v1/")
    headers = {
        "Authorization": f"Bearer {key}",
        "Stripe-Version": V1_API_VERSION if v1 else API_VERSION,
        "Accept": "application/json",
    }
    for attempt in range(RETRIES_429 + 1):
        status, body, hdrs = transport(url, headers)
        if status != 429:
            break
        if attempt < RETRIES_429:
            sleep(_pause(hdrs, attempt))
    if status == 0:
        logger.warning("bank_feed.stripe_fa_unreachable", extra={"status": 0})
        raise StripeFAError("network")
    if status == 401:
        logger.warning("bank_feed.stripe_fa_refused", extra={"status": status})
        raise StripeFAError("auth", status)
    if status == 403:
        raise StripeFAError("permission", status)
    if status == 429:
        raise StripeFAError("too_many", status)
    if not 200 <= status < 300:
        logger.warning("bank_feed.stripe_fa_error", extra={"status": status})
        raise StripeFAError("http", status)
    if len(body) > MAX_RESPONSE_BYTES:
        raise StripeFAError("bad_response", status)
    try:
        data = json.loads(body or b"{}")
    except (ValueError, RecursionError):
        raise StripeFAError("bad_response", status) from None
    if not isinstance(data, dict):
        raise StripeFAError("bad_response", status)
    return data


def _next_url(nxt: str, path: str) -> str:
    """The next page: Stripe's ``next_page_url``, relative or absolute (the
    docs show neither), on api.stripe.com and the same path only."""
    parts = urllib.parse.urlsplit(nxt)
    if parts.scheme or parts.netloc:
        url = nxt
    elif nxt.startswith("/"):
        url = f"{API_BASE}{nxt}"
    else:
        raise StripeFAError("bad_response")
    if not _url_ok(url) or urllib.parse.urlsplit(url).path != path:
        raise StripeFAError("bad_response")  # never followed to another place
    return url


def _check_mode(obj: dict, live: bool) -> None:
    mode = obj.get("livemode")
    if isinstance(mode, bool) and mode != live:
        raise StripeFAError("mode_mismatch")


@sensitive_variables("key")
def _list(key: str, path: str, params: dict) -> list[dict]:
    """Every row of a v2 list, following ``next_page_url`` on the same path."""
    url = f"{API_BASE}{path}?{urllib.parse.urlencode(params)}"
    rows: list[dict] = []
    live = livemode_of(key)
    for _page in range(MAX_PAGES):
        data = _get(key, url)
        page = data.get("data")
        if not isinstance(page, list):
            raise StripeFAError("bad_response")
        for row in page:
            if isinstance(row, dict):
                _check_mode(row, live)
                rows.append(row)
        nxt = data.get("next_page_url")
        if not nxt or not isinstance(nxt, str):
            return rows
        url = _next_url(nxt, path)
    # Never a part of the list as if it were all: lines would be missing unseen.
    raise StripeFAError("incomplete")


# --- Reading -------------------------------------------------------------------------------


def minor_units(value) -> int:
    """A v2 amount's ``value``: integer minor units (cents). A float, a
    boolean or anything with a fraction is refused, never rounded."""
    if isinstance(value, bool | float):
        raise StripeFAError("bad_response")
    if isinstance(value, int):
        cents = value
    elif isinstance(value, str) and re.fullmatch(r"[+-]?\d{1,15}", value.strip()):
        cents = int(value.strip())
    else:
        raise StripeFAError("bad_response")
    if abs(cents) >= MAX_ABS_CENTS:
        raise StripeFAError("bad_response")
    return cents


def _amount(obj, currency: str = CURRENCY) -> int | None:
    """``{"value": 123, "currency": "usd"}`` (or a map keyed by currency of
    those) in ``currency``; None when absent or another currency."""
    if not isinstance(obj, dict):
        return None
    if "value" in obj:
        if str(obj.get("currency") or currency).lower() != currency:
            return None
        return minor_units(obj["value"])
    inner = obj.get(currency)
    if isinstance(inner, dict) and "value" in inner:
        return minor_units(inner["value"])
    return None


def _moment(value) -> datetime.datetime | None:
    """An RFC 3339 timestamp (v2) or epoch seconds (v1)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if 0 < value < 4_102_444_800:
            return datetime.datetime.fromtimestamp(value, tz=datetime.UTC)
        return None
    if not isinstance(value, str) or len(value) > 40:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        moment = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.UTC)
    return moment


def _rfc3339(day: datetime.date) -> str:
    local = timezone.make_aware(datetime.datetime.combine(day, datetime.time()))
    return local.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


_SCHEMES = {
    "fdic": "FDIC (deposit account)",
    "fdic_passthrough": "FDIC pass-through",
}


def _insurance(row: dict) -> str:
    """Deposit-insurance eligibility, as a short note for the board:
    ``storage.deposit_insurance_eligibility``, an array of ``{bank_name,
    currencies, type}`` (only the US-dollar entries count)."""
    storage = row.get("storage") if isinstance(row.get("storage"), dict) else {}
    entries = storage.get("deposit_insurance_eligibility")
    if not isinstance(entries, list):
        return ""
    found = []
    for entry in entries[:10]:
        if not isinstance(entry, dict):
            continue
        currencies = entry.get("currencies")
        if not isinstance(currencies, list) or CURRENCY not in [
            str(c).lower() for c in currencies if isinstance(c, str)
        ]:
            continue
        scheme = _SCHEMES.get(str(entry.get("type") or ""))
        if not scheme:
            continue
        bank = clean_text(entry.get("bank_name"), 40).replace("_", " ").lower()
        if bank and re.fullmatch(r"[a-z0-9 ]{1,40}", bank):
            scheme = f"{scheme} at {bank.title()}"
        if scheme not in found:
            found.append(scheme)
    if not found:
        return "Deposit insurance: not eligible (as Stripe reports it)"
    return f"Deposit insurance: {', '.join(found)} (as Stripe reports it)"


def _currencies(row: dict) -> list[str]:
    storage = row.get("storage") if isinstance(row.get("storage"), dict) else {}
    held = storage.get("holds_currencies")
    if isinstance(held, list):
        return [str(c).lower() for c in held if isinstance(c, str)]
    balance = row.get("balance") if isinstance(row.get("balance"), dict) else {}
    available = balance.get("available")
    return [str(c).lower() for c in available] if isinstance(available, dict) else []


@dataclass(frozen=True)
class Address:
    bank_name: str
    last_four: str


def _address(row: dict, fa: str) -> Address | None:
    """``bank_account.aba`` of an active FinancialAddress of ``fa``."""
    if row.get("financial_account") not in (None, fa):
        return None
    if str(row.get("status") or "active").lower() != "active":
        return None
    bank = row.get("bank_account") if isinstance(row.get("bank_account"), dict) else {}
    aba = bank.get("aba") if isinstance(bank.get("aba"), dict) else {}
    if not aba:
        return None
    # Only the last four and the bank's name: the routing and full account
    # numbers in the answer are never kept.
    four = last_four(aba.get("last4") or aba.get("account_number") or "")
    return Address(clean_description(aba.get("bank_name"), 80), four)


def _account(row: dict, address: Address | None) -> Account | None:
    external = clean_text(row.get("id"), 255)
    if not _ID.match(external):
        return None
    if str(row.get("status") or "").lower() != "open":
        return None  # pending (being opened) or closed
    if CURRENCY not in _currencies(row):
        return None  # the association books in US dollars
    balance = row.get("balance") if isinstance(row.get("balance"), dict) else {}
    try:
        cents = _amount(balance.get("available"))
    except StripeFAError:
        cents = None
    name = clean_description(row.get("display_name"), 80)
    return Account(
        external_id=external,
        name=name or "Stripe financial account",
        org_name=(address.bank_name if address else "") or "Stripe",
        last_four=address.last_four if address else "",
        currency=CURRENCY.upper(),
        balance_cents=cents,
        balance_on=timezone.localdate() if cents is not None else None,
    )


def _line(row: dict, fa: str = "") -> tuple[str, TransactionInfo | None]:
    """("posted", line), ("pending", None) or ("skipped", None).

    Stripe: ``pending`` while an inbound or outbound pending impact is
    non-zero, ``posted`` once only ``balance_impact.available`` moved (the
    signed amount), ``void`` when nothing moved."""
    status = str(row.get("status") or "").lower()
    if status == "pending":
        return "pending", None
    if status != "posted":
        return "skipped", None  # void, or a status Stripe may add later
    if fa and row.get("financial_account") not in (None, fa):
        return "skipped", None
    bank_id = clean_text(row.get("id"), BANK_ID_MAX - 7)
    if not _TXN_ID.match(bank_id):
        return "skipped", None
    impact = row.get("balance_impact") if isinstance(row.get("balance_impact"), dict) else {}
    try:
        posted = _amount(impact.get("available"))
    except StripeFAError:
        return "skipped", None
    if not posted:
        return "skipped", None  # another currency, or nothing moved
    transitions = row.get("status_transitions")
    at = _moment(transitions.get("posted_at")) if isinstance(transitions, dict) else None
    at = at or _moment(row.get("created"))
    if at is None:
        return "skipped", None
    words = [row.get("description"), row.get("category")]
    text = " - ".join(clean_text(str(w).replace("_", " "), 200) for w in words if w)
    line = TransactionInfo(
        f"stripe:{bank_id}",
        timezone.localtime(at).date(),
        posted,
        clean_description(text) or "Stripe transaction",
        kind=clean_text(row.get("category"), 40),
    )
    return "posted", line


# --- What the feed calls --------------------------------------------------------------------


@sensitive_variables("key")
def account_id(key: str) -> str:
    """The Stripe account the key belongs to (acct_...): the pin."""
    problem = key_problem(key)
    if problem:
        raise StripeFAError(problem)
    data = _get(key, f"{API_BASE}/v1/account")
    acct = data.get("id")
    if not (isinstance(acct, str) and re.match(r"^acct_[A-Za-z0-9]{6,60}$", acct)):
        raise StripeFAError("no_account")
    return acct


@sensitive_variables("key")
def fetch(
    key: str,
    *,
    start: datetime.date | None = None,
    balances_only: bool = False,
    account_ids: tuple[str, ...] = (),
) -> Snapshot:
    """The financial accounts (with balances, last four and the insurance
    note) and, unless ``balances_only``, each chosen account's posted lines
    since ``start`` (at most 90 days back)."""
    problem = key_problem(key)
    if problem:
        raise StripeFAError(problem)
    snap = Snapshot()
    rows = _list(
        key,
        "/v2/money_management/financial_accounts",
        {"include[0]": INCLUDE_INSURANCE, "limit": PAGE_SIZE},
    )
    wanted = set(account_ids)
    if len(rows) > MAX_ACCOUNTS:
        raise StripeFAError("incomplete")
    for row in rows:
        fa = clean_text(row.get("id"), 255)
        if wanted and fa not in wanted:
            continue
        if not _ID.match(fa):
            continue
        addresses = _list(
            key,
            "/v2/money_management/financial_addresses",
            {"financial_account": fa, "limit": PAGE_SIZE},
        )
        address = next((a for a in (_address(r, fa) for r in addresses) if a and a.last_four), None)
        account = _account(row, address)
        if account is None:
            continue
        account.note = _insurance(row)
        snap.accounts.append(account)
        if balances_only:
            continue
        today = timezone.localdate()
        since = start or today - datetime.timedelta(days=WINDOW_DAYS)
        since = max(since, today - datetime.timedelta(days=WINDOW_DAYS))
        for txn in _list(
            key,
            "/v2/money_management/transactions",
            {"financial_account": fa, "created[gte]": _rfc3339(since), "limit": PAGE_SIZE},
        ):
            what, line = _line(txn, fa)
            if what == "pending":
                account.pending += 1
            elif what == "skipped" or line is None:
                account.skipped += 1
            elif line.posted_on >= since:
                account.lines.append(line)
    return snap


def login_ref(acct: str) -> str:
    """The pin for a Stripe financial account connection: the account id."""
    return acct
