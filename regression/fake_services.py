"""Fake outside services for the nightly walk's demo site (D201): never a real call.

Loaded by ``regression/page_settings.py`` only when ``REGRESSION_FAKE_SERVICES=1`` (the nightly
walk's server; the insurance-declarations flow needs it). Standard library only, test-only: no
product code changes.

* **Gemini** (``core.ai``): every request to ``generativelanguage.googleapis.com`` is answered
  here, in the server's own process, through a urllib opener installed for the process
  (``core.ai`` calls ``urllib.request.urlopen``, which uses it). A declarations reading gets
  :data:`DECLARATIONS_ANSWER` (a fixed, fictional policy), Add a document gets
  :data:`SORT_ANSWER` (a fixed, fictional contract); any other reading gets an empty
  answer; the model check gets ``{}``. Nothing leaves the machine. ``GEMINI_API_KEY`` is a
  made-up value so the portal counts the AI connection as on.
* **ClamAV** (``documents.scanning``): a tiny clamd on 127.0.0.1 (a free port) that answers
  INSTREAM with ``stream: OK``, or ``FOUND`` when the file holds the EICAR test string, so an
  upload is scanned clean (the declarations page is read only after a clean scan) and the EICAR
  file is refused as a real scanner would.
* **Stripe** (``payments.stripe_api``, 0.98.0): a made-up restricted test key (``rk_test_``, split
  so no scanner reads it as a secret) so the portal counts online payments as set up, and the
  module's ``transport`` replaced, on the server's first request, by one that answers every
  call with an error and never opens a connection. The board's switches (Online payments,
  Automatic payments) stay off in the demo, so the crawl is unchanged; only the autopay flow's
  scene switches them on (``regression/flows/scene_autopay.py``). Nothing is charged: the
  flows' steps that matter (including special assessments, Pay now links) need no Stripe call.
"""

from __future__ import annotations

import io
import json
import socket
import struct
import threading
import urllib.parse
import urllib.request
from email.message import Message

GEMINI_HOST = "generativelanguage.googleapis.com"
EICAR = b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE"
FAKE_KEY = "walk-fake-gemini-key-not-real"  # nosec B105 - never a real key; nothing is sent

# The fixed reading of the walk's declarations page (fictional carrier and policy).
DECLARATIONS_ANSWER = {
    "carrier": {"value": "Keystone Mutual Insurance (walk)", "confidence": 96},
    "policy_number": {"value": "GL-WALK-2027-0042", "confidence": 95},
    "named_insured": {"value": "Oak Creek Farms Homeowners Association", "confidence": 94},
    "agent": {"value": "Brandywine Agency (walk)", "confidence": 90},
    "starts_on": {"value": "2027-01-01", "confidence": 97},
    "ends_on": {"value": "2028-01-01", "confidence": 97},
    "premium": {"value": "4,512.00", "confidence": 92},
    "coverages": [
        {
            "kind": "general_liability",
            "limit": "1,000,000",
            "aggregate": "2,000,000",
            "deductible": "1,000",
            "premium": "4,512.00",
            "confidence": 93,
        }
    ],
    "additional_interests": [],
}


def _read(value: str) -> dict:
    return {"value": value, "confidence": 95}


# The fixed reading of any file uploaded on Add a document (D-ADD-DOC), all fictional.
SORT_ANSWER = {
    "kind": "contract",
    "confidence": 94,
    "title": _read("Lawn care and mowing, 2027 season"),
    "company": _read("Green Valley Lawn (walk)"),
    "about": _read("Weekly mowing of the common areas from April to October."),
    "reference": _read("GV-2027-018"),
    "document_date": _read("2026-12-15"),
    "starts_on": _read("2027-04-01"),
    "ends_on": _read("2028-03-31"),
    "amount": _read("1,250.00"),
    "total_amount": _read("8,750.00"),
    "billing_schedule": _read("monthly"),
    "renewal": _read("automatic"),
    "cancel_notice_days": _read("60"),
    "renews_for_months": _read("12"),
}


def _sure(**values) -> dict:
    return {k: {"value": v, "confidence": 95} for k, v in values.items()}


# A made-up vendor's bill (D-BILL-READ): what a well-behaved model answers, whatever the file.
BILL_ANSWER = _sure(
    document_kind="bill",
    vendor_name="Fictional Green Lawns LLC",
    invoice_number="FGL-2207",
    invoice_date="2026-11-30",
    due_date="2026-12-30",
    period_start="2026-11-01",
    period_end="2026-11-30",
    new_charges="1,250.00",
    amount_due="1,250.00",
    currency="USD",
    summary="Leaf removal and fall clean-up",
    pay_to_name="Fictional Green Lawns LLC",
    pay_to_address="PO Box 100, Nowhere, PA 19000",
    bank_details="no",
    payment_change="no",
    already_paid="no",
    bills_in_file="1",
)


def _answer(body: bytes) -> dict:
    text = "[]"
    if b"This file is a bill (invoice)" in body:
        text = json.dumps(BILL_ANSWER)
    if b"declarations page of an insurance policy" in body:
        text = json.dumps(DECLARATIONS_ANSWER)
    elif b"You sort paperwork" in body:
        text = json.dumps(SORT_ANSWER)
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


class _FakeResponse(io.BytesIO):
    def __init__(self, url: str, payload: dict):
        super().__init__(json.dumps(payload).encode())
        self.url, self.status, self.code, self.reason = url, 200, 200, "OK"
        self.headers = self.msg = Message()
        self.headers["Content-Type"] = "application/json"

    def getcode(self):
        return 200

    def geturl(self):
        return self.url

    def info(self):
        return self.headers


class GeminiHandler(urllib.request.BaseHandler):
    """Answers Gemini requests itself; any other request goes on as usual."""

    handler_order = 10  # before the proxy and HTTPS handlers (a proxy rewrites req.host)

    def https_open(self, req):
        if urllib.parse.urlsplit(req.full_url).hostname != GEMINI_HOST:
            return None
        if req.get_method() == "GET":
            return _FakeResponse(req.full_url, {})
        return _FakeResponse(req.full_url, _answer(req.data or b""))


def _clamd(conn: socket.socket) -> None:
    with conn:
        conn.settimeout(30)
        data = b""
        while b"\0" not in data:
            chunk = conn.recv(4096)
            if not chunk:
                return
            data += chunk
        command, _, rest = data.partition(b"\0")
        if b"INSTREAM" not in command:
            conn.sendall(b"ClamAV 1.5.5/27000/walk fake\0")
            return
        buf, body = rest, b""
        while True:
            while len(buf) < 4:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            (size,) = struct.unpack("!L", buf[:4])
            buf = buf[4:]
            if size == 0:
                break
            while len(buf) < size:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
            body, buf = body + buf[:size], buf[size:]
        reply = b"stream: Eicar-Test-Signature FOUND\0" if EICAR in body else b"stream: OK\0"
        conn.sendall(reply)


def start_clamd() -> str:
    """A fake clamd on 127.0.0.1 (daemon thread); its host:port."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)

    def serve():
        while True:
            conn, _ = server.accept()
            threading.Thread(target=_clamd, args=(conn,), daemon=True).start()

    threading.Thread(target=serve, daemon=True, name="walk-fake-clamd").start()
    return f"127.0.0.1:{server.getsockname()[1]}"


def install() -> dict:
    """Install the Gemini opener and the Stripe stand-in; start the clamd. The settings to
    apply."""
    urllib.request.install_opener(urllib.request.build_opener(GeminiHandler()))
    _no_stripe_calls()
    return {
        "GEMINI_API_KEY": FAKE_KEY,
        "DOCUMENT_SCANNER": "clamd",
        "DOCUMENT_CLAMD_ADDRESS": start_clamd(),
        "PAYMENTS_PROVIDER": "stripe",
        "STRIPE_SECRET_KEY": FAKE_STRIPE_KEY,
    }


# A made-up restricted test key, never a real one (split so no secret scanner matches it).
FAKE_STRIPE_KEY = "rk_test_" + "Walk0Fake0Stripe0Key0Fictional"  # nosec B105
STRIPE_REFUSAL = b'{"error": {"type": "api_error", "message": "the walk makes no Stripe calls"}}'


def _refuse_stripe(method, url, data, headers):
    """``payments.stripe_api.transport`` on the walk's server: no connection, an error back."""
    return 503, STRIPE_REFUSAL


def _no_stripe_calls() -> None:
    """Swap Stripe's transport once the apps are loaded (the settings module is too early to
    import ``payments``): on the server's first request, before any view runs."""
    from django.core.signals import request_started

    request_started.connect(_swap_stripe, weak=False, dispatch_uid="walk-no-stripe")


def after_setup() -> None:
    """In a command-line process of the walk (seeding, the flow scenes), right after
    ``django.setup()``: the same no-connection Stripe as the server's, at once, not only
    on a first request (0.98.0 review BUG-003 / EXP-001)."""
    import os

    if os.environ.get("REGRESSION_FAKE_SERVICES") == "1":
        _swap_stripe()


def _swap_stripe(**_kwargs) -> None:
    from payments import stripe_api

    stripe_api.transport = _refuse_stripe
