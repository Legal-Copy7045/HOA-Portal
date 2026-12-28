"""Everything outside the portal, faked (no network, ever: ``netguard.py``
refuses and records any outside lookup or connection while the fakes are in).

* Stripe: ``payments/tests/fake_stripe.py`` (the suite's own fake), with the
  balance lines dated when they happen and weekly payouts to the fake bank.
* The bank (SimpleFIN Bridge, D123): ``FakeBank`` is the association's bank.
  It holds an operating and a reserve account, posts lines for what really
  moves money (deposits the manager takes to the bank, Stripe payouts, vendor
  checks the payee cashes, transfers, fees and interest) a day after they
  happen, and answers the portal's SimpleFIN requests at the HTTP level
  (``ledger.bankfeeds.simplefin.transport``): GET /accounts with its date
  window, account filter and balances-only, amounts as decimal strings and
  the balance at the end of yesterday.
* Email: ``FakeSmtp2go`` answers SMTP2Go's send and activity API
  (``FakeSes`` Amazon SES's and its SQS report queue, with SIM_EMAIL_PROVIDER=ses); every
  accepted message is delivered except to the addresses the scenario marked
  as bouncing (hard bounce), so the portal's delivery reports, bounce records
  and paper-copy items run as in production.
* USPS: off (settings.py leaves the user name blank). Its transport is
  replaced by one that answers 503 and counts the call, so tracking turned on
  by mistake fails visibly instead of reaching USPS (review EXP-006, 0.47.0).
* Malware scanner (ClamAV): every scan answers "clean" and the health
  check's version query answers a current fictional version (review EXP-001).
* AI (signed ARC forms): a reader that returns the expected signer.
"""

from __future__ import annotations

import datetime
import hashlib
import itertools
import json
import time
from dataclasses import dataclass, field

from django.utils import timezone

from payments.tests.fake_stripe import FakeStripe


class SimStripe(FakeStripe):
    """The suite's fake, with balance lines dated now (the fake back-dates them
    three days for its own tests) and the payout of everything not paid out."""

    def __init__(self):
        super().__init__()
        self.paid_out: set[str] = set()

    def _fix_dates(self):
        now = int(time.time())
        for b in self.balance:
            if b["id"] not in self.paid_out and b.get("_dated") is None:
                b["created"] = now
                b["_dated"] = True

    def __call__(self, method, url, data, headers):
        out = super().__call__(method, url, data, headers)
        self._fix_dates()
        return out

    def pay(self, *args, **kwargs):
        out = super().pay(*args, **kwargs)
        self._fix_dates()
        return out

    def settle_ach(self, *args, **kwargs):
        out = super().settle_ach(*args, **kwargs)
        self._fix_dates()
        return out

    def payout_pending(self):
        """Pay out every balance line not yet paid out; returns (payout id, net)."""
        items = [b for b in self.balance if b["id"] not in self.paid_out]
        if not items:
            return None, 0
        clean = [{k: v for k, v in b.items() if not k.startswith("_")} for b in items]
        po_id = self.payout(clean)
        for b in items:
            self.paid_out.add(b["id"])
        return po_id, sum(b["net"] for b in items)


# --- The bank --------------------------------------------------------------------------------


@dataclass
class BankLine:
    bank_id: str
    posted_on: datetime.date
    amount_cents: int
    description: str
    kind: str = ""


@dataclass
class BankAccount:
    external_id: str
    name: str
    last_four: str
    opening_cents: int
    lines: list[BankLine] = field(default_factory=list)

    def balance_through(self, day: datetime.date) -> int:
        return self.opening_cents + sum(x.amount_cents for x in self.lines if x.posted_on <= day)


class FakeBank:
    """The association's bank, as SimpleFIN Bridge would show it."""

    INSTITUTION = "Example Community Bank (fictional)"

    def __init__(self, opening_operating: int, opening_reserve: int):
        self.accounts = {
            "acc_sim_operating": BankAccount(
                "acc_sim_operating", "Operating checking (sim)", "0101", opening_operating
            ),
            "acc_sim_reserve": BankAccount(
                "acc_sim_reserve", "Reserve savings (sim)", "0202", opening_reserve
            ),
        }
        self._ids = itertools.count(1)
        self.calls = 0

    @property
    def operating(self) -> BankAccount:
        return self.accounts["acc_sim_operating"]

    @property
    def reserve(self) -> BankAccount:
        return self.accounts["acc_sim_reserve"]

    def post(self, account: BankAccount, on: datetime.date, cents: int, text: str, kind=""):
        line = BankLine(f"sim-{next(self._ids):06d}", on, cents, text, kind)
        account.lines.append(line)
        return line

    # SimpleFIN Bridge, as the portal's transport sees it.
    def __call__(self, method, url, headers, data):
        import urllib.parse

        self.calls += 1
        parts = urllib.parse.urlsplit(url)
        if method != "GET" or not parts.path.endswith("/accounts"):
            return 404, b""
        query = urllib.parse.parse_qs(parts.query)
        wanted = set(query.get("account", [])) or set(self.accounts)
        yesterday = timezone.localdate() - datetime.timedelta(days=1)
        start = _sim_day(query.get("start-date", ["0"])[0], datetime.date(1900, 1, 1))
        end = _sim_day(query.get("end-date", ["0"])[0], datetime.date(2100, 1, 1))
        rows = []
        for a in self.accounts.values():
            if a.external_id not in wanted:
                continue
            row = {
                "id": a.external_id,
                "name": f"{a.name} {a.last_four}",
                "currency": "USD",
                "balance": _sim_amount(a.balance_through(yesterday)),
                "balance-date": _sim_epoch(yesterday, 23),
                "org": {"name": self.INSTITUTION, "domain": "example.org"},
            }
            if "balances-only" not in query:
                row["transactions"] = [
                    {
                        "id": x.bank_id,
                        "posted": _sim_epoch(x.posted_on, 12),
                        "amount": _sim_amount(x.amount_cents),
                        "description": x.description,
                        "payee": "",
                        "memo": "",
                    }
                    for x in a.lines
                    if start <= x.posted_on < end and x.posted_on <= yesterday
                ]
            rows.append(row)
        return 200, json.dumps({"errors": [], "accounts": rows}).encode()


def _sim_amount(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def _sim_epoch(day: datetime.date, hour: int) -> int:
    moment = timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour)))
    return int(moment.timestamp())


def _sim_day(epoch: str, default: datetime.date) -> datetime.date:
    try:
        seconds = int(epoch)
    except ValueError:
        return default
    if seconds <= 0:
        return default
    moment = datetime.datetime.fromtimestamp(seconds, tz=datetime.UTC)
    return timezone.localtime(moment).date()


# --- Email (SMTP2Go) -------------------------------------------------------------------------


class FakeSmtp2go:
    """SMTP2Go's v3 API: send, activity search, stats. Delivered unless bouncing."""

    def __init__(self):
        self.sent: list[dict] = []
        self.events: list[dict] = []
        self.bouncing: set[str] = set()
        self._ids = itertools.count(1)
        self.searches = 0

    def __call__(self, url, data, headers, timeout):
        body = json.loads(data)
        path = url.split("/v3/", 1)[1]
        if path == "email/send":
            email_id = f"sim{next(self._ids):07d}-zz"
            at = timezone.now()
            self.sent.append(
                {
                    "email_id": email_id,
                    "to": list(body.get("to", [])),
                    "subject": body.get("subject", ""),
                    "at": at,
                }
            )
            for rcpt in body.get("to", []):
                address = rcpt.rpartition("<")[2].rstrip(">").strip().lower()
                bounced = address in self.bouncing
                self.events.append(
                    {
                        "email_id": email_id,
                        "event": "hard_bounce" if bounced else "delivered",
                        "recipient": address,
                        "date": (at + datetime.timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "_at": at + datetime.timedelta(minutes=2),
                    }
                )
            return 200, json.dumps(
                {"data": {"succeeded": len(body["to"]), "failed": 0, "email_id": email_id}}
            ).encode()
        if path == "activity/search":
            self.searches += 1
            start = datetime.datetime.fromisoformat(body["start_date"].replace("Z", "+00:00"))
            end = datetime.datetime.fromisoformat(body["end_date"].replace("Z", "+00:00"))
            rows = [
                {k: v for k, v in e.items() if not k.startswith("_")}
                for e in self.events
                if start <= e["_at"] <= end
            ]
            limit = int(body.get("limit") or 500)
            offset = int(body.get("continue_token") or 0)
            page = rows[offset : offset + limit]
            token = str(offset + limit) if offset + limit < len(rows) else ""
            return 200, json.dumps({"data": {"events": page, "continue_token": token}}).encode()
        if path == "stats/email_summary":
            return 200, json.dumps({"data": {"cycle_used": len(self.sent)}}).encode()
        return 404, b"{}"

    def prune(self, before: datetime.datetime) -> None:
        """Forget activity older than the portal ever reads back (6 hours)."""
        self.events = [e for e in self.events if e["_at"] >= before]


class FakeSes:
    """Amazon SES v2 and its SQS report queue (0.87.0): send (raw), account,
    queue receive/delete/attributes. Delivered unless bouncing; the
    simulation uses it with SIM_EMAIL_PROVIDER=ses."""

    def __init__(self):
        self.sent: list[dict] = []
        self.queue: list[dict] = []  # {"receipt", "body", "_at"}
        self.bouncing: set[str] = set()
        self._ids = itertools.count(1)
        self.receives = 0

    def __call__(self, method, url, data, headers, timeout):
        if not url.startswith("https://") or ".amazonaws.com/" not in url:
            return 404, {}, b"{}"
        target = headers.get("X-Amz-Target", "")
        if target:
            body = json.loads(data)
            if target == "AmazonSQS.ReceiveMessage":
                self.receives += 1
                now = timezone.now()
                ready = [m for m in self.queue if m["_at"] <= now][: body["MaxNumberOfMessages"]]
                msgs = [{"ReceiptHandle": m["receipt"], "Body": m["body"]} for m in ready]
                return 200, {}, json.dumps({"Messages": msgs}).encode()
            if target == "AmazonSQS.DeleteMessage":
                self.queue = [m for m in self.queue if m["receipt"] != body["ReceiptHandle"]]
                return 200, {}, b"{}"
            if target == "AmazonSQS.GetQueueAttributes":
                attrs = {"ApproximateNumberOfMessages": str(len(self.queue))}
                return 200, {}, json.dumps({"Attributes": attrs}).encode()
            return 400, {"x-amzn-errortype": "InvalidAction"}, b"{}"
        if url.endswith("/v2/email/account") and method == "GET":
            quota = {"Max24HourSend": 50000.0, "MaxSendRate": 14.0, "SentLast24Hours": 0.0}
            answer = {"ProductionAccessEnabled": True, "SendingEnabled": True, "SendQuota": quota}
            return 200, {}, json.dumps(answer).encode()
        if url.endswith("/v2/email/outbound-emails") and method == "POST":
            body = json.loads(data)
            message_id = f"0100sim{next(self._ids):010d}-sim-000000"
            dest = body.get("Destination", {})
            recipients = [
                a.rpartition("<")[2].strip(" >").lower()
                for k in ("ToAddresses", "CcAddresses", "BccAddresses")
                for a in dest.get(k, [])
            ]
            at = timezone.now()
            self.sent.append({"message_id": message_id, "to": recipients, "at": at})
            for address in recipients:
                bounced = address in self.bouncing
                event = {"eventType": "Bounce" if bounced else "Delivery",
                         "mail": {"messageId": message_id, "timestamp": at.isoformat()}}  # fmt: skip
                when = (at + datetime.timedelta(minutes=2)).isoformat()
                if bounced:
                    event["bounce"] = {
                        "bounceType": "Permanent",
                        "timestamp": when,
                        "bouncedRecipients": [{"emailAddress": address, "status": "5.1.1"}],
                    }
                else:
                    event["delivery"] = {"timestamp": when, "recipients": [address]}
                envelope = {"Type": "Notification", "Message": json.dumps(event)}
                self.queue.append({"receipt": f"r-{message_id}-{address}", "_at": at,
                                   "body": json.dumps(envelope)})  # fmt: skip
            return 200, {}, json.dumps({"MessageId": message_id}).encode()
        return 404, {}, b"{}"

    def prune(self, before: datetime.datetime) -> None:
        """Forget reports nobody read (SQS keeps them four days by default)."""
        self.queue = [m for m in self.queue if m["_at"] >= before]


def fake_service_bills(method, url, body, headers) -> tuple[int, bytes]:
    """What the outside services charge (core.service_bills): Amazon answers 42
    cents for each month asked for. No other service has a key in the simulation."""
    if not url.startswith("https://ce.us-east-1.amazonaws.com/"):
        return 404, b"{}"
    asked = json.loads(body)["TimePeriod"]
    end = datetime.date.fromisoformat(asked["End"])
    start = datetime.date.fromisoformat(asked["Start"])
    months = []
    while start < end:
        following = (start.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
        cost = {"UnblendedCost": {"Amount": "0.42", "Unit": "USD"}}
        months.append(
            {
                "TimePeriod": {
                    "Start": start.isoformat(),
                    "End": min(following, end).isoformat(),
                },
                "Estimated": following > end,
                "Groups": [{"Keys": ["Amazon Simple Email Service"], "Metrics": cost}],
            }
        )
        start = following
    return 200, json.dumps({"ResultsByTime": months}).encode()


# --- AI --------------------------------------------------------------------------------------


def fake_ai_reader(data: bytes, content_type: str, expected: list[dict]) -> list[dict]:
    """Reads a "signed" ARC form: every expected neighbor approved (fictional)."""
    out = []
    for item in expected:
        out.append({**item, "position": "approve", "signer_name": item.get("name", "")})
    return out


def fake_governing_reader(documents: list[dict], settings: list[dict]) -> list[dict]:
    """Reads the governing documents for the setup wizard (D103): proposes
    nothing, so a simulated run never changes a rule from a reading."""
    return []


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


# --- USPS and the scanner ----------------------------------------------------------------


class RefusingUsps:
    """USPS Informed Visibility, switched off: every call answers 503."""

    def __init__(self):
        self.calls = 0

    def __call__(self, method, url, data, headers):
        self.calls += 1
        return 503, b"{}", {}


def fake_scanner_version() -> dict:
    """The ClamAV daemon's answer to VERSION, without a socket: answering,
    with signatures from earlier today on the simulated clock."""
    now = timezone.now().replace(tzinfo=None)
    return {
        "answering": True,
        "version": "1.4.2",
        "signatures_at": now.replace(hour=0, minute=0, second=0, microsecond=0),
    }


# --- Installing them -------------------------------------------------------------------------


class Fakes:
    def __init__(self, *, opening_operating: int = 2_500_000, opening_reserve: int = 4_000_000):
        self.stripe = SimStripe()
        self.bank = FakeBank(opening_operating, opening_reserve)
        self.smtp2go = FakeSmtp2go()
        self.ses = FakeSes()
        self.usps = RefusingUsps()
        self.guard = None
        self._undo: list[tuple[object, str, object]] = []

    def _patch(self, module, name, value):
        self._undo.append((module, name, getattr(module, name)))
        setattr(module, name, value)

    def install(self) -> None:
        from comms import ses, smtp2go
        from core import ai, service_bills
        from ledger.bankfeeds import simplefin
        from payments import stripe_api

        self._patch(stripe_api, "transport", self.stripe)
        self._patch(smtp2go, "transport", self.smtp2go)
        self._patch(ses, "transport", self.ses)
        self._patch(service_bills, "transport", fake_service_bills)
        self._patch(simplefin, "transport", self.bank)
        from documents import scanning
        from documents.models import ScanResult

        self._patch(scanning, "_clamd", lambda fileobj: (ScanResult.CLEAN, ""))
        self._patch(ai, "read_signed_form", fake_ai_reader)
        self._patch(ai, "read_governing_documents", fake_governing_reader)
        self._patch(ai, "api_key", lambda: "sim-fake-ai")
        self._patch(ai, "paid_key", lambda *_: True)
        self._patch(ai, "plan_said", lambda *_: True)
        # The regular test of the AI service: it always answers (SIM-114 saw it try the network).
        self._patch(ai, "ping", lambda model="": None)
        from comms import usps_iv
        from core import health

        self._patch(health, "scanner_version", fake_scanner_version)
        self._patch(usps_iv, "transport", self.usps)
        from regression.simulation import netguard

        self.guard = netguard.Guard(netguard.database_hosts())
        self.guard.install()

    @property
    def outbound_blocked(self) -> dict[str, int]:
        return dict(self.guard.blocked) if self.guard else {}

    def uninstall(self) -> None:
        if self.guard is not None:
            self.guard.uninstall()
        while self._undo:
            module, name, value = self._undo.pop()
            setattr(module, name, value)
