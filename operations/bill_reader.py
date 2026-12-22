"""Read any vendor's bill (D-BILL-READ, owner 2026-12-22).

``read(data, name)`` is the portal's one bill reader: the Invoices page
(``operations.bills``) and PostGrid's monthly bill use it. It takes the bytes
of a file that has already passed the upload checks and the malware scan,
asks the AI (``core.ai.read_bill``: usage feature "bill", the month's AI
limit) and returns a :class:`BillRead` of plain, checked values. It writes
nothing, decides nothing and creates nothing.

Everything the model returns is hostile data (the bill is written by an
outsider): known keys, strict dates, exact cents, short single-line text.
A value that is unsure, malformed, looks like an account, card or tax ID
number, or is not in the file's own text (when the file has text) is left
out and named in ``unclear``. Account numbers are never kept: only whether
the bill prints payment details.
"""

from __future__ import annotations

import datetime
import io
import logging
import re
from dataclasses import asdict, dataclass, fields

from django.utils import timezone

from core.money import format_cents
from core.text import single_line

log = logging.getLogger(__name__)

CONFIDENT = 70  # a value the model is less sure of than this is left blank
MAX_CENTS = 100_000_000  # $1,000,000: no bill of an association this size is larger
KINDS = ("bill", "receipt", "statement", "credit", "quote", "other")
TEXT_LIMITS = {
    "vendor_name": 200,
    "invoice_number": 60,
    "summary": 200,
    "pay_to_name": 200,
    "pay_to_address": 300,
}
DATES = ("invoice_date", "due_date", "period_start", "period_end")
YES_NO = ("bank_details", "payment_change", "already_paid")
TEXT_PAGES = 20  # pages of the file's own text the values are compared with
MIN_TEXT = 40  # fewer characters than this: a scan, nothing to compare with
_CONTENT_TYPES = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)
_LONG_NUMBER = re.compile(r"\d{10,}")
_MANY_DIGITS = re.compile(r"\d{13,}")


@dataclass(frozen=True)
class BillRead:
    """What a bill says. Blank or None: not printed, or not read clearly
    (then its name is in ``unclear``)."""

    vendor_name: str = ""
    invoice_number: str = ""
    invoice_date: datetime.date | None = None
    due_date: datetime.date | None = None
    period_start: datetime.date | None = None
    period_end: datetime.date | None = None
    # This bill's own charges: never a balance carried over.
    total_cents: int | None = None
    previous_balance_cents: int | None = None
    amount_due_cents: int | None = None
    summary: str = ""
    pay_to_name: str = ""
    pay_to_address: str = ""
    # Whether the bill prints bank or payment-app details (never the details).
    bank_details: bool = False
    # Whether it says the vendor's payment details have changed.
    payment_change: bool = False
    already_paid: bool = False
    document_kind: str = "bill"
    bills_in_file: int = 1
    model_name: str = ""
    unclear: tuple[str, ...] = ()

    @property
    def month(self) -> datetime.date | None:
        """The first day of the month the bill is for: its service period's
        when the period lies in one month, else None. A bill that prints no
        period gives None (the invoice date is often the month after)."""
        start, end = self.period_start, self.period_end
        if start and end and (start.year, start.month) == (end.year, end.month):
            return start.replace(day=1)
        return None

    @property
    def warnings(self) -> tuple[str, ...]:
        """Plain sentences about the bill itself (nothing from the portal's
        records), for whoever checks it."""
        return tuple(_warnings(self))

    def as_json(self) -> dict:
        out = {}
        for key, value in asdict(self).items():
            if isinstance(value, datetime.date):
                value = value.isoformat()
            out[key] = list(value) if isinstance(value, tuple) else value
        return out

    @classmethod
    def from_json(cls, data: dict) -> BillRead:
        known = {f.name for f in fields(cls)}
        out = {k: v for k, v in (data or {}).items() if k in known}
        for key in DATES:
            if out.get(key):
                out[key] = datetime.date.fromisoformat(out[key])
        out["unclear"] = tuple(out.get("unclear") or ())
        return cls(**out)


def _warnings(bill: BillRead) -> list[str]:
    out = []
    if bill.document_kind == "credit":
        out.append("This looks like a credit, not a bill: a credit is not an invoice to pay.")
    elif bill.document_kind == "quote":
        out.append("This looks like a quote, not a bill: nothing is owed on a quote.")
    elif bill.document_kind == "statement":
        out.append(
            "This looks like a statement of account, which can list bills already entered: "
            "enter the bill itself if you have it."
        )
    if bill.already_paid or bill.document_kind == "receipt":
        out.append(
            "This bill says it is already paid, or is charged automatically. If a board member "
            "paid it, use Claim an expense instead, so the same cost isn't entered twice."
        )
    if bill.previous_balance_cents:
        out.append(
            f"The bill carries over {format_cents(bill.previous_balance_cents)} from an earlier "
            "bill. The amount below is this bill's own charges only: check that the earlier "
            "bill is entered."
        )
    if bill.bills_in_file > 1:
        out.append(
            f"The file seems to hold {bill.bills_in_file} bills. Only one can be entered from "
            "it: split the file and upload each bill on its own."
        )
    return out


# --- Checking the model's answer --------------------------------------------------------------


def content_type_of(data: bytes, name: str) -> str:
    """The type from the file's first bytes (CSV: by its name, as text)."""
    for magic, content_type in _CONTENT_TYPES:
        if data.startswith(magic):
            return content_type
    return "text/csv" if (name or "").lower().endswith(".csv") else ""


def _scalar(raw: dict, key: str) -> tuple[str, bool]:
    item = raw.get(key)
    if not isinstance(item, dict) or not isinstance(item.get("value"), str):
        return "", False
    sure = item.get("confidence")
    if isinstance(sure, bool) or not isinstance(sure, int):
        sure = 0
    return single_line(item["value"]), sure >= CONFIDENT


def parse_date(value: str) -> datetime.date | None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value, re.ASCII):
        return None
    try:
        day = datetime.date.fromisoformat(value)
    except ValueError:
        return None
    return day if 2000 <= day.year <= 2100 else None


def parse_cents(value: str) -> int | None:
    """Exact cents from a strictly formatted positive amount, else None."""
    match = re.fullmatch(r"\$?\s?(\d{1,3}(?:,\d{3})+|\d{1,9})(?:\.(\d{2}))?", value, re.ASCII)
    if match is None:
        return None
    cents = int(match.group(1).replace(",", "")) * 100 + int(match.group(2) or 0)
    return cents if 0 < cents <= MAX_CENTS else None


def holds_private_number(text: str) -> bool:
    """Whether the text holds something like an account, card or tax ID
    number (never kept, CLAUDE.md)."""
    from operations.vendor_onboarding import looks_like_tin

    return looks_like_tin(text) or bool(_LONG_NUMBER.search(re.sub(r"[ -]", "", text)))


def own_text(data: bytes, content_type: str) -> str:
    """The file's own text, squeezed for comparing (no spaces or commas), or
    "" for a scan, a photo or a file whose text can't be read."""
    if content_type == "text/csv":
        text = data.decode("utf-8", "replace")
    elif content_type == "application/pdf":
        import pypdf

        try:
            reader = pypdf.PdfReader(io.BytesIO(data))
            if reader.is_encrypted and not reader.decrypt(""):
                return ""
            text = ""
            for i, page in enumerate(reader.pages):
                if i >= TEXT_PAGES:
                    break
                text += page.extract_text() or ""
        except Exception as exc:  # an odd PDF only loses this extra check
            log.warning("bill text unreadable", extra={"exc_type": type(exc).__name__})
            return ""
    else:
        return ""
    text = _squeeze(text)
    return text if len(text) >= MIN_TEXT else ""


def _squeeze(text: str) -> str:
    return re.sub(r"[\s,]+", "", text or "").casefold()


def _in_text(cents: int, text: str) -> bool:
    if f"{cents // 100}.{cents % 100:02d}" in text:
        return True
    return cents % 100 == 0 and f"{cents // 100}" in text


def clean(raw, *, text: str = "", model_name: str = "") -> BillRead:
    """The values kept from the model's answer. ``text``: the file's own
    text (``own_text``), when it has any."""
    out: dict = {}
    unclear: list[str] = []
    if not isinstance(raw, dict):
        return BillRead(model_name=model_name)
    for key, limit in TEXT_LIMITS.items():
        value, sure = _scalar(raw, key)
        if not value:
            continue
        private = (
            _MANY_DIGITS.search(re.sub(r"[ -]", "", value))
            if key == "invoice_number"  # a bill's own number may be long
            else holds_private_number(value)
        )
        found = key != "invoice_number" or not text or _squeeze(value) in text
        if sure and found and not private and len(value) <= limit:
            out[key] = value
        else:
            unclear.append(key)
    for key in DATES:
        value, sure = _scalar(raw, key)
        day = parse_date(value)
        if day and sure:
            out[key] = day
        elif value:
            unclear.append(key)
    if "invoice_date" in out and out["invoice_date"] > timezone.localdate() + datetime.timedelta(
        days=60
    ):
        del out["invoice_date"]
        unclear.append("invoice_date")
    if "due_date" in out and "invoice_date" in out and out["due_date"] < out["invoice_date"]:
        del out["due_date"]
        unclear.append("due_date")
    if not ("period_start" in out and "period_end" in out) or (
        out["period_end"] < out["period_start"]
    ):
        out.pop("period_start", None)
        out.pop("period_end", None)
    for key, name in (
        ("new_charges", "total_cents"),
        ("previous_balance", "previous_balance_cents"),
        ("amount_due", "amount_due_cents"),
    ):
        value, sure = _scalar(raw, key)
        cents = parse_cents(value)
        if cents and sure and (not text or _in_text(cents, text)):
            out[name] = cents
        elif value and value.strip("$ 0.,-"):  # "0.00" is a clear nothing
            unclear.append(name)
    _settle_amounts(out, unclear)
    value, sure = _scalar(raw, "currency")
    if value and value.upper() not in ("USD", "US$", "$"):
        # Another currency: the amount in dollars isn't known.
        out.pop("total_cents", None)
        unclear.append("total_cents")
    for key in YES_NO:
        value, _sure = _scalar(raw, key)
        # A warning is raised even when the model is unsure of it.
        out[key] = value.casefold() == "yes"
    value, sure = _scalar(raw, "document_kind")
    if value.casefold() in KINDS and sure:
        out["document_kind"] = value.casefold()
    value, _sure = _scalar(raw, "bills_in_file")
    if re.fullmatch(r"\d{1,2}", value, re.ASCII) and int(value) > 1:
        out["bills_in_file"] = int(value)
    return BillRead(**out, model_name=model_name, unclear=tuple(sorted(set(unclear))))


def _settle_amounts(out: dict, unclear: list[str]) -> None:
    """This bill's own charges must fit the amount due and any balance
    carried over; when they don't, the amount is left for the person."""
    total, before, due = (
        out.get(k) for k in ("total_cents", "previous_balance_cents", "amount_due_cents")
    )
    if "previous_balance_cents" in unclear or "total_cents" in unclear:
        out.pop("total_cents", None)
        unclear.append("total_cents")
        return
    if total is None and due is not None:
        # Only the amount due is printed: this bill's charges are the rest.
        rest = due - (before or 0)
        if rest > 0:
            out["total_cents"] = rest
        else:
            unclear.append("total_cents")
    elif total is not None and due == total:
        out.pop("previous_balance_cents", None)  # the earlier balance was paid
    elif total is not None and due is not None and due != total + (before or 0):
        # The amount due isn't explained by the charges (a late fee, a credit,
        # a balance the model did not name): never guess which one is right.
        del out["total_cents"]
        unclear.append("total_cents")


def read(data: bytes, name: str) -> BillRead:
    """Read one bill. ``data``: the bytes of a file that passed the upload
    checks and a clean malware scan (the caller's job); ``name``: its file
    name (only a ``.csv`` ending matters). Raises ``core.ai.AIError`` (its
    message is safe to show) when AI is off, over its monthly limit,
    unreachable, or the file is not a PDF, PNG, JPEG or CSV."""
    from core import ai

    content_type = content_type_of(data, name)
    raw = ai.read_bill(data, content_type)
    return clean(raw, text=own_text(data, content_type), model_name=ai.current_model())
