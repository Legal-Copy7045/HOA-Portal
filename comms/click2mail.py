"""Click2Mail: the third print-and-mail service's API, in one place (owner's
choice of print-and-mail services, D155; Click2Mail added in 0.60.0).

Everything the portal knows about Click2Mail's REST API (the "MOL Pro"
mailing-online API) is in this module, so a change on their side is fixed
here only. From Click2Mail's developer documentation (developers.click2mail.com,
"REST API": documents, address lists, jobs, job tracking, account credit):

* Two hosts: ``https://stage-rest.click2mail.com/molpro/`` (staging: a
  separate account that never prints or mails) and
  ``https://rest.click2mail.com/molpro/`` (production). HTTP Basic
  authentication with the Click2Mail account's user name and password. The
  answers are XML.
* One letter is four calls (``create_letter``):

  1. ``POST documents`` (``multipart/form-data``: ``documentName``,
     ``documentClass`` "Letter 8.5 x 11", ``documentFormat`` "PDF", ``file``):
     the letter's PDF; answers ``<document><id>``.
  2. ``POST addressLists`` (``application/xml``, ``<addressList>`` with
     ``addressListName``, ``addressMappingId`` 1 and one ``<address>``):
     answers ``<addressList><id>``.
  3. ``POST jobs`` (form fields: ``documentClass``, ``layout`` "Address on
     Separate Page" (Click2Mail adds its own address page, so the portal's own
     layout never has to match a window), ``productionTime`` "Next Day",
     ``envelope`` "#10 Double Window", ``color`` "Black and White" or "Full
     Color", ``paperType`` "White 24#", ``printOption`` "Printing One side" or
     "Printing both sides", ``mailClass`` (First Class, or Certified Mail,
     optionally with an electronic return receipt), ``documentId``,
     ``addressId`` and the return address ``rtnName``, ``rtnaddress1``,
     ``rtnaddress2``, ``rtnCity``, ``rtnState``, ``rtnZip``): answers
     ``<job><id>``.
  4. ``POST jobs/{id}/submit`` (``billingType`` "User Credit"): the job goes
     to print, paid from the account's credit.

* Status: ``GET jobs/{id}`` (``<status>`` / ``<description>`` in words such
  as "Editing", "Submitted", "In Production", "Mailed", "Cancelled");
  tracking: ``GET jobs/{id}/tracking?trackingType=IMB`` (Intelligent Mail
  scans: ``<tracking_item>`` with ``<status>`` and ``<barCode>``) and
  ``trackingType=Certified`` for a certified piece's USPS tracking number.
  Pull only: Click2Mail's callbacks are not used, so there is no anonymous
  page (D24, D79).
* Cancel: ``POST jobs/{id}/cancel``, only before production starts.
* Key check: ``GET account/credit`` reads the credit balance and sends
  nothing.

Click2Mail has no idempotency key. Steps 1 to 3 mail nothing (a document, an
address list or a job left behind is never printed), so they are retried once
after a network or server error; step 4 is never retried: after a failure
there the caller cancels the job, so a letter is never mailed twice.

The wire details that the documentation read for this module did not pin down
exactly (the mail-class words for certified mail, the address list's field
names, the job status words and the tracking answer's shape) are the
constants and the small ``_``-named readers below, and are checked against
Click2Mail's staging site by hand before production is switched on
(regression/manual.yaml).

The cost of a piece is estimated from the board's price rules
(``print_mail.*``), as for PostGrid; Click2Mail's own statement is the bill.

Test mode first: staging unless a sysadmin chooses production on Keys and
connections (a board member who did not make the change approves); a test
system refuses production (``core.environment.mail_live_refused``).

Safety, as for SMTP2Go and PostGrid: https to the two API hosts only (the
one for the chosen environment), redirects refused, certificate
verification, a timeout, errors as a short code and the HTTP status. The
password, user name, addresses, names and letter bodies are never logged.
Tests replace ``transport``; nothing in the test suite reaches the network.
"""

from __future__ import annotations

import base64
import contextlib
import html
import logging
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from defusedxml import ElementTree
from django.conf import settings

from comms.postgrid import Address
from core.outbound import http_request

logger = logging.getLogger("comms.click2mail")

PROVIDER = "click2mail"
STAGING, PRODUCTION = "staging", "production"
HOSTS = {STAGING: "stage-rest.click2mail.com", PRODUCTION: "rest.click2mail.com"}
API_PREFIX = "/molpro/"
USERNAME_RE = re.compile(r"^[A-Za-z0-9._@+\-]{2,100}$")
ID_RE = re.compile(r"^[0-9]{1,20}$")
MAX_RESPONSE = 2_000_000
MAX_PDF = 20 * 1024 * 1024

# The portal's mailing classes (the same words as PostGrid's, stored on
# ProviderPiece.mailing_class) and Click2Mail's words for each.
FIRST_CLASS, CERTIFIED, CERTIFIED_RECEIPT = "first_class", "certified", "certified_return_receipt"
MAILING_CLASSES = (FIRST_CLASS, CERTIFIED, CERTIFIED_RECEIPT)

# --- Click2Mail's product options (job fields) ------------------------------------------
DOCUMENT_CLASS = "Letter 8.5 x 11"
DOCUMENT_FORMAT = "PDF"
# Where Click2Mail prints the address (D180): "Address on Separate Page" (the
# default; our letter is then laid out plain) or "Address on First Page" (a
# Paper mail setting: Click2Mail prints it into our first page's address
# area, one sheet less). The
# option word and the area are NOT VERIFIED against Click2Mail's current
# documentation (its pages refused automated reading on 2026-12-08): the
# area left empty is the one both windows of the #10 double-window envelope
# show, with a margin, the same as PostGrid's. Check on staging before
# production (manual check "print-and-mail proof").
LAYOUT_FIRST_PAGE = "Address on First Page"
LAYOUT_SEPARATE = "Address on Separate Page"
LAYOUT = LAYOUT_SEPARATE  # the default (D180: the first page is a Paper mail setting)
PRODUCTION_TIME = "Next Day"
ENVELOPE = "#10 Double Window"
PAPER_TYPE = "White 24#"
COLOR = {False: "Black and White", True: "Full Color"}
PRINT_OPTION = {False: "Printing One side", True: "Printing both sides"}
MAIL_CLASS = {
    FIRST_CLASS: "First Class",
    CERTIFIED: "Certified Mail",
    CERTIFIED_RECEIPT: "Certified Mail with Electronic Return Receipt",
}
BILLING_TYPE = "User Credit"
ADDRESS_MAPPING_ID = "1"  # Click2Mail's standard address list layout
TRACKING_IMB, TRACKING_CERTIFIED = "IMB", "Certified"

# --- Statuses: the portal's own words for what Click2Mail reports ----------------------
CREATED, SUBMITTED, PRINTING, MAILED, CANCELLED = (
    "created",
    "submitted",
    "printing",
    "mailed",
    "cancelled",
)
STATUSES = (CREATED, SUBMITTED, PRINTING, MAILED, CANCELLED)
DELIVERED = "delivered"
# Intelligent Mail scans, as PostGrid's words (one My item for a returned letter).
ENTERED, OUT_FOR_DELIVERY, RETURNED = (
    "entered_mail_stream",
    "out_for_delivery",
    "returned_to_sender",
)
IMB_STATUSES = (ENTERED, OUT_FOR_DELIVERY, DELIVERED, RETURNED)
# A piece needs no more reading once delivered or cancelled.
FINAL_STATUSES = (DELIVERED, CANCELLED)
STATUS_WORDS = {
    CREATED: "Accepted, not yet submitted",
    SUBMITTED: "Submitted, waiting to print",
    PRINTING: "Printing",
    MAILED: "Handed to USPS",
    CANCELLED: "Canceled",
    ENTERED: "Scanned by USPS",
    OUT_FOR_DELIVERY: "Out for delivery",
    DELIVERED: "Delivered",
    RETURNED: "Returned to the association",
}

FAILURE_WORDS = {
    "not_configured": "no Click2Mail login is set: a sysadmin enters it on System status, Keys "
    "and connections",
    "bad_key": "the saved Click2Mail user name does not look like one: enter it again on Keys "
    "and connections",
    "auth": "Click2Mail refused the user name or password (wrong, or for the other site: "
    "staging and production have separate accounts): enter them again on Keys and connections",
    "address": "Click2Mail could not use an address on this letter: check the mailing address",
    "rejected": "Click2Mail refused the letter (see Click2Mail's job list for the reason)",
    "too_large": "the letter is too large to send",
    "rate_limited": "Click2Mail asked the portal to slow down; try again in a minute",
    "server": "Click2Mail's service answered with an error; try again shortly",
    "network": "Click2Mail could not be reached (network or timeout); try again shortly",
    "protocol": "Click2Mail answered in a way the portal did not expect",
    "bad_host": "the request was not for Click2Mail's own API host",
    "not_cancellable": "Click2Mail can cancel a letter only before production starts",
    "credit": "the Click2Mail account has too little credit: add funds in Click2Mail, then "
    "send again",
    "mail_held": (
        "the pre-launch mail hold is on: live paper mail is sent only once a board "
        "member opens mail to the community"
    ),
}
TRANSIENT = {"rate_limited", "server", "network"}


class Click2MailError(Exception):
    """A request that did not work: a short code and the HTTP status (0 = none).
    Never carries the password, a body, a name or an address. ``job_id``: a
    job that may already be submitted (the caller cancels it)."""

    def __init__(self, code: str, status: int = 0, job_id: str = ""):
        super().__init__(f"Click2Mail request failed ({code}, HTTP {status})")
        self.code = code
        self.status = status
        self.job_id = job_id

    @property
    def transient(self) -> bool:
        return self.code in TRANSIENT

    @property
    def words(self) -> str:
        return FAILURE_WORDS.get(self.code, "the request to Click2Mail failed")


@dataclass(frozen=True)
class Config:
    configured: bool
    username: str
    password: str
    environment: str = STAGING
    problem: str = ""
    code: str = ""

    @property
    def live(self) -> bool:
        return self.configured and self.environment == PRODUCTION

    @property
    def host(self) -> str:
        return HOSTS.get(self.environment, HOSTS[STAGING])

    def __repr__(self) -> str:  # never the login
        return f"Config(configured={self.configured}, environment={self.environment})"


def environment_choice() -> str:
    from core import credentials

    chosen = str(credentials.get("CLICK2MAIL_ENVIRONMENT") or STAGING).strip().lower()
    return chosen if chosen in HOSTS else STAGING


def config() -> Config:
    from core import credentials

    env = environment_choice()
    username = (credentials.get("CLICK2MAIL_USERNAME") or "").strip()
    password = credentials.get("CLICK2MAIL_PASSWORD") or ""
    if not username or not password:
        return Config(False, "", "", env, FAILURE_WORDS["not_configured"], "not_configured")
    if not USERNAME_RE.match(username):
        return Config(False, "", "", env, FAILURE_WORDS["bad_key"], "bad_key")
    if env == PRODUCTION:
        from core import environment

        if environment.mail_live_refused():
            return Config(False, "", "", env, environment.CLICK2MAIL_LIVE_REFUSED, "live_refused")
    return Config(True, username, password, env)


def test_mode() -> bool:
    """True unless production is chosen and set up: staging mails nothing."""
    return not config().live


def cents(value) -> int | None:
    """Dollars as Click2Mail writes them ("12.34") to whole cents."""
    try:
        amount = Decimal(str(value or "").strip().lstrip("$").replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or abs(amount) > 1_000_000:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


# --- Transport ----------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: the login header must never reach another URL."""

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


# Replaced in tests with a fake Click2Mail.
transport = _transport


def _allowed(url: str, host: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return (
        parts.scheme == "https"
        and parts.port is None
        and not parts.username
        and host in HOSTS.values()
        and parts.hostname == host
        and parts.path.startswith(API_PREFIX)
    )


def _xml(raw: bytes):
    """The answer's root element, or None (defusedxml: no entities, no DTDs)."""
    if not raw or not raw.strip():
        return None
    try:
        return ElementTree.fromstring(raw)
    except Exception:  # any parse refusal is "not XML we accept"
        return None


def _text(root, *names: str) -> str:
    """The first of ``names`` found anywhere under ``root``, as one line."""
    if root is None:
        return ""
    for name in names:
        if root.tag == name and (root.text or "").strip():
            return " ".join((root.text or "").split())[:200]
        found = root.find(f".//{name}")
        if found is not None and (found.text or "").strip():
            return " ".join((found.text or "").split())[:200]
    return ""


def request(
    method: str,
    path: str,
    *,
    what: str,
    body: bytes | None = None,
    content_type: str = "",
):
    """One call to ``/molpro/<path>`` on the configured environment's host;
    returns the answer's XML root. Raises Click2MailError with a short code.
    Logs the status and code only."""
    cfg = config()
    if not cfg.configured:
        raise Click2MailError(cfg.code or "not_configured")
    url = f"https://{cfg.host}{API_PREFIX}{path}"
    if not _allowed(url, cfg.host):
        raise Click2MailError("bad_host")
    login = base64.b64encode(f"{cfg.username}:{cfg.password}".encode()).decode()
    headers = {"Accept": "application/xml", "Authorization": f"Basic {login}"}
    if content_type:
        headers["Content-Type"] = content_type
    timeout = float(getattr(settings, "CLICK2MAIL_TIMEOUT", 30) or 30)
    try:
        status, raw = transport(method, url, body, headers, timeout)
    except (OSError, urllib.error.URLError, TimeoutError) as exc:
        logger.warning(
            "click2mail.request_failed",
            extra={"what": what, "status": 0, "code": "network", "exc_type": type(exc).__name__},
        )
        raise Click2MailError("network") from exc
    root = _xml(raw)
    code = ""
    if status in (401, 403):
        code = "auth"
    elif status == 413:
        code = "too_large"
    elif status == 429:
        code = "rate_limited"
    elif status >= 500:
        code = "server"
    elif status >= 400 or _refused(root):
        code = _refusal_code(root)
    elif root is None:
        code = "protocol"
    if code:
        logger.warning(
            "click2mail.request_failed", extra={"what": what, "status": status, "code": code}
        )
        raise Click2MailError(code, status)
    return root


def _status_code(root) -> str:
    found = root.find("status") if root is not None else None
    return (found.text or "").strip() if found is not None else ""


def _refused(root) -> bool:
    """A 200 answer can still refuse: Click2Mail's create answers carry
    ``<status>`` 0 and the new ``<id>`` on success, another number and a
    ``<description>`` without an id on a refusal."""
    if root is None:
        return False
    status = _status_code(root)
    found = root.find("id")
    has_id = found is not None and bool(ID_RE.match((found.text or "").strip()))
    return status.isdigit() and status != "0" and not has_id


def _refusal_code(root) -> str:
    text = _text(root, "description", "message", "error").lower()
    if "address" in text or "zip" in text or "postal" in text:
        return "address"
    if "cancel" in text:
        return "not_cancellable"
    if "credit" in text or "fund" in text or "balance" in text or "payment" in text:
        return "credit"
    return "rejected"


def _id(root, tag: str) -> str:
    found = root.find("id") if root is not None else None
    value = (found.text or "").strip() if found is not None else ""
    if not ID_RE.match(value):
        raise Click2MailError("protocol")
    return value


# --- Documents, address lists and jobs ----------------------------------------------------


def _line(value, limit: int = 200) -> str:
    return " ".join(str(value or "").split())[:limit]


def _multipart(fields: dict[str, str], pdf_bytes: bytes) -> tuple[bytes, str]:
    boundary = "----portal" + secrets.token_hex(16)
    out = bytearray()
    for name, value in fields.items():
        out += f"--{boundary}\r\n".encode()
        out += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        out += str(value).encode() + b"\r\n"
    out += f"--{boundary}\r\n".encode()
    out += b'Content-Disposition: form-data; name="file"; filename="letter.pdf"\r\n'
    out += b"Content-Type: application/pdf\r\n\r\n"
    out += pdf_bytes + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def upload_document(pdf_bytes: bytes, *, reference: str) -> str:
    """The letter's PDF as a Click2Mail document; its id. Mails nothing."""
    if len(pdf_bytes) > MAX_PDF:
        raise Click2MailError("too_large")
    body, content_type = _multipart(
        {
            "documentName": _line(reference, 60),
            "documentClass": DOCUMENT_CLASS,
            "documentFormat": DOCUMENT_FORMAT,
        },
        pdf_bytes,
    )
    root = request("POST", "documents", what="document", body=body, content_type=content_type)
    return _id(root, "document")


def _x(value, limit: int = 100) -> str:
    return html.escape(_line(value, limit), quote=True)


def address_list_xml(address: Address, *, reference: str) -> bytes:
    """One recipient as Click2Mail's address list (standard layout)."""
    if address.company:
        first, last, organization = "", "", address.name
    else:
        first, last, organization = "", address.name, ""
    parts = [
        "<addressList>",
        f"<addressListName>{_x(reference, 60)}</addressListName>",
        f"<addressMappingId>{ADDRESS_MAPPING_ID}</addressMappingId>",
        "<addresses><address>",
        f"<Firstname>{_x(first)}</Firstname>",
        f"<Lastname>{_x(last)}</Lastname>",
        f"<Organization>{_x(organization)}</Organization>",
        f"<Address1>{_x(address.line1)}</Address1>",
        f"<Address2>{_x(address.line2)}</Address2>",
        "<Address3></Address3>",
        f"<City>{_x(address.city)}</City>",
        f"<State>{_x(address.state, 2)}</State>",
        f"<Postalcode>{_x(address.zip, 10)}</Postalcode>",
        "<Country></Country>",
        "</address></addresses>",
        "</addressList>",
    ]
    return "".join(parts).encode()


def create_address_list(address: Address, *, reference: str) -> str:
    root = request(
        "POST",
        "addressLists",
        what="address_list",
        body=address_list_xml(address, reference=reference),
        content_type="application/xml",
    )
    return _id(root, "addressList")


def _zone():
    from core.pdf import ClearZone

    return ClearZone(0.0, 0.0, 4.75 * 72, 3.4 * 72)


CLEAR_ZONE = _zone()


def job_fields(
    *,
    document_id: str,
    address_id: str,
    sender: Address,
    mailing_class: str,
    double_sided: bool,
    color: bool = False,
    address_on_first_page: bool = False,
) -> dict[str, str]:
    """The job's product options: a letter in a #10 double-window envelope,
    Click2Mail's own address page (or, ``address_on_first_page``, the
    address on our first page), First-Class or certified."""
    if mailing_class not in MAILING_CLASSES:
        raise ValueError("mailing class")
    return {
        "documentClass": DOCUMENT_CLASS,
        "layout": LAYOUT_FIRST_PAGE if address_on_first_page else LAYOUT_SEPARATE,
        "productionTime": PRODUCTION_TIME,
        "envelope": ENVELOPE,
        "color": COLOR[bool(color)],
        "paperType": PAPER_TYPE,
        "printOption": PRINT_OPTION[bool(double_sided)],
        "mailClass": MAIL_CLASS[mailing_class],
        "documentId": document_id,
        "addressId": address_id,
        "rtnName": _line(sender.name, 100),
        "rtnaddress1": _line(sender.line1, 100),
        "rtnaddress2": _line(sender.line2, 100),
        "rtnCity": _line(sender.city, 60),
        "rtnState": _line(sender.state, 2),
        "rtnZip": _line(sender.zip, 10),
    }


def create_job(fields: dict[str, str]) -> str:
    root = request(
        "POST",
        "jobs",
        what="job",
        body=urllib.parse.urlencode(fields).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    return _id(root, "job")


def submit_job(job_id: str) -> None:
    if not ID_RE.match(job_id or ""):
        raise Click2MailError("protocol")
    root = request(
        "POST",
        f"jobs/{job_id}/submit",
        what="job_submit",
        body=urllib.parse.urlencode({"billingType": BILLING_TYPE}).encode(),
        content_type="application/x-www-form-urlencoded",
    )
    # The submit answer names the job; any status but 0 is a refusal.
    status = _status_code(root)
    if status.isdigit() and status != "0":
        code = _refusal_code(root)
        logger.warning(
            "click2mail.request_failed", extra={"what": "job_submit", "status": 200, "code": code}
        )
        raise Click2MailError(code, 200)


def _once_more(call, *args, **kwargs):
    """Steps that mail nothing are tried once more after a network or
    server error (an orphan document or job is never printed)."""
    try:
        return call(*args, **kwargs)
    except Click2MailError as exc:
        if not exc.transient:
            raise
        return call(*args, **kwargs)


@dataclass(frozen=True)
class Order:
    id: str
    live: bool
    status: str
    imb_status: str = ""
    tracking_number: str = ""


def create_letter(
    *,
    to: Address,
    sender: Address,
    pdf_bytes: bytes,
    mailing_class: str,
    double_sided: bool,
    reference: str,
    address_on_first_page: bool = False,
) -> Order:
    """One letter from a PDF, submitted to print. ``reference`` (the piece's
    own random key) names the document and address list, so a letter can be
    found in Click2Mail's lists. Raises Click2MailError; when the job was made
    but its submit failed, the error carries ``job_id`` so it is cancelled."""
    if mailing_class not in MAILING_CLASSES:
        raise ValueError("mailing class")
    from comms import mailhold

    # The pre-launch mail hold (D173): no live letter leaves while it is on.
    mailhold.refuse_paper(
        live=config().live, service="click2mail", error=lambda: Click2MailError("mail_held")
    )
    document_id = _once_more(upload_document, pdf_bytes, reference=reference)
    address_id = _once_more(create_address_list, to, reference=reference)
    fields = job_fields(
        document_id=document_id,
        address_id=address_id,
        sender=sender,
        mailing_class=mailing_class,
        double_sided=double_sided,
        address_on_first_page=address_on_first_page,
    )
    job_id = _once_more(create_job, fields)
    try:
        submit_job(job_id)
    except Click2MailError as exc:
        raise Click2MailError(exc.code, exc.status, job_id=job_id) from exc
    return Order(id=job_id, live=config().live, status=SUBMITTED)


def job_status(words: str) -> str:
    """Click2Mail's job status words as the portal's own ("" when unknown)."""
    text = (words or "").lower()
    if "cancel" in text:
        return CANCELLED
    if "mailed" in text or "complete" in text or "shipped" in text:
        return MAILED
    if "production" in text or "print" in text or "process" in text:
        return PRINTING
    if "submit" in text or "pending" in text or "queue" in text or "awaiting" in text:
        return SUBMITTED
    if "edit" in text or "created" in text:
        return CREATED
    return ""


def scan_status(words: str) -> str:
    """A USPS tracking scan's words as the portal's own ("" when none)."""
    text = (words or "").lower()
    if not text:
        return ""
    if "return" in text or "undeliverable" in text:
        return RETURNED
    if "out for delivery" in text:
        return OUT_FOR_DELIVERY
    if "deliver" in text:
        return DELIVERED
    return ENTERED


def get_job(job_id: str) -> Order:
    if not ID_RE.match(job_id or ""):
        raise Click2MailError("protocol")
    root = request("GET", f"jobs/{job_id}", what="job_status")
    words = _text(root, "jobStatus", "statusDescription", "description")
    status = job_status(words)
    if not status:
        status = job_status(_text(root, "status"))
    return Order(id=job_id, live=config().live, status=status)


def tracking(job_id: str, *, certified: bool = False) -> tuple[str, str]:
    """(the newest USPS scan as the portal's word, the tracking number) for
    a job; ("", "") before the first scan."""
    if not ID_RE.match(job_id or ""):
        raise Click2MailError("protocol")
    kind = TRACKING_CERTIFIED if certified else TRACKING_IMB
    root = request("GET", f"jobs/{job_id}/tracking?trackingType={kind}", what="job_tracking")
    items = list(root.iter("tracking_item")) if root is not None else []
    if not items:
        return "", ""
    newest = items[-1]
    status = scan_status(_text(newest, "status", "statusDescription"))
    barcode = re.sub(r"[^A-Za-z0-9]", "", _text(newest, "barCode", "barcode"))[:40]
    return status, barcode


def cancel_job(job_id: str) -> None:
    if not ID_RE.match(job_id or ""):
        raise Click2MailError("protocol")
    request("POST", f"jobs/{job_id}/cancel", what="job_cancel")


def check_key() -> int | None:
    """Read the account's credit balance: proves the login works, mails
    nothing. The balance in cents, or None when not reported."""
    root = request("GET", "account/credit", what="key_check")
    return cents(_text(root, "balance"))
