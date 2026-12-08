"""Brevo: the second email relay with an HTTP API (owner's choice, 0.87.0).

Everything the portal knows about Brevo's transactional email API is in this
module, so a change on their side is fixed here only. It works like
comms/smtp2go.py (the shared parts are in comms/email_api.py):

* Sending: ``POST /v3/smtp/email`` with the API key in the ``api-key``
  header and a JSON body (``sender``, ``to``, ``cc``, ``bcc``, ``replyTo``,
  ``subject``, ``textContent``, ``htmlContent``, ``headers``, ``tags``,
  ``attachment``). The answer's ``messageId`` is Brevo's id of the message,
  kept (without its angle brackets) on the portal's ``OutgoingEmail`` so
  delivery reports can be matched to it later.
* Delivery and bounces: ``GET /v3/smtp/statistics/events`` (``startDate``,
  ``endDate`` as dates, ``limit``, ``offset``, ``sort``), read by the worker
  every few minutes (comms/delivery.py). Brevo filters by whole days, so the
  portal asks for the days around its window and keeps only the events
  inside it; the next page is the next ``offset`` (the "continue token").
  Pull only: Brevo never calls the portal, so there is no webhook and no
  new anonymous page (D24, D74).
* Key check: ``GET /v3/account``, which reads the account's plan and sends
  nothing; nothing from the answer is kept or shown.

The inline logo: Brevo's attachment items carry a name and base64 content
but no Content-ID, so the HTML part points at the portal's own absolute
address of the logo instead (``email_logo()["url"]``), as SMTP2Go's
fallback does.

Safety, as for SMTP2Go: https only to ``api.brevo.com`` (the one host ever
contacted), redirects refused (urllib would copy the key header to whatever
host a 30x names), Python's certificate verification, a timeout
(``BREVO_TIMEOUT``). Errors are reported by HTTP status and a short code
only: request and response bodies, the key and recipient addresses are
never logged.

Tests replace ``transport``; nothing in the test suite reaches the network.
Brevo's reference (https://developers.brevo.com/) could not be read from
the build environment; the shapes follow its v3 API as published, and the
owner's first real send and report read are a manual check (MAN-750).
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import email.utils
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from comms.email_api import DELIVERED, HARD, SOFT, SPAM, UNSUB, EmailApiError, Event
from core.outbound import http_request

logger = logging.getLogger("comms.brevo")

PROVIDER = "brevo"
LABEL = "Brevo"
HOST = "api.brevo.com"
API_PREFIX = "/v3/"
KEY_HEADER = "api-key"
# Brevo's API keys start xkeysib-; its SMTP keys (xsmtpsib-) do not work here.
KEY_RE = re.compile(r"^xkeysib-[A-Za-z0-9-]{20,120}$")
SMTP_KEY_PREFIX = "xsmtpsib-"
MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9._%+=@-]{1,100}$")
MAX_RESPONSE = 8_000_000
MAX_ATTACHMENTS_BYTES = 10 * 1024 * 1024  # below Brevo's own limit for one message
EVENTS_LIMIT = 2500
# Headers the API sets from its own fields (never sent as custom headers).
_OWN_HEADERS = {
    "from",
    "to",
    "cc",
    "bcc",
    "subject",
    "reply-to",
    "content-type",
    "mime-version",
    "content-transfer-encoding",
}

FAILURE_WORDS = {
    "not_configured": "Brevo is the email provider but no API key is set: a sysadmin enters it "
    "on System status, Keys and connections",
    "bad_key": "the saved key does not look like a Brevo API key (xkeysib-...): enter it again "
    "on Keys and connections",
    "smtp_key": "that is a Brevo SMTP key (xsmtpsib-...), not an API key: make an API key in "
    "Brevo (SMTP & API, API Keys) and enter it on Keys and connections",
    "auth": "Brevo refused the API key (wrong or deleted): make a new API key in Brevo "
    "(SMTP & API, API Keys) and enter it on Keys and connections",
    "ip_blocked": "Brevo refused the request because the server's address is not on the "
    "account's authorized IPs: add it in Brevo (Security, Authorized IPs) or turn that "
    "restriction off",
    "credits": "Brevo has no email credits left on the account: check the plan in Brevo",
    "sender": "Brevo refused the sender address: verify the sender and authenticate the domain "
    "in Brevo (Senders, Domains) or fix the sender address on Keys and connections",
    "rejected": "Brevo refused the message (see Brevo's transactional logs for the reason)",
    "too_large": "the message's attachments are too large to send",
    "rate_limited": "Brevo asked the portal to slow down (too many requests); the worker "
    "tries again shortly",
    "server": "Brevo's service answered with an error; the worker tries again shortly",
    "network": "Brevo could not be reached (network or timeout); the worker tries again shortly",
    "protocol": "Brevo answered in a way the portal did not expect",
    "bad_host": "the request was not for Brevo's own API host",
}
TRANSIENT = frozenset({"rate_limited", "server", "network"})


class BrevoError(EmailApiError):
    """A request that did not work: a short code and the HTTP status (0 = none).
    Never carries the key, a body or an address."""

    FAILURE_WORDS = FAILURE_WORDS
    TRANSIENT = TRANSIENT
    NAME = "Brevo"


@dataclass(frozen=True)
class Config:
    configured: bool
    host: str
    key: str
    problem: str = ""
    code: str = ""

    def __repr__(self) -> str:  # never the key
        return f"Config(configured={self.configured}, host={self.host!r})"


def selected() -> bool:
    """Whether Brevo is the chosen provider (EMAIL_PROVIDER=brevo)."""
    from comms import email_api

    return email_api.chosen_name() == PROVIDER


def config() -> Config:
    from core import credentials

    key = (credentials.get("BREVO_API_KEY") or "").strip()
    if not key:
        return Config(False, HOST, "", FAILURE_WORDS["not_configured"], "not_configured")
    if key.startswith(SMTP_KEY_PREFIX):
        return Config(False, HOST, "", FAILURE_WORDS["smtp_key"], "smtp_key")
    if not KEY_RE.match(key):
        return Config(False, HOST, "", FAILURE_WORDS["bad_key"], "bad_key")
    return Config(True, HOST, key)


def default_from() -> str:
    from core import credentials

    return credentials.get("DEFAULT_FROM_EMAIL")


def provider_label() -> str:
    return "Brevo (HTTP API)"


# --- Transport ----------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: the key header must never reach another URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def _transport(
    url: str, data: bytes | None, headers: dict, timeout: float, method: str = "POST"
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


# Replaced in tests with a fake Brevo.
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


def _code_for(status: int, answer) -> str:
    """A short code for an answer, "" when it worked."""
    text = ""
    if isinstance(answer, dict):
        text = f"{answer.get('code', '')} {answer.get('message', '')}".lower()
    if status in (401, 403):
        if " ip" in f" {text}" and ("unrecogni" in text or "authori" in text or "address" in text):
            return "ip_blocked"
        return "auth"
    if status == 402:
        return "credits"
    if status == 429:
        return "rate_limited"
    if status >= 500:
        return "server"
    if status == 413:
        return "too_large"
    if status >= 400:
        if "sender" in text:
            return "sender"
        if "credit" in text:
            return "credits"
        if "key not found" in text or "unauthori" in text:
            return "auth"
        return "rejected"
    if status < 200 or status >= 300:
        return "protocol"
    return ""


def request(method: str, path: str, *, payload=None, query=None, what: str) -> dict:
    """Call ``/v3/<path>`` and return the answer (a dict; ``{}`` for an empty
    one). Raises BrevoError with a short code. Logs the status and code only."""
    cfg = config()
    if not cfg.configured:
        raise BrevoError(cfg.code or "not_configured")
    url = f"https://{HOST}{API_PREFIX}{path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode(query)}"
    if not _allowed(url):
        raise BrevoError("bad_host")
    headers = {"Accept": "application/json", KEY_HEADER: cfg.key}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    timeout = float(getattr(settings, "BREVO_TIMEOUT", 15) or 15)
    try:
        status, body = transport(url, data, headers, timeout, method)
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        logger.warning(
            "brevo.request_failed",
            extra={"what": what, "status": 0, "code": "network", "exc_type": type(exc).__name__},
        )
        raise BrevoError("network") from exc
    answer: object = {}
    if body and body.strip():
        try:
            answer = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            answer = None
    code = _code_for(status, answer)
    if not code and not isinstance(answer, dict):
        code = "protocol"
    if code:
        logger.warning("brevo.request_failed", extra={"what": what, "status": status, "code": code})
        raise BrevoError(code, status)
    return answer


# --- Sending ------------------------------------------------------------------------------


def _single_line(value) -> str:
    return " ".join(str(value or "").split())


def _person(value) -> dict:
    """``"Name <a@b>"`` -> {"email": "a@b", "name": "Name"} (name only when given)."""
    name, address = email.utils.parseaddr(_single_line(value))
    out = {"email": address or _single_line(value)}
    if name:
        out["name"] = name[:200]
    return out


def _content_id(item) -> str:
    if isinstance(item, tuple | list):
        return ""
    return str(item.get("Content-ID", "") or "").strip().strip("<>")


def _attachments(message) -> list[dict]:
    """Ordinary attachments (Brevo's ``attachment``: name and base64 content).
    Inline parts (the logo) are left out: the HTML uses its absolute URL."""
    out, total = [], 0
    for item in getattr(message, "attachments", None) or []:
        if _content_id(item):
            continue
        if isinstance(item, tuple | list):  # (filename, content, mimetype)
            filename, content, _mimetype = item
            raw = content.encode() if isinstance(content, str) else bytes(content or b"")
        else:  # a MIMEBase part
            filename = item.get_filename() or "attachment"
            raw = item.get_payload(decode=True) or b""
        total += len(raw)
        if total > MAX_ATTACHMENTS_BYTES:
            raise BrevoError("too_large")
        out.append(
            {
                "name": _single_line(filename)[:200] or "attachment",
                "content": base64.b64encode(raw).decode(),
            }
        )
    return out


def _logo_by_url(html: str) -> str:
    """The inline logo (``cid:``) cannot be carried by Brevo's API: point the
    HTML at the portal's own copy instead."""
    from community import branding

    data = branding.email_logo()
    if data is None:
        return html
    return html.replace(f"cid:{data['cid']}", data["url"])


def payload_for(message) -> dict:
    """The /smtp/email body for one Django EmailMessage."""
    headers = dict(getattr(message, "extra_headers", None) or {})
    lower = {k.lower(): k for k in headers}
    sender = headers.get(lower["from"]) if "from" in lower else ""
    sender = _single_line(sender or message.from_email or default_from())
    body: dict = {
        "sender": _person(sender),
        "to": [_person(a) for a in message.to],
        "subject": _single_line(message.subject),
    }
    if message.cc:
        body["cc"] = [_person(a) for a in message.cc]
    if message.bcc:
        body["bcc"] = [_person(a) for a in message.bcc]
    # Brevo takes one reply-to address: the board+<code>@ address the inbox
    # gives each recipient (D171) is a single address, so nothing is lost.
    reply_to = headers.get(lower["reply-to"]) if "reply-to" in lower else ""
    reply_to = reply_to or (message.reply_to[0] if message.reply_to else "")
    if reply_to:
        body["replyTo"] = _person(reply_to)
    if getattr(message, "content_subtype", "plain") == "html":
        body["htmlContent"] = message.body or ""
    else:
        body["textContent"] = message.body or ""
    for alt in getattr(message, "alternatives", None) or []:
        content, mimetype = alt[0], alt[1]
        if mimetype == "text/html" and "htmlContent" not in body:
            body["htmlContent"] = content
    if "htmlContent" in body and "cid:" in body["htmlContent"]:
        body["htmlContent"] = _logo_by_url(body["htmlContent"])
    custom = {
        _single_line(name)[:100]: _single_line(value)[:900]
        for name, value in headers.items()
        if name.lower() not in _OWN_HEADERS
    }
    if custom:
        body["headers"] = custom
    kind = _single_line(getattr(message, "portal_kind", ""))[:40]
    if kind:
        body["tags"] = ["portal", kind]
    attachments = _attachments(message)
    if attachments:
        body["attachment"] = attachments
    return body


def message_id(value) -> str:
    """Brevo's messageId as the portal keeps it: without angle brackets, or
    "" when it does not look like one."""
    text = str(value or "").strip().strip("<>").strip()
    return text if MESSAGE_ID_RE.match(text) else ""


def send(message) -> str:
    """Send one message; returns Brevo's message id ("" if it gave none)."""
    answer = request("POST", "smtp/email", payload=payload_for(message), what="send")
    found = answer.get("messageId")
    if not found and isinstance(answer.get("messageIds"), list) and answer["messageIds"]:
        found = answer["messageIds"][0]
    return message_id(found)


def check_key() -> dict:
    """A harmless call that proves the key works: the account's plan (no email
    is sent; nothing from the answer is kept). Returns {"ok": True}."""
    request("GET", "account", what="check")
    return {"ok": True}


class BrevoBackend(BaseEmailBackend):
    """Django email backend over Brevo's HTTP API (EMAIL_PROVIDER=brevo).
    core.email.RedirectingBackend wraps it (tags, POC redirect, failure
    notes). After a send, each message carries ``provider_message_id``."""

    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages or []:
            if not message.recipients():
                continue
            try:
                message.provider_message_id = send(message)
            except BrevoError:
                if self.fail_silently:
                    continue
                raise
            message.provider = PROVIDER
            sent += 1
        return sent


# --- Events (delivery, bounces, complaints, unsubscribes) --------------------------------

# Brevo's event names (lower case, letters only) -> the portal's kinds.
# ``blocked``: Brevo did not send because the address is on its block list
# (an earlier hard bounce, complaint or unsubscribe); ``invalid``: not a
# valid address. Both mean the address does not get the portal's mail.
# Opens, clicks, requests, deferrals, proxy loads and errors are ignored.
_EVENT_NAMES = {
    "delivered": DELIVERED,
    "hardbounce": HARD,
    "hardbounces": HARD,
    "softbounce": SOFT,
    "softbounces": SOFT,
    "blocked": HARD,
    "invalid": HARD,
    "invalidemail": HARD,
    "spam": SPAM,
    "complaint": SPAM,
    "unsubscribed": UNSUB,
    "unsubscribe": UNSUB,
}
_STATUS_RE = re.compile(r"(?<![0-9.])([245])\.(\d{1,3})\.(\d{1,3})(?![0-9.])")
_SMTP_RE = re.compile(r"(?<![0-9])([245]\d\d)(?![0-9])")


def _when(value) -> datetime.datetime | None:
    if isinstance(value, str):
        parsed = parse_datetime(value.strip().replace(" ", "T", 1))
        if parsed is not None:
            if timezone.is_naive(parsed):
                parsed = parsed.replace(tzinfo=datetime.UTC)
            return parsed
    return None


def normalize_event(raw, *, now=None) -> Event | None:
    """One Brevo event -> Event, or None for events the portal ignores and
    malformed entries."""
    now = now or timezone.now()
    if not isinstance(raw, dict):
        return None
    name = re.sub(r"[^a-z]", "", str(raw.get("event") or "").lower())
    reason = str(raw.get("reason") or "")[:2000]
    m = _STATUS_RE.search(reason)
    status = ".".join(m.groups()) if m else ""
    if not status:
        smtp = _SMTP_RE.search(reason)
        status = f"{smtp.group(1)[0]}.0.0" if smtp else ""
    kind = _EVENT_NAMES.get(name)
    if kind is None and name in ("bounce", "bounces"):
        kind = HARD if status.startswith("5") else SOFT
    if kind is None:
        return None
    email_id = message_id(raw.get("messageId"))
    if not email_id:
        return None
    recipient = str(raw.get("email") or "").strip().strip("<>").lower()[:254]
    if kind == HARD and not status:
        status = "5.0.0"
    if kind == SOFT and not status:
        status = "4.0.0"
    return Event(email_id, kind, recipient, _when(raw.get("date")) or now, status[:12])


def search_activity(start, end, *, continue_token: str = "", now=None) -> tuple[list[Event], str]:
    """One page of events between ``start`` and ``end``; returns the events the
    portal uses and the token for the next page ("" when done). Brevo filters
    by whole days (UTC dates, a day either side for its account time zone);
    events outside the window are dropped here. The token is the next offset."""
    offset = int(continue_token) if str(continue_token or "").isdigit() else 0
    first = (start.astimezone(datetime.UTC) - datetime.timedelta(days=1)).date()
    last = (end.astimezone(datetime.UTC) + datetime.timedelta(days=1)).date()
    query = {
        "startDate": first.isoformat(),
        "endDate": last.isoformat(),
        "limit": EVENTS_LIMIT,
        "offset": offset,
        "sort": "asc",
    }
    answer = request("GET", "smtp/statistics/events", query=query, what="activity")
    raw = answer.get("events")
    if not isinstance(raw, list):
        raw = []
    events = []
    for entry in raw[:EVENTS_LIMIT]:
        event = normalize_event(entry, now=now)
        if event is not None and start <= event.at <= end:
            events.append(event)
    token = str(offset + len(raw)) if len(raw) >= EVENTS_LIMIT else ""
    return events, token
