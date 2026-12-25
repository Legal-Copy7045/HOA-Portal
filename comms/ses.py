"""Amazon SES: the second email relay with an HTTP API (owner's choice,
2026-12-08, 0.87.0), beside SMTP2Go. Everything the portal knows about SES
and its report queue is in this module; what the two providers share is in
comms/email_api.py.

* Sending: SES v2 ``SendEmail`` with **Raw** content
  (``POST https://email.<region>.amazonaws.com/v2/email/outbound-emails``):
  the portal's own MIME goes unchanged (branded HTML, the inline logo by
  Content-ID, the per-recipient ``board+<code>@`` reply address, its
  headers), with every recipient in ``Destination`` (so Bcc works), the
  configuration set (which publishes the delivery events) and a ``kind``
  tag. SES's ``MessageId`` is kept on the append-only ``OutgoingEmail``.
* Tracking off on every send (``ConfigurationOverrides``, owner's live portal
  2026-12-22): an AWS account with Virtual Deliverability Manager's engagement
  tracking on rewrites every link to an ``awstrack.me`` address and adds an
  opening pixel, sign-in links included. AWS wants a permission of its own for
  that (``ses:ApplyTrackingConfigurationOverrides``) and refuses the whole send
  without it, so a refusal is sent again without the override, the override
  rests for a day, and System administration names the missing permission.
  https://docs.aws.amazon.com/ses/latest/dg/configuration-overrides.html
* Delivery reports, pull only (no webhook, no anonymous page): the
  configuration set's event destination is an SNS topic subscribed by one
  SQS queue; the worker polls the queue (``ReceiveMessage``), stores each
  event and only then deletes the message (``DeleteMessage``). The SQS JSON
  protocol (``X-Amz-Target: AmazonSQS.*``) on
  ``https://sqs.<region>.amazonaws.com/``.
* Key check, nothing sent: ``GetAccount`` (``GET /v2/email/account``: the
  sandbox state and SES's own daily quota, shown on System status) and the
  queue's ``GetQueueAttributes``.

Least privilege (docs/manual/sysadmin-setup.md): ``ses:SendRawEmail`` /
``ses:SendEmail`` on the verified identity and the configuration set,
``ses:ApplyTrackingConfigurationOverrides`` (to switch tracking off, below),
``ses:GetAccount``, and ``sqs:ReceiveMessage``, ``sqs:DeleteMessage``,
``sqs:GetQueueAttributes`` on the one queue. Nothing else is called.

Safety, as for SMTP2Go: https only to ``email.<region>.amazonaws.com`` and
``sqs.<region>.amazonaws.com`` for the one configured region, redirects
refused, Python's certificate verification, a timeout (``SES_TIMEOUT``),
requests signed with SigV4 (comms/aws_sigv4.py, no new dependency). Errors
are reported by HTTP status and a short code only: request and response
bodies, the keys and recipient addresses are never logged.

Tests replace ``transport``; nothing in the test suite reaches the network.
AWS's documentation could not be read from the build environment: the
shapes follow the SES v2, SQS JSON and SES event-publishing formats as
published, and the owner's first real send and report read are manual checks.
"""

from __future__ import annotations

import base64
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
from django.core.mail.backends.base import BaseEmailBackend
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.debug import sensitive_variables

from comms import aws_sigv4
from comms.email_api import (
    DELIVERED,
    HARD,
    REJECTED,
    SOFT,
    SPAM,
    EmailApiError,
    Event,
    never_sent,
)
from core.outbound import http_request

logger = logging.getLogger("comms.ses")

PROVIDER = "ses"
LABEL = "Amazon SES"
REGION_RE = re.compile(r"^[a-z]{2}(-gov)?-[a-z]+-\d$")
KEY_ID_RE = re.compile(r"^(AKIA|ASIA)[A-Z0-9]{16}$")
SECRET_RE = re.compile(r"^[A-Za-z0-9/+=]{40}$")
CONFIG_SET_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
QUEUE_PATH_RE = re.compile(r"^/(\d{12})/([A-Za-z0-9_-]{1,80})$")
MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9._@-]{1,100}$")
MAX_RESPONSE = 4_000_000
MAX_RAW_BYTES = 30 * 1024 * 1024  # below SES's own limit for one message
RECEIVE_MAX = 10  # SQS's most per ReceiveMessage
VISIBILITY_SECONDS = 120  # a message not deleted comes back after this

FAILURE_WORDS = {
    "not_configured": "Amazon SES is the email provider but its keys are not all set: a "
    "sysadmin enters them on Keys and connections",
    "bad_region": "the SES region must look like us-east-1 (Keys and connections)",
    "bad_key": "the access key ID does not look like an AWS access key (AKIA...): enter it "
    "again on Keys and connections",
    "bad_secret": "the secret access key does not look like an AWS secret key (40 characters): "  # nosec B105
    "enter it again on Keys and connections",
    "bad_config_set": "the configuration set name may use letters, digits, - and _ only",
    "bad_queue": "the queue URL must be the SQS queue's own address in the same region "
    "(https://sqs.<region>.amazonaws.com/<account>/<queue>)",
    "auth": "AWS refused the keys or the request (wrong keys, or the IAM user lacks the "
    "permission for this call): check the keys and the policy in the Setup guide",
    "sandbox": "SES refused an address that is not verified: in its sandbox SES sends only "
    "to verified addresses (request production access in SES, Account dashboard), and the "
    "sender's domain must always be verified (SES, Identities)",
    "sender": "SES refused the sender: verify the sender's domain in SES (Identities) "
    "and use an address on it on Keys and connections",
    "config_set": "SES does not know the configuration set named on Keys and connections "
    "(SES, Configuration sets)",
    "paused": "SES has paused sending for this account (check the SES Account dashboard and "
    "any message from AWS)",
    "quota": "SES's sending quota for the last 24 hours is used up; SES sends again as the "
    "window moves on, or raise the quota in SES",
    "rejected": "SES refused the message (see the SES console for the reason)",
    "too_large": "the message is too large to send",
    "rate_limited": "SES asked the portal to slow down (too many requests); the worker tries "
    "again shortly",
    "server": "AWS answered with an error; the worker tries again shortly",
    "network": "AWS could not be reached (network or timeout); the worker tries again shortly",
    "protocol": "AWS answered in a way the portal did not expect",
    "bad_host": "the request was not for SES's or SQS's own host in the configured region",
}
TRANSIENT = frozenset({"rate_limited", "server", "network"})


class SesError(EmailApiError):
    """A request that did not work: a short code and the HTTP status (0 = none).
    Never carries a key, a body or an address."""

    FAILURE_WORDS = FAILURE_WORDS
    TRANSIENT = TRANSIENT
    NAME = "Amazon SES"


@dataclass(frozen=True)
class Config:
    configured: bool
    region: str = ""
    key_id: str = ""
    secret: str = ""
    config_set: str = ""
    queue_url: str = ""
    problem: str = ""
    code: str = ""

    @property
    def host(self) -> str:
        return f"email.{self.region}.amazonaws.com" if self.region else ""

    @property
    def sqs_host(self) -> str:
        return f"sqs.{self.region}.amazonaws.com" if self.region else ""

    def __repr__(self) -> str:  # never the keys
        return f"Config(configured={self.configured}, region={self.region!r})"


def selected() -> bool:
    """Whether SES is the chosen provider (EMAIL_PROVIDER=ses)."""
    from comms import email_api

    return email_api.chosen_name() == PROVIDER


def queue_problem(url: str, region: str) -> str:
    """ "" when ``url`` is an SQS queue URL in ``region``, else a short code."""
    parts = urllib.parse.urlsplit(url or "")
    if (
        parts.scheme != "https"
        or parts.port is not None
        or parts.username
        or parts.query
        or parts.hostname != f"sqs.{region}.amazonaws.com"
        or not QUEUE_PATH_RE.match(parts.path or "")
    ):
        return "bad_queue"
    return ""


@sensitive_variables("secret", "key_id")
def config() -> Config:
    from core import credentials

    region = (credentials.get("SES_REGION") or "").strip().lower()
    key_id = (credentials.get("SES_ACCESS_KEY_ID") or "").strip()
    secret = (credentials.get("SES_SECRET_ACCESS_KEY") or "").strip()
    config_set = (credentials.get("SES_CONFIGURATION_SET") or "").strip()
    queue_url = (credentials.get("SES_QUEUE_URL") or "").strip()

    def bad(code: str) -> Config:
        return Config(False, region if REGION_RE.match(region) else "", "", "", "", "",
                      FAILURE_WORDS[code], code)  # fmt: skip

    if not (region and key_id and secret and config_set and queue_url):
        return bad("not_configured")
    if not REGION_RE.match(region):
        return bad("bad_region")
    if not KEY_ID_RE.match(key_id):
        return bad("bad_key")
    if not SECRET_RE.match(secret):
        return bad("bad_secret")
    if not CONFIG_SET_RE.match(config_set):
        return bad("bad_config_set")
    if queue_problem(queue_url, region):
        return bad("bad_queue")
    return Config(True, region, key_id, secret, config_set, queue_url)


def default_from() -> str:
    from core import credentials

    return credentials.get("DEFAULT_FROM_EMAIL")


def provider_label() -> str:
    return "Amazon SES (HTTP API)"


# --- Transport ----------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect: a signed request must never reach another URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def _transport(method: str, url: str, data: bytes, headers: dict, timeout: float):
    """(status, response headers (lower-case names), body)."""
    request = http_request(url, data=data if method != "GET" else None, method=method,
                           headers=headers)  # fmt: skip
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:  # nosec B310 - https checked
            got = {k.lower(): v for k, v in response.headers.items()}
            return response.status, got, response.read(MAX_RESPONSE)
    except urllib.error.HTTPError as exc:
        body = b""
        with contextlib.suppress(Exception):
            body = exc.read(65536)
        got = {k.lower(): v for k, v in (exc.headers or {}).items()}
        return exc.code, got, body


# Replaced in tests with a fake AWS.
transport = _transport


def _allowed(url: str, cfg: Config) -> bool:
    parts = urllib.parse.urlsplit(url)
    return (
        parts.scheme == "https"
        and parts.port is None
        and not parts.username
        and bool(cfg.region)
        and parts.hostname in (cfg.host, cfg.sqs_host)
    )


def _error_type(headers: dict, answer) -> str:
    raw = headers.get("x-amzn-errortype", "") or headers.get("x-amzn-query-error", "")
    if not raw and isinstance(answer, dict):
        raw = str(answer.get("__type") or answer.get("code") or "")
    return raw.split(":", 1)[0].rsplit("#", 1)[-1].lower()


def _code_for(status: int, headers: dict, answer) -> str:
    kind = _error_type(headers, answer)
    message = (
        str(answer.get("message") or answer.get("Message") or "")
        if isinstance(answer, dict)
        else ""
    )
    text = message.lower()
    # AWS reports the used-up daily quota as throttling too; only its words differ.
    # https://docs.aws.amazon.com/ses/latest/dg/manage-sending-quotas-errors.html
    if "daily message quota" in text:
        return "quota"
    if status == 429 or "throttl" in kind or "toomanyrequests" in kind:
        return "rate_limited"
    if status >= 500:
        return "server"
    if "accountsuspended" in kind or "sendingpaused" in kind:
        return "paused"
    if "limitexceeded" in kind or "quota" in text:
        return "quota"
    if "mailfromdomainnotverified" in kind:
        return "sender"
    if kind == "notfoundexception" and "configuration set" in text:
        return "config_set"
    if "messagerejected" in kind or (status == 400 and "not verified" in text):
        if "not verified" in text:
            return "sandbox"
        if "too large" in text or "size" in text:
            return "too_large"
        return "rejected"
    if status in (401, 403) or kind in (
        "unrecognizedclientexception",
        "invalidsignatureexception",
        "accessdeniedexception",
        "accessdenied",
        "invalidclienttokenid",
        "signaturedoesnotmatch",
    ):
        return "auth"
    if status == 413:
        return "too_large"
    if "nonexistentqueue" in kind or "queuedoesnotexist" in kind:
        return "bad_queue"
    if status >= 400:
        return "rejected"
    if status < 200 or status >= 300:
        return "protocol"
    return ""


@sensitive_variables("cfg", "signed", "headers")
def call(method: str, url: str, *, service: str, payload=None, target: str = "",
         what: str) -> dict:  # fmt: skip
    """One signed request; the answer's JSON (``{}`` when empty). Raises
    SesError with a short code. Logs the status and code only."""
    cfg = config()
    if not cfg.configured:
        raise SesError(cfg.code or "not_configured")
    if not _allowed(url, cfg):
        raise SesError("bad_host")
    body = json.dumps(payload).encode() if payload is not None else b""
    headers = {"Accept": "application/json"}
    if target:
        headers["Content-Type"] = "application/x-amz-json-1.0"
        headers["X-Amz-Target"] = target
    elif payload is not None:
        headers["Content-Type"] = "application/json"
    signed = aws_sigv4.sign(method, url, headers, body, region=cfg.region, service=service,
                            key_id=cfg.key_id, secret=cfg.secret)  # fmt: skip
    timeout = float(getattr(settings, "SES_TIMEOUT", 15) or 15)
    try:
        status, got, raw = transport(method, url, body, signed, timeout)
    except (OSError, http.client.HTTPException) as exc:
        logger.warning(
            "ses.request_failed",
            extra={"what": what, "status": 0, "code": "network", "exc_type": type(exc).__name__},
        )
        raise SesError("network", unsent=never_sent(exc)) from exc
    answer: object = {}
    if raw and raw.strip():
        try:
            answer = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            answer = None
    code = _code_for(status, got or {}, answer)
    if not code and not isinstance(answer, dict):
        code = "protocol"
    if code:
        logger.warning("ses.request_failed", extra={"what": what, "status": status, "code": code})
        raise SesError(code, status)
    return answer


def _ses_url(cfg: Config, path: str) -> str:
    return f"https://{cfg.host}/v2/email/{path}"


def _sqs(target: str, payload: dict, *, what: str) -> dict:
    cfg = config()
    return call("POST", f"https://{cfg.sqs_host}/", service="sqs", payload=payload,
                target=f"AmazonSQS.{target}", what=what)  # fmt: skip


# --- Sending ------------------------------------------------------------------------------


def _single_line(value) -> str:
    return " ".join(str(value or "").split())


def _tag_value(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", value or "other")[:64] or "other"


# Links and opens are never tracked, whatever the AWS account is set to.
NO_TRACKING = {"Tracking": {"ClickTrackingEnabled": "DISABLED", "OpenTrackingEnabled": "DISABLED"}}
TRACKING_REFUSED_KEY = "ses_tracking_override_refused"
TRACKING_REFUSED_SECONDS = 24 * 3600


def tracking_refused() -> bool:
    """AWS refused to switch tracking off in the last day: the IAM user lacks
    the permission (the setup guide's policy names it)."""
    from django.core.cache import cache

    # The end is kept in the value: reading an expired row of the database cache deletes
    # it, which locks it for every other sender until this transaction ends (BUG-001).
    return (cache.get(TRACKING_REFUSED_KEY) or 0) > time.time()


def _note_tracking_refused(refused: bool) -> None:
    from django.core.cache import cache

    if refused:
        cache.set(TRACKING_REFUSED_KEY, time.time() + TRACKING_REFUSED_SECONDS, timeout=None)
    else:
        cache.delete(TRACKING_REFUSED_KEY)


def payload_for(message, cfg: Config) -> dict:
    """The SendEmail body for one Django EmailMessage: its own MIME, unchanged."""
    raw = message.message().as_bytes(linesep="\r\n")
    if len(raw) > MAX_RAW_BYTES:
        raise SesError("too_large")
    destination = {"ToAddresses": list(message.to)}
    if message.cc:
        destination["CcAddresses"] = list(message.cc)
    if message.bcc:
        destination["BccAddresses"] = list(message.bcc)
    body = {
        "Destination": destination,
        "Content": {"Raw": {"Data": base64.b64encode(raw).decode()}},
        "ConfigurationSetName": cfg.config_set,
        "EmailTags": [{"Name": "kind", "Value": _tag_value(getattr(message, "portal_kind", ""))}],
    }
    sender = _single_line(message.from_email or default_from())
    if sender:
        body["FromEmailAddress"] = sender
    return body


def message_id(value) -> str:
    text = str(value or "").strip().strip("<>")
    return text if MESSAGE_ID_RE.match(text) else ""


def send(message) -> str:
    """Send one message; returns SES's MessageId ("" if it gave none)."""
    cfg = config()
    if not cfg.configured:
        raise SesError(cfg.code or "not_configured")
    payload = payload_for(message, cfg)

    def post(body: dict) -> str:
        answer = call("POST", _ses_url(cfg, "outbound-emails"), service="ses",
                      payload=body, what="send")  # fmt: skip
        return message_id(answer.get("MessageId"))

    if tracking_refused():
        return post(payload)
    try:
        return post(payload | {"ConfigurationOverrides": NO_TRACKING})
    except SesError as exc:
        # AWS refuses before sending anything, so the second try is never a
        # second email. Any other refusal is the send's own.
        if exc.code != "auth":
            raise
    sent = post(payload)  # wrong keys fail here too, and are reported as before
    logger.warning("ses.tracking_override_refused")
    # After the caller's transaction, and never the send's own failure: Amazon has
    # the email already, so an error here would only have it sent again (SIR-5201).
    transaction.on_commit(lambda: _note_tracking_refused(True), robust=True)
    return sent


def account() -> dict:
    """SES's account state (GetAccount): {"production": bool, "sending": bool,
    "daily_quota": int | None, "sent_24h": int | None}. Sends nothing."""
    cfg = config()
    answer = call("GET", _ses_url(cfg, "account"), service="ses", what="account")
    quota = answer.get("SendQuota") if isinstance(answer.get("SendQuota"), dict) else {}

    def number(value):
        return int(value) if isinstance(value, int | float) and value >= 0 else None

    return {
        "production": bool(answer.get("ProductionAccessEnabled")),
        "sending": answer.get("SendingEnabled") is not False,
        "daily_quota": number(quota.get("Max24HourSend")),
        "sent_24h": number(quota.get("SentLast24Hours")),
    }


def queue_waiting() -> int | None:
    """GetQueueAttributes: how many reports wait in the queue. Reads nothing."""
    cfg = config()
    answer = _sqs("GetQueueAttributes", {"QueueUrl": cfg.queue_url,
                  "AttributeNames": ["ApproximateNumberOfMessages"]}, what="queue")  # fmt: skip
    attrs = answer.get("Attributes") if isinstance(answer.get("Attributes"), dict) else {}
    value = str(attrs.get("ApproximateNumberOfMessages", ""))
    return int(value) if value.isdigit() else None


def check_key() -> dict:
    """The harmless calls that prove the keys work: GetAccount and the queue's
    attributes (no email is sent, no report is read or deleted)."""
    state = account()
    state["waiting"] = queue_waiting()
    return state


def ask_tracking_again() -> None:
    """A person tested the keys: the policy may have been changed, so the next email asks
    Amazon again. The hourly check never does, or the note that the permission is missing
    would go away by itself (#515)."""
    _note_tracking_refused(False)


class SesBackend(BaseEmailBackend):
    """Django email backend over SES's v2 API (EMAIL_PROVIDER=ses).
    core.email.RedirectingBackend wraps it (tags, POC redirect, failure
    notes). After a send, each message carries ``provider_message_id``."""

    def send_messages(self, email_messages):
        sent = 0
        for message in email_messages or []:
            if not message.recipients():
                continue
            try:
                message.provider_message_id = send(message)
            except SesError as exc:
                if self.fail_silently:
                    # Kept for the send record (core.email, D-SENDS).
                    message.send_refused = exc.code or "refused"
                    continue
                raise
            message.provider = PROVIDER
            sent += 1
        return sent


# --- The report queue (SES events through SNS to SQS) -----------------------------------


@dataclass(frozen=True)
class QueueMessage:
    receipt: str
    body: str

    def __repr__(self) -> str:  # never the body (it names addresses)
        return "QueueMessage(...)"


def receive() -> list[QueueMessage]:
    """Up to ten waiting reports; each comes back after VISIBILITY_SECONDS
    unless deleted."""
    cfg = config()
    answer = _sqs("ReceiveMessage", {"QueueUrl": cfg.queue_url, "MaxNumberOfMessages": RECEIVE_MAX,
                  "VisibilityTimeout": VISIBILITY_SECONDS, "WaitTimeSeconds": 0},
                  what="receive")  # fmt: skip
    out = []
    for raw in answer.get("Messages") or []:
        if not isinstance(raw, dict):
            continue
        receipt, body = raw.get("ReceiptHandle"), raw.get("Body")
        if isinstance(receipt, str) and receipt and isinstance(body, str):
            out.append(QueueMessage(receipt[:4000], body[:256_000]))
    return out


def delete(item: QueueMessage) -> None:
    cfg = config()
    _sqs("DeleteMessage", {"QueueUrl": cfg.queue_url, "ReceiptHandle": item.receipt},
         what="delete")  # fmt: skip


_STATUS_RE = re.compile(r"(?<![0-9.])([245])\.(\d{1,3})\.(\d{1,3})(?![0-9.])")


def _when(value, fallback) -> datetime.datetime:
    if isinstance(value, str):
        try:
            parsed = parse_datetime(value.strip())
        except ValueError:  # impossible date or time (0.88.0 review, B9)
            parsed = None
        if parsed is not None:
            return parsed if timezone.is_aware(parsed) else parsed.replace(tzinfo=datetime.UTC)
    return fallback


def _address(value) -> str:
    return str(value or "").strip().rpartition("<")[2].strip(" <>").lower()[:254]


def _report_data(body: str):
    try:
        data = json.loads(body)
        if isinstance(data, dict) and data.get("Type") == "Notification" and "Message" in data:
            data = json.loads(data["Message"])
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def report_sent_at(body: str) -> datetime.datetime | None:
    """When SES accepted the message a report is about (``mail.timestamp``),
    or None when the report does not say."""
    data = _report_data(body)
    mail = data.get("mail") if data else None
    if not isinstance(mail, dict) or not isinstance(mail.get("timestamp"), str):
        return None
    try:
        parsed = parse_datetime(mail["timestamp"].strip())
    except ValueError:  # well formed but impossible (Feb 30, hour 25): 0.88.0 review, B9
        return None
    if parsed is None:
        return None
    return parsed if timezone.is_aware(parsed) else parsed.replace(tzinfo=datetime.UTC)


def parse_report(body: str, *, now=None) -> list[Event] | None:
    """One queue message -> its events ([] for kinds the portal ignores), or
    None when it is not an SES event at all (malformed). Accepts the SNS
    envelope and raw message delivery, and both ``eventType`` (configuration
    set events) and ``notificationType`` (identity notifications)."""
    now = now or timezone.now()
    data = _report_data(body)
    if not isinstance(data, dict) or not isinstance(data.get("mail"), dict):
        return None
    kind = str(data.get("eventType") or data.get("notificationType") or "")
    email_id = message_id(data["mail"].get("messageId"))
    if not email_id:
        return None
    out: list[Event] = []
    if kind == "Delivery":
        part = data.get("delivery") if isinstance(data.get("delivery"), dict) else {}
        at = _when(part.get("timestamp"), now)
        for rcpt in part.get("recipients") or []:
            out.append(Event(email_id, DELIVERED, _address(rcpt), at, ""))
    elif kind == "Bounce":
        part = data.get("bounce") if isinstance(data.get("bounce"), dict) else {}
        permanent = str(part.get("bounceType") or "") == "Permanent"
        at = _when(part.get("timestamp"), now)
        for rcpt in part.get("bouncedRecipients") or []:
            if not isinstance(rcpt, dict):
                continue
            found = _STATUS_RE.search(str(rcpt.get("status") or rcpt.get("diagnosticCode") or ""))
            status = ".".join(found.groups()) if found else ("5.0.0" if permanent else "4.0.0")
            out.append(Event(email_id, HARD if permanent else SOFT,
                             _address(rcpt.get("emailAddress")), at, status[:12]))  # fmt: skip
    elif kind == "Complaint":
        part = data.get("complaint") if isinstance(data.get("complaint"), dict) else {}
        if str(part.get("complaintFeedbackType") or "").lower() == "not-spam":
            return []  # the recipient's provider says it is not spam (review nit, 0.87.0)
        at = _when(part.get("timestamp"), now)
        for rcpt in part.get("complainedRecipients") or []:
            if isinstance(rcpt, dict):
                out.append(Event(email_id, SPAM, _address(rcpt.get("emailAddress")), at, ""))
    elif kind == "Reject":
        # SES refused the whole message (a virus, for one): nobody's address is
        # at fault, so it is recorded for the message only, never as a bounce.
        out.append(Event(email_id, REJECTED, "", _when(data["mail"].get("timestamp"), now), ""))
    return [e for e in out if e.recipient or e.kind == REJECTED]
