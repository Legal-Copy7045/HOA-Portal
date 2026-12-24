"""Reading the outside services' own bills (D-SERVICE-COSTS, owner 2026-12-22).

The worker asks each provider that can say what it charges, once a week
(``core.tasks.read_service_bills``) or on Read the bills now, and keeps one figure per service
and month (``core.ServiceBill``). Checked in each provider's documentation on 2026-12-22:

* **Twilio**: Usage Records by month, with the Account SID and token the portal already holds.
  Free.
* **Amazon**: Cost Explorer ``GetCostAndUsage`` with the SES user's key, which needs the one
  extra permission ``ce:GetCostAndUsage`` (read only; Amazon has no narrower one, so it sees the
  whole account's bill). Amazon charges $0.01 a request, so a good read is never repeated within
  a day, however often the button is pressed.
* **Cloudflare**: billable usage, with a token of its own that holds only Billing: Read (Keys
  and connections, the worker's only). Free. It covers use above the free allowance, by
  Cloudflare's billing dates, not fixed plan prices.

Every host is fixed, redirects are refused, answers are capped and only amounts, service names
and dates are kept. A failure keeps a short code, never a provider's reply. Nothing here touches
the books.
"""

from __future__ import annotations

import base64
import datetime
import http.client
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.outbound import http_request
from core.service_costs import add_months, first_of

logger = logging.getLogger(__name__)

TWILIO = "https://api.twilio.com"
AWS = "https://ce.us-east-1.amazonaws.com/"
AWS_TARGET = "AWSInsightsIndexService.GetCostAndUsage"
CLOUDFLARE = "https://api.cloudflare.com/client/v4"
TIMEOUT = 20
MAX_BYTES = 4 * 1024 * 1024
MAX_PAGES = 3
MAX_LINES = 12
MAX_MICROS = 10**13  # $10 million: anything above is not a bill of ours
MONTHS_BACK = 6
AMAZON_AGAIN = datetime.timedelta(hours=24)
AMAZON_RETRY = datetime.timedelta(minutes=10)
# Usage can still arrive for a couple of days after a month ends.
SETTLE = datetime.timedelta(days=3)

NAMES = {"amazon": "Amazon", "twilio": "Twilio", "cloudflare": "Cloudflare"}
# The Keys and connections entries each reader uses.
NEEDS = {
    "amazon": ("ses",),
    "twilio": ("sms", "twilio_verify"),
    "cloudflare": ("cloudflare_billing",),
}
SID_RE = re.compile(r"^AC[0-9a-fA-F]{32}$")
ACCOUNT_RE = re.compile(r"^[0-9a-f]{32}$")
# Twilio's top categories; the rest of the total is shown as Other.
TWILIO_PARTS = (
    ("sms", "Text messages"),
    ("phonenumbers", "Phone numbers"),
    ("lookups", "Number checks"),
    ("calls", "Calls"),
)

FAILURES = {
    "network": "{name} didn't answer. The portal tries again next week, or press Read the bills "
    "now.",
    "busy": "{name} asked the portal to slow down. Try again in an hour.",
    "protocol": "{name} answered in a way the portal doesn't understand, so no figure was saved.",
    "currency": "{name} bills in another currency, so no figure was saved.",
    "refused": "{name} refused the saved key. Check it on Keys and connections.",
}
OWN_WORDS = {
    ("amazon", "refused"): "Amazon refused to show the bill. In the AWS console, open IAM, the "
    "portal's email user, and add the permission ce:GetCostAndUsage. Until then the page shows "
    "an estimate.",
    ("amazon", "not_enabled"): "Amazon hasn't switched on Cost Explorer for this account. Open "
    "Cost Explorer once in the AWS billing console; the figures appear about a day later. Until "
    "then the page shows an estimate.",
    ("cloudflare", "refused"): "Cloudflare refused the billing token. It needs the account "
    "permission Billing: Read. Save a new one on Keys and connections.",
    ("twilio", "refused"): "Twilio refused the saved keys. Its test credentials can't read a "
    "bill; otherwise check the keys on Keys and connections.",
}


class BillError(Exception):
    """A bill that could not be read: a short code only."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def words(service: str, code: str) -> str:
    text = OWN_WORDS.get((service, code)) or FAILURES.get(code) or FAILURES["protocol"]
    return text.format(name=NAMES[service])


# --- Transport -------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a key never follows a redirect to another host


@sensitive_variables("headers", "request")
def _transport(method: str, url: str, body: bytes, headers: dict) -> tuple[int, bytes]:
    request = http_request(url, data=body or None, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=TIMEOUT) as response:  # nosec B310 - fixed https hosts
            return response.status, response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read(65536)
        except (OSError, http.client.HTTPException):
            return exc.code, b""


# Replaced in tests with fake providers.
transport = _transport


@sensitive_variables("headers")
def _ask(method: str, url: str, headers: dict, body: bytes = b"") -> dict:
    try:
        status, raw = transport(method, url, body, headers)
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        # ``from None``: the request (and its header) stays out of tracebacks.
        raise BillError("network") from None
    if len(raw) > MAX_BYTES:
        raise BillError("protocol")
    try:
        answer = json.loads(raw) if raw else {}
    except (ValueError, RecursionError):
        answer = None
    if status == 429:
        raise BillError("busy")
    if status >= 500:
        raise BillError("network")
    if not 200 <= status < 300:
        raise BillError(_refusal(status, answer))
    if not isinstance(answer, dict):
        raise BillError("protocol")
    return answer


KEY_REFUSED = ("accessdenied", "unrecognizedclient", "invalidsignature", "invalidclienttoken")


def _refusal(status: int, answer) -> str:
    said = answer if isinstance(answer, dict) else {}
    kind = str(said.get("__type") or "").lower()
    text = str(said.get("message") or said.get("Message") or "").lower()
    if "throttl" in kind or "limitexceeded" in kind:
        return "busy"
    if "dataunavailable" in kind or "not enabled" in text:
        return "not_enabled"
    if status in (401, 403) or any(k in kind for k in KEY_REFUSED):
        return "refused"
    return "protocol"  # the request or the address, not the key


def _micros(value) -> int:
    """A provider's dollar amount in millionths, exactly."""
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise BillError("protocol") from None
    if not amount.is_finite():
        raise BillError("protocol")
    if abs(amount) > MAX_MICROS / 10**6:
        raise BillError("protocol")
    return int((amount * 10**6).to_integral_value())


def _day(value) -> datetime.date:
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        raise BillError("protocol") from None


def _dollars_only(currency) -> None:
    if str(currency or "USD").upper() != "USD":
        raise BillError("currency")


def _rows(value) -> list[dict]:
    if not isinstance(value, list) or not all(isinstance(r, dict) for r in value):
        raise BillError("protocol")
    return value


def _top(parts: dict[str, int]) -> list[list]:
    """The largest parts, the rest added up as Other."""
    ordered = sorted(((n, m) for n, m in parts.items() if m), key=lambda p: -abs(p[1]))
    shown = [[n[:80], m] for n, m in ordered[:MAX_LINES]]
    rest = sum(m for _n, m in ordered[MAX_LINES:])
    return [*shown, ["Other", rest]] if rest else shown


# --- Each provider: {first of the month: (micros, lines, final)} -------------------------
# Cloudflare adds its billing period: (micros, lines, final, first day, last day).


@sensitive_variables("token", "headers")
def _twilio_account(sid: str, token: str, now) -> dict:
    if not SID_RE.match(sid):
        raise BillError("refused")
    basic = base64.b64encode(f"{sid}:{token}".encode()).decode()
    headers = {"Authorization": f"Basic {basic}", "Accept": "application/json"}
    start = add_months(first_of(now.date()), 1 - MONTHS_BACK)

    def read(category: str) -> dict:
        query = urllib.parse.urlencode(
            {
                "Category": category,
                "StartDate": start.isoformat(),
                "PageSize": 50,
                "IncludeSubaccounts": "false",
            }
        )
        answer = _ask(
            "GET",
            f"{TWILIO}/2010-04-01/Accounts/{sid}/Usage/Records/Monthly.json?{query}",
            headers,
        )
        out: dict[datetime.date, int] = {}
        for record in _rows(answer.get("usage_records")):
            if str(record.get("category") or "") != category:
                raise BillError("protocol")
            _dollars_only(record.get("price_unit"))
            month = first_of(_day(record.get("start_date")))
            out[month] = out.get(month, 0) + _micros(record.get("price") or 0)
        return out

    total = read("totalprice")
    parts = {label: read(category) for category, label in TWILIO_PARTS}
    result = {}
    for month, micros in total.items():
        known = {label: found.get(month, 0) for label, found in parts.items()}
        rest = micros - sum(known.values())
        # Twilio's categories may overlap; when they do, only the total is sure.
        lines = [[n, m] for n, m in known.items() if m] if rest >= 0 else []
        if lines and rest:
            lines.append(["Other", rest])
        result[month] = (micros, lines, _over(add_months(month, 1), now))
    return result


@sensitive_variables("accounts", "token")
def read_twilio(now) -> dict:
    """Both Twilio entries' accounts, one account counted once (and a main
    account without its subaccounts, which Twilio would add by itself)."""
    from core import credentials

    accounts: dict[str, str] = {}
    for sid_name, token_name in (
        ("SMS_ACCOUNT_SID", "SMS_AUTH_TOKEN"),
        ("TWILIO_VERIFY_ACCOUNT_SID", "TWILIO_VERIFY_AUTH_TOKEN"),
    ):
        sid = str(credentials.get(sid_name) or "").strip()
        token = str(credentials.get(token_name) or "").strip()
        if sid and token:
            accounts.setdefault(sid, token)
    merged: dict = {}
    for sid, token in accounts.items():
        for month, (micros, lines, final) in _twilio_account(sid, token, now).items():
            had = merged.get(month, (0, [], True))
            parts: dict[str, int] = {}
            for name, value in [*had[1], *lines]:
                parts[name] = parts.get(name, 0) + value
            merged[month] = (had[0] + micros, _top(parts), had[2] and final)
    return merged


@sensitive_variables("cfg", "signed")
def read_amazon(now) -> dict:
    from comms import aws_sigv4, ses

    cfg = ses.config()
    if not cfg.configured:
        raise BillError("refused")
    today = now.date()
    start = add_months(first_of(today), 1 - MONTHS_BACK)
    # The end day is not included; the first of a month reads up to the month before.
    payload = {
        "TimePeriod": {"Start": start.isoformat(), "End": today.isoformat()},
        "Granularity": "MONTHLY",
        "Metrics": ["UnblendedCost"],
        "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}],
    }
    totals: dict[datetime.date, dict[str, int]] = {}
    final: dict[datetime.date, bool] = {}
    for _page in range(MAX_PAGES):
        body = json.dumps(payload).encode()
        signed = aws_sigv4.sign(
            "POST",
            AWS,
            {"Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": AWS_TARGET},
            body,
            region="us-east-1",
            service="ce",
            key_id=cfg.key_id,
            secret=cfg.secret,
        )
        answer = _ask("POST", AWS, signed, body)
        for period in _rows(answer.get("ResultsByTime")):
            month = first_of(_day((period.get("TimePeriod") or {}).get("Start")))
            parts = totals.setdefault(month, {})
            over = _over(add_months(month, 1), now)
            final[month] = final.get(month, True) and over and period.get("Estimated") is False
            for group in _rows(period.get("Groups") or []):
                cost = (group.get("Metrics") or {}).get("UnblendedCost") or {}
                _dollars_only(cost.get("Unit"))
                name = str((group.get("Keys") or ["Other"])[0])
                parts[name] = parts.get(name, 0) + _micros(cost.get("Amount") or 0)
        if not answer.get("NextPageToken"):
            return {m: (sum(p.values()), _top(p), final[m]) for m, p in totals.items()}
        payload["NextPageToken"] = str(answer["NextPageToken"])
    raise BillError("protocol")  # more pages than a bill of ours can have


@sensitive_variables("token", "headers")
def read_cloudflare(now) -> dict:
    """The billing period under way and the one before it. A period counts as
    the month it starts in; no lines at all means nothing to pay."""
    from core import credentials

    account = str(credentials.get("CLOUDFLARE_BILLING_ACCOUNT_ID") or "").strip().lower()
    token = str(credentials.get("CLOUDFLARE_BILLING_TOKEN") or "").strip()
    if not ACCOUNT_RE.match(account) or not token:
        raise BillError("refused")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    base = f"{CLOUDFLARE}/accounts/{account}/billable-usage"
    today, day = now.date(), datetime.timedelta(days=1)
    ends: dict[datetime.date, datetime.date] = {}  # the day after a period, where it is said

    def read(first: datetime.date | None = None, last: datetime.date | None = None) -> dict:
        query = f"?{urllib.parse.urlencode({'from': first, 'to': last})}" if first else ""
        answer = _ask("GET", base + query, headers)
        if answer.get("success") is not True:
            raise BillError("protocol")
        periods: dict[datetime.date, dict[str, int]] = {}
        # No lines may come as null; any other change is an error, never a zero.
        lines = answer.get("result", False)
        for line in _rows([] if lines is None else lines):
            _dollars_only(line.get("BillingCurrency"))
            # Never the day of the charge instead: that is a piece of a period.
            began = _day(line.get("BillingPeriodStart"))
            if line.get("BillingPeriodEnd"):
                ends[began] = _day(line["BillingPeriodEnd"])
                if not began < ends[began] <= began + 32 * day:
                    raise BillError("protocol")
            cost = line.get("BilledCost")
            cost = line.get("ContractedCost") if cost is None else cost
            parts = periods.setdefault(began, {})
            name = str(line.get("ServiceName") or "Other")
            parts[name] = parts.get(name, 0) + _micros(cost or 0)
        return periods

    current = read()
    found: dict[datetime.date, dict[str, int]] = {}
    if current:
        began = max(current)
        found[began] = current[began]
        # The period before. An answer can also hold the last days of an older
        # one (billing days 29 to 31), which is not a whole period: left out.
        since = _back_a_month(began)
        earlier = read(since, began - day)
        before = [s for s in earlier if since <= s < began]
        if before:
            found[max(before)] = earlier[max(before)]
            ends[max(before)] = began
    else:
        # Nothing to pay yet in this period: the last month's lines say when
        # the period before began, which is then read whole.
        # Its last charge can be up to two months old; 31 days are asked for at a time.
        recent = read(today - 30 * day, today) or read(today - 61 * day, today - 31 * day)
        if recent:
            began = max(recent)
            ended = ends.get(began) or _latest_end(began)
            found[began] = read(began, min(ended - day, today)).get(began, {})
            while ended <= today:
                found[ended] = {}
                ended = _latest_end(ended)
        else:
            found[first_of(today)] = {}
    return {
        first_of(start): (
            sum(parts.values()),
            _top(parts),
            _over(ends.get(start) or _latest_end(start), now),
            start,
            (ends.get(start) or _latest_end(start)) - day,
        )
        for start, parts in sorted(found.items())
    }


def _on_a_month(day: datetime.date) -> datetime.date:
    """The same day next month (the month's last day when it has no such day)."""
    after = add_months(first_of(day), 1)
    last = add_months(after, 1) - datetime.timedelta(days=1)
    return after.replace(day=min(day.day, last.day))


def _latest_end(began: datetime.date) -> datetime.date:
    """The day after the last day a period can have. One that starts on the
    last day of a short month may bill on the 29th, 30th or 31st."""
    if (began + datetime.timedelta(days=1)).day == 1:
        after = add_months(first_of(began), 1)
        return add_months(after, 1) - datetime.timedelta(days=1)
    return _on_a_month(began)


def _back_a_month(day: datetime.date) -> datetime.date:
    before = add_months(first_of(day), -1)
    last = add_months(before, 1) - datetime.timedelta(days=1)
    return before.replace(day=min(day.day, last.day))


def _over(end: datetime.date, now) -> bool:
    """Whether a period that ended just before ``end`` can no longer grow."""
    return now.date() >= end + SETTLE


READERS = {"amazon": read_amazon, "twilio": read_twilio, "cloudflare": read_cloudflare}


# --- The weekly read ---------------------------------------------------------------------


def _wanted(service: str) -> bool:
    from core.service_costs import _connected

    connected = _connected()
    return any(connected(key) for key in NEEDS[service])


def wait_until(service: str, now) -> datetime.datetime | None:
    """When ``service`` may next be asked, or None for now. Amazon charges for
    every request, so it is not asked again at once."""
    from core.models import ServiceBillRead

    if service != "amazon":
        return None
    read = ServiceBillRead.objects.filter(service=service).first()
    if read is None:
        return None
    worked = read.ok_at and not read.code
    until = read.ok_at + AMAZON_AGAIN if worked else read.attempted_at + AMAZON_RETRY
    return until if until > now else None


def wanted() -> list[str]:
    """The services with a bill to read and their keys saved."""
    return [service for service in READERS if _wanted(service)]


def _store(service: str, found: dict, now) -> None:
    from core.models import ServiceBill, ServiceBillRead

    with transaction.atomic():
        for month, (micros, lines, final, *period) in found.items():
            starts_on, ends_on = period or (None, None)
            ServiceBill.objects.update_or_create(
                service=service,
                month=month,
                defaults={
                    "amount_micros": micros,
                    "lines": lines,
                    "final": final,
                    "starts_on": starts_on,
                    "ends_on": ends_on,
                    "read_at": now,
                },
            )
        ServiceBillRead.objects.update_or_create(
            service=service, defaults={"attempted_at": now, "ok_at": now, "code": ""}
        )


def read_all(now=None) -> dict[str, str]:
    """Read every connected bill. {service: "ok" | "skipped" | a failure code};
    one provider's failure never stops the others or removes a kept figure."""
    from core.models import ServiceBillRead

    now = now or timezone.now()
    out: dict[str, str] = {}
    for service, reader in READERS.items():
        if not _wanted(service):
            continue
        if wait_until(service, now):
            out[service] = "skipped"
            continue
        try:
            _store(service, reader(now.astimezone(datetime.UTC)), now)
            out[service] = "ok"
            continue
        except BillError as exc:
            code = exc.code
        except Exception as exc:  # an answer of a shape nobody expected
            logger.warning(
                "service_bills.error",
                extra={"service": service, "exc_type": type(exc).__name__},
            )
            code = "protocol"
        logger.warning("service_bills.failed", extra={"service": service, "code": code})
        ServiceBillRead.objects.update_or_create(
            service=service, defaults={"attempted_at": now, "code": code}
        )
        out[service] = code
    return out
