"""DocuPost: the second print-and-mail service's API, in one place (owner's
choice of 2026-11-30: PostGrid or DocuPost, the board picks one, D155).

From DocuPost's API reference v2.0.0 (api.docupost.com/openapi.yaml, read
2026-11-30):

* Host ``https://api.docupost.com``, paths under ``/v2/``, JSON bodies, the
  token in ``Authorization: Bearer <token>`` (never in a URL).
* ``GET /v2/prices/letters?pages=&mail_class=&extra_service=&double_sided=&quantity=``
  quotes a letter: ``unit_price`` and ``total`` in dollars, ``estimated_delivery``
  in words. Nothing is sent.
* ``POST /v2/letters`` queues a letter (``202``, ``status: queued``) with
  ``to``/``from`` addresses (``name`` up to 40 characters, ``address_line1``/``2``
  up to 64, ``city``, ``state``, ``postal_code``), ``document`` (exactly one of a
  public ``url``, ``html`` up to 9,000 characters, or an ``upload_id``),
  ``mail_class`` (``usps_first_class``), ``extra_service`` (``certified``,
  ``certified_return_receipt``), ``double_sided``, ``description``. An
  ``Idempotency-Key`` header makes a retry within 24 hours return the first
  letter (``Idempotent-Replayed: true``) instead of mailing again.
* ``GET /v2/letters/{id}``: ``status`` queued, processing, accepted (the
  balance was charged ``cost``, dollars), failed (``error.code``, e.g.
  ``insufficient_funds``), canceled; ``sandbox`` (true in Sandbox Mode: never
  printed or billed), ``page_count``, ``delivery`` (``status`` preparing,
  in_transit, delivered, needs_attention; ``tracking_number`` for certified
  mail).
* ``POST /v2/letters/{id}/cancel``: always while queued; while accepted only
  inside DocuPost's cancellation window.
* ``GET /v2/account``: the prepaid ``balance`` (dollars, may be null).
* Sandbox Mode is switched on and off in DocuPost's Account Settings, not by
  the token: the portal learns it from each accepted letter's ``sandbox``.

Documents: the portal sends each letter as HTML (the letter's own words,
escaped). DocuPost's upload links are a page for a person to pick a file in a
browser, and a ``document.url`` must be a public link to the PDF; the portal
has no anonymous page and its file store is never public (D79), so neither
is used.

Safety, as for SMTP2Go and PostGrid: https to the one API host only,
redirects refused, certificate verification, a timeout, errors as a short code
and the HTTP status. The token, addresses, names and letter bodies are never
logged. Tests replace ``transport``; nothing in the test suite reaches the
network.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.conf import settings

from core.outbound import http_request

logger = logging.getLogger("comms.docupost")

PROVIDER = "docupost"
HOST = "api.docupost.com"
API_PREFIX = "/v2/"
TOKEN_RE = re.compile(r"^[A-Za-z0-9._\-]{16,200}$")
LETTER_ID_RE = re.compile(r"^letter_[A-Za-z0-9_\-]{4,64}$")
MAX_RESPONSE = 2_000_000
MAX_HTML = 9000

FIRST_CLASS = "usps_first_class"
CERTIFIED, CERTIFIED_RECEIPT = "certified", "certified_return_receipt"
EXTRA_SERVICES = ("", CERTIFIED, CERTIFIED_RECEIPT)
STATUSES = ("queued", "processing", "accepted", "failed", "canceled")
DELIVERY_STATUSES = ("preparing", "in_transit", "delivered", "needs_attention")
DELIVERED = "delivered"
# A piece needs no more reading once failed, canceled or delivered.
FINAL_STATUSES = ("failed", "canceled", DELIVERED)
SETTLED_STATUSES = ("accepted", "failed", "canceled", DELIVERED)
STATUS_WORDS = {
    "queued": "Queued at DocuPost",
    "processing": "Being submitted",
    "accepted": "Accepted for printing",
    "failed": "Not sent",
    "canceled": "Canceled",
    "preparing": "Being printed",
    "in_transit": "In the mail",
    "delivered": "Delivered",
    "needs_attention": "Needs attention (see DocuPost)",
}
ERROR_CODES = (
    "insufficient_funds",
    "bank_account_not_found",
    "account_suspended",
    "invalid_api_token",
    "invalid_request",
    "mailing_rejected",
    "service_unavailable",
    "delivery_uncertain",
)
UNCERTAIN = "delivery_uncertain"
PIECE_ERROR_WORDS = {
    "insufficient_funds": "the DocuPost balance did not cover it: add funds in DocuPost",
    "account_suspended": "DocuPost suspended the account: contact DocuPost",
    "invalid_api_token": "the DocuPost token was changed after it was queued",  # nosec B105 - a message, not a secret
    "invalid_request": "DocuPost could not use it",
    "canceled": "it was canceled at DocuPost",
    "mailing_rejected": "DocuPost rejected it",
    "service_unavailable": "DocuPost could not submit it",
    "delivery_uncertain": "DocuPost could not confirm whether it was sent: check DocuPost's "
    "dashboard before sending it again",
}

FAILURE_WORDS = {
    "not_configured": "no DocuPost API token is set: a sysadmin enters it on Keys and connections",
    "bad_key": "the saved token does not look like a DocuPost API token: enter it again on Keys "
    "and connections",
    "auth": "DocuPost refused the API token (wrong or regenerated): copy the token from "
    "DocuPost (Account Settings, API) and enter it on Keys and connections",
    "address": "DocuPost could not use an address on this letter: check the mailing address",
    "rejected": "DocuPost refused the letter",
    "not_found": "DocuPost does not know that letter",
    "too_large": "the letter is too large to send",
    "rate_limited": "DocuPost asked the portal to slow down; try again in a minute",
    "server": "DocuPost's service answered with an error; try again shortly",
    "network": "DocuPost could not be reached (network or timeout); try again shortly",
    "protocol": "DocuPost answered in a way the portal did not expect",
    "bad_host": "the request was not for DocuPost's own API host",
    "canceled": "DocuPost had already canceled this letter; send again and it gets a new one",
    "not_cancellable": "DocuPost can no longer cancel this letter",
    "busy": "DocuPost is submitting this letter right now; try again in a few seconds",
    "mail_held": (
        "the pre-launch message hold is on: live paper mail is sent only once a board "
        "member opens mail to the community"
    ),
}
TRANSIENT = {"rate_limited", "server", "network", "busy"}
# The letter may be queued although nothing here has its number; "too many
# requests" is a plain refusal.
LOST_ANSWER = {"server", "network", "protocol", "busy"}


class DocuPostError(Exception):
    """A request that did not work: a short code and the HTTP status (0 = none).
    Never carries the token, a body, a name or an address."""

    def __init__(self, code: str, status: int = 0):
        super().__init__(f"DocuPost request failed ({code}, HTTP {status})")
        self.code = code
        self.status = status
        self.maybe_taken = code in LOST_ANSWER

    @property
    def transient(self) -> bool:
        return self.code in TRANSIENT

    @property
    def words(self) -> str:
        words = FAILURE_WORDS.get(self.code) or PIECE_ERROR_WORDS.get(self.code)
        return words or "the request to DocuPost failed"


@dataclass(frozen=True)
class Config:
    configured: bool
    token: str
    problem: str = ""
    code: str = ""

    def __repr__(self) -> str:  # never the token
        return f"Config(configured={self.configured})"


def config() -> Config:
    from core import credentials

    token = (credentials.get("DOCUPOST_API_TOKEN") or "").strip()
    if not token:
        return Config(False, "", FAILURE_WORDS["not_configured"], "not_configured")
    if not TOKEN_RE.match(token):
        return Config(False, "", FAILURE_WORDS["bad_key"], "bad_key")
    return Config(True, token)


def cents(value) -> int | None:
    """Dollars as DocuPost writes them (a JSON number) to whole cents."""
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or amount < 0 or amount > 1_000_000:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


# --- Transport ----------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: the token header must never reach another URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def _transport(
    method: str, url: str, data: bytes | None, headers: dict, timeout: float
) -> tuple[int, bytes]:
    request = http_request(url, data=data, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:  # nosec B310 - https checked
            return response.status, response.read(MAX_RESPONSE)
    except urllib.error.HTTPError as exc:
        body = b""
        with contextlib.suppress(Exception):
            body = exc.read(65536)
        return exc.code, body


# Replaced in tests with a fake DocuPost.
transport = _transport


def _allowed(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return (
        parts.scheme == "https"
        and parts.port is None
        and not parts.username
        and parts.hostname == HOST
        and parts.path.startswith(API_PREFIX)
    )


def request(
    method: str,
    path: str,
    *,
    what: str,
    query: dict | None = None,
    payload: dict | None = None,
    idempotency_key: str = "",
) -> dict:
    """One call to ``/v2/<path>``; returns the answer object. Raises
    DocuPostError with a short code. Logs the status and code only."""
    cfg = config()
    if not cfg.configured:
        raise DocuPostError(cfg.code or "not_configured")
    url = f"https://{HOST}{API_PREFIX}{path}"
    if query:
        url += "?" + urllib.parse.urlencode(query)
    if not _allowed(url):
        raise DocuPostError("bad_host")
    headers = {"Accept": "application/json", "Authorization": f"Bearer {cfg.token}"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    timeout = float(getattr(settings, "DOCUPOST_TIMEOUT", 30) or 30)
    try:
        status, raw = transport(method, url, body, headers, timeout)
    except (OSError, http.client.HTTPException) as exc:  # URLError and timeouts are OSErrors
        logger.warning(
            "docupost.request_failed",
            extra={"what": what, "status": 0, "code": "network", "exc_type": type(exc).__name__},
        )
        raise DocuPostError("network") from exc
    try:
        answer = json.loads(raw or b"{}")
    except (ValueError, UnicodeDecodeError):
        answer = None
    code = ""
    if status >= 400:
        error = answer.get("error") if isinstance(answer, dict) else None
        error_code = str(error.get("code") or "") if isinstance(error, dict) else ""
        fields = (
            [str(d.get("field") or "") for d in error.get("details") or [] if isinstance(d, dict)]
            if isinstance(error, dict)
            else []
        )
        if status == 401:
            code = "auth"
        elif status == 404:
            code = "not_found"
        elif status == 413:
            code = "too_large"
        elif status == 429:
            code = "rate_limited"
        elif status >= 500:
            code = "server"
        elif error_code == "mailing_processing" or error_code == "idempotency_key_in_use":
            code = "busy"
        elif error_code == "not_cancelable":
            code = "not_cancellable"
        elif any(f.startswith(("to.", "from.")) for f in fields):
            code = "address"
        else:
            code = "rejected"
    elif not isinstance(answer, dict):
        code = "protocol"
    if code:
        logger.warning(
            "docupost.request_failed", extra={"what": what, "status": status, "code": code}
        )
        raise DocuPostError(code, status)
    return answer


# --- Prices, letters, balance -------------------------------------------------------------


@dataclass(frozen=True)
class Quote:
    unit_cents: int
    total_cents: int
    quantity: int
    estimated_delivery: str


def _line(value, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit]


def quote_letter(
    *, pages: int, extra_service: str = "", double_sided: bool = False, quantity: int = 1
) -> Quote:
    """DocuPost's price for ``quantity`` letters of ``pages`` pages. Sends nothing."""
    if extra_service not in EXTRA_SERVICES:
        raise ValueError("extra service")
    query = {
        "pages": max(1, min(int(pages), 1000)),
        "mail_class": FIRST_CLASS,
        "double_sided": "true" if double_sided else "false",
        "color": "false",
        "quantity": max(1, int(quantity)),
    }
    if extra_service:
        query["extra_service"] = extra_service
    answer = request("GET", "prices/letters", what="price", query=query)
    unit, total = cents(answer.get("unit_price")), cents(answer.get("total"))
    if unit is None or total is None:
        raise DocuPostError("protocol")
    return Quote(
        unit_cents=unit,
        total_cents=total,
        quantity=int(answer.get("quantity") or query["quantity"]),
        estimated_delivery=_line(answer.get("estimated_delivery"), 80),
    )


def _address(address, *, sender: bool) -> dict:
    """DocuPost's address object from the portal's parsed address
    (comms.postgrid.Address): ``name`` up to 40 characters; the sender takes no
    company field."""
    body = {
        "name": _line(address.name, 40),
        "address_line1": _line(address.line1, 64),
        "city": _line(address.city, 80),
        "state": address.state,
        "postal_code": address.zip,
    }
    if address.line2:
        body["address_line2"] = _line(address.line2, 64)
    if not sender:
        body["country"] = "US"
    return body


@dataclass(frozen=True)
class Piece:
    id: str
    status: str
    cost_cents: int | None
    sandbox: bool | None
    page_count: int | None
    delivery_status: str
    tracking_number: str
    error_code: str


def _piece(answer: dict) -> Piece:
    letter_id = str(answer.get("id") or "")
    if not LETTER_ID_RE.match(letter_id):
        raise DocuPostError("protocol")
    status = str(answer.get("status") or "")
    delivery = answer.get("delivery")
    delivery_status = ""
    tracking = ""
    if isinstance(delivery, dict):
        delivery_status = str(delivery.get("status") or "")
        tracking = re.sub(r"[^A-Za-z0-9]", "", str(delivery.get("tracking_number") or ""))[:40]
    error = answer.get("error")
    error_code = str(error.get("code") or "") if isinstance(error, dict) else ""
    sandbox = answer.get("sandbox")
    pages = answer.get("page_count")
    return Piece(
        id=letter_id,
        status=status if status in STATUSES else "",
        cost_cents=cents(answer.get("cost")),
        sandbox=sandbox if isinstance(sandbox, bool) else None,
        page_count=pages if isinstance(pages, int) and 0 < pages < 10000 else None,
        delivery_status=delivery_status if delivery_status in DELIVERY_STATUSES else "",
        tracking_number=tracking,
        error_code=re.sub(r"[^a-z_]", "", error_code)[:40],
    )


def create_letter(
    *,
    to,
    sender,
    html: str,
    extra_service: str,
    double_sided: bool,
    idempotency_key: str,
    description: str,
) -> Piece:
    """Queue one letter. ``idempotency_key`` is the piece's own key: sending
    again returns the first letter, never a second one."""
    if extra_service not in EXTRA_SERVICES:
        raise ValueError("extra service")
    if len(html) > MAX_HTML:
        raise DocuPostError("too_large")
    from comms import mailhold

    # The pre-launch message hold (D173): no live letter leaves while it is on.
    mailhold.refuse_paper(live=True, service="docupost", error=lambda: DocuPostError("mail_held"))
    payload = {
        "to": _address(to, sender=False),
        "from": _address(sender, sender=True),
        "document": {"html": html},
        "mail_class": FIRST_CLASS,
        "color": False,
        "double_sided": bool(double_sided),
        "return_envelope": "none",
        "description": _line(description, 200),
    }
    if extra_service:
        payload["extra_service"] = extra_service
    answer = request(
        "POST", "letters", what="letter", payload=payload, idempotency_key=idempotency_key
    )
    return _piece(answer)


def get_letter(letter_id: str) -> Piece:
    if not LETTER_ID_RE.match(letter_id or ""):
        raise DocuPostError("protocol")
    return _piece(request("GET", f"letters/{letter_id}", what="letter_status"))


def cancel_letter(letter_id: str) -> Piece:
    if not LETTER_ID_RE.match(letter_id or ""):
        raise DocuPostError("protocol")
    return _piece(request("POST", f"letters/{letter_id}/cancel", what="letter_cancel", payload={}))


def balance_cents() -> int | None:
    """The account's prepaid balance in cents (None when DocuPost reports none)."""
    answer = request("GET", "account", what="balance")
    if answer.get("object") not in (None, "account"):
        raise DocuPostError("protocol")
    return cents(answer.get("balance"))


def check_key() -> int | None:
    """Read the balance: proves the token works, mails nothing."""
    return balance_cents()
