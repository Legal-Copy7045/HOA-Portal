"""Statement import with a preview (D123): CSV, Excel (XLSX), OFX/QFX and PDF
statements for a chosen association bank account.

1. Upload: the file goes through the upload checks (type by content, size
   before buffering, Office macro checks), the malware scan and private
   storage, kept as the import's evidence (``Attachment``).
2. CSV and Excel: the person maps the columns (date, description, amount or
   debit and credit, optional balance and check number); the mapping is
   remembered per account and kind, so the next file goes straight to step 3.
   OFX/QFX are read as they are. A PDF is sent to Google Gemini (the page
   says so first; only with a key on Keys and connections) and read into
   the same lines, each with its page.
3. Preview: every line with duplicates flagged against the account's lines
   from the feed and earlier imports (the same bank id; or the same date,
   amount and description; or the same date and amount as a SimpleFIN
   line). Duplicates are left out unless a person includes one. A PDF is
   checked on the server: each date inside the statement period, every
   amount exact cents, and opening balance + lines = closing balance; a
   difference blocks the import until it balances or a person records that
   lines are missing from the statement (with a note).
4. Commit: a person confirms; the included lines become ``BankTransaction``
   rows like the feed's (same matching, coding rules and reconciliation),
   each pointing at its import, and the statement's closing balance is
   recorded. A committed import never changes.

Audit metadata carries ids and counts only, never a description or amount.
"""

from __future__ import annotations

import datetime
import hashlib
import io
import itertools
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM, require
from documents.validation import ARCHIVE_ERRORS
from ledger.bankfeeds import csvfile, ofx
from ledger.bankfeeds.base import (
    BalanceInfo,
    BankFeedError,
    TransactionInfo,
    clean_check_number,
    clean_description,
    clean_text,
    exact_cents,
    last_four,
)
from ledger.bankfeeds.models import (
    ImportKind,
    ImportStatus,
    StatementImport,
    StatementImportLine,
    StatementMapping,
)
from ledger.models import (
    AccountingSetup,
    BankConnectionStatus,
    BankTransaction,
    BankTransactionSource,
)

ALLOWED = {"csv", "xlsx", "ofx", "qfx", "pdf"}
MAX_BYTES = {
    "csv": csvfile.MAX_BYTES,
    "xlsx": 4 * 1024 * 1024,
    "ofx": ofx.MAX_BYTES,
    "qfx": ofx.MAX_BYTES,
    "pdf": 15 * 1024 * 1024,
}
MAX_ROWS = csvfile.MAX_ROWS
MAX_COLUMNS = csvfile.MAX_COLUMNS
SKIPPED_SHOWN = 10  # skipped rows listed on the preview
MAP_FIELDS = (
    ("date", "Date", True),
    ("description", "Description", True),
    ("amount", "Amount", False),
    ("debit", "Debit (money out)", False),
    ("credit", "Credit (money in)", False),
    ("balance", "Balance (optional)", False),
    ("check", "Check number (optional)", False),
)
SOURCE = {
    ImportKind.CSV: BankTransactionSource.CSV,
    ImportKind.XLSX: BankTransactionSource.XLSX,
    ImportKind.OFX: BankTransactionSource.OFX,
    ImportKind.PDF: BankTransactionSource.PDF,
}
EVIDENCE_LABEL = "Statement file"


def _user(actor):
    return None if actor is SYSTEM else actor


def ai_ready() -> bool:
    from core import ai

    return ai.papers_ready()


@dataclass
class Parsed:
    row: int
    posted_on: datetime.date
    amount_cents: int
    description: str
    bank_id: str
    check_number: str = ""
    balance_cents: int | None = None
    page: int | None = None
    problem: str = ""


# --- Reading the file ------------------------------------------------------------------------


def evidence(imp: StatementImport):
    from documents.attachments import attachments_for

    return attachments_for(imp).filter(label=EVIDENCE_LABEL).first()


class ScanPending(BankFeedError):
    """The statement has no clean malware scan yet: nothing reads it."""


SCAN_WAITING = (
    "The file has not passed its malware scan yet. It is read once the scan is clean: "
    "come back to this page in a few minutes."
)


def scan_clean(imp: StatementImport) -> bool:
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    att = evidence(imp)
    return att is not None and scan_allows_download(current_scan(att))


def file_bytes(imp: StatementImport) -> bytes:
    """The statement's bytes, only once its malware scan is clean (EXP-002):
    nothing parses the file or sends it to Gemini before."""
    att = evidence(imp)
    if att is None:
        raise BankFeedError("The statement file is missing.")
    if not scan_clean(imp):
        raise ScanPending(SCAN_WAITING)
    limit = MAX_BYTES[imp.kind]
    with att.file.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise BankFeedError("The file is too large for a bank statement.")
    return data


def _cell_text(value) -> str:
    """An Excel cell as the text a CSV would hold. Numbers come from the
    file as binary floats: written out with Python's shortest exact form
    (repr), and a value within a millionth of a cent of whole cents is
    taken as those cents (spreadsheet arithmetic noise); anything else is
    left for the exact parser to refuse."""
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        try:
            exact = Decimal(repr(value))
        except InvalidOperation:
            return ""
        if abs(exact) >= 10**20:  # no money: a long number typed as one
            return format(exact, "f") if exact.is_finite() and exact.adjusted() < 60 else ""
        cents = exact.quantize(Decimal("0.01"))
        return format(cents if abs(exact - cents) < Decimal("0.00000001") else exact, "f")
    return str(value)[:500]


# What a damaged workbook raises; broken XML is a SyntaxError.
_NOT_A_WORKBOOK = (
    *ARCHIVE_ERRORS,
    KeyError,
    IndexError,
    TypeError,
    AttributeError,
    SyntaxError,
    ArithmeticError,
)
_UNREADABLE = "The file is not a readable Excel workbook."
EXCEL_ROWS = 1_048_576  # the most a real sheet has; a made-up row number stops here
HEAD_ROWS = 100


def xlsx_rows(data: bytes, *, head: bool = False) -> list[list[str]]:
    """The first sheet's rows as text (header first), capped. ``head``: only
    the first line that isn't blank, looked for near the top."""

    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except _NOT_A_WORKBOOK as exc:
        raise BankFeedError(_UNREADABLE) from exc
    try:
        sheet = book.worksheets[0] if book.worksheets else None
        if sheet is None:
            raise BankFeedError("The workbook has no sheet.")
        rows: list[list[str]] = []
        most = HEAD_ROWS if head else EXCEL_ROWS
        for raw in sheet.iter_rows(values_only=True, max_row=most, max_col=MAX_COLUMNS):
            if len(rows) > MAX_ROWS:
                raise BankFeedError("The file has too many lines.")
            if not any(v is not None for v in raw):
                continue
            cells = [_cell_text(v) for v in raw[:MAX_COLUMNS]]
            if any(c.strip() for c in cells):
                rows.append(cells)
                if head:
                    return rows
    except _NOT_A_WORKBOOK as exc:
        if isinstance(exc, BankFeedError):
            raise
        raise BankFeedError(_UNREADABLE) from exc
    finally:
        book.close()
    if len(rows) < 2:
        raise BankFeedError("The file needs a header row and at least one line.")
    return rows


def table_rows(imp: StatementImport) -> list[list[str]]:
    data = file_bytes(imp)
    if imp.kind == ImportKind.XLSX:
        return xlsx_rows(data)
    return csvfile._rows(csvfile.decode(data))


def headers_and_sample(imp: StatementImport, sample: int = 5):
    rows = table_rows(imp)
    headers = [clean_text(h, 60) or f"Column {i + 1}" for i, h in enumerate(rows[0])]
    return headers, [[clean_description(c, 60) for c in r] for r in rows[1 : 1 + sample]]


def _line_id(prefix: str, posted, amount, description, seen: dict, check: str = "") -> str:
    """The id csvfile has always given a line: a hash of date, amount and
    description plus how often that line already appeared in the file, so a
    re-imported file adds nothing twice and two identical deposits count."""
    key = f"{posted.isoformat()}|{amount}|{description.casefold()}"
    if check:
        key += f"|#{check}"  # two checks for the same amount on one day are two lines
    n = seen.get(key, 0)
    seen[key] = n + 1
    return f"{prefix}:{hashlib.sha256(f'{key}|{n}'.encode()).hexdigest()[:48]}"


def check_mapping(mapping: dict, columns: int) -> dict:
    out = {}
    for key, _label, _required in MAP_FIELDS:
        value = mapping.get(key)
        if value in (None, ""):
            continue
        if not isinstance(value, int) and not (isinstance(value, str) and value.isdigit()):
            raise BankFeedError("Choose the columns from the list.")
        out[key] = int(value)
    out["flip"] = bool(mapping.get("flip"))
    if mapping.get("date_format") in DATE_FORMAT_LABELS:
        out["date_format"] = mapping["date_format"]
    if "date" not in out or "description" not in out:
        raise BankFeedError("Choose the date and description columns.")
    money = ["amount"] if "amount" in out else ["debit", "credit"]
    if not all(k in out for k in money):
        raise BankFeedError("Choose the amount column, or both the debit and credit columns.")
    if "amount" in out:
        out.pop("debit", None)
        out.pop("credit", None)
    used = [v for k, v in out.items() if k not in ("flip", "date_format")]
    if any(c < 0 or c >= columns for c in used) or len(set(used)) != len(used):
        raise BankFeedError("Choose a different column for each part.")
    return out


# The date formats a bank file may use. A file's format is decided from the
# whole date column, never line by line (owner, 2026-11-29: "It's imperative
# we don't have them in the wrong months"): every date in the column must
# read in that one format; a column that two formats read differently (all
# days 12 or less: 03/04/2026) is shown with its interpretation and must be
# confirmed; a column no single format reads is refused.
DATE_FORMATS = (
    ("%Y-%m-%d", "year-month-day (2026-03-04)"),
    ("%Y/%m/%d", "year/month/day (2026/03/04)"),
    ("%Y%m%d", "yearmonthday (20260304)"),
    ("%m/%d/%Y", "month/day/year (03/04/2026 is March 4)"),
    ("%d/%m/%Y", "day/month/year (03/04/2026 is 3 April)"),
    ("%m/%d/%y", "month/day/2-digit year (03/04/26 is March 4)"),
    ("%d/%m/%y", "day/month/2-digit year (03/04/26 is 3 April)"),
    ("%m-%d-%Y", "month-day-year (03-04-2026 is March 4)"),
    ("%d-%m-%Y", "day-month-year (03-04-2026 is 3 April)"),
    ("%d.%m.%Y", "day.month.year (03.04.2026 is 3 April)"),
    ("%b %d, %Y", "month name (Mar 4, 2026)"),
    ("%d %b %Y", "day and month name (4 Mar 2026)"),
)
DATE_FORMAT_LABELS = dict(DATE_FORMATS)


def _read_date(fmt: str, text: str) -> datetime.date | None:
    try:
        return datetime.datetime.strptime(text, fmt).date()
    except ValueError:
        return None


@dataclass
class DateReading:
    fmt: str
    ambiguous: bool
    alternatives: list[str]
    example: str = ""
    example_read: datetime.date | None = None
    # The first rows left out for want of a readable date or amount, as
    # [row number, the row's text]: shown on the preview (B9), never guessed at.
    skipped_rows: list = field(default_factory=list)

    @property
    def label(self) -> str:
        return DATE_FORMAT_LABELS[self.fmt]


def detect_date_format(values: list[str], preferred: str | None = None) -> DateReading:
    """The one format the whole date column is written in. Raises
    BankFeedError for a column no single format reads (mixed formats)."""
    texts = [" ".join((v or "").split())[:30] for v in values]
    datelike = [t for t in texts if t and any(_read_date(f, t) for f, _ in DATE_FORMATS)]
    if not datelike:
        raise BankFeedError("No dates were found in the column chosen for the date.")
    fits = [f for f, _ in DATE_FORMATS if all(_read_date(f, t) for t in datelike)]
    if not fits:
        raise BankFeedError(
            "The date column mixes date formats (for example day/month and month/day, or "
            "two ways of writing the year), so the months cannot be trusted. Export the "
            "statement again from the bank, or fix the file, and import it again."
        )
    readings = {f: tuple(_read_date(f, t) for t in datelike) for f in fits}
    differ = [f for f in fits if readings[f] != readings[fits[0]]]
    chosen = preferred if preferred in fits else fits[0]
    alternatives = [f for f in fits if readings[f] != readings[chosen]]
    example = next((t for t in datelike if len({_read_date(f, t) for f in fits}) > 1), datelike[0])
    return DateReading(
        fmt=chosen,
        ambiguous=bool(differ),
        alternatives=alternatives,
        example=example,
        example_read=_read_date(chosen, example),
    )


# D-BANK-WAY: some banks print every amount without a sign and say in a column
# of its own whether it was money out or in.
_WAY_WORDS = {
    "debit": -1,
    "dr": -1,
    "withdrawal": -1,
    "credit": 1,
    "cr": 1,
    "deposit": 1,
}


def _way_column(body: list[list[str]], mapping: dict) -> int | None:
    """The one column, not chosen for anything else, whose cells say only
    DEBIT or CREDIT (DR/CR, Withdrawal/Deposit) on every line that has an
    amount, while no amount carries a minus sign. None when there is none."""
    used = {v for k, v in mapping.items() if k not in ("flip", "date_format")}
    with_amount = [r for r in body if r[mapping["amount"]].strip()]
    if not with_amount or any(
        r[mapping["amount"]].strip().startswith(("-", "(")) for r in with_amount
    ):
        return None
    found = [
        c
        for c in range(MAX_COLUMNS)
        if c not in used and all(r[c].strip().lower() in _WAY_WORDS for r in with_amount)
    ]
    return found[0] if len(found) == 1 else None


def parse_rows(rows: list[list[str]], mapping: dict, prefix: str):
    """(lines, rows skipped, the date reading). Rows without a date in the
    column's format or without an amount (totals, notes) are skipped and
    counted; nothing is ever given a date of its own."""
    mapping = check_mapping(mapping, max(len(r) for r in rows))
    body = [r + [""] * (MAX_COLUMNS - len(r)) for r in rows[1:]]
    reading = detect_date_format([r[mapping["date"]] for r in body], mapping.get("date_format"))
    out: list[Parsed] = []
    seen: dict = {}
    skipped = 0
    # Only the lines that will be read decide: a total without a date doesn't count.
    dated = [r for r in body if _read_date(reading.fmt, " ".join(r[mapping["date"]].split())[:30])]
    way = _way_column(dated, mapping) if "amount" in mapping else None
    for n, cells in enumerate(body, start=2):
        posted = _read_date(reading.fmt, " ".join(cells[mapping["date"]].split())[:30])
        try:
            if posted is None:
                raise BankFeedError("No date.")
            if "amount" in mapping:
                amount = exact_cents(cells[mapping["amount"]])
            else:
                debit = cells[mapping["debit"]].strip()
                credit = cells[mapping["credit"]].strip()
                if not debit and not credit:
                    raise BankFeedError("No amount.")
                amount = (exact_cents(credit) if credit else 0) - (
                    abs(exact_cents(debit)) if debit else 0
                )
        except BankFeedError:
            skipped += 1
            if len(reading.skipped_rows) < SKIPPED_SHOWN:
                text = clean_description(" | ".join(c.strip() for c in cells if c.strip()), 200)
                reading.skipped_rows.append([n, text])
            continue
        word = _WAY_WORDS.get(cells[way].strip().lower()) if way is not None else None
        if word is not None:
            amount = word * abs(amount)  # the column says which way, not the sign
        elif mapping["flip"]:
            amount = -amount
        balance = None
        if "balance" in mapping and cells[mapping["balance"]].strip():
            try:
                balance = exact_cents(cells[mapping["balance"]])
            except BankFeedError:
                balance = None
        check = clean_check_number(cells[mapping["check"]]) if "check" in mapping else ""
        description = clean_description(cells[mapping["description"]])
        out.append(
            Parsed(
                row=n,
                posted_on=posted,
                amount_cents=amount,
                description=description,
                bank_id=_line_id(prefix, posted, amount, description, seen, check),
                check_number=check,
                balance_cents=balance,
            )
        )
    if not out:
        raise BankFeedError("No lines with a date and an amount were found with those columns.")
    return out, skipped, reading


def later_balance_note(imp: StatementImport) -> str:
    """What the preview says about a file balance that was not taken (B6)."""
    found = (imp.mapping or {}).get("later_balance")
    if not found:
        return ""
    day = _iso(found[0])
    if day is None:
        return ""
    from core.money import format_cents

    last = f" ({imp.period_end:%B %-d, %Y})" if imp.period_end else ""
    return (
        f"The file's balance ({format_cents(found[1])}) is for {day:%B %-d, %Y}, after the "
        f"last day this file covers{last}, so it is not used as the closing balance. Type the "
        "statement's ending balance on Reconcile."
    )


def parse_ofx(imp: StatementImport, data: bytes) -> tuple[list[Parsed], int, BalanceInfo | None]:
    lines, skipped, balance, _end = _parse_ofx(imp, data)
    return lines, skipped, balance


def later_balance(
    balance: BalanceInfo | None, last_line: datetime.date, covered_end, chosen_end
) -> bool:
    """An OFX/QFX file's balance is often the account's balance on the day of the
    download, not at the end of the period the file covers (D-FILE-BALANCE-DAY; full
    review 2026-12-28, B6). True when it is dated after that period: after the file's
    own last day (DTEND) or the period the person chose; with neither, when it falls in
    a later month than the file's last line. Such a balance is not taken as the closing
    balance: lines between the period's end and its day are not in the file."""
    if balance is None:
        return False
    ends = [d for d in (covered_end, chosen_end) if d is not None]
    if ends:
        return balance.as_of > max(last_line, min(ends))
    return (balance.as_of.year, balance.as_of.month) > (last_line.year, last_line.month)


def _parse_ofx(imp: StatementImport, data: bytes):
    statement = ofx.parse(data)
    conn = imp.connection
    accounts = statement.accounts
    if len(accounts) > 1:
        same = [
            a for a in accounts if conn.account_last_four and a.last_four == conn.account_last_four
        ]
        if len(same) != 1:
            raise BankFeedError(
                "The file holds several accounts; add the last four digits to this account so "
                "the right one is imported."
            )
        accounts = same
    account = accounts[0]
    if conn.account_last_four and account.last_four and account.last_four != conn.account_last_four:
        raise BankFeedError(
            f"This file is for the account ending {account.last_four}, not "
            f"{conn.account_last_four}."
        )
    if not conn.account_last_four and account.last_four:
        conn.account_last_four = account.last_four  # the last four only (ofx.py keeps no more)
        conn.save(update_fields=["account_last_four"])
    lines = [
        Parsed(
            row=i + 1,
            posted_on=t.posted_on,
            amount_cents=t.amount_cents,
            description=t.description,
            bank_id=t.bank_id,
            check_number=clean_check_number(t.check_number),
        )
        for i, t in enumerate(account.transactions)
    ]
    if not lines:
        raise BankFeedError("The statement holds no transactions.")
    return lines, statement.skipped, account.balance, account.period_end


def _iso(value) -> datetime.date | None:
    try:
        return csvfile.parse_date(str(value or ""))
    except BankFeedError:
        return None


def parse_pdf_reading(result: dict) -> dict:
    """Gemini's proposal, checked: dates, exact cents, pages. Lines that
    cannot be read are counted (the balance check then shows them)."""
    start, end = _iso(result.get("period_start")), _iso(result.get("period_end"))
    figures = {}
    for key in ("opening_balance", "closing_balance"):
        try:
            figures[key] = exact_cents(result.get(key))
        except BankFeedError:
            figures[key] = None
    lines, skipped, seen = [], 0, {}
    for n, x in enumerate(result.get("lines") or [], start=1):
        posted = _iso(x.get("date"))
        try:
            amount = exact_cents(x.get("amount"))
        except BankFeedError:
            amount = None
        if posted is None or amount is None:
            skipped += 1
            continue
        page = x.get("page")
        page = (
            page
            if isinstance(page, int) and not isinstance(page, bool) and 0 < page < 1000
            else None
        )
        description = clean_description(x.get("description"))
        check = clean_check_number(x.get("check_number"))
        try:
            balance = exact_cents(x.get("balance")) if x.get("balance") not in (None, "") else None
        except BankFeedError:
            balance = None
        problem = ""
        if start is None or end is None:
            problem = "The statement period could not be read"
        elif not start <= posted <= end:
            problem = "Outside the statement period"
        lines.append(
            Parsed(
                row=n,
                page=page,
                posted_on=posted,
                amount_cents=amount,
                description=description,
                bank_id=_line_id("pdf", posted, amount, description, seen, check),
                check_number=check,
                balance_cents=balance,
                problem=problem,
            )
        )
    return {
        "period_start": start,
        "period_end": end,
        "opening": figures["opening_balance"],
        "closing": figures["closing_balance"],
        "lines": lines,
        "skipped": skipped,
        "last_four": last_four(result.get("account_last_four")),
    }


# --- Preview -----------------------------------------------------------------------------


def _repeats(conn, lines, taken=()) -> list[tuple[int | None, str]]:
    """For each line, the line already in the account it repeats and how
    ("same", "possible" or "") (D123, owner 2026-11-29).

    A duplicate is the same bank id, or the same account, posted date,
    amount, description and check number, counted: two identical $40 lines
    on one day in the file and one already in the books give one duplicate
    and one new line. The same amount and text on another date is never a
    duplicate. A line with the same date and amount as a SimpleFIN line
    whose text differs is a *possible* duplicate."""
    existing = BankTransaction.objects.filter(connection=conn, void__isnull=True)
    by_id = dict(
        existing.filter(bank_id__in=[x.bank_id for x in lines]).values_list("bank_id", "pk")
    )
    days = {x.posted_on for x in lines}
    by_text: dict = defaultdict(list)
    by_feed: dict = defaultdict(list)
    for pk, day, cents, text, check, source in (
        existing.filter(posted_on__in=days)
        .order_by("id")
        .values_list("pk", "posted_on", "amount_cents", "description", "check_number", "source")
    ):
        by_text[(day, cents, (text or "").casefold(), check or "")].append(pk)
        if source in (BankTransactionSource.SIMPLEFIN, BankTransactionSource.STRIPE_FA):
            by_feed[(day, cents)].append(pk)
    taken = set(taken)  # lines in the account already spoken for

    def take(pool):
        while pool:
            pk = pool.pop(0)
            if pk not in taken:
                taken.add(pk)
                return pk
        return None

    out: list[tuple[int | None, str]] = []
    for x in lines:
        dup = by_id.get(x.bank_id)
        if dup is not None and dup in taken:
            dup = None
        if dup is not None:
            taken.add(dup)
        else:
            key = (x.posted_on, x.amount_cents, x.description.casefold(), x.check_number)
            dup = take(by_text[key])
        out.append((dup, "same" if dup is not None else ""))
    # Only then the possible ones: a feed line that another line repeats exactly is
    # never taken by one that only has its date and amount.
    for i, x in enumerate(lines):
        if out[i][0] is None:
            dup = take(by_feed[(x.posted_on, x.amount_cents)])
            out[i] = (dup, "possible" if dup is not None else "")
    return out


def _store_preview(imp: StatementImport, lines: list[Parsed], skipped: int) -> None:
    """Replace the draft lines and flag duplicates (``_repeats``). They start
    unticked and are shown; a person decides each one."""
    imp.lines.all().delete()
    rows, dups = [], 0
    for x, (dup, kind) in zip(lines, _repeats(imp.connection, lines), strict=True):
        dups += dup is not None
        closed = _closed_problem(x.posted_on)
        rows.append(
            StatementImportLine(
                statement=imp,
                row=x.row,
                page=x.page,
                posted_on=x.posted_on,
                amount_cents=x.amount_cents,
                description=x.description,
                check_number=x.check_number,
                balance_cents=x.balance_cents,
                bank_id=x.bank_id,
                duplicate_of_id=dup,
                duplicate_kind=kind,
                problem=x.problem or closed,
                include=dup is None and not x.problem and not closed,
            )
        )
    StatementImportLine.objects.bulk_create(rows)
    imp.status = ImportStatus.PREVIEW
    imp.skipped = skipped
    imp.duplicates = dups
    imp.save(update_fields=["status", "skipped", "duplicates", "mapping"])


ARRIVED = (
    "Some of these lines came in since this preview was made (from the feed or another import). "
    "They are marked and unchecked now. Check them, then import."
)


def _arrived(imp: StatementImport) -> list[tuple]:
    """Ticked lines nobody was told repeat one: (line, the line in the account, how)."""
    every = list(imp.lines.all())
    return [
        (x, dup, kind)
        for x, (dup, kind) in zip(every, _repeats(imp.connection, every), strict=True)
        if x.include and not x.problem and x.duplicate_of_id is None and dup is not None
    ]


def recheck_repeats(imp: StatementImport) -> int:
    """Lines that came into the account since the preview was made (the same file
    uploaded twice, #650) are marked and unticked, for a person to decide."""
    with transaction.atomic():
        imp = _open(imp)
        found = _arrived(imp)
        for line, dup, kind in found:
            line.duplicate_of_id, line.duplicate_kind, line.include = dup, kind, False
            line.save(update_fields=["duplicate_of", "duplicate_kind", "include"])
        if found:
            imp.duplicates += len(found)
            imp.save(update_fields=["duplicates"])
    return len(found)


REOPENED = (
    "A month in this statement was reopened: its lines are checked now. Check them, then import."
)
CLOSED_MONTH = "In a closed month: the board reopens it first (Month and year close)"


def recheck_closed_months(imp: StatementImport) -> int:
    """A month may have closed since the preview was built (BUG-010): its
    ticked lines get the closed-month problem now, so the preview shows which ones
    and the commit is refused until they are unticked. One reopened since
    loses the problem, and its lines left out for it are ticked again unless
    they repeat a line that is here by now; returns how many."""
    ticked = 0
    with transaction.atomic():
        imp = _open(imp)
        reopened = [
            line
            for line in imp.lines.filter(problem=CLOSED_MONTH)
            if not _closed_problem(line.posted_on)
        ]
        found = {}
        if any(not line.include and line.duplicate_of_id is None for line in reopened):
            # Those about to be ticked first, so a line left out never uses up the one
            # they repeat (#592).
            back = {x.pk for x in reopened if not x.include and x.duplicate_of_id is None}
            every = sorted(imp.lines.all(), key=lambda x: x.pk not in back)
            # A line already marked keeps the one it repeats: no second line repeats it too.
            marked = {x.duplicate_of_id for x in every if x.duplicate_of_id is not None}
            every = [x for x in every if x.duplicate_of_id is None]
            again = _repeats(imp.connection, every, taken=marked)
            found = {x.pk: r for x, r in zip(every, again, strict=True)}
        for line in reopened:
            line.problem = ""
            if not line.include and line.duplicate_of_id is None:
                # Lines may have come in since the preview was built.
                line.duplicate_of_id, line.duplicate_kind = found[line.pk]
                if line.duplicate_of_id is None:
                    line.include = True
                    ticked += 1
                else:
                    imp.duplicates += 1
                    imp.save(update_fields=["duplicates"])
            line.save(update_fields=["problem", "include", "duplicate_of", "duplicate_kind"])
        # One a person left out stays as they left it, also once the month reopens.
        for line in imp.lines.filter(problem="", include=True):
            problem = _closed_problem(line.posted_on)
            if problem:
                line.problem = problem
                line.save(update_fields=["problem"])
    return ticked


def _closed_problem(day: datetime.date) -> str:
    from ledger.books.periods import is_closed

    if is_closed(day):
        return CLOSED_MONTH
    return ""


# --- What a person must see before importing ------------------------------------------------


def month_summary(imp: StatementImport) -> list[dict]:
    """Per month: the file's lines and total, what will be imported, and
    what the account already holds then (so a wrong-month file stands out)."""
    lines = list(imp.lines.all())
    months: dict = {}
    for x in lines:
        key = x.posted_on.replace(day=1)
        m = months.setdefault(
            key, {"month": key, "count": 0, "total": 0, "in_count": 0, "in_total": 0}
        )
        m["count"] += 1
        m["total"] += x.amount_cents
        if x.include:
            m["in_count"] += 1
            m["in_total"] += x.amount_cents
    for key, m in months.items():
        end = (key + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
        held = BankTransaction.objects.filter(
            connection=imp.connection, void__isnull=True, posted_on__range=(key, end)
        ).exclude(statement_import=imp)
        m["held_count"] = held.count()
        m["held_total"] = sum(held.values_list("amount_cents", flat=True))
        m["same_as_held"] = m["held_count"] >= 3 and (
            m["held_count"] == m["count"] or m["held_total"] == m["total"]
        )
    return [months[k] for k in sorted(months)]


def warnings(imp: StatementImport) -> list[str]:
    """What a person confirms explicitly before importing (none blocks)."""
    out: list[str] = []
    lines = list(imp.lines.all())
    if not lines:
        return out
    first, last = min(x.posted_on for x in lines), max(x.posted_on for x in lines)
    start = imp.chosen_start or (imp.period_start if imp.kind == ImportKind.PDF else None)
    end = imp.chosen_end or (imp.period_end if imp.kind == ImportKind.PDF else None)
    if start and end:
        outside = [x for x in lines if not start <= x.posted_on <= end]
        if outside:
            out.append(
                f"{len(outside)} line(s) are dated outside the statement period you chose "
                f"({start:%b %-d, %Y} to {end:%b %-d, %Y}): is this the right file?"
            )
    held = BankTransaction.objects.filter(
        connection=imp.connection, void__isnull=True, posted_on__range=(first, last)
    ).exclude(statement_import=imp)
    if held.exists():
        out.append(
            f"The account already has {held.count()} line(s) between {first:%b %-d, %Y} and "
            f"{last:%b %-d, %Y} (from the feed or an earlier import): this file overlaps them."
        )
    for m in month_summary(imp):
        if m["same_as_held"]:
            out.append(
                f"{m['month']:%B %Y} already has {m['held_count']} line(s) totaling "
                f"{_money(m['held_total'])} for this account, like this file: likely the same "
                "statement twice."
            )
    dups = sum(1 for x in lines if x.duplicate_of_id)
    if dups and dups * 2 >= len(lines):
        out.append(f"{dups} of {len(lines)} lines look like lines already in the books.")
    if imp.mapping.get("date_ambiguous"):
        example = imp.mapping.get("date_example") or ["", ""]
        out.append(
            "The dates could be read two ways. They are read as "
            f"{DATE_FORMAT_LABELS.get(imp.mapping.get('date_format'), '')}: "
            f"{example[0]} is {example[1]}. Choose the columns again to change it."
        )
    return out


def _money(cents: int) -> str:
    from core.money import format_cents

    return format_cents(cents)


def _open(imp: StatementImport) -> StatementImport:
    imp = StatementImport.objects.select_for_update().get(pk=imp.pk)
    if imp.status in (ImportStatus.COMMITTED, ImportStatus.DISCARDED):
        raise BankFeedError("This import is finished and can no longer change.")
    return imp


def start(
    conn, upload, *, actor, request=None, chosen_start=None, chosen_end=None, made=None
) -> StatementImport:
    """Store the uploaded statement as evidence and read what can be read
    straight away (OFX, PDF, a CSV or Excel file with remembered columns).
    ``made``: told of the import in the transaction that stores it."""
    from documents.services import DocumentError

    require(actor, "bank_feed.import")
    if conn.status == BankConnectionStatus.DISCONNECTED:
        raise BankFeedError("This account is disconnected.")
    name = (getattr(upload, "name", "") or "").lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    if ext not in ALLOWED:
        raise BankFeedError("Choose a CSV, Excel (.xlsx), OFX, QFX or PDF statement.")
    if upload.size > MAX_BYTES[ext]:
        raise BankFeedError("The file is too large for a bank statement.")
    from core import ai

    if ext == "pdf" and ai.papers_stopped():
        raise BankFeedError(
            f"{ai.NOT_CONFIRMED} Until then, download the statement as CSV or Excel from the "
            "bank's website and import that."
        )
    if ext == "pdf" and not ai_ready():
        raise BankFeedError(
            "Reading a PDF statement needs the Gemini key: a sysadmin adds it on "
            "Keys and connections (Reading documents, Gemini). Until then, download the "
            "statement as CSV or Excel from the bank's website and import that."
        )
    kind = ImportKind.OFX if ext in ("ofx", "qfx") else ext
    from documents.attachments import attach

    with transaction.atomic():
        if chosen_start and chosen_end and chosen_end < chosen_start:
            raise BankFeedError("The statement period ends before it starts.")
        imp = StatementImport.objects.create(
            connection=conn,
            kind=kind,
            uploaded_by=actor,
            chosen_start=chosen_start,
            chosen_end=chosen_end,
        )
        try:
            attach(imp, upload, actor=actor, label=EVIDENCE_LABEL, allowed={ext}, request=request)
        except DocumentError as exc:
            raise BankFeedError(str(exc)) from exc
        if made is not None:
            made(imp)
    record_event(
        "bank_feed.import_started",
        actor=_user(actor),
        request=request,
        target=imp,
        metadata={"connection_id": conn.pk, "import_id": imp.pk, "kind": kind},
    )
    if not scan_clean(imp):
        # Scanner unavailable (the rescan is queued): read it once it is clean
        # (``read_when_scanned``), never before (EXP-002).
        return StatementImport.objects.get(pk=imp.pk)
    if kind == ImportKind.PDF:
        # Gemini can take two minutes: the worker reads it while the review
        # page shows "Waiting for Gemini…" (owner 2026-12-04).
        queue_read(imp, actor=actor)
        return StatementImport.objects.get(pk=imp.pk)
    try:
        _read(imp, actor=actor)
    except BankFeedError:
        # Nothing in it can be read, so no unfinished import is left behind.
        discard(imp, actor=actor, request=request)
        raise
    return StatementImport.objects.get(pk=imp.pk)


def waiting_for_scan(imp: StatementImport) -> bool:
    """Uploaded, not read yet, and the scan is not clean."""
    return imp.status == ImportStatus.MAPPING and not imp.mapping and not scan_clean(imp)


def read_when_scanned(imp: StatementImport, *, actor) -> bool:
    """The review page: an import left unread at upload because its scan was
    not clean is read now that it is. True when it was read."""
    require(actor, "bank_feed.import")
    if imp.status != ImportStatus.MAPPING or imp.mapping or imp.lines.exists():
        return False
    if (
        imp.kind in (ImportKind.CSV, ImportKind.XLSX)
        and not StatementMapping.objects.filter(connection=imp.connection, kind=imp.kind).exists()
    ):
        return False  # nothing remembered: the person chooses the columns
    if not scan_clean(imp):
        return False
    if imp.kind == ImportKind.PDF:
        queue_read(imp, actor=actor)  # on the worker; the page shows its progress
        return False
    _read(imp, actor=actor)
    return True


READ_RUN = "ledger.bank_statement_read"


def queue_read(imp: StatementImport, *, actor):
    """Ask the worker to read a PDF statement with Gemini. One run per
    import, so a reload or a second press finds the same one (a failed read
    is tried again). ``(run, created)``."""
    from django.urls import reverse

    from core import background

    require(actor, "bank_feed.import")
    return background.start(
        READ_RUN,
        actor=actor,
        key=str(imp.pk),
        params={"import_id": imp.pk},
        page=reverse("bank_import_review", args=[imp.pk]),
    )


def read_run(imp: StatementImport):
    from core import background

    return background.find(READ_RUN, str(imp.pk)) if imp.kind == ImportKind.PDF else None


def read_on_worker(imp: StatementImport, *, actor) -> str:
    """The worker's read of a queued PDF statement. A statement that cannot
    be read is discarded (as at upload) and the reason raised."""
    require(actor, "bank_feed.import")
    if imp.status != ImportStatus.MAPPING or imp.lines.exists():
        return "The statement was already read."
    try:
        _read(imp, actor=actor)
    except BankFeedError:
        discard(imp, actor=actor)
        raise
    imp.refresh_from_db()
    return f"Read {imp.lines.count()} line(s) from the statement: check them and import."


def _read(imp: StatementImport, *, actor) -> None:
    reading = None
    if imp.kind == ImportKind.PDF:
        # Gemini is asked outside the transaction (it can take a minute).
        from core import ai

        try:
            reading = parse_pdf_reading(ai.read_bank_statement(file_bytes(imp)))
        except ai.AIError as exc:
            if ai.papers_stopped():
                raise BankFeedError(f"{exc} Until then, import a CSV or Excel file.") from exc
            raise BankFeedError(f"{exc} Try again, or import a CSV or Excel file instead.") from exc
        if not reading["lines"]:
            raise BankFeedError("No transactions could be read from the PDF.")
    with transaction.atomic():
        imp = _open(imp)
        if imp.kind in (ImportKind.CSV, ImportKind.XLSX):
            remembered = StatementMapping.objects.filter(
                connection=imp.connection, kind=imp.kind
            ).first()
            rows = table_rows(imp)
            if remembered is not None:
                try:
                    lines, skipped, reading = parse_rows(rows, remembered.mapping, imp.kind)
                except BankFeedError:
                    return  # the columns changed: the person chooses them again
                imp.mapping = _with_reading(remembered.mapping, reading)
                _store_preview(imp, lines, skipped)
            return
        if imp.kind == ImportKind.OFX:
            lines, skipped, balance, covered_end = _parse_ofx(imp, file_bytes(imp))
            imp.period_start = min(x.posted_on for x in lines)
            imp.period_end = max(x.posted_on for x in lines)
            if later_balance(balance, imp.period_end, covered_end, imp.chosen_end):
                # Not the period's closing balance (B6): shown on the preview, and the
                # person types the statement's ending balance on Reconcile.
                imp.mapping = {"later_balance": [balance.as_of.isoformat(), balance.balance_cents]}
            elif balance is not None:
                imp.period_end = max(imp.period_end, balance.as_of)
                imp.closing_cents = balance.balance_cents
            imp.save(update_fields=["period_start", "period_end", "closing_cents"])
            _store_preview(imp, lines, skipped)
            return
        imp.period_start = reading["period_start"]
        imp.period_end = reading["period_end"]
        imp.opening_cents = reading["opening"]
        imp.closing_cents = reading["closing"]
        imp.mapping = {"account_last_four": reading["last_four"]}
        imp.save(update_fields=["period_start", "period_end", "opening_cents", "closing_cents"])
        _store_preview(imp, reading["lines"], reading["skipped"])


def _with_reading(mapping: dict, reading) -> dict:
    return {
        **mapping,
        "skipped_rows": reading.skipped_rows,
        "date_format": reading.fmt,
        "date_ambiguous": reading.ambiguous,
        "date_example": [reading.example, f"{reading.example_read:%B %-d, %Y}"],
    }


def set_mapping(imp: StatementImport, mapping: dict, *, actor, request=None) -> StatementImport:
    """Read a CSV or Excel file with the chosen columns, remember them for
    the account, and show the preview."""
    require(actor, "bank_feed.import")
    if imp.kind not in (ImportKind.CSV, ImportKind.XLSX):
        raise BankFeedError("Only CSV and Excel files have columns to choose.")
    with transaction.atomic():
        imp = _open(imp)
        lines, skipped, reading = parse_rows(table_rows(imp), mapping, imp.kind)
        clean = check_mapping(mapping, MAX_COLUMNS)
        clean["date_format"] = reading.fmt
        imp.mapping = _with_reading(clean, reading)
        StatementMapping.objects.update_or_create(
            connection=imp.connection,
            kind=imp.kind,
            defaults={
                "mapping": clean,
                "updated_by": _user(actor),
                "updated_at": timezone.now(),
            },
        )
        _store_preview(imp, lines, skipped)
    return imp


def set_included(imp: StatementImport, line_ids, *, actor) -> None:
    """Exactly the given lines are imported (the preview's ticks)."""
    require(actor, "bank_feed.import")
    wanted = {int(i) for i in line_ids}
    with transaction.atomic():
        imp = _open(imp)
        for line in imp.lines.all():
            include = line.pk in wanted
            if include != line.include:
                line.include = include
                # Left out by a person, not by the closed month: it stays out when
                # the month reopens (recheck_closed_months).
                if not include and line.problem == CLOSED_MONTH:
                    line.problem = ""
                line.save(update_fields=["include", "problem"])


def set_figures(
    imp: StatementImport, *, period_start, period_end, opening_cents, closing_cents, actor
) -> None:
    """A person corrects what the PDF reading took as the statement's
    period and balances (read from the PDF itself); line checks rerun."""
    require(actor, "bank_feed.import")
    if imp.kind != ImportKind.PDF:
        raise BankFeedError("Only a PDF statement has these figures to check.")
    if period_start and period_end and period_end < period_start:
        raise BankFeedError("The period ends before it starts.")
    with transaction.atomic():
        imp = _open(imp)
        imp.period_start, imp.period_end = period_start, period_end
        imp.opening_cents, imp.closing_cents = opening_cents, closing_cents
        imp.missing_marked_by, imp.missing_note = None, ""
        imp.save()
        for line in imp.lines.all():
            if period_start is None or period_end is None:
                problem = "The statement period could not be read"
            elif not period_start <= line.posted_on <= period_end:
                problem = "Outside the statement period"
            else:
                problem = ""
            # Only a line that would be imported: one a person left out stays out
            # when its month reopens (recheck_closed_months).
            if not problem and (line.include or line.problem == CLOSED_MONTH):
                problem = _closed_problem(line.posted_on)
            if problem != line.problem:
                line.problem = problem
                line.include = line.include and not problem
                line.save(update_fields=["problem", "include"])


def mark_missing(imp: StatementImport, *, note: str, actor, request=None) -> None:
    """A person records that the statement lists lines the reading missed (or
    that the difference is otherwise explained), so it may be imported."""
    require(actor, "bank_feed.import")
    note = clean_text(note, 300)
    if len(note) < 5:
        raise BankFeedError("Say which lines are missing, or why the difference is right.")
    with transaction.atomic():
        imp = _open(imp)
        imp.missing_marked_by = _user(actor)
        imp.missing_note = note
        imp.save(update_fields=["missing_marked_by", "missing_note"])
    record_event(
        "bank_feed.import_missing_marked",
        actor=_user(actor),
        request=request,
        target=imp,
        metadata={"import_id": imp.pk, "difference": balance_check(imp)["difference"]},
    )


def balance_check(imp: StatementImport) -> dict:
    """PDF statements: opening + the statement's lines = closing. The lines
    on the statement are those included and those left out as duplicates
    (they are on the statement, already in the books)."""
    if imp.kind != ImportKind.PDF:
        return {"applies": False, "ok": True, "difference": 0}
    lines = list(imp.lines.all())
    total = sum(x.amount_cents for x in lines if x.include or x.duplicate_of_id)
    if imp.opening_cents is None or imp.closing_cents is None:
        return {"applies": True, "ok": False, "difference": None, "total": total}
    expected = imp.opening_cents + total
    difference = imp.closing_cents - expected
    return {
        "applies": True,
        "ok": difference == 0,
        "difference": difference,
        "total": total,
        "expected": expected,
    }


def problems(imp: StatementImport) -> list[str]:
    """Why the import cannot be confirmed yet ([] when it can)."""
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    out = []
    if imp.status != ImportStatus.PREVIEW:
        out.append("Choose the columns first." if imp.status == ImportStatus.MAPPING else "Done.")
        return out
    att = evidence(imp)
    if att is None or not scan_allows_download(current_scan(att)):
        out.append("The file has not passed the malware scan yet; try again in a few minutes.")
    if imp.lines.filter(include=True).exclude(problem="").exists():
        out.append("A checked line has a problem (shown beside it): uncheck it or fix the period.")
    read_four = (imp.mapping or {}).get("account_last_four") or ""
    if (
        read_four
        and imp.connection.account_last_four
        and read_four != imp.connection.account_last_four
    ):
        out.append(
            f"The statement is for the account ending {read_four}, not "
            f"{imp.connection.account_last_four}: choose the right account and upload it again."
        )
    check = balance_check(imp)
    if check["applies"]:
        if imp.period_start is None or imp.period_end is None:
            out.append("Enter the statement period, as printed on the statement.")
        if check["difference"] is None:
            out.append("Enter the opening and closing balances, as printed on the statement.")
        elif not check["ok"] and not imp.missing_marked_by_id:
            out.append(
                "The lines do not add up to the closing balance. Check the lines and the "
                "balances against the PDF, or record which lines are missing."
            )
    return out


def commit(imp: StatementImport, *, actor, request=None, confirm_warnings: bool = False) -> dict:
    """A person confirms the preview: the included lines are stored as one
    append-only batch. Warnings (wrong period, overlap, mostly duplicates,
    dates read one of two ways) must be confirmed explicitly."""
    from documents.add_document import record_saved
    from ledger.bankfeeds import services
    from ledger.bankfeeds.models import ImportBatch

    require(actor, "bank_feed.import")
    if recheck_closed_months(imp):
        raise BankFeedError(REOPENED)
    if recheck_repeats(imp):
        raise BankFeedError(ARRIVED)
    with transaction.atomic():
        # The lock month close takes: no month closes while the lines go in.
        AccountingSetup.objects.select_for_update().get(pk=AccountingSetup.get().pk)
        imp = _open(imp)
        blocked = problems(imp)
        if blocked:
            raise BankFeedError(" ".join(blocked))
        warned = warnings(imp)
        if warned and not confirm_warnings:
            raise BankFeedError(
                "Check the warnings above and check that you have, then import: " + " ".join(warned)
            )
        lines = list(imp.lines.filter(include=True, problem=""))
        # BUG-010: the preview's flags may be days old; never trust them.
        if any(_closed_problem(x.posted_on) for x in lines):
            raise BankFeedError(
                "A checked line is in a month closed since the preview: uncheck it, or the board "
                "reopens the month first (Month and year close)."
            )
        if _arrived(imp):  # another import finished in between
            raise BankFeedError(ARRIVED)
        live = set(
            BankTransaction.objects.filter(
                connection=imp.connection, bank_id__in=[x.bank_id for x in lines]
            ).values_list("bank_id", flat=True)
        )
        infos = []
        for x in lines:
            bank_id = x.bank_id
            if bank_id in live:
                # A person included a line flagged as already in the books: it
                # is a separate transaction, so it gets its own id.
                bank_id = f"{bank_id[:230]}~i{imp.pk}-{x.row}"
            infos.append(
                TransactionInfo(
                    bank_id=bank_id,
                    posted_on=x.posted_on,
                    amount_cents=x.amount_cents,
                    description=x.description,
                    check_number=x.check_number,
                )
            )
        source = SOURCE[imp.kind]
        new, seen = services.store_lines(
            imp.connection, infos, source=source, actor=actor, statement=imp
        )
        balance = _closing_balance(imp, lines)
        if balance is not None:
            services.store_balance(imp.connection, balance, source, statement=imp)
        stored = list(
            BankTransaction.objects.filter(statement_import=imp).values_list(
                "posted_on", "amount_cents"
            )
        )
        att = evidence(imp)
        ImportBatch.objects.create(
            statement=imp,
            connection=imp.connection,
            sha256=att.sha256 if att else "",
            line_count=len(stored),
            money_in_cents=sum(c for _d, c in stored if c > 0),
            money_out_cents=sum(c for _d, c in stored if c < 0),
            first_date=min((d for d, _c in stored), default=None),
            last_date=max((d for d, _c in stored), default=None),
            warnings=warned,
            committed_by=_user(actor),
        )
        conn = imp.connection
        imp.status = ImportStatus.COMMITTED
        imp.committed_by = _user(actor)
        imp.committed_at = timezone.now()
        imp.new_lines = new
        imp.save(update_fields=["status", "committed_by", "committed_at", "new_lines"])
        record_saved(imp, actor=_user(actor), request=request)
    if new:
        services._apply_coding_rules()
    record_event(
        "bank_feed.imported",
        actor=_user(actor),
        request=request,
        target=conn,
        metadata={
            "connection_id": conn.pk,
            "import_id": imp.pk,
            "source": source,
            "new": new,
            "seen": seen,
            "skipped": imp.skipped,
            "duplicates": imp.duplicates,
        },
    )
    return {"new": new, "seen": seen, "skipped": imp.skipped, "duplicates": imp.duplicates}


def _oldest_first(rows) -> bool | None:
    """Whether the file lists its lines oldest first. Lines all of one day say
    nothing by their dates: their running balance decides, or nothing does."""
    if rows[0].posted_on != rows[-1].posted_on:
        return rows[0].posted_on < rows[-1].posted_on
    if any(r.balance_cents is None for r in rows):
        return None
    pairs = list(itertools.pairwise(rows))
    down = all(a.balance_cents + b.amount_cents == b.balance_cents for a, b in pairs)
    up = all(b.balance_cents + a.amount_cents == a.balance_cents for a, b in pairs)
    return down if down != up else None


def _closing_balance(imp: StatementImport, lines) -> BalanceInfo | None:
    """The balance the statement shows at its end: a PDF's or OFX's closing
    balance; for CSV and Excel the balance column of the last day's last
    line, when the file's order makes that line clear."""
    if imp.closing_cents is not None and imp.period_end is not None:
        return BalanceInfo(imp.period_end, imp.closing_cents)
    rows = list(imp.lines.all().order_by("row"))
    with_balance = [r for r in rows if r.balance_cents is not None]
    if not with_balance or len(rows) < 2:
        return None
    last_day = max(r.posted_on for r in rows)
    ascending = _oldest_first(rows)
    if ascending is None:
        return None
    edge = rows[-1] if ascending else rows[0]
    if edge.posted_on != last_day or edge.balance_cents is None:
        return None
    return BalanceInfo(last_day, edge.balance_cents)


def discard(imp: StatementImport, *, actor, request=None) -> None:
    require(actor, "bank_feed.import")
    with transaction.atomic():
        imp = _open(imp)
        imp.status = ImportStatus.DISCARDED
        imp.save(update_fields=["status"])
        imp.lines.all().delete()
    record_event(
        "bank_feed.import_discarded",
        actor=_user(actor),
        request=request,
        target=imp,
        metadata={"import_id": imp.pk},
    )


def recent(limit: int = 10):
    return StatementImport.objects.select_related("connection")[:limit]
