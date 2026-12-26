"""Read any vendor's bill (D-BILL-READ, owner 2026-12-22).

``read(data, name)`` is the portal's one bill reader, used by the Invoices
page (``operations.bills``). It takes the bytes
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

import csv
import datetime
import io
import re
import unicodedata
from dataclasses import asdict, dataclass, fields

from django.utils import timezone

from core.money import format_cents
from core.text import single_line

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
_CONTENT_TYPES = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)
_LONG_NUMBER = re.compile(r"\d{10,}")
_MANY_DIGITS = re.compile(r"\d{13,}")
_NAMED_NUMBER = re.compile(
    r"\b(?:acct|account|a/c|routing|aba|iban|ein|ssn|tin|tax id|card)\b\D{0,12}\d{4}"
    # A year or a street number may follow these two in ordinary words.
    r"|\b(?:checking|savings)\b\D{0,12}\d{5}",
    re.I,
)
_ALL_HOURS = re.compile(r"\b24\s*/\s*7(?:\s*/?\s*365)?\b")  # "24/7/365 Plumbing" is a name
_AMOUNT = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3}){1,3}|\d{1,9})(?:\.(\d{2}))?(?!\d|[.,]\d)")
# Words of a changed payment on the file itself, raised whatever the model
# answered (a bill can carry words meant for the model). Matched on lower-case
# words with one space between them (``_words_only``).
_PAY = r"(?:bank|banking|payment|remittance|remit to|ach|wire|mailing|billing)"
_THING = r"(?:account|accounts|address|details|detail|information|info|instructions|number)"
_CHANGED = r"(?:changed|updated|moved|switched|replaced)"
_CHANGE_WORDS = re.compile(
    rf"\b(?:{_PAY}(?: {_THING})*|{_THING} {_THING})"
    rf" (?:(?:has|have|had|was|were|is|are)(?: \w+)?(?: been)?(?: recently| now)?"
    rf" (?:{_CHANGED}|new|different)|{_CHANGED})\b"
    rf"|\b{_CHANGED}(?: to)?(?: a| our| the| my)?(?: new)? (?:banks?|banking|remittance|ach|wire)\b"
    rf"|\b{_CHANGED}(?: our| the)?(?: \w+)? {_PAY} {_THING}\b"
    rf"|\bnew (?:{_PAY} {_THING}|{_THING} {_THING})\b"
    rf"|\b(?:our|a|to) new (?:bank|account|remit(?:tance)? address)\b"
    rf"|\baccount has (?:been )?{_CHANGED}\b"
    rf"|\b{_PAY}(?: {_THING})+ (?:is|are) now\b"
    rf"|\bupdate (?:our|your records with our) (?:\w+ )?{_PAY}\b"
    r"|\bto our new (?:\w+ )?address\b|(?<!service at )\bnew address (?:is|below)\b"
    r"|\b(?:new|following) account (?:below|from now on)\b"
    # Not "we have moved the irrigation heads": something else was moved, and nothing about
    # a place to pay comes soon after it.
    r"|\bwe (?:have|ve) moved\b(?! (?:the|a|an|your|some|all|both|these|those|two|three|\d+)\b"
    r"(?!(?: \w+){0,9} (?:offices?|business|company|headquarters|banks?|banking|accounts?"
    r"|credit union|lenders?|trust|deposits?|receipts?|receivables?"
    r"|payments?|pay|billing|bills?|invoices?|remittances?|remit|mail|mailing|checks?|ach|wires?"
    r"|(?:direct )?debits?|standing orders?|auto ?pay"
    r"|address(?:es)?|processors?|shops?|stores?|firm|warehouse|studio|practice|premises"
    r"|location|lock ?box|p ?o box|suite)\b))"
)
# Bank or payment app details on the file itself, whatever the model answered.
_BANK_WORDS = re.compile(
    r"\b(?:routing (?:number|no|transit|(?:and )?account)|aba (?:number|no|routing)|iban"
    r"|swift (?:code|bic)|bic swift|zelle|venmo"
    # A routing number can be printed in groups: 0210 0002 1.
    r"|cash ?app|(?:routing|aba|rtn)(?: \d{1,5}){2,5}|(?:routing|aba|rtn) \d{9}"
    r"|swift (?=[a-z]*\d)[a-z0-9]{8,11}|by ach to"
    r"|(?:wire|ach)(?: transfer| payment)? (?:instructions|details|information))\b"
)
# Words that go with a place to pay, when the model says none is printed.
_PLACE_WORDS = re.compile(
    r"\b(?:remit (?:payment )?to|mail (?:payments?|checks?) to|send (?:payments?|checks?) to"
    r"|payable to|p ?o box|remittance address)\b"
)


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
    elif bill.document_kind == "other":
        out.append(
            "This doesn't look like a bill: check that something is owed before entering it."
        )
    if bill.already_paid or bill.document_kind == "receipt":
        out.append(
            "This bill says it is already paid, or is charged automatically. If a board member "
            "paid it, use Claim an expense instead, so the same cost isn't entered twice."
        )
    if bill.previous_balance_cents:
        before = format_cents(bill.previous_balance_cents)
        if bill.amount_due_cents and bill.amount_due_cents == bill.total_cents:
            out.append(
                f"The bill also shows {before} from an earlier bill: check that the amount below "
                "doesn't include it."
            )
        else:
            out.append(
                f"The bill carries over {before} from an earlier bill. The amount below is this "
                "bill's own charges only: check that the earlier bill is entered."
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


def _answered(raw: dict, key: str) -> bool:
    item = raw.get(key)
    return isinstance(item, dict) and isinstance(item.get("value"), str)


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
    match = re.fullmatch(r"\$?\s?(\d{1,3}(?:,\d{3}){1,3}|\d{1,9})(?:\.(\d{2}))?", value, re.ASCII)
    if match is None:
        return None
    cents = int(match.group(1).replace(",", "")) * 100 + int(match.group(2) or 0)
    return cents if 0 < cents <= MAX_CENTS else None


def _joined_digits(text: str) -> str:
    """The text with its dates and ZIP+4 endings taken out and each group of
    digits written in parts ("4111.1111 1111") joined, however it is parted."""
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", " x ", text)
    text = re.sub(r"(?<!\d)\d{1,2}[/.-]\d{1,2}[/.-](\d{4}|\d{2})(?!\d)", " x ", text)
    text = re.sub(r"(?<=[\s,]\d{5})-\d{4}(?!\d)", "", text)
    return re.sub(r"(?<=\d{3})[^0-9A-Za-z]{1,3}(?=\d{3})", "", text)


def _tax_number(text: str) -> bool:
    from operations.vendor_onboarding import looks_like_tin

    text = unicodedata.normalize("NFKC", text or "")
    return looks_like_tin(re.sub(r"(?<=\d)[^0-9A-Za-z\s,/](?=\d)", "-", text))


def holds_private_number(text: str) -> bool:
    """Whether the text holds something like an account, card or tax ID
    number (never kept, CLAUDE.md)."""
    return (
        _tax_number(text)
        or bool(_LONG_NUMBER.search(_joined_digits(text)))
        or bool(_NAMED_NUMBER.search(unicodedata.normalize("NFKC", text or "")))
    )


def _private(key: str, value: str) -> bool:
    if key == "invoice_number":
        # A bill's own number may be long (a utility's): only a card's length
        # or a tax ID's form is refused.
        return _tax_number(value) or bool(_MANY_DIGITS.search(_joined_digits(value)))
    if key in ("summary", "vendor_name", "pay_to_name"):
        # What a bill is for, or a name, never needs a long number, however parted.
        value = _ALL_HOURS.sub(" x ", value)
        joined = re.sub(r"(?<=\d)[^0-9A-Za-z]{1,3}(?=\d)", "", _joined_digits(value))
        if re.search(r"\d{6,}", joined if key != "summary" else _joined_digits(value)):
            return True
    return holds_private_number(value)


def own_text(data: bytes, content_type: str) -> tuple[str, bool]:
    """(the file's own text, whether all of it could be read). A scan or a
    photo has none; ("", False) is a file that would not open."""
    if content_type == "text/csv":
        # Cell by cell: a comma between two numbers is not a thousands comma.
        rows = csv.reader(io.StringIO(data.decode("utf-8", "replace")))
        try:
            return "\n".join(cell for row in rows for cell in row), True
        except csv.Error:
            return "", False
    if content_type == "application/pdf":
        from operations.pdf_text import pdf_text

        return pdf_text(data)
    return "", True


def _words_only(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def _printed(value: str, words: str) -> bool:
    """Whether every word and number of the value is in the file's words."""
    have = set(words.split())
    return all(w in have for w in _words_only(value).split())


def _squeeze(text: str) -> str:
    return re.sub(r"[\s,]+", "", text or "").casefold()


def _number_printed(value: str, text: str) -> bool:
    """Whether the bill's number stands in the text, never cut inside its
    digits, nor at a letter or a dash: "PL-207" is not "in" PL-207-B. Spaces and
    commas may differ. Only for a value of a bill number's length: a long one would
    search for minutes."""
    marks = [re.escape(c) for c in _squeeze(value)]
    before = r"(?<!\d)(?<![a-z0-9]-)" if marks and marks[0].isdigit() else ""
    after = r"(?!\d)(?!-[a-z0-9])(?![a-z](?![a-z]))" if marks and marks[-1].isdigit() else ""
    return bool(marks) and bool(
        re.search(before + r"[\s,]*".join(marks) + after, (text or "").casefold())
    )


def _amounts(text: str) -> set[int]:
    """Every whole amount or number printed in the text, in cents: 250.00 is
    not "in" 1,250.00."""
    out = set()
    for whole, part in _AMOUNT.findall(text):
        out.add(int(whole.replace(",", "")) * 100 + int(part or 0))
    return out


def clean(
    raw, *, text: str = "", whole: bool = True, model_name: str = "", table: bool = False
) -> BillRead:
    """The values kept from the model's answer. ``text`` and ``whole``: what
    ``own_text`` gave. Text without one amount in it (a scanner app's footer)
    is nothing to compare the values with, nor is text cut short. ``table``: a CSV
    file, whose text is always all of it, whole dollars too."""
    out: dict = {}
    unclear: list[str] = []
    if not isinstance(raw, dict):
        return BillRead(model_name=model_name, unclear=("pay_to_address", "payment_change"))
    words = _words_only(text)
    if not whole or not (table or re.search(r"\d\.\d{2}(?!\d)|\$\s?\d", text)):
        text = ""
    printed = _amounts(text)
    for key, limit in TEXT_LIMITS.items():
        value, sure = _scalar(raw, key)
        if not value:
            # Every bill has a sender; a missing or malformed answer about
            # where to pay is never taken as "not printed".
            silent = key == "pay_to_address" and _PLACE_WORDS.search(words)
            asked = key.startswith("pay_to") and not _answered(raw, key)
            if key == "vendor_name" or asked or silent:
                unclear.append(key)
            continue
        if not text:
            found = True
        elif key == "invoice_number":
            found = len(value) <= limit and _number_printed(value, text)
        else:  # a name or address the file doesn't print was made up, or asked for
            found = not key.startswith("pay_to") or _printed(value, words)
        if sure and found and not _private(key, value) and len(value) <= limit:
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
        if cents and sure and (not text or cents in printed):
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
        # A warning is raised even when the model is unsure of it, and an
        # answer that is neither yes nor no is never taken as "no".
        answer = value.casefold().strip(" .!")
        out[key] = answer in ("yes", "y", "true")
        if not out[key] and answer not in ("no", "n", "false"):
            unclear.append(key)
    if _BANK_WORDS.search(words):
        out["bank_details"] = True
    if _CHANGE_WORDS.search(words):
        out["payment_change"] = True
    elif not whole:
        unclear.append("payment_change")  # its words could not all be looked at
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
    if {"previous_balance_cents", "total_cents"} & set(unclear) or (
        total is None and "amount_due_cents" in unclear
    ):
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
    elif total is not None and due not in (None, total, total + (before or 0)):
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
    text, whole = own_text(data, content_type)
    return clean(
        raw,
        text=text,
        whole=whole,
        model_name=ai.current_model(),
        table=content_type == "text/csv",
    )
