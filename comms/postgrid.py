"""PostGrid: the print-and-mail service's API, in one place (owner's choice, D155).

Everything the portal knows about PostGrid's Print & Mail API is in this
module, so a change on their side is fixed here only. From PostGrid's
reference (read 2026-11-30: postgrid.readme.io "Create Letter", "Get Letter",
"Cancel Letter", "Sending Letters using the API", "Response Codes and Retry
Logic", "Tracking", "Carrier Tracking"; www.postgrid.com/pricing-print-mail):

* Host ``https://api.postgrid.com``, paths under ``/print-mail/v1/``, the API
  key in the ``X-API-Key`` header. A test key creates orders that are never
  printed or mailed; every order says ``live: true/false``.
* A contact: ``POST /contacts`` (JSON: ``firstName`` or ``companyName``,
  ``addressLine1``, ``addressLine2``, ``city``, ``provinceOrState``,
  ``postalOrZip``, ``countryCode``). PostGrid verifies the address of a contact
  made with a live key.
* A letter from a PDF: ``POST /letters`` as ``multipart/form-data`` with
  ``to`` and ``from`` (contact ids), the ``pdf`` file, ``mailingClass``
  (``first_class``; ``certified``; ``certified_return_receipt``),
  ``addressPlacement`` (``top_first_page``: PostGrid prints both addresses on
  the letter's first page, which ``core.pdf``'s STAMPED layout leaves room
  for, D-ONE-SHEET; ``insert_blank_page``: PostGrid adds an address page, for
  a letter not laid out that way), ``color``,
  ``doubleSided``, ``description`` and ``metadata``. An ``Idempotency-Key``
  header makes a retry within 24 hours return the first answer without a
  second order: the portal uses one key per piece, so a piece is never mailed
  twice.
* Status: ``GET /letters/{id}`` (``status``: ready, printing,
  processed_for_delivery, completed, cancelled; ``imbStatus``:
  entered_mail_stream, out_for_delivery, returned_to_sender; ``imbDate``;
  ``trackingNumber`` for certified mail; ``carrierTracking.status``). Pull
  only: PostGrid's webhooks are not used, so there is no anonymous page (D24).
* Cancel: ``DELETE /letters/{id}``, only while ``ready``.
* Key check: ``GET /letters?limit=1`` reads and sends nothing.

PostGrid's orders carry no price. The cost of a piece is worked out from the
board's price rules (``print_mail.*``, defaulting to PostGrid's published
per-piece prices on 2026-11-30) and checked against PostGrid's monthly bill.

Safety, as for SMTP2Go (comms/smtp2go.py): https to the one API host only,
redirects refused, certificate verification, a timeout, errors as a short
code and the HTTP status. The key, addresses, names and letter bodies are
never logged. Tests replace ``transport``; nothing in the test suite reaches
the network.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import logging
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace

from django.conf import settings

from comms import recipient_check
from core.outbound import http_request

logger = logging.getLogger("comms.postgrid")

PROVIDER = "postgrid"
HOST = "api.postgrid.com"
API_PREFIX = "/print-mail/v1/"
KEY_HEADER = "X-API-Key"
KEY_RE = re.compile(r"^(test|live)_sk_[A-Za-z0-9]{8,120}$")
ORDER_ID_RE = re.compile(r"^letter_[A-Za-z0-9]{4,80}$")
# PostGrid's own name for an error ("invalid_pdf_error"): letters only, so it
# can never carry an address; its message can, and is never kept.
ERROR_TYPE_RE = re.compile(r"^[a-z]+(?:_[a-z]+){0,7}$")
# "You cannot send from '...' because it failed to verify": which of the two.
_REFUSED_SIDE = re.compile(r"\bcannot (?:send|mail)(?: \w+)? (from|to)\b")
STRICTNESS = "address_strictness_error"
_CARE_OF = re.compile(r"^(?:c/o|care of)\b[\s:,.]*", re.IGNORECASE)
_STREET = re.compile(
    r"#?\d+[a-z]?\s|p\.?\s?o\.?\s?box\b"
    # A rural or highway contract route: "RR 2 Box 5", "Rural Route 2", "HC 67 Box 9".
    r"|(?:r\.?\s?r\.?|r\.?\s?d\.?|rural\s+(?:route|rte?\.?)|h\.?\s?c\.?)\s*#?\s*\d+\b"
    r"|(?:route|rte?\.?)\s+#?\d+\s+box\b",
    re.IGNORECASE,
)
CONTACT_ID_RE = re.compile(r"^contact_[A-Za-z0-9]{4,80}$")
MAX_RESPONSE = 2_000_000
MAX_PDF = 20 * 1024 * 1024

FIRST_CLASS, CERTIFIED, CERTIFIED_RECEIPT = "first_class", "certified", "certified_return_receipt"
MAILING_CLASSES = (FIRST_CLASS, CERTIFIED, CERTIFIED_RECEIPT)
STATUSES = ("ready", "printing", "processed_for_delivery", "completed", "cancelled")
FINAL_STATUSES = ("completed", "cancelled")
IMB_STATUSES = ("entered_mail_stream", "out_for_delivery", "returned_to_sender")
RETURNED = "returned_to_sender"
STATUS_WORDS = {
    "ready": "Accepted, waiting to print",
    "printing": "Printing",
    "processed_for_delivery": "Handed to USPS",
    "completed": "Delivered (most likely)",
    "cancelled": "Canceled",
    "entered_mail_stream": "Scanned by USPS",
    "out_for_delivery": "Out for delivery",
    "returned_to_sender": "Returned to the association",
}

FAILURE_WORDS = {
    "not_configured": "no PostGrid API key is set: a sysadmin enters it on Keys and connections",
    "bad_key": "the saved key does not look like a PostGrid API key (test_sk_... or "
    "live_sk_...): enter it again on Keys and connections",
    "auth": "PostGrid refused the API key (wrong or revoked): make a new key in PostGrid "
    "(Settings, API keys) and enter it on Keys and connections",
    "forbidden": "PostGrid turned the request away before checking the key (HTTP 403): "
    "try again in a few minutes; if it keeps happening, the server's address may be "
    "blocked by PostGrid",
    "address": "PostGrid could not use an address on this letter, and did not say which: check "
    "the mailing address and the association's return address",
    "address_to": "PostGrid could not use the address this letter goes to: check it where the "
    "letter gets it (the letter itself, or the owner's mailing address)",
    "address_from": "PostGrid could not use the association's return address: check it on "
    "Letters and certificates",
    "rejected": "PostGrid refused the letter (see PostGrid's dashboard for the reason)",
    "too_large": "the letter is too large to send",
    "unreadable": "the letter could not be prepared for PostGrid; print it and mail it by hand",
    "rate_limited": "PostGrid asked the portal to slow down; try again in a minute",
    "server": "PostGrid's service answered with an error; try again shortly",
    "network": "PostGrid could not be reached (network or timeout); try again shortly",
    "protocol": "PostGrid answered in a way the portal did not expect",
    "mode": "PostGrid answered in the other mode than the key (live versus test)",
    "wrong_page": (
        "the finished letter does not show the name and address it would be mailed to, so it "
        "was not sent: read the letter as it prints and check who it is to"
    ),
    "unread_recipient": (
        "PostGrid took the letter, but the portal could not confirm that it recorded the right "
        "recipient, so the letter was stopped: check how the street's name is spelled, then try "
        "again later"
    ),
    "wrong_recipient": (
        "PostGrid recorded another name or address than the one this letter is for, so it was "
        "stopped: check the address, then send it again"
    ),
    "canceled": ("PostGrid had already canceled this letter; send again and it gets a new one"),
    "bad_host": "the request was not for PostGrid's own API host",
    "not_cancellable": "PostGrid can cancel a letter only before it is printed",
    "mail_held": (
        "the pre-launch message hold is on: live paper mail is sent only once a board "
        "member opens mail to the community"
    ),
}
UNCONFIRMED = (
    " (the postal database has no match for it; if it is right, as for a new home, Address "
    "strictness in PostGrid's own settings decides whether it is mailed)"
)
TRANSIENT = {"rate_limited", "server", "network"}
KEY_GONE = {"not_configured", "bad_key", "live_refused", "auth"}
# After these PostGrid may have the letter; "too many requests" is a plain refusal.
LOST_ANSWER = {"server", "network", "protocol", "mode"}


class PostGridError(Exception):
    """A request that did not work: a short code and the HTTP status (0 = none).
    Never carries the key, a body, a name or an address."""

    def __init__(self, code: str, status: int = 0, error_type: str = ""):
        super().__init__(f"PostGrid request failed ({code}, HTTP {status})")
        self.code = code
        self.status = status
        self.error_type = error_type
        self.unconfirmed = False  # the postal database has no match for the address
        # PostGrid may have accepted the letter although nothing here has its
        # number: no answer, an answer that can't be read, or the other mode's.
        self.maybe_taken = code in LOST_ANSWER

    @property
    def transient(self) -> bool:
        return self.code in TRANSIENT

    @property
    def words(self) -> str:
        words = FAILURE_WORDS.get(self.code, "the request to PostGrid failed")
        if self.unconfirmed:
            words += UNCONFIRMED
        if self.error_type and self.code in ("rejected", "address", "address_to", "address_from"):
            words += f". PostGrid's name for the error: {self.error_type}"
        return words


@dataclass(frozen=True)
class Config:
    configured: bool
    key: str
    live: bool = False
    problem: str = ""
    code: str = ""

    def __repr__(self) -> str:  # never the key
        return f"Config(configured={self.configured}, live={self.live})"


def config() -> Config:
    from core import credentials

    key = (credentials.get("POSTGRID_API_KEY") or "").strip()
    if not key:
        return Config(False, "", False, FAILURE_WORDS["not_configured"], "not_configured")
    if not KEY_RE.match(key):
        return Config(False, "", False, FAILURE_WORDS["bad_key"], "bad_key")
    if key.startswith("live_"):
        from core import environment

        if environment.mail_live_refused():
            return Config(False, "", False, environment.LIVE_MAIL_REFUSED, "live_refused")
    return Config(True, key, key.startswith("live_"))


def test_mode() -> bool:
    """True unless a live key is saved: nothing is mailed in test mode."""
    cfg = config()
    return not (cfg.configured and cfg.live)


# --- Transport ----------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: the key header must never reach another URL."""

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


# Replaced in tests with a fake PostGrid.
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


def _error_type(error) -> str:
    """The error's ``type`` when it reads as one, else ""."""
    kind = error.get("type") if isinstance(error, dict) else None
    return kind if isinstance(kind, str) and len(kind) <= 60 and ERROR_TYPE_RE.match(kind) else ""


def request(
    method: str,
    path: str,
    *,
    what: str,
    body: bytes | None = None,
    content_type: str = "",
    idempotency_key: str = "",
) -> dict:
    """One call to ``/print-mail/v1/<path>``; returns the answer object.
    Raises PostGridError with a short code. Logs the status, the code and
    PostGrid's name for the error only."""
    cfg = config()
    if not cfg.configured:
        raise PostGridError(cfg.code or "not_configured")
    url = f"https://{HOST}{API_PREFIX}{path}"
    if not _allowed(url):
        raise PostGridError("bad_host")
    headers = {"Accept": "application/json", KEY_HEADER: cfg.key}
    if content_type:
        headers["Content-Type"] = content_type
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    timeout = float(getattr(settings, "POSTGRID_TIMEOUT", 30) or 30)
    try:
        status, raw = transport(method, url, body, headers, timeout)
    except (OSError, http.client.HTTPException) as exc:  # URLError and timeouts are OSErrors
        logger.warning(
            "postgrid.request_failed",
            extra={"what": what, "status": 0, "code": "network", "exc_type": type(exc).__name__},
        )
        raise PostGridError("network") from exc
    try:
        answer = json.loads(raw or b"{}")
    except (ValueError, UnicodeDecodeError):
        answer = None
    code = kind = ""
    if status == 401:
        code = "auth"
    elif status == 403:
        # A 403 may be bot protection in front of the API, not the key (0.63.0).
        error = answer.get("error") if isinstance(answer, dict) else None
        code = "auth" if error else "forbidden"
    elif status == 413:
        code = "too_large"
    elif status == 429:
        code = "rate_limited"
    elif status >= 500:
        code = "server"
    elif status >= 400:
        error = answer.get("error") if isinstance(answer, dict) else None
        kind = _error_type(error)
        text = json.dumps(error or "").lower()
        side = _REFUSED_SIDE.search(text)
        # Not "contact support", an email address or an IP address.
        if re.search(r"(?<!email )(?<!ip )address", text) or "contact" in kind:
            code = f"address_{side[1]}" if side else "address"
        elif "cancel" in text:
            code = "not_cancellable"
        else:
            code = "rejected"
    elif not isinstance(answer, dict):
        code = "protocol"
    elif "live" in answer and bool(answer["live"]) != cfg.live:
        code = "mode"
    if code:
        logger.warning(
            "postgrid.request_failed",
            extra={"what": what, "status": status, "code": code, "error_type": kind},
        )
        refused = PostGridError(code, status, kind)
        refused.unconfirmed = kind == STRICTNESS
        raise refused
    return answer


# --- Contacts and letters -----------------------------------------------------------------


def _line(value, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit]


@dataclass(frozen=True)
class Address:
    name: str  # people's names, or the association's name
    line1: str
    line2: str
    city: str
    state: str
    zip: str
    company: bool = False


MAX_NAME = 100  # a longer name is cut for the service
_CITY_LINE = re.compile(
    r"^(?P<city>.+?),?\s+(?P<state>[A-Za-z]{2})\.?,?\s+(?P<zip>\d{5}(?:-\d{4})?)$"
)
# "PA 16055" on a line of its own, under the town (owner 2026-12-04).
_STATE_ZIP_LINE = re.compile(r"^[A-Za-z]{2}\.?,?\s+\d{5}(?:-\d{4})?$")


def _join_town(lines: list[str]) -> list[str]:
    """The town and "ST 12345" written on two lines, joined into one."""
    if len(lines) >= 3 and _STATE_ZIP_LINE.match(lines[-1]) and not _CITY_LINE.match(lines[-2]):
        return [*lines[:-2], f"{lines[-2].rstrip(' ,')}, {lines[-1]}"]
    return lines


def is_city_line(value: str) -> bool:
    """Whether ``value`` reads as the last line of a US address ("City, ST
    12345" or "City, ST 12345-6789"), as ``parse_address`` reads it."""
    return bool(_CITY_LINE.match(_line(value)))


def state_of(value: str) -> str:
    """The two letters before the ZIP code of a "City, ST 12345" line, else ""."""
    match = _CITY_LINE.match(_line(value))
    return match["state"].upper() if match else ""


def split_one_line(value: str) -> list[str] | None:
    """A whole address typed on one line ("3 Gamma Way, Anytown, PA 19380")
    as its street and "City, ST 12345" lines; None when it is not one
    (0.64.1 review BUG-001: register imports keep a home's address on one line)."""
    match = _CITY_LINE.match(_line(value))
    if not match or "," not in match["city"]:
        return None
    street, city = (part.strip() for part in match["city"].rsplit(",", 1))
    if not street or not city:
        return None
    return [street, f"{city}, {match['state'].upper()} {match['zip']}"]


def parse_address(name: str, lines: list[str], *, company: bool = False) -> Address | None:
    """A US postal address from its printed lines (street, optional second
    line, "City, ST 12345"); None when it does not read as one."""
    lines = [_line(line) for line in lines if _line(line)]
    if lines and lines[-1].upper() in ("USA", "US", "UNITED STATES"):
        lines = lines[:-1]
    if len(lines) == 1 and (whole := split_one_line(lines[0])):
        # A whole address typed on one line (an older free-text address).
        lines = whole
    lines = _join_town(lines)
    if len(lines) < 2 or len(lines) > 4:
        return None
    match = _CITY_LINE.match(lines[-1])
    if not match:
        return None
    street = lines[:-1]
    return Address(
        name=_line(name, MAX_NAME),
        line1=street[0],
        line2=" ".join(street[1:])[:200],
        city=match["city"].strip(" ,"),
        state=match["state"].upper(),
        zip=match["zip"],
        company=company,
    )


def _contact_body(address: Address) -> dict:
    body = {
        "addressLine1": address.line1,
        "city": address.city,
        "provinceOrState": address.state,
        "postalOrZip": address.zip,
        "countryCode": "US",
    }
    if address.line2:
        body["addressLine2"] = address.line2
    who, care_of = ("companyName", "firstName") if address.company else ("firstName", "companyName")
    body[who] = address.name
    if care_of_line(address):
        # "C/O a name" is no street: PostGrid looks the street line up.
        body[care_of] = address.line1
        body["addressLine1"] = address.line2
        body.pop("addressLine2")
    return body


def _care_of(address: Address) -> str:
    """Whoever a first line starting with "C/O" names, else ""."""
    match = _CARE_OF.match(address.line1)
    return address.line1[match.end() :] if match else ""


def care_of_line(address: Address) -> str:
    """The first line when it is "C/O a name" over the street, else ""."""
    return address.line1 if _care_of(address) and _STREET.match(address.line2) else ""


def bare_care_of(address: Address) -> bool:
    """A street line that starts with "C/O" and names nobody ("C/O 12 Main
    St"): the postal database has no match for it, so it is refused. With the
    street on the next line, what follows "C/O" is a name ("C/O 1st Choice")."""
    if not _CARE_OF.match(address.line1):
        return False
    after = _care_of(address)
    return not after or bool(_STREET.match(after) and not _STREET.match(address.line2))


def create_contact(address: Address) -> tuple[str, bool]:
    """The contact's id, and whether the postal database has no match for its
    address (``addressStatus`` "failed"; checked with a live key only)."""
    answer = request(
        "POST",
        "contacts",
        what="contact",
        body=json.dumps(_contact_body(address)).encode(),
        content_type="application/json",
    )
    contact_id = str(answer.get("id") or "")
    if not CONTACT_ID_RE.match(contact_id):
        raise PostGridError("protocol")
    return contact_id, str(answer.get("addressStatus") or "").lower() == "failed"


def _multipart(fields: dict[str, str], pdf_bytes: bytes) -> tuple[bytes, str]:
    boundary = "----portal" + secrets.token_hex(16)
    out = bytearray()
    for name, value in fields.items():
        out += f"--{boundary}\r\n".encode()
        out += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        out += str(value).encode() + b"\r\n"
    out += f"--{boundary}\r\n".encode()
    out += b'Content-Disposition: form-data; name="pdf"; filename="letter.pdf"\r\n'
    out += b"Content-Type: application/pdf\r\n\r\n"
    out += pdf_bytes + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


@dataclass(frozen=True)
class Order:
    id: str
    live: bool
    status: str
    imb_status: str
    imb_date: str
    tracking_number: str
    carrier_status: str
    # Another recipient on PostGrid's record than the one asked for (D-RIGHT-HOME).
    wrong_to: bool = False
    unread_to: bool = False  # whom PostGrid recorded could not be read back


def _order(answer: dict) -> Order:
    order_id = str(answer.get("id") or "")
    if not ORDER_ID_RE.match(order_id):
        raise PostGridError("protocol")
    status = str(answer.get("status") or "")
    imb = str(answer.get("imbStatus") or "")
    carrier = answer.get("carrierTracking")
    carrier_status = str(carrier.get("status") or "") if isinstance(carrier, dict) else ""
    return Order(
        id=order_id,
        live=bool(answer.get("live")),
        status=status if status in STATUSES else "",
        imb_status=imb if imb in IMB_STATUSES else "",
        imb_date=_line(answer.get("imbDate"), 40),
        tracking_number=re.sub(r"[^A-Za-z0-9]", "", str(answer.get("trackingNumber") or ""))[:40],
        # "Out for Delivery" on their pages, "out_for_delivery" from the API.
        carrier_status=re.sub(r"[^a-z]+", "_", carrier_status.lower()).strip("_")[:40],
    )


def create_letter(
    *,
    to: Address,
    sender: Address,
    pdf_bytes: bytes,
    mailing_class: str,
    double_sided: bool,
    idempotency_key: str,
    description: str,
    metadata: dict[str, str],
    address_page: bool = True,
    to_seen: bool = False,
) -> Order:
    """One letter from a PDF. ``idempotency_key`` is the piece's own key:
    sending again returns the first order, never a second one. ``address_page``:
    False for a letter whose first page leaves the address zone to PostGrid
    (``core.pdf.STAMPED``); the portal's own copy shows the addresses there, so
    they are taken out first: it cancels a letter with anything there.

    The right home (D-RIGHT-HOME): the first page must name ``to``, or nothing is
    asked of PostGrid (``to_seen``: a person compared a page that can't be read, a
    scan); and the order says whether PostGrid recorded somebody else (``wrong_to``),
    which the caller cancels."""
    if mailing_class not in MAILING_CLASSES:
        raise ValueError("mailing class")
    from comms import mailhold

    # The pre-launch message hold (D173): no live letter leaves while it is on.
    mailhold.refuse_paper(
        live=config().live, service="postgrid", error=lambda: PostGridError("mail_held")
    )
    if not to_seen and not recipient_check.printed_for(pdf_bytes, to):
        logger.warning("postgrid: the letter does not name its recipient")
        refused = PostGridError("wrong_page")
        refused.maybe_taken = False
        raise refused
    if not address_page:
        from core import pdf_pages

        try:
            pdf_bytes = pdf_pages.clear_address_zone(pdf_bytes)
        except Exception as exc:
            logger.warning("postgrid: the address zone could not be cleared", exc_info=True)
            refused = PostGridError("unreadable")
            refused.maybe_taken = False  # nothing was asked of PostGrid
            raise refused from exc
    if len(pdf_bytes) > MAX_PDF:
        raise PostGridError("too_large")
    party = "address_to"
    try:
        to_id, to_failed = create_contact(to)
        party = "address_from"
        from_id, from_failed = create_contact(sender)
    except PostGridError as exc:
        exc.maybe_taken = False  # no letter was asked for yet
        if exc.code == "address":
            exc.code = party
        raise
    fields = {
        "to": to_id,
        "from": from_id,
        "mailingClass": mailing_class,
        "addressPlacement": "insert_blank_page" if address_page else "top_first_page",
        "color": "false",
        "doubleSided": "true" if double_sided else "false",
        "description": _line(description, 200),
    }
    for key, value in metadata.items():
        fields[f"metadata[{key}]"] = _line(value, 60)
    body, content_type = _multipart(fields, pdf_bytes)
    try:
        answer = request(
            "POST",
            "letters",
            what="letter",
            body=body,
            content_type=content_type,
            idempotency_key=idempotency_key,
        )
    except PostGridError as exc:
        if exc.code == "address" and to_failed != from_failed:
            exc.code = "address_to" if to_failed else "address_from"
            exc.unconfirmed = True
        raise
    order = _order(answer)
    right = _recorded_right(answer, to, to_id)
    return replace(order, wrong_to=right is False, unread_to=right is None)


def _recorded_right(answer: dict, to: Address, to_id: str) -> bool | None:
    """Whether the letter PostGrid took is for ``to``. An answer that only names the
    contact names the one just made for ``to``, or the contact is read back (a letter
    asked for again is answered with its first order, whose address may be older): None
    when that can't be read, asked twice."""
    recorded = answer.get("to")
    if isinstance(recorded, str) and recorded != to_id and CONTACT_ID_RE.match(recorded):
        for last in (False, True):
            try:
                recorded = request("GET", f"contacts/{recorded}", what="contact_check")
                break
            except PostGridError:
                if last:
                    return None
    if isinstance(recorded, dict) and recorded.get("addressLine1"):
        return recipient_check.recorded_for(recorded, to)
    if isinstance(recorded, dict):
        recorded = recorded.get("id")
    return recorded == to_id if recorded else None  # it names nobody: nothing to compare


def cancel_confirmed(order_id: str) -> bool:
    """Cancel the letter; True only once PostGrid says it is canceled."""
    for ask in (cancel_letter, get_letter):
        try:
            if ask(order_id).status == "cancelled":
                return True
        except PostGridError:
            continue
    return False


def still_there(order_id: str) -> bool:
    """PostGrid answers that it has the letter and has not canceled it. False
    when it does not know the letter (another key) or the key can't be used any
    more; every other answer says neither and is raised."""
    try:
        return get_letter(order_id).status != "cancelled"
    except PostGridError as exc:
        if exc.status == 404 or exc.code in KEY_GONE:
            return False
        raise


def get_letter(order_id: str) -> Order:
    if not ORDER_ID_RE.match(order_id or ""):
        raise PostGridError("protocol")
    return _order(request("GET", f"letters/{order_id}", what="letter_status"))


def cancel_letter(order_id: str) -> Order:
    if not ORDER_ID_RE.match(order_id or ""):
        raise PostGridError("protocol")
    return _order(request("DELETE", f"letters/{order_id}", what="letter_cancel"))


def check_key() -> None:
    """Read one letter of the list: proves the key works, mails nothing."""
    request("GET", "letters?limit=1", what="key_check")
