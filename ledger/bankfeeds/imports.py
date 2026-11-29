"""Statement import with a preview (D113): CSV, Excel (XLSX), OFX/QFX and PDF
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
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import SYSTEM, require
from ledger.bankfeeds import csvfile, ofx
from ledger.bankfeeds.base import (
    BalanceInfo,
    BankFeedError,
    TransactionInfo,
    clean_description,
    clean_text,
    exact_cents,
)
from ledger.bankfeeds.models import (
    ImportKind,
    ImportStatus,
    StatementImport,
    StatementImportLine,
    StatementMapping,
)
from ledger.models import BankConnectionStatus, BankTransaction, BankTransactionSource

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

    return bool(ai.api_key())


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


def file_bytes(imp: StatementImport) -> bytes:
    att = evidence(imp)
    if att is None:
        raise BankFeedError("The statement file is missing.")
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
        cents = exact.quantize(Decimal("0.01"))
        return format(cents if abs(exact - cents) < Decimal("0.00000001") else exact, "f")
    return str(value)[:500]


def xlsx_rows(data: bytes) -> list[list[str]]:
    """The first sheet's rows as text (header first), capped."""
    import zipfile

    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError, TypeError) as exc:
        raise BankFeedError("The file is not a readable Excel workbook.") from exc
    try:
        sheet = book.worksheets[0] if book.worksheets else None
        if sheet is None:
            raise BankFeedError("The workbook has no sheet.")
        rows: list[list[str]] = []
        for raw in sheet.iter_rows(values_only=True, max_col=MAX_COLUMNS):
            if len(rows) > MAX_ROWS:
                raise BankFeedError("The file has too many lines.")
            cells = [_cell_text(v) for v in raw[:MAX_COLUMNS]]
            if any(c.strip() for c in cells):
                rows.append(cells)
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


def _line_id(prefix: str, posted, amount, description, seen: dict) -> str:
    """The id csvfile has always given a line: a hash of date, amount and
    description plus how often that line already appeared in the file, so a
    re-imported file adds nothing twice and two identical deposits count."""
    key = f"{posted.isoformat()}|{amount}|{description.casefold()}"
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
    if "date" not in out or "description" not in out:
        raise BankFeedError("Choose the date and description columns.")
    money = ["amount"] if "amount" in out else ["debit", "credit"]
    if not all(k in out for k in money):
        raise BankFeedError("Choose the amount column, or both the debit and credit columns.")
    if "amount" in out:
        out.pop("debit", None)
        out.pop("credit", None)
    used = [v for k, v in out.items() if k != "flip"]
    if any(c < 0 or c >= columns for c in used) or len(set(used)) != len(used):
        raise BankFeedError("Choose a different column for each part.")
    return out


def parse_rows(rows: list[list[str]], mapping: dict, prefix: str) -> tuple[list[Parsed], int]:
    """(lines, rows skipped). Rows without a valid date or amount (totals,
    notes) are skipped and counted."""
    mapping = check_mapping(mapping, max(len(r) for r in rows))
    out: list[Parsed] = []
    seen: dict = {}
    skipped = 0
    for n, row in enumerate(rows[1:], start=2):
        cells = row + [""] * (MAX_COLUMNS - len(row))
        try:
            posted = csvfile.parse_date(cells[mapping["date"]])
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
            continue
        if mapping["flip"]:
            amount = -amount
        balance = None
        if "balance" in mapping and cells[mapping["balance"]].strip():
            try:
                balance = exact_cents(cells[mapping["balance"]])
            except BankFeedError:
                balance = None
        check = clean_text(cells[mapping["check"]], 12) if "check" in mapping else ""
        description = clean_description(cells[mapping["description"]])
        out.append(
            Parsed(
                row=n,
                posted_on=posted,
                amount_cents=amount,
                description=description,
                bank_id=_line_id(prefix, posted, amount, description, seen),
                check_number=check if check.isdigit() else "",
                balance_cents=balance,
            )
        )
    if not out:
        raise BankFeedError("No lines with a date and an amount were found with those columns.")
    return out, skipped


def parse_ofx(imp: StatementImport, data: bytes) -> tuple[list[Parsed], int, BalanceInfo | None]:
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
            check_number=t.check_number if t.check_number.isdigit() else "",
        )
        for i, t in enumerate(account.transactions)
    ]
    if not lines:
        raise BankFeedError("The statement holds no transactions.")
    return lines, statement.skipped, account.balance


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
        check = clean_text(x.get("check_number"), 12)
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
                bank_id=_line_id("pdf", posted, amount, description, seen),
                check_number=check if check.isdigit() else "",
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
    }


# --- Preview -----------------------------------------------------------------------------


def _store_preview(imp: StatementImport, lines: list[Parsed], skipped: int) -> None:
    """Replace the draft lines and flag duplicates."""
    imp.lines.all().delete()
    conn = imp.connection
    existing = BankTransaction.objects.filter(connection=conn)
    by_id = dict(
        existing.filter(bank_id__in=[x.bank_id for x in lines]).values_list("bank_id", "pk")
    )
    days = {x.posted_on for x in lines}
    by_text: dict = defaultdict(list)
    by_feed: dict = defaultdict(list)
    for pk, day, cents, text, source in existing.filter(posted_on__in=days).values_list(
        "pk", "posted_on", "amount_cents", "description", "source"
    ):
        if pk in by_id.values():
            continue
        by_text[(day, cents, (text or "").casefold())].append(pk)
        if source == BankTransactionSource.SIMPLEFIN:
            by_feed[(day, cents)].append(pk)
    taken: set[int] = set()

    def take(pool):
        while pool:
            pk = pool.pop(0)
            if pk not in taken:
                taken.add(pk)
                return pk
        return None

    rows, dups = [], 0
    for x in lines:
        dup = by_id.get(x.bank_id)
        if dup is None:
            dup = take(by_text[(x.posted_on, x.amount_cents, x.description.casefold())])
        if dup is None:
            dup = take(by_feed[(x.posted_on, x.amount_cents)])
        dups += dup is not None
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
                problem=x.problem,
                include=dup is None and not x.problem,
            )
        )
    StatementImportLine.objects.bulk_create(rows)
    imp.status = ImportStatus.PREVIEW
    imp.skipped = skipped
    imp.duplicates = dups
    imp.save(update_fields=["status", "skipped", "duplicates"])


def _open(imp: StatementImport) -> StatementImport:
    imp = StatementImport.objects.select_for_update().get(pk=imp.pk)
    if imp.status in (ImportStatus.COMMITTED, ImportStatus.DISCARDED):
        raise BankFeedError("This import is finished and can no longer change.")
    return imp


def start(conn, upload, *, actor, request=None) -> StatementImport:
    """Store the uploaded statement as evidence and read what can be read
    straight away (OFX, PDF, a CSV or Excel file with remembered columns)."""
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
    if ext == "pdf" and not ai_ready():
        raise BankFeedError(
            "Reading a PDF statement needs the Gemini key: a sysadmin adds it on System status "
            "→ Keys and connections (Reading documents, Gemini). Until then, download the "
            "statement as CSV or Excel from the bank's website and import that."
        )
    kind = ImportKind.OFX if ext in ("ofx", "qfx") else ext
    from documents.attachments import attach

    with transaction.atomic():
        imp = StatementImport.objects.create(connection=conn, kind=kind, uploaded_by=actor)
        try:
            attach(imp, upload, actor=actor, label=EVIDENCE_LABEL, allowed={ext}, request=request)
        except DocumentError as exc:
            raise BankFeedError(str(exc)) from exc
    record_event(
        "bank_feed.import_started",
        actor=_user(actor),
        request=request,
        target=imp,
        metadata={"connection_id": conn.pk, "import_id": imp.pk, "kind": kind},
    )
    try:
        _read(imp, actor=actor)
    except BankFeedError:
        if kind != ImportKind.CSV and kind != ImportKind.XLSX:
            discard(imp, actor=actor, request=request)
        raise
    return imp


def _read(imp: StatementImport, *, actor) -> None:
    reading = None
    if imp.kind == ImportKind.PDF:
        # Gemini is asked outside the transaction (it can take a minute).
        from core import ai

        try:
            reading = parse_pdf_reading(ai.read_bank_statement(file_bytes(imp)))
        except ai.AIError as exc:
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
                    lines, skipped = parse_rows(rows, remembered.mapping, imp.kind)
                except BankFeedError:
                    return  # the columns changed: the person chooses them again
                imp.mapping = remembered.mapping
                imp.save(update_fields=["mapping"])
                _store_preview(imp, lines, skipped)
            return
        if imp.kind == ImportKind.OFX:
            lines, skipped, balance = parse_ofx(imp, file_bytes(imp))
            imp.period_start = min(x.posted_on for x in lines)
            imp.period_end = max(x.posted_on for x in lines)
            if balance is not None:
                imp.period_end = max(imp.period_end, balance.as_of)
                imp.closing_cents = balance.balance_cents
            imp.save(update_fields=["period_start", "period_end", "closing_cents"])
            _store_preview(imp, lines, skipped)
            return
        imp.period_start = reading["period_start"]
        imp.period_end = reading["period_end"]
        imp.opening_cents = reading["opening"]
        imp.closing_cents = reading["closing"]
        imp.save(update_fields=["period_start", "period_end", "opening_cents", "closing_cents"])
        _store_preview(imp, reading["lines"], reading["skipped"])


def set_mapping(imp: StatementImport, mapping: dict, *, actor, request=None) -> StatementImport:
    """Read a CSV or Excel file with the chosen columns, remember them for
    the account, and show the preview."""
    require(actor, "bank_feed.import")
    if imp.kind not in (ImportKind.CSV, ImportKind.XLSX):
        raise BankFeedError("Only CSV and Excel files have columns to choose.")
    with transaction.atomic():
        imp = _open(imp)
        lines, skipped = parse_rows(table_rows(imp), mapping, imp.kind)
        clean = check_mapping(mapping, MAX_COLUMNS)
        imp.mapping = clean
        imp.save(update_fields=["mapping"])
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
                line.save(update_fields=["include"])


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
        out.append("A ticked line has a problem (shown beside it): untick it or fix the period.")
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


def commit(imp: StatementImport, *, actor, request=None) -> dict:
    """A person confirms the preview: the included lines are stored."""
    from ledger.bankfeeds import services

    require(actor, "bank_feed.import")
    with transaction.atomic():
        imp = _open(imp)
        blocked = problems(imp)
        if blocked:
            raise BankFeedError(" ".join(blocked))
        lines = list(imp.lines.filter(include=True, problem=""))
        infos = [
            TransactionInfo(
                bank_id=x.bank_id,
                posted_on=x.posted_on,
                amount_cents=x.amount_cents,
                description=x.description,
                check_number=x.check_number,
            )
            for x in lines
        ]
        source = SOURCE[imp.kind]
        new, seen = services.store_lines(
            imp.connection, infos, source=source, actor=actor, statement=imp
        )
        balance = _closing_balance(imp, lines)
        if balance is not None:
            services.store_balance(imp.connection, balance, source)
        conn = imp.connection
        imp.status = ImportStatus.COMMITTED
        imp.committed_by = _user(actor)
        imp.committed_at = timezone.now()
        imp.new_lines = new
        imp.save(update_fields=["status", "committed_by", "committed_at", "new_lines"])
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
    ascending = rows[0].posted_on <= rows[-1].posted_on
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
