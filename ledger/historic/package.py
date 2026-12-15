"""Reading and checking a historic data package, exchange format v2 (and v1,
still accepted) (D129, D139, docs/historic-import-format.md: the contract,
followed exactly).

Pure: no database. ``read(data, kind)`` refuses a package whose manifest does
not match (``PackageError``: format, version, a file's row count or SHA-256),
and returns the rows with every row-level problem (a bad month, an amount
without exactly two decimal places, a value that looks like an email address
or a phone number...) for the preview; a package with problems cannot be
imported. Income and expense lines may carry a minus sign (a credit or
reversal of the category, never zero, D139); transfers stay positive.
``month_table`` and ``continuity`` are the spec's checks, used by
the preview on the package and by the insights on the stored layer.

Nothing here logs or audits a value: problems name the file, the line and
the column, never what was written in it.
"""

from __future__ import annotations

import csv
import datetime
import hashlib
import io
import json
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

FORMAT = "hoa-historic"
VERSION = 2  # the version the portal writes (template, demo)
VERSIONS = (1, 2)  # the versions it reads
# The manifest's reporting basis (version 2, required). A version 1 package
# states none: its months carry "not stated" (D139).
ACCRUAL, MODIFIED_CASH, NOT_STATED = "accrual", "modified_cash", "not_stated"
BASES = (ACCRUAL, MODIFIED_CASH)
BASIS_LABELS = {
    ACCRUAL: "Accrual basis",
    MODIFIED_CASH: "Modified cash basis",
    NOT_STATED: "Basis not stated",
}
# Version 2's reconciling items: why the bank differs from the books for a
# fund at a month end.
ITEMS = (
    "receivables",
    "payables",
    "prepaids",
    "uncleared_checks",
    "deposits_in_transit",
    "interfund",
    "equity",
    "other",
)

FILES: dict[str, list[str]] = {
    "lines": [
        "row_id",
        "month",
        "fund",
        "kind",
        "category_code",
        "category_name",
        "amount",
        "description",
        "source_ref",
    ],
    "balances": ["row_id", "month", "account", "as_of", "bank_balance"],
    "budgets": [
        "row_id",
        "fiscal_year",
        "month",
        "fund",
        "kind",
        "category_code",
        "category_name",
        "amount",
    ],
    "collections": [
        "row_id",
        "month",
        "homes_total",
        "homes_billed",
        "homes_paid",
        "assessment_amount",
        "prepaid_total",
        "prepaid_homes",
        "owed_total",
    ],
    # Version 2 only (D139).
    "reconciling": ["row_id", "month", "fund", "item", "amount", "description", "source_ref"],
}
V2_FILES = {"reconciling"}
# Columns that may be left empty.
OPTIONAL = {
    "lines": {"category_name", "description", "source_ref"},
    "balances": {"as_of"},
    "budgets": {"month", "category_name"},
    "collections": {"homes_billed", "prepaid_total", "prepaid_homes", "owed_total"},
    "reconciling": {"description", "source_ref"},
}
FUNDS = ("operating", "reserve")
KINDS = ("income", "expense", "transfer_in", "transfer_out")
TEXT_COLUMNS = ("category_name", "description", "source_ref")
MONEY = {
    "lines": ("amount",),
    "balances": ("bank_balance",),
    "budgets": ("amount",),
    "collections": ("assessment_amount", "prepaid_total", "owed_total"),
    "reconciling": ("amount",),
}
COUNTS = {"collections": ("homes_total", "homes_billed", "homes_paid", "prepaid_homes")}
# A bank balance may be below zero (an overdrawn fund), and a reconciling
# item is signed (positive: the bank is higher than the books); every other
# amount is a positive decimal with exactly two places, except the amount of
# an income or expense line (below).
SIGNED = {("balances", "bank_balance"), ("reconciling", "amount")}
# Income and expense lines may be negative: a credit or reversal of that
# category (owner decision 2026-11-29, D139), never zero. Transfers stay
# positive.
SIGNED_LINE_KINDS = ("income", "expense")

MANIFEST_NAME = "manifest.json"
MEMBER_NAMES = {f"{name}.csv": name for name in FILES}
MAX_BYTES = 5 * 1024 * 1024
MAX_UNPACKED = 25 * 1024 * 1024
MAX_MEMBER = 10 * 1024 * 1024
MAX_RATIO = 100
MAX_ROWS = 20000
MAX_CELL = 300
MAX_ROW_ID = 160
EXAMPLE_PREFIX = "example:"

_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_AMOUNT = re.compile(r"^\d+\.\d{2}$")
_SIGNED_AMOUNT = re.compile(r"^-?\d+\.\d{2}$")
_CODE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,59}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
# Personal data has no place in the package (the format says so): values that
# look like an email address, a phone number or an account number are refused.
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}(?!\d)")
# Account-like numbers: ten or more digits in a row, or any digits right after
# "acct", "account", "a/c" or "routing". Shorter invoice and check numbers
# (seven to nine digits) are allowed (D129).
_DIGITS = re.compile(r"\d{10,}")
_ACCOUNT_WORD = re.compile(r"(?:acct|account|a/c|routing)\b[\s.:#-]*\d", re.IGNORECASE)


class PackageError(ValueError):
    """The package as a whole is refused. The message is safe to show."""


@dataclass(frozen=True)
class Problem:
    file: str  # "lines", "manifest", ...
    message: str
    line: int | None = None
    column: str = ""

    def __str__(self) -> str:
        where = f"{self.file}.csv" if self.file in FILES else self.file
        if self.line is not None:
            where += f" line {self.line}"
        if self.column:
            where += f", {self.column}"
        return f"{where}: {self.message}"


@dataclass
class Row:
    file: str
    row_id: str
    values: dict
    month: datetime.date | None
    line: int


@dataclass
class Package:
    kind: str
    manifest: dict
    period_start: datetime.date
    period_end: datetime.date
    rows: dict[str, list[Row]] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)
    warnings: list[Problem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def all_rows(self) -> list[Row]:
        return [r for name in FILES for r in self.rows.get(name, [])]


# --- Small parsers -------------------------------------------------------------------------


def parse_month(value: str) -> datetime.date | None:
    m = _MONTH.match(value or "")
    return datetime.date(int(m.group(1)), int(m.group(2)), 1) if m else None


def month_key(day: datetime.date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def next_month(day: datetime.date) -> datetime.date:
    return datetime.date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def months_between(first: datetime.date, last: datetime.date) -> list[datetime.date]:
    out, day = [], first.replace(day=1)
    while day <= last:
        out.append(day)
        day = next_month(day)
    return out


def parse_cents(value: str, *, signed: bool = False) -> int | None:
    """ "1234.50" -> 123450. Exactly two decimal places, no thousands
    separators (the format's rule); ``signed`` allows a leading minus."""
    pattern = _SIGNED_AMOUNT if signed else _AMOUNT
    if not pattern.match(value or ""):
        return None
    negative = value.startswith("-")
    whole, _, frac = value.lstrip("-").partition(".")
    cents = int(whole) * 100 + int(frac)
    return -cents if negative else cents


def cents_text(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def looks_personal(text: str) -> bool:
    return bool(
        _EMAIL.search(text)
        or _PHONE.search(text)
        or _DIGITS.search(text)
        or _ACCOUNT_WORD.search(text)
    )


# --- Reading the files ---------------------------------------------------------------------


def _header(raw) -> list[str]:
    return [("" if h is None else str(h)).strip().lower() for h in raw]


def _decode(data: bytes, name: str) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PackageError(f"{name} is not UTF-8 text.") from exc
    if "\x00" in text:
        raise PackageError(f"{name} is not a text file.")
    return text


def _csv_table(text: str, name: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = _header(next(reader, []))
        rows = []
        for raw in reader:
            if not any((v or "").strip() for v in raw):
                continue
            rows.append((reader.line_num, [(v or "").strip() for v in raw]))
            if len(rows) > MAX_ROWS:
                raise PackageError(f"{name} has too many rows.")
    except csv.Error as exc:
        raise PackageError(f"{name} could not be read (check its quotes).") from exc
    return header, rows


def _check_zip(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    infos = archive.infolist()
    if len(infos) > 10:
        raise PackageError("The package holds more files than the format allows.")
    total = 0
    members: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        name = info.filename
        if info.is_dir() or "/" in name or "\\" in name or name.startswith("."):
            raise PackageError(
                "The package may hold only manifest.json and the CSV files, not folders."
            )
        if name != MANIFEST_NAME and name not in MEMBER_NAMES:
            raise PackageError(
                "The package holds a file the format does not define. Only manifest.json, "
                "lines.csv, balances.csv, budgets.csv, collections.csv and reconciling.csv "
                "are accepted."
            )
        if info.flag_bits & 0x1:
            raise PackageError("Encrypted packages are not accepted.")
        total += info.file_size
        if (
            info.file_size > MAX_MEMBER
            or total > MAX_UNPACKED
            or (info.compress_size and info.file_size / info.compress_size > MAX_RATIO)
        ):
            raise PackageError("The package is too large when unpacked.")
        members[name] = info
    if MANIFEST_NAME not in members:
        raise PackageError("The package has no manifest.json.")
    return members


def _clean_manifest(raw) -> dict:
    """The manifest's known fields, checked; refuses the wrong format or
    version. ``files`` keeps rows and sha256 per CSV."""
    if not isinstance(raw, dict):
        raise PackageError("manifest.json is not a JSON object.")
    if raw.get("format") != FORMAT:
        raise PackageError(f'This is not a historic data package (format must be "{FORMAT}").')
    version = raw.get("version")
    if isinstance(version, str) and version.isdigit():
        version = int(version)
    if version not in VERSIONS or isinstance(version, bool):
        raise PackageError(
            f"This package is format version {version!s:.10}; the portal reads versions 1 and 2."
        )
    if version == 1:
        # Version 1 states no basis: its months carry "not stated" (D139).
        basis = NOT_STATED
    else:
        basis = raw.get("basis")
        if basis in (None, ""):
            raise PackageError(
                'A version 2 manifest must say its basis: "accrual" or "modified_cash".'
            )
        if basis not in BASES:
            raise PackageError(
                'The manifest\'s basis must be "accrual" or "modified_cash"; this package '
                "gives something else."
            )
    start = parse_month(str(raw.get("period_start", "")))
    end = parse_month(str(raw.get("period_end", "")))
    if start is None or end is None:
        raise PackageError("The manifest's period_start and period_end must be YYYY-MM months.")
    if end < start:
        raise PackageError("The manifest's period ends before it starts.")
    files_raw = raw.get("files")
    if not isinstance(files_raw, dict) or not files_raw:
        raise PackageError("The manifest lists no files.")
    files = {}
    for name, spec in files_raw.items():
        if name not in MEMBER_NAMES:
            raise PackageError("The manifest lists a file the format does not define.")
        if version == 1 and MEMBER_NAMES[name] in V2_FILES:
            raise PackageError(f"{name} is part of format version 2; this manifest says version 1.")
        if not isinstance(spec, dict):
            raise PackageError(f"The manifest's entry for {name} is not an object.")
        rows = spec.get("rows")
        if isinstance(rows, bool) or not isinstance(rows, int) or rows < 0:
            raise PackageError(f"The manifest's row count for {name} is not a number.")
        entry = {"rows": rows}
        sha = spec.get("sha256")
        if sha is not None:
            if not isinstance(sha, str) or not _SHA.match(sha.lower()):
                raise PackageError(f"The manifest's SHA-256 for {name} is not a SHA-256.")
            entry["sha256"] = sha.lower()
        files[name] = entry
    out = {
        "format": FORMAT,
        "version": version,
        "basis": basis,
        "period_start": month_key(start),
        "period_end": month_key(end),
        "files": files,
    }
    for key in ("association", "source", "generated_at", "generated_by"):
        value = raw.get(key)
        if isinstance(value, str):
            out[key] = value.strip()[:200]
    out["unaudited"] = raw.get("unaudited") is not False
    return out


def read_zip(data: bytes) -> Package:
    if len(data) > MAX_BYTES:
        raise PackageError("The package is too large.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PackageError("The file is not a .zip package.") from exc
    with archive:
        members = _check_zip(archive)
        try:
            manifest_raw = json.loads(_decode(archive.read(MANIFEST_NAME)[:65536], MANIFEST_NAME))
        except json.JSONDecodeError as exc:
            raise PackageError("manifest.json is not valid JSON.") from exc
        manifest = _clean_manifest(manifest_raw)
        present = {n for n in members if n != MANIFEST_NAME}
        listed = set(manifest["files"])
        if present != listed:
            raise PackageError(
                "The manifest and the package do not list the same files "
                "(a file is missing, or not in the manifest)."
            )
        tables = {}
        for name in sorted(present):
            body = archive.read(name)
            spec = manifest["files"][name]
            if "sha256" not in spec:
                raise PackageError(f"The manifest gives no SHA-256 for {name}.")
            if hashlib.sha256(body).hexdigest() != spec["sha256"]:
                raise PackageError(
                    f"{name} does not match the SHA-256 in the manifest: the file changed "
                    "after the package was made. Export the package again."
                )
            header, rows = _csv_table(_decode(body, name), name)
            if len(rows) != spec["rows"]:
                raise PackageError(
                    f"{name} has {len(rows)} rows; the manifest says {spec['rows']}. "
                    "Export the package again."
                )
            tables[MEMBER_NAMES[name]] = (header, rows)
    return _package("zip", manifest, tables)


# --- The workbook form ---------------------------------------------------------------------


def _xlsx_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        value = value.date()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        try:
            return str(Decimal(repr(value)).quantize(Decimal("0.01")))
        except InvalidOperation:
            return str(value)
    return str(value).strip()[: MAX_CELL + 1]


def _xlsx_value(column: str, value) -> str:
    """Excel turns "2026-10" into a date and drops an amount's trailing zero:
    read such cells back in the format's form."""
    text = _xlsx_cell(value)
    if column == "month" and isinstance(value, datetime.date | datetime.datetime):
        return text[:7]
    if column in {c for cols in MONEY.values() for c in cols} and re.match(r"^-?\d+(\.\d)?$", text):
        return f"{Decimal(text):.2f}"
    return text


def read_xlsx(data: bytes) -> Package:
    """One sheet per CSV (named ``lines`` or ``lines.csv``...) and a
    ``manifest`` sheet of key / value rows: format, version, period_start,
    period_end, the other labels, and ``lines.csv`` (etc.) with each sheet's
    row count. A workbook carries no SHA-256 per sheet; the upload's own
    SHA-256 is recorded."""
    from documents.validation import TYPES, _office_problem

    if len(data) > MAX_BYTES:
        raise PackageError("The workbook is too large.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if _office_problem(archive, TYPES["xlsx"]):
                raise PackageError("Workbooks with macros, links or damage are not accepted.")
            total = sum(i.file_size for i in archive.infolist())
            if total > MAX_UNPACKED or len(archive.infolist()) > 200:
                raise PackageError("The workbook is too large when unpacked.")
    except zipfile.BadZipFile as exc:
        raise PackageError("The file is not an Excel workbook (.xlsx).") from exc
    import openpyxl

    try:
        book = openpyxl.load_workbook(
            io.BytesIO(data), read_only=True, data_only=True, keep_links=False, keep_vba=False
        )
    except Exception as exc:  # any damaged or unusual workbook
        raise PackageError("The workbook could not be read. Save it again as .xlsx.") from exc
    try:
        sheets = {ws.title.strip().lower(): ws for ws in book.worksheets}
        manifest_ws = sheets.get("manifest") or sheets.get(MANIFEST_NAME)
        if manifest_ws is None:
            raise PackageError("The workbook has no manifest sheet.")
        raw: dict = {"files": {}}
        for cells in manifest_ws.iter_rows(values_only=True, max_col=2, max_row=60):
            key = _xlsx_cell(cells[0] if cells else None).lower()
            value = _xlsx_cell(cells[1] if len(cells) > 1 else None)
            if not key or key == "key":
                continue
            if key in MEMBER_NAMES:
                raw["files"][key] = {"rows": int(value) if value.isdigit() else value}
            elif key == "version":
                raw[key] = int(value) if value.isdigit() else value
            elif key == "unaudited":
                raw[key] = value.upper() not in {"FALSE", "NO", "0"}
            else:
                raw[key] = value
        manifest = _clean_manifest(raw)
        tables = {}
        for name in FILES:
            ws = sheets.get(name) or sheets.get(f"{name}.csv")
            listed = f"{name}.csv" in manifest["files"]
            if ws is None:
                if listed:
                    raise PackageError(f"The manifest lists {name}.csv but the sheet is missing.")
                continue
            it = ws.iter_rows(values_only=True, max_col=len(FILES[name]) + 5)
            header = _header(next(it, ()) or ())
            while header and header[-1] == "":
                header.pop()
            rows = []
            number = 1
            for raw_row in it:
                number += 1
                values = [
                    _xlsx_value(header[i] if i < len(header) else "", v)
                    for i, v in enumerate(raw_row)
                ]
                if not any(values):
                    continue
                rows.append((number, values))
                if len(rows) > MAX_ROWS:
                    raise PackageError(f"The {name} sheet has too many rows.")
            if not rows and not listed:
                continue
            if not listed:
                raise PackageError(f"The {name} sheet has rows but the manifest does not list it.")
            if len(rows) != manifest["files"][f"{name}.csv"]["rows"]:
                raise PackageError(
                    f"The {name} sheet has {len(rows)} rows; the manifest says "
                    f"{manifest['files'][f'{name}.csv']['rows']}."
                )
            tables[name] = (header, rows)
    except PackageError:
        raise
    except Exception as exc:
        raise PackageError("The workbook could not be read.") from exc
    finally:
        book.close()
    return _package("xlsx", manifest, tables)


def read(data: bytes, kind: str) -> Package:
    if kind == "zip":
        return read_zip(data)
    if kind == "xlsx":
        return read_xlsx(data)
    raise PackageError("Only the .zip package or an .xlsx workbook is accepted.")


# --- Checking each row ---------------------------------------------------------------------


def _package(kind: str, manifest: dict, tables: dict) -> Package:
    start = parse_month(manifest["period_start"])
    end = parse_month(manifest["period_end"])
    pkg = Package(kind, manifest, start, end)
    for name, (header, rows) in tables.items():
        columns = FILES[name]
        unknown = [h for h in header if h and h not in columns]
        missing = [c for c in columns if c not in header]
        if unknown:
            # Never read: a column the format does not define could hold
            # personal data (an owner's name, an account number).
            pkg.problems.append(
                Problem(
                    name,
                    f"columns the format does not define: {', '.join(sorted(unknown))[:200]}. "
                    "Remove them (the package holds no personal data).",
                )
            )
            continue
        if missing:
            pkg.problems.append(Problem(name, f"missing column(s): {', '.join(missing)}."))
            continue
        index = {h: i for i, h in enumerate(header) if h}
        seen: set[str] = set()
        out = []
        for line, raw in rows:
            cells = {c: (raw[index[c]] if index[c] < len(raw) else "") for c in columns}
            row = _check_row(pkg, name, line, cells, seen)
            if row is not None:
                out.append(row)
        pkg.rows[name] = out
    if not any(pkg.rows.values()) and not pkg.problems:
        pkg.problems.append(Problem("manifest", "the package holds no rows."))
    if not pkg.manifest.get("unaudited", True):
        pkg.warnings.append(
            Problem(
                "manifest",
                "the manifest says the figures are audited; the portal still marks every "
                "historic figure unaudited.",
            )
        )
    return pkg


def _check_row(pkg: Package, name: str, line: int, cells: dict, seen: set) -> Row | None:
    problems_before = len(pkg.problems)

    def bad(column: str, message: str) -> None:
        pkg.problems.append(Problem(name, message, line, column))

    row_id = cells["row_id"]
    if not row_id:
        bad("row_id", "every row needs a row_id.")
    elif len(row_id) > MAX_ROW_ID:
        bad("row_id", f"a row_id may be at most {MAX_ROW_ID} characters.")
    elif row_id.lower().startswith(EXAMPLE_PREFIX):
        bad("row_id", "this is the template's example row: delete it before importing.")
    elif row_id in seen:
        bad("row_id", "the same row_id appears twice in this file.")
    seen.add(row_id)
    for column, value in cells.items():
        if not value and column not in OPTIONAL[name]:
            bad(column, "a value is required.")
        if len(value) > MAX_CELL:
            bad(column, f"at most {MAX_CELL} characters.")
    for column in TEXT_COLUMNS:
        if column in cells and looks_personal(cells[column]):
            bad(
                column,
                "looks like it holds an email address, a phone number or an account number. "
                "The package must hold no personal data: remove it.",
            )
    values: dict = {}
    month = None
    if "month" in cells and name != "budgets":
        month = parse_month(cells["month"])
        if cells["month"] and month is None:
            bad("month", "the month must be written YYYY-MM.")
        elif month and not (pkg.period_start <= month <= pkg.period_end):
            bad("month", "the month is outside the manifest's period.")
        values["month"] = cells["month"]
    if "fund" in cells:
        if cells["fund"] and cells["fund"] not in FUNDS:
            bad("fund", "fund must be operating or reserve.")
        values["fund"] = cells["fund"]
    if "account" in cells:
        if cells["account"] and cells["account"] not in FUNDS:
            bad("account", "account must be operating or reserve.")
        values["account"] = cells["account"]
    if "kind" in cells:
        if cells["kind"] and cells["kind"] not in KINDS:
            bad(
                "kind",
                # us-english: keep (names the import's kind column)
                "kind must be income, expense, transfer_in or transfer_out.",
            )
        values["kind"] = cells["kind"]
    if "item" in cells:
        if cells["item"] and cells["item"] not in ITEMS:
            bad("item", f"item must be one of {', '.join(ITEMS)}.")
        values["item"] = cells["item"]
    if "category_code" in cells:
        code = cells["category_code"].lower()
        if code and not _CODE.match(code):
            bad("category_code", "a short code of letters, digits and dashes (e.g. lawn-care).")
        values["category_code"] = code
    for column in ("category_name", "description", "source_ref"):
        if column in cells:
            values[column] = " ".join(cells[column].split())
    if name == "balances":
        if cells["as_of"] and not _DATE.match(cells["as_of"]):
            bad("as_of", "the date must be written YYYY-MM-DD.")
        values["as_of"] = cells["as_of"]
    if name == "budgets":
        fy = cells["fiscal_year"]
        if fy and not (fy.isdigit() and 1990 <= int(fy) <= 2200):
            bad("fiscal_year", "the fiscal year must be a year such as 2025.")
        values["fiscal_year"] = int(fy) if fy.isdigit() else None
        m = cells["month"]
        if m and not (m.isdigit() and 1 <= int(m) <= 12):
            bad("month", "the month must be 1 to 12, or empty for an annual amount.")
        values["month"] = int(m) if m.isdigit() else None
    for column in MONEY[name]:
        text = cells[column]
        if not text:
            values[column] = None
            continue
        signed_line = name == "lines" and cells.get("kind") in SIGNED_LINE_KINDS
        signed = (name, column) in SIGNED or signed_line
        cents = parse_cents(text, signed=signed)
        if cents is None and signed_line:
            bad(
                column,
                "an income or expense amount is a decimal with exactly two places, a minus "
                "sign for a credit or reversal, and no thousands separators (e.g. -24.73).",
            )
        elif signed_line and cents == 0:
            bad(column, "an income or expense amount is never zero: leave the line out.")
        elif cents is None:
            bad(
                column,
                "amounts are written as decimals with exactly two places, a minus sign "
                "for a negative amount, and no thousands separators (e.g. -12.50)."
                if signed
                else "amounts are written as positive decimals with exactly two places "
                "and no thousands separators (e.g. 1250.00).",
            )
        values[column] = cents
    for column in COUNTS.get(name, ()):
        text = cells[column]
        if text and not text.isdigit():
            bad(column, "a whole number is required.")
        values[column] = int(text) if text.isdigit() else None
    if name == "collections" and len(pkg.problems) == problems_before:
        total, paid = values["homes_total"], values["homes_paid"]
        if total is not None and paid is not None and paid > total:
            bad("homes_paid", "more homes paid than there are homes.")
    if len(pkg.problems) != problems_before:
        return None
    return Row(name, row_id, values, month, line)


# --- The spec's checks ---------------------------------------------------------------------


@dataclass
class FundMonth:
    """One fund in one month. ``opening`` is the bank balance at the end of the
    month before; ``closing`` the bank balance at this month end;
    ``reconciling`` the sum of this month's reconciling items (version 2).

    Each reconciling amount is the month's change (movement) in that item,
    not the outstanding position at the month end (D139, owner decision
    2026-11-29): positive when it makes the bank higher than the books for
    the month. So the books' opening is simply the previous month's bank
    balance, as in version 1, and the month before's items play no part."""

    income: int = 0
    expense: int = 0
    transfer_in: int = 0
    transfer_out: int = 0
    closing: int | None = None
    opening: int | None = None
    reconciling: int = 0
    items: int = 0  # how many reconciling rows this month has

    @property
    def flows(self) -> int:
        return self.income + self.transfer_in - self.expense - self.transfer_out

    @property
    def expected(self) -> int | None:
        """Books closing = opening + income + transfers in - spending -
        transfers out, the opening being the previous month's bank balance."""
        if self.opening is None:
            return None
        return self.opening + self.flows

    books_closing = expected

    @property
    def difference(self) -> int | None:
        """Bank balance - books closing, before any reconciling item explains it."""
        if self.expected is None or self.closing is None:
            return None
        return self.closing - self.expected

    @property
    def unexplained(self) -> int | None:
        """Bank balance - books closing - the sum of this month's reconciling items."""
        if self.difference is None:
            return None
        return self.difference - self.reconciling

    @property
    def differs(self) -> bool:
        return self.difference is not None and abs(self.difference) > TOLERANCE

    @property
    def unexplained_differs(self) -> bool:
        return self.unexplained is not None and abs(self.unexplained) > TOLERANCE

    @property
    def reconciled(self) -> bool:
        return self.unexplained is not None and not self.unexplained_differs


def month_table(
    lines: list[dict],
    balances: list[dict],
    months: list[datetime.date],
    reconciling: list[dict] | None = None,
) -> dict[datetime.date, dict[str, FundMonth]]:
    """Per month and fund: income, spending, transfers, the closing bank
    balance and the month's reconciling items (changes, not positions),
    with the opening the previous month's bank balance. ``lines``,
    ``balances`` and ``reconciling`` are values dicts (amounts in cents)."""
    table = {m: {f: FundMonth() for f in FUNDS} for m in months}
    for v in lines:
        m = parse_month(v.get("month", ""))
        if m not in table or v.get("fund") not in FUNDS or v.get("amount") is None:
            continue
        cell = table[m][v["fund"]]
        setattr(cell, v["kind"], getattr(cell, v["kind"]) + v["amount"])
    for v in balances:
        m = parse_month(v.get("month", ""))
        if m not in table or v.get("account") not in FUNDS or v.get("bank_balance") is None:
            continue
        cell = table[m][v["account"]]
        cell.closing = (cell.closing or 0) + v["bank_balance"]
    for v in reconciling or []:
        m = parse_month(v.get("month", ""))
        if m not in table or v.get("fund") not in FUNDS or v.get("amount") is None:
            continue
        cell = table[m][v["fund"]]
        cell.reconciling += v["amount"]
        cell.items += 1
    previous: dict[str, int | None] = dict.fromkeys(FUNDS)
    for m in months:
        for f in FUNDS:
            table[m][f].opening = previous[f]
            previous[f] = table[m][f].closing
    return table


def basis_of(manifest: dict) -> str:
    return manifest.get("basis") or NOT_STATED


def against_bank(basis: str) -> str:
    """ "accrual against bank": what the books are compared with."""
    return {
        ACCRUAL: "accrual against bank",
        MODIFIED_CASH: "modified cash against bank",
    }.get(basis, "books against bank (basis not stated)")


TOLERANCE = 1  # cents: "within $0.01"


def credits(lines: list[Row]) -> list[Row]:
    """The income and expense lines with a negative amount: credits and
    reversals of their category (D139), for the board to see before and
    after importing. In month, fund, kind and category order."""
    out = [
        r
        for r in lines
        if r.values.get("kind") in SIGNED_LINE_KINDS and (r.values.get("amount") or 0) < 0
    ]
    return sorted(
        out,
        key=lambda r: (
            r.values.get("month", ""),
            r.values.get("fund", ""),
            r.values.get("kind", ""),
            r.values.get("category_code", ""),
            r.row_id,
        ),
    )


def checks(pkg: Package) -> tuple[list[dict], dict]:
    """The spec's checks on a package and its month table: the books against
    the bank per fund and month (shown, never refused or plugged), funds
    below zero (flagged), continuous months, and transfers with both sides.
    Go-live matching needs the portal's books (services)."""
    months = months_between(pkg.period_start, pkg.period_end)
    lines = [r.values for r in pkg.rows.get("lines", [])]
    balances = [r.values for r in pkg.rows.get("balances", [])]
    reconciling = [r.values for r in pkg.rows.get("reconciling", [])]
    table = month_table(lines, balances, months, reconciling)
    out = []
    before = [(m, f) for m in months for f in FUNDS if table[m][f].differs]
    diffs = [
        (m, f, table[m][f].unexplained)
        for m in months
        for f in FUNDS
        if table[m][f].unexplained_differs
    ]
    basis = basis_of(pkg.manifest)
    if not diffs:
        detail = (
            "Each fund and month: books closing = opening + income + transfers in - spending "
            "- transfers out; bank balance - books closing - the month's reconciling items is "
            "within $0.01."
        )
        if before:
            detail += (
                f" {len(before)} month{'s' if len(before) != 1 else ''} differed before the "
                "reconciling items explained them."
            )
    else:
        detail = (
            f"{len(diffs)} month{'s' if len(diffs) != 1 else ''} differ by more than $0.01 "
            f"after the reconciling items ({against_bank(basis)}; shown in the table, "
            "counted per fund). Differences are shown, never refused or plugged; a board "
            "member may note them with a reason."
        )
    out.append(
        {
            "key": "continuity",
            "title": "The books agree with the bank, month by month",
            "ok": not diffs,
            "detail": detail,
            "items": [(month_key(m), f, d) for m, f, d in diffs[:24]],
        }
    )
    negative = [
        (m, f, table[m][f].closing)
        for m in months
        for f in FUNDS
        if table[m][f].closing is not None and table[m][f].closing < 0
    ]
    out.append(
        {
            "key": "negative",
            "title": "No fund below zero",
            "ok": not negative,
            "detail": (
                "Every month-end balance is zero or more."
                if not negative
                else "A fund was below zero: the board may want to explain it "
                "(for example a loan between funds)."
            ),
            "items": [(month_key(m), f, c) for m, f, c in negative[:24]],
        }
    )
    with_lines = {parse_month(v["month"]) for v in lines}
    with_balances = {parse_month(v["month"]) for v in balances}
    gaps = []
    if lines:
        gaps += [(month_key(m), "lines") for m in months if m not in with_lines]
    if balances:
        gaps += [(month_key(m), "balances") for m in months if m not in with_balances]
    out.append(
        {
            "key": "months",
            "title": "Months are continuous",
            "ok": not gaps,
            "detail": (
                f"Every month from {month_key(pkg.period_start)} to {month_key(pkg.period_end)} "
                "has figures."
                if not gaps
                else f"{len(gaps)} month{'s' if len(gaps) != 1 else ''} without figures."
            ),
            "items": gaps[:24],
        }
    )
    pairs: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for v in lines:
        if v["kind"] in ("transfer_in", "transfer_out"):
            pairs[v.get("source_ref") or "(no source_ref)"][v["kind"]] += v["amount"]
    unpaired = [ref for ref, p in pairs.items() if p["transfer_in"] != p["transfer_out"]]
    out.append(
        {
            "key": "transfers",
            "title": "Transfers have both sides",
            "ok": not unpaired,
            "detail": (
                "Every transfer appears once on each side with the same source reference."
                if not unpaired
                else f"{len(unpaired)} transfer reference(s) without a matching other side."
            ),
            "items": [],
        }
    )
    return out, table
