"""The home and owner register: reading, checking and loading it (D54).

Used by the ``import_register`` management command (a file on the server)
and by the board's "Import homes and owners" page (an uploaded file). Both
read the same columns, find the same problems and write through the same
services, so the audit trail is the usual one (``lot.recorded``,
``person.recorded``, ``ownership.recorded``, then ``register.imported``).

Columns (header row required; one row per owner, repeat the lot for joint
owners)::

    lot,street_address,owner_name,owner_email,owner_since,ownership_type
    [owner_phone,mailing_street,mailing_city,mailing_state,mailing_zip]
    [collection_stage,last_notice_on,collection_citation]
    [delivery]

``delivery`` (0.86.0) is each owner's one delivery choice as the portal
holds it: ``email``, ``post`` or blank (never chosen). The download fills it
in; an upload never changes it (the choice to get notices by email is the
owner's own consent, D44, made on My profile): a different value is listed
as a difference to look at, and one for a new owner is noted and not used.

The stage columns (D169) carry over each home's collection stage with the
previous manager, cited to its records; they are recorded through
``ledger.services.record_carried_stage`` (board only, ``collections.carry_over``).

The file holds real personal data. Nothing from it is printed, logged or
audited except row numbers, column names and counts.
"""

from __future__ import annotations

import contextlib
import csv
import datetime
import hashlib
import io
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from community.models import Lot, Ownership, OwnershipType, Person, RegisterImport
from core.scoping import system_access

COLUMNS = ["lot", "street_address", "owner_name", "owner_email", "owner_since", "ownership_type"]
REQUIRED = COLUMNS[:5]
CONTACT_COLUMNS = ["owner_phone", "mailing_street", "mailing_city", "mailing_state", "mailing_zip"]
MAILING = CONTACT_COLUMNS[1:]
STAGE_COLUMNS = ["collection_stage", "last_notice_on", "collection_citation"]
DELIVERY_COLUMNS = ["delivery"]
ALL_COLUMNS = COLUMNS + CONTACT_COLUMNS + STAGE_COLUMNS + DELIVERY_COLUMNS
# The words the delivery column takes (any case); "mail" reads as "post".
DELIVERY_VALUES = {"": "", "email": "email", "post": "post", "mail": "post"}
MAX_ROWS = 2000
MAX_COLUMNS = 40
MAX_BYTES = 2_000_000
MAX_CELL = 500
# A real register workbook unpacks to well under a megabyte; these stop a
# small file that expands into gigabytes (a zip bomb) before it is opened.
XLSX_MAX_UNPACKED = 50 * 1024 * 1024
XLSX_MAX_MEMBERS = 200
XLSX_MAX_RATIO = 100
EXCEL_ERRORS = {"#N/A", "#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#NUM!", "#NULL!", "#GETTING_DATA"}
EXAMPLE = "example"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class RegisterError(ValueError):
    """The file as a whole cannot be read. The message is safe to show."""


@dataclass(frozen=True)
class Problem:
    """One thing to fix: a row (``row``, the spreadsheet's row number) or a
    lot (``lot``). The message names no person, email or address."""

    message: str
    row: int | None = None
    column: str = ""
    lot: int | None = None

    def __str__(self) -> str:
        where = f"row {self.row}" if self.row is not None else f"lot {self.lot}"
        return f"{where}: {self.message}"


@dataclass(frozen=True)
class Conflict:
    """A difference between the file and the portal for a home already on
    record (D54 addendum, owner 2026-12-07). ``message`` names no person,
    email or address (it goes to the done page's record); ``portal`` and
    ``file`` are the values, shown to the board on the check page only.
    ``choice``: "Use the file's" may be chosen (default: keep the portal's).
    ``own``: it would be offered, but it is the importer's own home."""

    lot: int
    field: str
    message: str
    lot_id: int | None = None
    portal: str = ""
    file: str = ""
    person_id: int | None = None
    person_name: str = ""
    ownership_id: int | None = None
    value: object = None
    choice: bool = False
    own: bool = False

    @property
    def key(self) -> str:
        return f"{self.lot}-{self.field}-{self.person_id or 0}"

    @property
    def label(self) -> str:
        return FIELD_LABELS.get(self.field, self.field)


@dataclass
class Sheet:
    header: list[str]
    rows: list[dict]  # each with "_row": the row number people see
    unknown_columns: list[str] = field(default_factory=list)


STAGE_KEPT = (
    "The portal's collection stage was kept: it was corrected on the Collections page, or it is "
    "the previous owners'. Change it there if the file is right."
)


def _stage_kept(rec, stage: dict, lot) -> bool:
    """Whether the file's collection stage is left out: the board corrected the recorded one by
    hand, or it was recorded for owners who have since sold. The same stage again is no change."""
    from ledger.accounts import current_account_id

    if rec is None:
        return False
    same = (rec.stage, rec.last_notice_on, rec.citation) == (
        stage["stage"],
        stage["last_notice_on"],
        " ".join((stage["citation"] or "").split())[:200],
    )
    if rec.account_id is not None and rec.account_id != current_account_id(lot.pk):
        return True
    return rec.source != "import" and not same


def _plain(value) -> str:
    """A planned value as text that is the same each time the file is checked."""
    if isinstance(value, dict):
        return repr(sorted((str(k), _plain(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple, set, frozenset)):
        return repr([_plain(v) for v in value])
    if getattr(value, "pk", None) is not None:
        return f"#{value.pk}"
    return str(value)


@dataclass
class Check:
    """The result of reading and checking a register: what would happen."""

    rows: int
    lots: dict  # number -> {"address", "owners": [...]}
    problems: list[Problem]
    unknown_columns: list[str] = field(default_factory=list)
    notes: list[Problem] = field(default_factory=list)
    new_lots: list[int] = field(default_factory=list)
    fill: dict = field(default_factory=dict)  # number -> owners to record
    skip: list[int] = field(default_factory=list)  # lots that already have owners
    own_lots: list[int] = field(default_factory=list)  # lots listing the importer
    people_new: int = 0
    people_matched: int = 0
    # D169: number -> {"stage", "last_notice_on", "citation"} to record.
    stages: dict = field(default_factory=dict)
    # Homes of the importer the file gives a stage: left for another board
    # member (D65), the rest of the file is imported (BUG-002).
    own_stages: list[int] = field(default_factory=list)
    # D54 addendum (owner 2026-12-07): emails the file fills in for current
    # owners who have none ({"lot", "person_id", "email"}), the conflicts to
    # look at (each changes nothing; per lot, naming no person, email or
    # address) and the importer's own homes whose emails are left for
    # another board member (D65).
    emails: list = field(default_factory=list)
    # Owner 2026-12-07: homes in the file with no owner yet (new or kept),
    # and addresses filled in for homes recorded without one (number -> address).
    empty_homes: list[int] = field(default_factory=list)
    addresses: dict = field(default_factory=dict)
    conflicts: list[Conflict] = field(default_factory=list)
    own_emails: list[int] = field(default_factory=list)
    # Homes where an owner whose email the file fills in shares a home with
    # the importer (D65, as ``set_email_by_board``): left for another board
    # member, noted and audited like the importer's own homes.
    household_emails: list[int] = field(default_factory=list)
    # Phones and mailing addresses the file gives for someone already in the portal who
    # has none on record ({"lot", "person_id", "phone", "mailing"}), added with the home
    # the import gives them (D-GOLIVE-FIXES; before, only a second upload offered them).
    contacts: list = field(default_factory=list)
    household_contacts: list[int] = field(default_factory=list)  # the same, for these
    # The sole board member's own homes (D177; owner 2026-12-16: "the home
    # owners import needs to allow the single member to import themselves"):
    # planned like any other home whether or not their passkey or app check
    # is fresh now, and the import asks for one first (``needs_fresh``), so
    # the plan, and its fingerprint, never depend on the check's timing.
    alone_lots: list[int] = field(default_factory=list)

    @property
    def owners(self) -> int:
        return sum(len(v) for v in self.fill.values())

    @property
    def ok(self) -> bool:
        return not self.problems

    def counts(self) -> dict:
        return {
            "rows": self.rows,
            "lots_created": len(self.new_lots),
            "lots_filled": len(self.fill),
            "lots_left_alone": len(self.skip) + len(self.own_lots),
            "owners": self.owners,
            "people_created": self.people_new,
            "people_matched": self.people_matched,
            "stages": len(self.stages),
            "stages_left": len(self.own_stages),
            "emails": len(self.emails),
            "contacts": len({c["person_id"] for c in self.contacts}),
            "homes_without_owners": len(self.empty_homes),
            "addresses": len(self.addresses),
            "conflicts": len(self.conflicts),
            "choices": len(self.choices),
            "emails_left": len(self.own_emails),
            "emails_household": len(self.household_emails),
        }

    @property
    def choices(self) -> list[Conflict]:
        """Conflicts where the board may choose the file's value."""
        return [c for c in self.conflicts if c.choice]

    def fingerprint(self) -> str:
        """What the board confirmed, so a register that changed between the
        check and the import is checked again rather than written."""
        from django.utils.crypto import salted_hmac

        c = self.counts()
        # Not only how much changes but what: each home, person and value, with the
        # portal's value it would replace. Keyed, as it goes to the page.
        what = salted_hmac(
            "community.register_import",
            repr(
                [
                    sorted(self.new_lots),
                    sorted((n, _plain(v)) for n, v in self.fill.items()),
                    sorted((n, _plain(v)) for n, v in self.stages.items()),
                    sorted(_plain(e) for e in self.emails),
                    sorted(_plain(c) for c in self.contacts),
                    sorted((n, _plain(v)) for n, v in self.addresses.items()),
                    sorted(
                        (x.key, x.portal, x.file, _plain(x.value), x.ownership_id or 0, x.choice)
                        for x in self.conflicts
                    ),
                    sorted(self.empty_homes),
                ]
            ),
            algorithm="sha256",
        ).hexdigest()[:32]
        return (
            f"{c['lots_created']}-{c['lots_filled']}-{c['owners']}-{c['people_created']}"
            f"-{c['stages']}-{c['emails']}-{c['conflicts']}-{c['choices']}"
            f"-{c['homes_without_owners']}-{c['addresses']}-{what}"
        )


# --- Reading -----------------------------------------------------------------------------


def _unquote(value: str) -> str:
    """Undo the export's formula guard (``core.lists.safe_cell``) exactly
    (``core.lists.unquote``): a quote it added is ours, so an unedited
    export reads back as it was (a phone like +44 ... or a value with
    leading spaces before = included)."""
    from core.lists import unquote

    return unquote(value)


def _header(raw) -> list[str]:
    return [("" if h is None else str(h)).strip().lower() for h in raw]


def _check_header(header: list[str]) -> list[str]:
    if len(header) > MAX_COLUMNS:
        raise RegisterError(f"Too many columns (at most {MAX_COLUMNS}).")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise RegisterError(f"Missing column(s): {', '.join(missing)}.")
    return [h[:40] for h in dict.fromkeys(header) if h and h not in ALL_COLUMNS][:10]


def read_csv(data: bytes, *, header_check=None, what: str = "a register") -> Sheet:
    """UTF-8 (with or without a byte-order mark), comma separated.
    ``header_check`` and ``what``: another upload with its own columns (the
    home neighbors import, D176) reads the same way."""
    if len(data) > MAX_BYTES:
        raise RegisterError(f"File too large for {what}.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RegisterError(
            "The file is not UTF-8 text. Save it as 'CSV UTF-8' and upload it again."
        ) from exc
    if "\x00" in text:
        raise RegisterError("The file is not a CSV text file.")
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = _header(next(reader, []))
        unknown = (header_check or _check_header)(header)
        rows = []
        for raw in reader:
            if not any((v or "").strip() for v in raw):
                continue
            row = {
                header[i]: _unquote((v or "").strip())[:MAX_CELL]
                for i, v in enumerate(raw)
                if i < len(header) and header[i]
            }
            row["_row"] = reader.line_num
            rows.append(row)
            if len(rows) > MAX_ROWS:
                raise RegisterError("Too many rows.")
    except csv.Error as exc:
        raise RegisterError("The CSV file could not be read (check its quotes).") from exc
    return Sheet(header, rows, unknown)


def _check_archive(data: bytes, what: str = "a register") -> None:
    """Refuse a workbook that would unpack too large, before opening it.
    Python's zip reader never returns more than a member's declared size, so
    the declared sizes checked here bound what openpyxl can read."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise RegisterError("The file is not an Excel workbook (.xlsx).") from exc
    if len(infos) > XLSX_MAX_MEMBERS:
        raise RegisterError(f"The workbook has too many parts to be {what}.")
    total = 0
    for info in infos:
        total += info.file_size
        if total > XLSX_MAX_UNPACKED or (
            info.compress_size and info.file_size / info.compress_size > XLSX_MAX_RATIO
        ):
            raise RegisterError(f"The workbook is too large when unpacked to be {what}.")
        name = info.filename.lower()
        if "vbaproject" in name or name.endswith(".bin"):
            raise RegisterError("Workbooks with macros are not accepted.")


def _cell(value, column: str) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int) and column == "mailing_zip" and 0 < value < 100000:
        return f"{value:05d}"  # Excel drops a ZIP code's leading zero
    return _unquote(str(value).strip())[:MAX_CELL]


def read_xlsx(data: bytes, *, header_check=None, what: str = "a register") -> Sheet:
    """The first sheet; row 1 is the header. Read-only, cached values only
    (no formulas are evaluated), links and macros never loaded."""
    if len(data) > MAX_BYTES:
        raise RegisterError(f"File too large for {what}.")
    _check_archive(data, what)
    import openpyxl

    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(data), read_only=True, data_only=True, keep_links=False, keep_vba=False
        )
    except Exception as exc:  # any damaged or unusual workbook
        raise RegisterError("The workbook could not be read. Save it again as .xlsx.") from exc
    try:
        if not workbook.worksheets:
            raise RegisterError("The workbook has no sheets.")
        sheet = workbook.worksheets[0]
        rows_iter = sheet.iter_rows(values_only=True, max_col=MAX_COLUMNS + 1)
        try:
            header = _header(next(rows_iter, ()) or ())
        except Exception as exc:
            raise RegisterError("The workbook could not be read.") from exc
        while header and header[-1] == "":
            header.pop()
        unknown = (header_check or _check_header)(header)
        rows: list[dict] = []
        number = 1
        try:
            for raw in rows_iter:
                number += 1
                values = [_cell(v, header[i] if i < len(header) else "") for i, v in enumerate(raw)]
                if not any(values):
                    continue
                row = {header[i]: v for i, v in enumerate(values) if i < len(header) and header[i]}
                row["_row"] = number
                rows.append(row)
                if len(rows) > MAX_ROWS:
                    raise RegisterError("Too many rows.")
        except RegisterError:
            raise
        except Exception as exc:
            raise RegisterError("The workbook could not be read.") from exc
    finally:
        workbook.close()
    return Sheet(header, rows, unknown)


def read(data: bytes, kind: str, *, header_check=None, what: str = "a register") -> Sheet:
    if kind == "xlsx":
        return read_xlsx(data, header_check=header_check, what=what)
    if kind == "csv":
        return read_csv(data, header_check=header_check, what=what)
    raise RegisterError("Only CSV and Excel (.xlsx) files are accepted.")


# --- Checking ----------------------------------------------------------------------------


def _clean(value: str) -> str:
    return " ".join((value or "").split())


def _valid_phone(value: str) -> bool:
    from core import phones

    return phones.is_valid(value)


# Common USPS street suffixes (Publication 28), so "Lane" and "Ln." are the
# same street when rows of one home are compared (owner 2026-12-07).
SUFFIXES = {
    "lane": "ln",
    "street": "st",
    "road": "rd",
    "drive": "dr",
    "court": "ct",
    "circle": "cir",
    "avenue": "ave",
    "av": "ave",
    "place": "pl",
    "boulevard": "blvd",
    "terrace": "ter",
    "trail": "trl",
}


def address_key(address: str) -> str:
    """An address compared ignoring case, spacing, punctuation and common
    suffix abbreviations ("100 Oak Lane." = "100 oak ln")."""
    words = re.sub(r"[^a-z0-9 ]+", " ", (address or "").lower()).split()
    return " ".join(SUFFIXES.get(w, w) for w in words)


OWNER_COLUMNS = ("owner_name", "owner_email", "owner_since", "ownership_type", *CONTACT_COLUMNS)


# What two rows for one owner of one home may give differently.
REPEAT_COLUMNS = (
    ("phone", ("owner_phone",)),
    ("mailing address", MAILING),
    ("owner since date", ("owner_since",)),
    ("ownership type", ("ownership_type",)),
    ("collection stage", STAGE_COLUMNS),
)


def _is_example(row: dict) -> bool:
    return any(
        _clean(row.get(col, "")).lower().startswith(EXAMPLE) for col in ("lot", "owner_name")
    )


def _differs(row: dict, kept: dict) -> str:
    """What a skipped repeat gives that the row kept in its place does not:
    the board is told, so no phone or address is lost unseen."""

    def cells(source: dict, columns) -> list[str]:
        return [_clean(source.get(c, "")).lower() for c in columns]

    return " and ".join(
        label
        for label, columns in REPEAT_COLUMNS
        if any(cells(row, columns)) and cells(row, columns) != cells(kept, columns)
    )


def validate(sheet: Sheet, names_by_email: dict | None = None) -> tuple[dict, list[Problem]]:
    """Check every row. Returns the lots (number -> address and owners) and
    the problems; the messages are the ones the command has always printed.
    ``names_by_email``: the names on record in the portal for each address, so
    an email a couple shares stays with the one who has it already."""
    from community.services import US_STATES

    problems: list[Problem] = []
    lots: dict[int, dict] = defaultdict(
        lambda: {"address": None, "owners": [], "rows": [], "empty_row": None, "notes": []}
    )
    seen: dict[tuple, dict] = {}
    for row in sheet.rows:
        i = row["_row"]

        def problem(message, column="", _i=i):
            problems.append(Problem(message, row=_i, column=column))

        for column, value in row.items():
            if column != "_row" and value in EXCEL_ERRORS:
                problem(f"{column} holds a spreadsheet error ({value})", column)
        if _is_example(row):
            problem("this is an example row from the template; delete it", "owner_name")
            continue
        try:
            number = int(_clean(row.get("lot", "")))
            if not 1 <= number <= 9999:
                raise ValueError
        except ValueError:
            problem("lot must be a whole number", "lot")
            continue
        address = _clean(row.get("street_address", ""))[:200]
        name = _clean(row.get("owner_name", ""))[:150]
        email = row.get("owner_email", "").strip()
        kind = _clean(row.get("ownership_type") or "").lower()
        before = lots[number]["address"]
        if address and before and address_key(before) != address_key(address):
            problem(
                f"lot {number} has two different addresses: {before} and {address}",
                "street_address",
            )
        elif address and not before:
            lots[number]["address"] = address  # the first row's spelling is kept
        if not any(_clean(row.get(c, "")) for c in OWNER_COLUMNS):
            # A home with no owner yet (owner 2026-12-07), its address blank
            # while it is still being built.
            if any(_clean(row.get(c, "")) for c in STAGE_COLUMNS):
                problem("a collection stage needs the home's owner", "collection_stage")
            if _clean(row.get("delivery", "")):
                problem("a delivery choice needs the home's owner", "delivery")
            if lots[number]["empty_row"] is None:
                lots[number]["empty_row"] = i
            continue
        # The same owner twice on one home: skipped with a note (owner
        # 2026-12-07), never a blocking problem.
        key = (number, name.lower(), email.lower())
        if key in seen:
            note = f"row {i} repeats row {seen[key]['_row']}; it was skipped"
            if differs := _differs(row, seen[key]):
                note += (
                    f". It gives a different {differs}, which was not used: if it is right, "
                    "record it on the owner's page afterwards"
                )
            lots[number]["notes"].append(note)
            continue
        seen[key] = row
        if not address:
            problem("street_address is empty", "street_address")
        if not name:
            problem("owner_name is empty", "owner_name")
        if email:
            try:
                validate_email(email)
                if len(email) > 254:
                    raise ValidationError("too long")
            except ValidationError:
                problem("owner_email is not a valid address", "owner_email")
        try:
            since = datetime.date.fromisoformat(row.get("owner_since", ""))
        except ValueError:
            problem("owner_since must be YYYY-MM-DD", "owner_since")
            continue
        if since > timezone.localdate():
            problem("owner_since is in the future", "owner_since")
        if kind and kind not in OwnershipType.values:
            problem(f"ownership_type must be one of {OwnershipType.values}", "ownership_type")
        phone = _clean(row.get("owner_phone", ""))
        if phone and not _valid_phone(phone):
            problem(
                "owner_phone is not a phone number (a US number with its area code, "
                "e.g. (215) 555-0123)",
                "owner_phone",
            )
        delivery = _clean(row.get("delivery", "")).lower()
        if delivery not in DELIVERY_VALUES:
            problem("delivery must be email, post or blank", "delivery")
        delivery = DELIVERY_VALUES.get(delivery, "")
        mailing = None
        given = {c: _clean(row.get(c, "")) for c in MAILING}
        if any(given.values()):
            state = given["mailing_state"].upper()
            zip_code = given["mailing_zip"]
            bad = [c for c in ("mailing_street", "mailing_city") if not given[c]]
            if state not in US_STATES:
                bad.append("mailing_state")
            if not re.fullmatch(r"[0-9]{5}(-?[0-9]{4})?", zip_code):
                bad.append("mailing_zip")
            if bad:
                problem(
                    "the mailing address needs a street, city, two-letter state and ZIP code "
                    f"(check {', '.join(bad)})",
                    bad[0],
                )
            else:
                if len(zip_code) == 9:
                    zip_code = f"{zip_code[:5]}-{zip_code[5:]}"
                mailing = {
                    "street": given["mailing_street"],
                    "city": given["mailing_city"],
                    "state": state,
                    "zip": zip_code,
                }
        stage_cells = {c: _clean(row.get(c, "")) for c in STAGE_COLUMNS}
        if any(stage_cells.values()):
            carried = _stage_of(stage_cells, problem)
            if carried is not None:
                before = lots[number].get("stage")
                if before is not None and before != carried:
                    problem(f"lot {number} has two different collection stages", "collection_stage")
                lots[number]["stage"] = carried
        lots[number]["owners"].append(
            {
                "name": name,
                "email": email,
                "since": since,
                "kind": kind,
                "phone": phone,
                "mailing": mailing,
                "delivery": delivery,
                "row": i,
            }
        )
    for number, lot in lots.items():
        if lot["empty_row"] is not None and lot["owners"]:
            problems.append(
                Problem(
                    f"row {lot['empty_row']} lists the home with no owner, but other rows "
                    "list its owners: keep either the row without an owner or the owner rows",
                    lot=number,
                )
            )
        lot["address"] = lot["address"] or ""
        lot["given"] = [(o["email"].lower(), o["name"]) for o in lot["owners"] if o["email"]]
        _share_out_emails(lot, names_by_email or {})
    return dict(lots), problems


def _share_out_emails(lot: dict, names_by_email: dict) -> None:
    """One email shared by a couple (owner 2026-12-07): it stays with the one
    who already has it in the portal, else goes to the first owner listed;
    the others are imported without one."""
    sharing: dict[str, list[dict]] = defaultdict(list)
    for owner in lot["owners"]:
        if owner["email"]:
            sharing[owner["email"].lower()].append(owner)
    for email, owners in sharing.items():
        on_record = names_by_email.get(email, ())
        holder = next(
            (o for o in owners if any(same_person_name(o["name"], n) for n in on_record)), None
        )
        keeper = holder or owners[0]
        for owner in owners:
            if owner is keeper:
                continue
            owner["email"] = ""
            # The address of someone with another name is given to neither.
            outcome = (
                f"it was left off {owner['name']}'s record"
                if on_record and holder is None
                else f"it was given to {keeper['name']}"
            )
            lot["notes"].append(
                f"{keeper['name']} and {owner['name']} share one email; {outcome}. "
                f"{owner['name']} can add their own later"
            )


def _stage_of(cells: dict, problem) -> dict | None:
    """The carried collection stage a row gives (D169), or None after
    reporting what is wrong."""
    from ledger.carried_stage import NEEDS_DATE, CarriedStageError, parse_stage

    try:
        stage = parse_stage(cells["collection_stage"])
    except CarriedStageError as exc:
        problem(str(exc), "collection_stage")
        return None
    if stage is None:
        problem(
            "last_notice_on and collection_citation need a collection_stage", "collection_stage"
        )
        return None
    on = None
    if cells["last_notice_on"]:
        try:
            on = datetime.date.fromisoformat(cells["last_notice_on"])
        except ValueError:
            problem("last_notice_on must be YYYY-MM-DD", "last_notice_on")
            return None
        if on > timezone.localdate():
            problem("last_notice_on is in the future", "last_notice_on")
            return None
    elif stage in NEEDS_DATE:
        problem("last_notice_on is needed for this collection_stage", "last_notice_on")
        return None
    citation = " ".join(cells["collection_citation"].split())[:200]
    if not citation:
        problem(
            "collection_citation is needed: cite the previous manager's records",
            "collection_citation",
        )
        return None
    return {"stage": stage, "last_notice_on": on, "citation": citation}


def _person_of(actor) -> int | None:
    if actor is None or not getattr(actor, "is_authenticated", False):
        return None
    with system_access("register import: importer"):
        return Person.objects.filter(user=actor).values_list("pk", flat=True).first()


def _importer_email(actor) -> str:
    """The importer's email on their Person record ("" when none)."""
    if actor is None or not getattr(actor, "is_authenticated", False):
        return ""
    with system_access("register import: importer email"):
        email = Person.objects.filter(user=actor).values_list("email", flat=True).first()
    return (email or "").lower()


def _own_or_alone(result: Check, actor, obj, number: int, *, sole: bool) -> bool:
    """Whether ``obj`` (a home, or a person sharing one) is left for another
    board member as the importer's own matter (D65). The sole board member's
    own matter is never left (D177): it is noted in ``result.alone_lots``
    and the import asks a fresh check before it is written."""
    from core import conflicts

    if not sole:
        if isinstance(obj, Person):
            return conflicts.shares_a_home(actor, obj)
        return conflicts.own_matter(actor, obj)
    if isinstance(obj, Person):
        mine = conflicts.shares_a_home(actor, obj, override=False)
    else:
        mine = conflicts.is_own(actor, obj)
    if mine and number not in result.alone_lots:
        result.alone_lots.append(number)
    return False


_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "v"})
# A trust, an estate, a company or two people written as one owner: "The Hillcrest
# Family Trust" and "The Lakeview Family Trust" share their first and last word.
_WHOLE_NAME_WORDS = re.compile(
    r"\b(trust|tr|trustees?|living|revocable|fund|estate|llc|pllc|llp|lp|pc|ltd|limited|inc|incorporated|corp"
    r"|corporation|co|company|partnership|partners|association|bank|homes|properties|holdings"
    r"|investments|foundation|church|and|of)\b"
)
_TOGETHER = re.compile(r"[&+/;]")  # "Morgan & Casey": two people
_SPELLED = re.compile(r"\b(l l c|l l p|p l l c|l p|p c)$")  # "L.L.C." is LLC


def _whole_name(name: str) -> str:
    """The name to compare whole: two people joined by "and", company letters
    written together."""
    from community.services import name_key

    first, comma, second = name.partition(",")
    company = _SPELLED.search(name_key(second))  # "Morgan Rentals, L. L. C."
    if comma and not company and len(first.split()) > 1 and len(second.split()) > 1:
        name = f"{first} and {second}"  # "Morgan Lakeview, Casey Lakeview"
    key = name_key(_TOGETHER.sub(" and ", name))
    return _SPELLED.sub(lambda m: m[0].replace(" ", ""), key)


def same_person_name(a: str, b: str) -> bool:
    """Whether two names read as one person's: the same first and last name
    and the same suffix, and middle names that don't contradict each other
    ("Mary Imaginary" is "Mary J. Imaginary"; "John A. Imaginary" is not
    "John B. Imaginary", nor "John Imaginary Jr." "John Imaginary Sr.": a
    parent is not their grown child). A trust, an estate, a company or
    two people written together match only on the whole name. An email alone
    never makes two owners one person (review 2026-12-25)."""
    from community.services import name_key

    whole_a, whole_b = _whole_name(a), _whole_name(b)
    if _WHOLE_NAME_WORDS.search(f"{whole_a} {whole_b}"):
        return bool(whole_a) and whole_a == whole_b

    def parts(name: str):
        words = name_key(name).split()
        suffix = words[-1] if len(words) > 2 and words[-1] in _NAME_SUFFIXES else ""
        if suffix:
            words = words[:-1]
        return ((words[0], words[-1], suffix), words[1:-1]) if words else None

    first, second = parts(a), parts(b)
    if first is None or second is None or first[0] != second[0]:
        return False
    if not first[1] or not second[1]:
        return True
    return any(
        x == y or (1 in (len(x), len(y)) and x[0] == y[0]) for x in first[1] for y in second[1]
    )


SHARED_EMAIL_HOMES = (
    "{name} has the same email in the file as {other} of lot {lot}; it was left off "
    "{name}'s record. {name} can add their own later"
)
SHARED_EMAIL_PORTAL = (
    "the email in the file for {name} already belongs to someone with another name in "
    "the portal; it was left off {name}'s record. {name} can add their own later; if "
    "they are the same person, merge the two records from the person's page afterwards"
)


SAME_NAME = (
    "{name} has no email here and the same name as {other}; they are recorded as two "
    "people. If they are one person, merge the two records from the person's page afterwards"
)
YOURS_BY_EMAIL = (
    "{name} is taken to be you, because the row has your email. If it is someone else, take "
    "the email out of the row and check the file again"
)
NOT_YOURS = (
    "your email is on the rows of different people in the file and none has your name as the "
    "portal shows it ({mine}). Write your own name that way in the file, or take your email "
    "off the others' rows"
)


def _holders_of(emails: set[str]) -> dict[str, list[tuple[int, list[str]]]]:
    """Who has each address on record: (person, their names), the oldest record
    first. A record merged into another is nobody's any more."""
    holders: dict[str, list[tuple[int, list[str]]]] = defaultdict(list)
    with system_access("register import: people with these emails"):
        for pk, email, name, legal in (
            Person.objects.filter(email__isnull=False, merged_into__isnull=True)
            .order_by("pk")
            .values_list("pk", "email", "display_name", "legal_name")
        ):
            if email and email.lower() in emails:
                holders[email.lower()].append((pk, [n for n in (name, legal) if n]))
    return holders


def _matching(name: str, holders) -> int | None:
    """The first person on record with the address whose name agrees too."""
    return next(
        (pk for pk, names in holders if any(same_person_name(name, n) for n in names)), None
    )


def check(sheet: Sheet, *, actor=None) -> Check:
    """Read-only: what an import of ``sheet`` would do now. ``actor`` is the
    board member importing in the portal; lots listing them are left for
    another board member (nobody records their own ownership)."""
    raw = {str(row.get("owner_email") or "").strip().lower() for row in sheet.rows} - {""}
    holders = _holders_of(raw)
    lots, problems = validate(
        sheet, {email: [n for _pk, names in who for n in names] for email, who in holders.items()}
    )
    result = Check(
        rows=len(sheet.rows),
        lots=lots,
        problems=problems,
        unknown_columns=sheet.unknown_columns,
    )
    for number, lot in sorted(lots.items()):
        for note in lot["notes"]:  # shared emails, repeated rows (board-only screen)
            result.notes.append(Problem(note, lot=number))
    if problems:
        return result
    from community import services

    me = _person_of(actor)
    from core import sole_board

    # The sole board member (D177), fresh check or not: their own homes are
    # planned like any other and the import asks the check (``alone_lots``).
    sole = sole_board.applies(actor)
    # Whose each address is; the importer's own first (their rows are left to
    # another board member, or ask a check).
    known: dict[str, int] = {
        email: me if any(pk == me for pk, _names in who) else who[0][0]
        for email, who in holders.items()
    }
    with system_access("register import: check"):
        existing = {lot.number: lot for lot in Lot.objects.filter(number__in=list(lots))}
        names_of: dict[int, list[str]] = {}
        recorded: dict[int, dict[int, dict]] = defaultdict(dict)
        for number, ownership_id, kind, pk, name, legal, email, user_id in (
            Ownership.objects.active()
            .filter(lot__number__in=list(lots))
            .order_by("lot__number", "id")
            .values_list(
                "lot__number",
                "pk",
                "ownership_type",
                "person_id",
                "person__display_name",
                "person__legal_name",
                "person__email",
                "person__user_id",
            )
        ):
            names_of[pk] = [n for n in (name, legal) if n]
            recorded[number][pk] = {
                "pk": pk,
                "name": name,
                "names": {services.name_key(name), services.name_key(legal)} - {""},
                "email": (email or "").strip().lower(),
                "user_id": user_id,
                "ownership_id": ownership_id,
                "type": kind,
            }
        owned = set(recorded)
    _compare(result, lots, existing, recorded, actor=actor, me=me, known=known)
    # Emails the file fills in for current owners: theirs once imported.
    for fill_in in result.emails:
        holders[fill_in["email"].lower()].append(
            (fill_in["person_id"], names_of.get(fill_in["person_id"], []))
        )
    # The file's email of an owner already on record at a home in the file, whether
    # it differs from theirs, waits for another board member or stands on a home with
    # other owners: their row on another home is still them. The address isn't theirs
    # yet, so another name with it keeps it. By the whole name only: "John" may be the
    # son of the "John A." on record.
    differs: dict[str, list[tuple[int, list[str]]]] = defaultdict(list)
    for number, people in sorted(recorded.items()):
        for o in lots[number]["owners"]:
            named = [pk for pk in people if services.name_key(o["name"]) in people[pk]["names"]]
            if o["email"] and len(named) == 1:
                differs[o["email"].lower()].append((named[0], names_of[named[0]]))

    def person_of(owner: dict) -> int | None:
        email = owner["email"].lower()
        return _matching(owner["name"], [*holders.get(email, ()), *differs.get(email, ())])

    planned_new: dict[str, tuple[str, int]] = {}  # email -> (name, lot) of a new person
    # The importer's own row is theirs on the email alone: they are signed in
    # with it, whatever short name their profile carries (D177: the sole
    # board member imports their own home). Only when that is one person in
    # the file and nobody there has the importer's name: a co-owner or another
    # home listed with the same email is never taken for them.
    by_email_alone = ""
    mine = {email for email, who in holders.items() if any(pk == me for pk, _n in who)}
    if me is not None and sole and mine:
        my_names = [n for who in holders.values() for pk, names in who if pk == me for n in names]
        listed = [
            (number, name)
            for number, lot in sorted(lots.items())
            for email, name in lot["given"]
            if email in mine
        ]
        # Their own row may carry another email, or none: then nobody else is them (#746).
        whole = {services.name_key(n) for n in my_names}
        own_row = any(
            services.name_key(o["name"]) in whole for lot in lots.values() for o in lot["owners"]
        )
        if not own_row and not any(
            same_person_name(name, n) for _number, name in listed for n in my_names
        ):
            new = [(number, name) for number, name in listed if number not in owned]
            if any(not same_person_name(name, new[0][1]) for _number, name in new[1:]):
                result.problems.append(
                    Problem(
                        NOT_YOURS.format(mine=my_names[0] if my_names else "no name yet"),
                        lot=new[0][0],
                    )
                )
                return result
            by_email_alone = new[0][1] if new else ""
    recorded = {}
    if any(lot.get("stage") for lot in lots.values()):
        from ledger import carried_stage

        recorded = carried_stage.in_force_map([x.pk for x in existing.values()])
    for number, lot in sorted(lots.items()):
        current = existing.get(number)
        if lot.get("stage"):
            if current is not None and _stage_kept(recorded.get(current.pk), lot["stage"], current):
                result.notes.append(Problem(STAGE_KEPT, lot=number))
            else:
                result.stages[number] = lot["stage"]
        if current is None:
            result.new_lots.append(number)
        elif lot["address"] and not current.has_address:
            # A home recorded while still being built gets its address
            # (owner 2026-12-07); a blank in the file never wipes one.
            if _own_or_alone(result, actor, current, number, sole=sole):
                result.notes.append(Problem(OWN_ADDRESS, lot=number))
            else:
                result.addresses[number] = lot["address"]
        # A home with no owner yet (owner 2026-12-07): created or kept as it
        # is. A home with owners on record is a conflict (_compare); its
        # owners are never changed by an import.
        if not lot["owners"] and not (current is not None and number in owned):
            result.empty_homes.append(number)
            continue
        # The sole board member (D177) imports their own home like any other,
        # confirming it's them at the import (``alone_lots``).
        lists_me = me is not None and any(
            known.get(o["email"].lower()) == me or person_of(o) == me
            for o in lot["owners"]
            if o["email"]
        )
        if lists_me and sole:
            lists_me = False
            if number not in result.alone_lots:
                result.alone_lots.append(number)
        # One's own home (the file lists you, or the portal already records
        # it as yours, D65): its stage is left for another board member,
        # whether or not the home already has owners (BUG-002).
        if number in result.stages and (
            lists_me
            or (current is not None and _own_or_alone(result, actor, current, number, sole=sole))
        ):
            result.stages.pop(number)
            result.own_stages.append(number)
            result.notes.append(
                Problem(
                    "is your home: its collection stage is left for another board member",
                    lot=number,
                )
            )
        if current is not None and number in owned:
            result.skip.append(number)
            continue
        if lists_me:
            result.own_lots.append(number)
            continue
        result.fill[number] = lot["owners"]
        if any(o.get("delivery") for o in lot["owners"]):
            result.notes.append(Problem(DELIVERY_NEW, lot=number))
        for owner in lot["owners"]:
            email = owner["email"].lower()
            matched = person_of(owner) if email else None
            if (
                matched is None
                and by_email_alone
                and email in mine
                and same_person_name(owner["name"], by_email_alone)
            ):
                matched = me
                result.notes.append(Problem(YOURS_BY_EMAIL.format(name=owner["name"]), lot=number))
            if matched is not None:
                owner["person_id"] = matched
                result.people_matched += 1
            elif email and holders.get(email):
                # Someone else's address (another name): never the same
                # person. The owner is recorded without it and the board is
                # told (review 2026-12-25).
                owner["email"] = ""
                result.people_new += 1
                result.notes.append(
                    Problem(SHARED_EMAIL_PORTAL.format(name=owner["name"]), lot=number)
                )
            elif email and email in planned_new:
                other, other_lot = planned_new[email]
                if same_person_name(owner["name"], other):
                    result.people_matched += 1  # the same new person on another lot
                else:
                    owner["email"] = ""
                    result.people_new += 1
                    result.notes.append(
                        Problem(
                            SHARED_EMAIL_HOMES.format(
                                name=owner["name"], other=other, lot=other_lot
                            ),
                            lot=number,
                        )
                    )
            else:
                result.people_new += 1
                if email:
                    planned_new[email] = (owner["name"], number)
    _note_same_names(result)
    _plan_contacts(result, actor=actor, sole=sole)
    return result


def _note_same_names(result: Check) -> None:
    """An owner with no email can't be matched to anybody, so an owner of two
    homes would be recorded twice: the check says so for each such row."""
    from community.services import name_key

    rows = [(n, o) for n, owners in sorted(result.fill.items()) for o in owners]
    lots_of: dict[str, list[int]] = defaultdict(list)
    for number, owner in rows:
        lots_of[name_key(owner["name"])].append(number)
    without = {name_key(o["name"]) for _n, o in rows if not o["email"]} - {""}
    if not without:
        return
    with system_access("register import: people with the same name"):
        on_record = {
            name_key(name)
            for names in Person.objects.filter(merged_into__isnull=True).values_list(
                "display_name", "legal_name"
            )
            for name in names
            if name
        }
    for number, owner in rows:
        key = name_key(owner["name"])
        if owner["email"] or key not in without:
            continue
        others = [n for n in lots_of[key] if n != number]
        if others:
            other = f"an owner of lot {others[0]} in the file"
        elif key in on_record:
            other = "someone already in the portal"
        else:
            continue
        result.notes.append(Problem(SAME_NAME.format(name=owner["name"], other=other), lot=number))


def _plan_contacts(result: Check, *, actor, sole: bool) -> None:
    """The phone and mailing address of owners who are already in the portal when the
    file gives them a home. Only what they have none of is added; what differs, and a
    household of the importer's own, is noted on the check page and left as it is."""
    from community.models import ContactMethod, ContactMethodKind, ContactProfile
    from core import phones as phone_rules

    rows = [
        (number, o.get("person_id"), o)
        for number, owners in sorted(result.fill.items())
        for o in owners
        if o["email"] and (o.get("phone") or o.get("mailing"))
    ]
    ids = {pid for _n, pid, _o in rows if pid}
    phones, on_file = _profiles(ids)
    with system_access("register import: people matched"):
        people = {p.pk: p for p in Person.objects.filter(pk__in=ids)}
        chose_post = {
            p.person_id
            for p in ContactProfile.objects.filter(person_id__in=ids)
            if p.mail_to_home is not None or p.mail_street or p.mailing_address.strip()
        }
        # Typed before the one address for post (D44): letters still go there.
        chose_post |= set(
            ContactMethod.objects.filter(
                person_id__in=ids, kind=ContactMethodKind.ADDRESS
            ).values_list("person_id", flat=True)
        )

    def note(message: str, number: int) -> None:
        result.notes.append(Problem(message, lot=number))

    # Asked on this page already ("Use the file's" for a home they have on
    # record): the board's choice there decides, never this other home's row.
    asked: dict[tuple, list] = defaultdict(list)
    for c in result.conflicts:
        asked[c.person_id, c.field].append(c.value)
    # One person has one mailing address: the first the file gives.
    first: dict[object, dict] = {}
    planned: set[tuple] = set()  # what an earlier home's row already adds
    for number, pid, o in rows:
        person = people.get(pid)
        who = pid or o["email"].lower()  # a new person has one name per address
        tel = phone_rules.tel(o["phone"]) if o.get("phone") else ""
        mailing = o.get("mailing")
        if tel and (pid, "phone") in asked:
            on_list = phones[pid]["tels"] if pid in phones else set()
            if tel not in {*asked[pid, "phone"], *on_list}:
                note(ASKED_OTHER.format(what="phone"), number)
            tel = ""
        if mailing and (pid, "mailing") in asked:
            if not any(
                _same_mailing(mailing, m) for m in (*asked[pid, "mailing"], on_file.get(pid))
            ):
                note(ASKED_OTHER.format(what="mailing address"), number)
            mailing = None
        if mailing and pid in chose_post:
            if not _same_mailing(mailing, on_file.get(pid)):
                note(OTHER_MAILING, number)
            mailing = None
        if mailing and not _same_mailing(first.setdefault(who, mailing), mailing):
            note(SECOND_MAILING, number)
            mailing = None
        if person is None:
            continue  # recorded by this import, with these details
        if tel and pid in phones:
            if tel not in phones[pid]["tels"]:
                note(OTHER_PHONE, number)
            tel = ""
        if (pid, tel) in planned:
            tel = ""
        if mailing and (pid, "mailing") in planned:
            mailing = None
        if not tel and not mailing:
            continue
        if _own_or_alone(result, actor, person, number, sole=sole):
            result.household_contacts.append(number)
            note(HOUSEHOLD_CONTACTS, number)
            continue
        planned |= {(pid, tel)} if tel else set()
        planned |= {(pid, "mailing")} if mailing else set()
        result.contacts.append({"lot": number, "person_id": pid, "phone": tel, "mailing": mailing})


def _add_contacts(
    person, *, name: str, planned: dict | None, given: dict, made: dict, alone: bool, **who
) -> list[str]:
    """What the check planned for someone on record before, or what this row gives
    someone the import has just recorded for another home (the same name only).
    Returns the fields that could not be added: one full Phone list, or a rule about
    this person, never stops everybody else's homes."""
    from community import services
    from core import conflicts

    if person.pk in made:
        if same_person_name(made[person.pk], name) and (given.get("phone") or given.get("mailing")):
            services.record_imported_contact(
                person, phone=given.get("phone") or "", mailing=given.get("mailing"), **who
            )
        return []
    if not planned:
        return []
    if alone:  # the sole board member's own household (D177), as the emails are recorded
        conflicts.record_own_step(
            who["actor"],
            person,
            area="register",
            action="fill_contact",
            request=who["request"],
            household=True,
        )
    if person.user_id is not None and person.user_id == getattr(who["actor"], "pk", None):
        services.record_imported_contact(
            person, phone=planned["phone"], mailing=planned["mailing"], **who
        )
        return []
    # Anyone else on record is told, as of any contact detail the board changes.
    failed = []
    for name_, add in (("phone", _add_phone), ("mailing", _fill_mailing)):
        if not planned[name_]:
            continue
        try:
            # Outside the savepoint: its refusal stays in the audit log.
            services._refuse_after_own_reset(who["actor"], person, who["request"])
            with transaction.atomic():
                add(person, planned[name_], **who)
        except services.CommunityError:
            failed.append(name_)
    return failed


def _add_phone(person, number: str, **who) -> None:
    """Onto the Phone list, unless this import or anyone else put it there."""
    from community import services

    with system_access("register import: phone on record"):
        listed = services._phone_on_list(person, number)
    if not listed:
        services.add_contact_method(person, kind="phone", value=number, untyped=True, **who)


def _fill_mailing(person, m: dict, **who) -> None:
    """Only while they still have none: an address saved since the check stays."""
    from community import services
    from community.models import ContactProfile

    with system_access("register import: address on record"):
        now = ContactProfile.objects.select_for_update().filter(person=person).first()
        if (
            now is not None and (now.mail_to_home is not None or now.mail_street)
        ) or services.old_address(person.pk, now):
            raise services.CommunityError("They have a mailing address by now.")
    _add_mailing(person, m, **who)


def _add_mailing(person, m: dict, **who) -> None:
    from community import services

    services.record_mailing_address(
        person,
        street=m["street"],
        city=m["city"],
        state=m["state"],
        zip_code=m["zip"],
        via="register_import",
        **who,
    )


NOT_ADDED = (
    "the file's could not be added for an owner here who was already in the portal; add it "
    "on their page"
)
CONFLICT_OWNERS = (
    "the owners in the file differ from the current owners on record: if the home was "
    "sold, record the sale as a transfer on the home's page"
)
CONFLICT_ADDRESS = "the home's address on record differs from the file"
CONFLICT_RECORDED = "a different email is on record"
CONFLICT_SIGNED_UP = "this owner has signed up; their email is theirs to change"
CONFLICT_SOMEONE_ELSE = "the email belongs to someone else in the portal; it is not added"
CONFLICT_TWO_PEOPLE = "the file gives the same email to two different owners; it is not added"
CONFLICT_PHONE = "the phone in the file is not on record"
CONFLICT_MAILING = "a different mailing address is on record"
CONFLICT_TYPE = "a different ownership type is on record"
CONFLICT_DELIVERY = (
    "a different delivery choice is on record; only the owner changes it, on My profile"
)
DELIVERY_NEW = (
    "the delivery column is not used for new owners: notices go by mail until each owner "
    "chooses on My profile"
)
CONFLICT_TYPE_DEED = (
    "a different ownership type is on record; this change needs an owner request with the "
    "recorded deed, or a transfer"
)
OWN_EMAILS = "is your home: its emails are left for another board member"
HOUSEHOLD_EMAILS = (
    "an owner here shares a home with you: their email is left for another board member"
)
HOUSEHOLD_CONTACTS = (
    "an owner here shares a home with you: their phone and mailing address are left for "
    "another board member"
)
OTHER_PHONE = (
    "an owner here has another phone on record; it is kept. Add the file's on their page if "
    "it is right"
)
OTHER_MAILING = (
    "an owner here already has a different choice for their mail on record; it is kept. "
    "Change it on their page if the file is right"
)
SECOND_MAILING = (
    "an owner here has a different mailing address on another home in the file; a person "
    "has one, so the first is used. Change it on their page if this one is right"
)
ASKED_OTHER = (
    "an owner here has a different {what} on another home in the file, which is the one asked "
    "about under Conflicts. Add this one on their page if it is right"
)
OWN_ADDRESS = "is your home: its address is left for another board member"
FIELD_LABELS = {
    "owners": "Owners",
    "street_address": "Home's address",
    "email": "Email",
    "phone": "Phone",
    "mailing": "Mailing address",
    "ownership_type": "Ownership type",
    "delivery": "Delivery choice",
}
# "Use the file's" for these asks a fresh passkey or app check (the 0.59.0
# contact-change rule, through the field's own service).
FRESH_FIELDS = frozenset({"email", "phone", "mailing"})


def _email_holders(emails: set[str]) -> dict[str, set]:
    """Who in the portal holds each address (any case): person ids (email on
    record or a contact method) and "login" for a login's address. A few
    queries for the whole file."""
    from allauth.account.models import EmailAddress

    from accounts.models import User
    from community.models import ContactMethod, ContactMethodKind

    holders: dict[str, set] = defaultdict(set)
    if not emails:
        return holders
    with system_access("register import: emails in the portal"):
        for pk, email in Person.objects.exclude(email="").values_list("pk", "email"):
            if email.strip().lower() in emails:
                holders[email.strip().lower()].add(pk)
        for pk, value in ContactMethod.objects.filter(kind=ContactMethodKind.EMAIL).values_list(
            "person_id", "value"
        ):
            if value.strip().lower() in emails:
                holders[value.strip().lower()].add(pk)
        for email in User.objects.values_list("email", flat=True):
            if (email or "").lower() in emails:
                holders[email.lower()].add("login")
        for email in EmailAddress.objects.values_list("email", flat=True):
            if (email or "").lower() in emails:
                holders[email.lower()].add("login")
    return holders


def _profiles(person_ids) -> tuple[dict, dict]:
    """The phones (E.164 forms and the first one as shown) and the mailing
    address for post of each person, a few queries for the whole file."""
    from community.models import ContactMethod, ContactMethodKind, ContactProfile
    from core import phones as phone_rules

    phones: dict[int, dict] = defaultdict(lambda: {"tels": set(), "first": ""})
    mailing: dict[int, dict] = {}
    with system_access("register import: contact details on record"):
        for pk, value in (
            ContactMethod.objects.filter(person_id__in=person_ids, kind=ContactMethodKind.PHONE)
            .order_by("id")
            .values_list("person_id", "value")
        ):
            entry = phones[pk]
            entry["tels"].add(phone_rules.tel(value) or value)
            entry["first"] = entry["first"] or phone_rules.display(value)
        for profile in ContactProfile.objects.filter(person_id__in=person_ids):
            if profile.mail_to_home is False and profile.mail_street:
                mailing[profile.person_id] = {
                    "street": _clean(f"{profile.mail_street} {profile.mail_unit}"),
                    "city": profile.mail_city,
                    "state": profile.mail_state,
                    "zip": profile.mail_zip,
                }
    return phones, mailing


def _deliveries(person_ids) -> dict[int, str]:
    """Each person's one delivery choice ("email", "post" or "")."""
    from community.models import ContactProfile
    from community.services import delivery_choice

    with system_access("register: delivery choices on record"):
        return {
            p.person_id: delivery_choice(p)
            for p in ContactProfile.objects.filter(person_id__in=person_ids)
        }


def mailing_line(mailing: dict | None) -> str:
    if not mailing:
        return ""
    return f"{mailing['street']}, {mailing['city']}, {mailing['state']} {mailing['zip']}"


def _same_mailing(a: dict | None, b: dict | None) -> bool:
    def norm(m):
        return tuple(_clean(m[k]).lower() for k in ("street", "city", "state", "zip"))

    return bool(a) and bool(b) and norm(a) == norm(b)


def _type_allowed(kind: str, owners: int) -> bool:
    """The ownership types a board correction may set (the deed rules, D41):
    sole for a home with one owner, joint for two or more, a trust or an
    entity for any. Anything else is an owner request or a transfer."""
    if kind == OwnershipType.SOLE:
        return owners == 1
    if kind == OwnershipType.JOINT:
        return owners >= 2
    return kind in (OwnershipType.TRUST, OwnershipType.ENTITY)


def _compare(result: Check, lots, existing, recorded, *, actor, me, known) -> None:
    """Homes already on record (D54 addendum, owner 2026-12-07).

    A missing email is filled in only for a current owner whose name matches
    the file's (``services.name_key``), who has no email and no login, when
    nobody else in the portal has the address and the file gives it to
    nobody else. Every other difference is a conflict, per lot and field,
    with the portal's and the file's values for the board to see and a
    choice that starts at "Keep the portal's"; "Use the file's" is offered
    only where it is safe and goes through the field's own service (applied
    by ``run_import``). Different owners are never changed by an import: a
    sale is a transfer on the home's page (D41)."""
    from community import services
    from core import phones as phone_rules

    key = services.name_key
    given: dict[str, set] = defaultdict(set)  # email -> the names the file gives it to
    for lot in lots.values():
        for o in lot["owners"]:
            if o["email"]:
                given[o["email"].lower()].add(key(o["name"]))
    from core import sole_board

    sole = sole_board.applies(actor)
    own_cache: dict[int, bool] = {}
    household_cache: dict[int, bool] = {}

    def household(person_id: int, number: int) -> bool:
        """``set_email_by_board``'s household refusal (D65): someone who
        shares a home with the importer has their email recorded by
        another board member."""
        if person_id not in household_cache:
            household_cache[person_id] = _own_or_alone(
                result, actor, Person(pk=person_id), number, sole=sole
            )
        return household_cache[person_id]

    def own(number: int) -> bool:
        if number not in own_cache:
            lists_me = me is not None and any(
                known.get(o["email"].lower()) == me for o in lots[number]["owners"] if o["email"]
            )
            if lists_me and sole:
                lists_me = False
                if number not in result.alone_lots:
                    result.alone_lots.append(number)
            own_cache[number] = lists_me or _own_or_alone(
                result, actor, existing.get(number), number, sole=sole
            )
        return own_cache[number]

    def add(number, field_, message, *, portal="", file="", person=None, value=None, choice=False):
        lot = existing[number]
        mine = own(number)
        result.conflicts.append(
            Conflict(
                lot=number,
                lot_id=lot.pk,
                field=field_,
                message=message,
                portal=portal,
                file=file,
                person_id=person["pk"] if person else None,
                person_name=person["name"] if person else "",
                ownership_id=person["ownership_id"] if person else None,
                value=value,
                choice=choice and not mine,
                own=mine and choice,
            )
        )

    # The home's address, for every home already on record.
    for number in sorted(lots):
        current = existing.get(number)
        if current is None or not current.has_address or not lots[number]["address"]:
            continue  # nothing to compare; a blank in the file never wipes one
        if address_key(current.street_address) != address_key(lots[number]["address"]):
            add(
                number,
                "street_address",
                CONFLICT_ADDRESS,
                portal=_clean(current.street_address),
                file=lots[number]["address"],
                value=lots[number]["address"],
                choice=True,
            )
    candidates: list[tuple[int, dict, str]] = []
    matched_rows: list[tuple[int, dict, dict]] = []
    for number in sorted(recorded):
        lot = lots[number]
        people = recorded[number]
        by_name: dict[str, dict] = {}
        for person in people.values():
            for name in person["names"]:
                by_name.setdefault(name, person)
        names = {key(o["name"]) for o in lot["owners"]}
        matched = {by_name[n]["pk"] for n in names if n in by_name}
        if any(n not in by_name for n in names) or matched != set(people):
            add(
                number,
                "owners",
                CONFLICT_OWNERS,
                portal="; ".join(sorted(p["name"] for p in people.values())),
                file="; ".join(o["name"] for o in lot["owners"]),
            )
            continue
        for o in lot["owners"]:
            person = by_name[key(o["name"])]
            matched_rows.append((number, person, o))
            if o["email"]:
                candidates.append((number, person, o["email"].lower()))
    holders = _email_holders({email for _n, _p, email in candidates})
    planned: dict[str, int] = {}
    for number, person, email in candidates:
        if person["email"] == email:
            continue  # already on record
        shared = len(given[email]) > 1 or planned.get(email, person["pk"]) != person["pk"]
        elsewhere = bool(holders.get(email, set()) - {person["pk"]})
        if person["user_id"]:
            add(
                number,
                "email",
                CONFLICT_SIGNED_UP,
                portal=person["email"],
                file=email,
                person=person,
            )
            continue
        if person["email"]:
            if shared or elsewhere:
                message = CONFLICT_TWO_PEOPLE if shared else CONFLICT_SOMEONE_ELSE
                add(number, "email", message, portal=person["email"], file=email, person=person)
            else:
                add(
                    number,
                    "email",
                    CONFLICT_RECORDED,
                    portal=person["email"],
                    file=email,
                    person=person,
                    value=email,
                    choice=True,
                )
            continue
        if shared:
            add(number, "email", CONFLICT_TWO_PEOPLE, file=email, person=person)
            continue
        if elsewhere:
            add(number, "email", CONFLICT_SOMEONE_ELSE, file=email, person=person)
            continue
        if own(number):
            if number not in result.own_emails:
                result.own_emails.append(number)
                result.notes.append(Problem(OWN_EMAILS, lot=number))
            continue
        if household(person["pk"], number):
            if number not in result.household_emails:
                result.household_emails.append(number)
                result.notes.append(Problem(HOUSEHOLD_EMAILS, lot=number))
            continue
        if planned.get(email) == person["pk"]:
            continue  # the same owner on another home in the file
        planned[email] = person["pk"]
        result.emails.append({"lot": number, "person_id": person["pk"], "email": email})
    phones, mailing = _profiles({p["pk"] for _n, p, _o in matched_rows})
    deliveries = _deliveries({p["pk"] for _n, p, _o in matched_rows})
    for number, person, o in matched_rows:
        if o.get("delivery") and o["delivery"] != deliveries.get(person["pk"], ""):
            # Never chosen by the file (D44 consent is the owner's own).
            add(
                number,
                "delivery",
                CONFLICT_DELIVERY,
                portal=deliveries.get(person["pk"], "") or "not chosen",
                file=o["delivery"],
                person=person,
            )
        if o.get("phone"):
            tel = phone_rules.tel(o["phone"])
            on_file = phones.get(person["pk"])
            if tel and not (on_file and tel in on_file["tels"]):
                add(
                    number,
                    "phone",
                    CONFLICT_PHONE,
                    portal=on_file["first"] if on_file else "",
                    file=phone_rules.display(tel),
                    person=person,
                    value=tel,
                    choice=True,
                )
        if o.get("mailing") and not _same_mailing(o["mailing"], mailing.get(person["pk"])):
            add(
                number,
                "mailing",
                CONFLICT_MAILING,
                portal=mailing_line(mailing.get(person["pk"])),
                file=mailing_line(o["mailing"]),
                person=person,
                value=o["mailing"],
                choice=True,
            )
        if o["kind"] and o["kind"] != person["type"]:
            allowed = _type_allowed(o["kind"], len(recorded[number]))
            add(
                number,
                "ownership_type",
                CONFLICT_TYPE if allowed else CONFLICT_TYPE_DEED,
                portal=OwnershipType(person["type"]).label,
                file=OwnershipType(o["kind"]).label,
                person=person,
                value=o["kind"],
                choice=allowed,
            )


# --- Writing -----------------------------------------------------------------------------


def chosen(result: Check, choices: dict | None) -> list[Conflict]:
    """The conflicts where the board chose the file's value (``choices``:
    the posted form, ``choice-<key>`` = "file"); every other one is kept."""
    choices = choices or {}
    return [c for c in result.choices if choices.get(f"choice-{c.key}") == "file"]


def needs_fresh(result: Check, choices: dict | None) -> bool:
    """A fresh passkey or app check is needed for "Use the file's" on an
    email, phone or mailing address, and for any missing email the import
    fills in (release review R-1: the email decides where an invitation
    goes, the same rule as the person page's ``set_email_by_board``)."""
    return (
        bool(result.emails)
        or bool(result.contacts)
        or bool(result.alone_lots)
        or any(c.field in FRESH_FIELDS for c in chosen(result, choices))
    )


def _apply(conflict: Conflict, *, actor, request) -> None:
    """One "Use the file's", through the same service as the field's own
    page, so its rules, audit and notices apply (D54 addendum)."""
    from community import services

    with system_access("register import: apply a choice"):
        lot = Lot.objects.get(pk=conflict.lot_id)
        person = Person.objects.filter(pk=conflict.person_id).first()
        ownership = Ownership.objects.filter(pk=conflict.ownership_id).first()
    if conflict.field == "street_address":
        services.set_lot_address(lot, conflict.value, actor=actor, request=request)
    elif conflict.field == "email":
        services.set_email_by_board(person, conflict.value, actor=actor, request=request)
    elif conflict.field == "phone":
        _add_phone(person, conflict.value, actor=actor, request=request)
    elif conflict.field == "mailing":
        _add_mailing(person, conflict.value, actor=actor, request=request)
    elif conflict.field == "ownership_type":
        services.set_ownership_type(ownership, conflict.value, actor=actor, request=request)
    else:  # owners: never by import (a transfer, D41)
        raise RegisterError("Owners are never changed by an import.")


def _require_fresh_for_emails(result: Check, *, actor, request) -> None:
    """Release review R-1: filling in a missing email, phone or mailing address
    of someone already on record needs a fresh passkey or app check for anyone but
    SYSTEM (the command), exactly as ``set_email_by_board`` does. Refused before anything
    is written."""
    from core import fresh_mfa
    from core.policy import SYSTEM

    if not (result.emails or result.contacts) or actor is SYSTEM:
        return
    user = getattr(request, "user", None) if request is not None else None
    if (
        user is None
        or getattr(user, "pk", None) != getattr(actor, "pk", None)
        or not fresh_mfa.is_fresh(request)
    ):
        raise RegisterError(
            "Confirm it's you with your passkey or authenticator app to add the missing "
            "emails or contact details. Nothing was imported."
        )


def write(result: Check, *, actor, request=None, choices: dict | None = None) -> dict:
    """Write a checked register in one transaction through the community
    services, as ``actor`` (``core.policy.SYSTEM`` from the command, the
    board member in the portal). Returns the counts written."""
    from community import services

    if result.problems:
        raise RegisterError("The register has problems; nothing was written.")
    _require_fresh_for_emails(result, actor=actor, request=request)
    created_people = matched_people = created_lots = filled = 0
    left: list[int] = []
    not_added: list[list] = []  # a contact detail the portal refused, for the done page
    with transaction.atomic():
        # Owner 2026-12-07: homes with no owner yet, and the address of a
        # home recorded while still being built.
        for number in result.empty_homes:
            with system_access("register import: lot"):
                exists = Lot.objects.filter(number=number).exists()
            if not exists:
                services.record_lot(
                    number=number,
                    street_address=result.lots[number]["address"],
                    actor=actor,
                    request=request,
                    allow_blank=True,
                )
                created_lots += 1
        for number, address in sorted(result.addresses.items()):
            with system_access("register import: lot"):
                lot = Lot.objects.get(number=number)
            services.set_lot_address(lot, address, actor=actor, request=request)
        # D54 addendum: missing emails first, so an owner of another home in
        # the file with the same name and email is matched to them.
        for fill in result.emails:
            filled_now = services.fill_email_from_register(fill["person_id"], fill["email"])
            if filled_now and fill["lot"] in result.alone_lots:
                # The sole board member's own home or household (D177): a fill
                # actually made is recorded as approved alone, in this
                # transaction (review of PR 179).
                from core import conflicts

                person = Person(pk=fill["person_id"])  # its id is all the record needs
                conflicts.record_own_step(
                    actor,
                    person,
                    area="register",
                    action="fill_email",
                    request=request,
                    household=True,
                )
            filled += filled_now
        if filled:
            from audit.services import record_event
            from core.policy import SYSTEM

            record_event(
                "register.emails_filled",
                actor=None if actor is SYSTEM else actor,
                request=request,
                metadata={"emails": filled},
            )
        contacts = {(c["lot"], c["person_id"]): c for c in result.contacts}
        given_contacts: set[int] = set()  # people on record who got a phone or address
        made: dict[int, str] = {}  # people this import records -> their name in the file
        for number, owners in result.fill.items():
            with system_access("register import: lot"):
                lot = Lot.objects.filter(number=number).first()
            if lot is None:
                lot = services.record_lot(
                    number=number,
                    street_address=result.lots[number]["address"],
                    actor=actor,
                    request=request,
                )
                created_lots += 1
            # The importer first (the sole board member's own home, D177): a
            # self-recorded ownership is allowed only while the home has no
            # owner yet (review 0.84.0 M3), so their co-owners come after.
            mine = _importer_email(actor)
            importer = _person_of(actor)
            owners = sorted(
                owners,
                key=lambda o: (
                    not (
                        (o["email"] or "").lower() == mine
                        or (importer is not None and o.get("person_id") == importer)
                    )
                ),
            )
            for owner in owners:
                person = None
                email = owner["email"]
                if email:
                    # The same email AND the same name (review 2026-12-25): an
                    # address that became someone else's since the check is
                    # left off, never a reason to make them this home's owner.
                    with system_access("register import: match person"):
                        # The person the check matched first, whatever email the
                        # portal keeps for them.
                        checked = owner.get("person_id")
                        holders = sorted(
                            Person.objects.filter(
                                Q(email__iexact=email) | Q(pk=checked), merged_into__isnull=True
                            ),
                            key=lambda p: (p.pk != checked, p.pk),
                        )
                    person = next(
                        (
                            p
                            for p in holders
                            if same_person_name(owner["name"], p.display_name)
                            or same_person_name(owner["name"], p.legal_name)
                            # The importer's own row, on the email alone, where
                            # the check said so.
                            or (p.pk == importer and owner.get("person_id") == importer)
                        ),
                        None,
                    )
                    if person is None and holders:
                        email = ""
                if person is None:
                    person = services.record_person(
                        display_name=owner["name"],
                        email=email,
                        actor=actor,
                        request=request,
                    )
                    created_people += 1
                    made[person.pk] = owner["name"]
                    if owner.get("phone") or owner.get("mailing"):
                        services.record_imported_contact(
                            person,
                            phone=owner.get("phone", ""),
                            mailing=owner.get("mailing"),
                            actor=actor,
                            request=request,
                        )
                else:
                    matched_people += 1
                    planned = contacts.get((number, person.pk))
                    refused = _add_contacts(
                        person,
                        name=owner["name"],
                        planned=planned,
                        given=owner,
                        made=made,
                        alone=number in result.alone_lots,
                        actor=actor,
                        request=request,
                    )
                    not_added += [[number, FIELD_LABELS[f], NOT_ADDED, "kept"] for f in refused]
                    if planned and any(
                        planned[f] and f not in refused for f in ("phone", "mailing")
                    ):
                        given_contacts.add(person.pk)
                kind = owner["kind"] or (
                    OwnershipType.JOINT if len(owners) > 1 else OwnershipType.SOLE
                )
                services.record_ownership(
                    person=person,
                    lot=lot,
                    start_date=owner["since"],
                    ownership_type=kind,
                    actor=actor,
                    request=request,
                )
        # Homes listing the importer: the home is added, the owners are left
        # for another board member.
        for number in result.own_lots:
            with system_access("register import: lot"):
                exists = Lot.objects.filter(number=number).exists()
            if not exists:
                services.record_lot(
                    number=number,
                    street_address=result.lots[number]["address"],
                    actor=actor,
                    request=request,
                )
                created_lots += 1
        # D54 addendum: the conflicts where the board chose the file's value.
        applied = chosen(result, choices)
        for conflict in applied:
            try:
                _apply(conflict, actor=actor, request=request)
            except (ValueError, PermissionError) as exc:  # CommunityError and refusals
                raise RegisterError(
                    f"lot {conflict.lot}, {conflict.label.lower()}: {exc} Nothing was imported."
                ) from exc
        if result.conflicts:
            from audit.services import record_event
            from core.policy import SYSTEM

            per_field = {f: 0 for f in FIELD_LABELS if f not in ("owners", "delivery")}
            for conflict in applied:
                per_field[conflict.field] += 1
            record_event(
                "register.changes_applied",
                actor=None if actor is SYSTEM else actor,
                request=request,
                metadata={**per_field, "kept": len(result.conflicts) - len(applied)},
            )
        # D169: the collection stage carried over, through the ledger's
        # service (board only; nothing recorded twice on a re-import).
        if result.stages:
            from core import conflicts
            from ledger import services as ledger_services

            for number, carried in sorted(result.stages.items()):
                with system_access("register import: lot"):
                    lot = Lot.objects.get(number=number)
                if conflicts.own_matter(
                    actor, lot, record=True, area="register import", action="carried_stage"
                ):
                    # Became the importer's home since the check: left for
                    # another board member, never a failed import (BUG-002).
                    left.append(number)
                    continue
                try:
                    ledger_services.record_carried_stage(
                        lot,
                        stage=carried["stage"],
                        last_notice_on=carried["last_notice_on"],
                        citation=carried["citation"],
                        actor=actor,
                        source="import",
                        request=request,
                    )
                except ValueError as exc:  # CarriedStageError: nothing is written
                    raise RegisterError(f"lot {number}: {exc}") from exc
    if left:
        from core import conflicts

        for number in left:
            result.stages.pop(number, None)
            result.own_stages.append(number)
            with system_access("register import: lot"):
                lot = Lot.objects.get(number=number)
            # Audited once the import commits (refuse_own_stages audits the
            # ones the check found, before the import's transaction).
            transaction.on_commit(
                lambda lot=lot: conflicts.audit_refusal(
                    actor, lot, area="collection", action="carry_over", request=request
                )
            )
    counts = result.counts()
    counts.update(
        lots_created=created_lots,
        people_created=created_people,
        people_matched=matched_people,
        emails=filled,
        contacts=len(given_contacts),
        # Lot numbers, field names, fixed wording and the outcome only (no
        # values): shown again on the done page.
        conflict_list=[
            [c.lot, c.label, c.message, "changed" if c in applied else "kept"]
            for c in result.conflicts
        ]
        + not_added,
        changed=len(applied),
    )
    return counts


def refuse_own_stages(result: Check, *, actor, request=None) -> None:
    """Audit the importer's own homes whose stage or emails the import leaves
    for another board member (D65: an own-matter refusal is always audited).
    Called before the import's transaction, so a later rollback keeps it."""
    from core import conflicts

    for numbers, area, action in (
        (result.own_stages, "collection", "carry_over"),
        (result.own_emails, "register", "fill_email"),
        (result.household_emails, "register", "fill_email"),
        (result.household_contacts, "register", "fill_contact"),
    ):
        if not numbers:
            continue
        with system_access("register import: lot"):
            lots = list(Lot.objects.filter(number__in=numbers).order_by("number"))
        for lot in lots:
            conflicts.audit_refusal(actor, lot, area=area, action=action, request=request)


# --- Uploaded files (the portal) -------------------------------------------------------


UPLOAD_TYPES = {"csv", "xlsx"}


class UploadError(ValueError):
    """An upload that was refused. The message is safe to show."""


def scan(fileobj):  # a seam for tests, like documents.services.scan
    from documents.scanning import scan as run

    return run(fileobj)


def latest_scan(record: RegisterImport) -> str:
    newest = record.scans.first()
    return newest.result if newest else record.scan_result


def scan_ok(record: RegisterImport) -> bool:
    from documents.services import scan_allows_download

    return scan_allows_download(latest_scan(record))


def upload(uploaded, *, actor, request=None) -> RegisterImport:
    """Check, scan and store an uploaded register privately. Board only
    (``ownership.manage``). Nothing is imported here."""
    from audit.services import record_event
    from core.policy import require
    from documents.models import ScanResult
    from documents.validation import UploadRejected, check_upload, safe_filename

    require(actor, "ownership.manage")
    if uploaded is None:
        raise UploadError("Choose the register file (CSV or Excel .xlsx).")
    name = (uploaded.name or "").lower()
    if name.endswith((".xlsm", ".xlsb", ".xls", ".xltm")):
        raise UploadError(
            "Only CSV and Excel .xlsx files are accepted. Save the workbook as "
            "'Excel Workbook (.xlsx)': workbooks with macros are never accepted."
        )
    if uploaded.size is not None and uploaded.size > MAX_BYTES:
        raise UploadError(f"A register file must be {MAX_BYTES // 1_000_000} MB or smaller.")
    try:
        kind = check_upload(uploaded, allowed=UPLOAD_TYPES)
    except UploadRejected as exc:
        raise UploadError(str(exc)) from exc
    digest = hashlib.sha256()
    for chunk in uploaded.chunks():
        digest.update(chunk)
    uploaded.seek(0)
    result, _scanner = scan(uploaded)
    if result == ScanResult.INFECTED:
        record_event(
            "register.upload_blocked", actor=actor, request=request, metadata={"reason": "malware"}
        )
        raise UploadError("The file was flagged by the malware scanner and was not stored.")
    record = RegisterImport(
        kind=kind.ext,
        original_filename=safe_filename(uploaded.name, kind.ext),
        size=uploaded.size,
        sha256=digest.hexdigest(),
        scan_result=result,
        uploaded_by=actor,
    )
    with transaction.atomic():
        record.file.save("upload", uploaded, save=False)
        record.save()
        record_event(
            "register.file_uploaded",
            actor=actor,
            request=request,
            target=record,
            metadata={"kind": kind.ext, "scan": result, "size": uploaded.size},
        )
    return record


def rescan(record: RegisterImport, *, actor, request=None) -> str:
    from audit.services import record_event
    from community.models import RegisterImportScan
    from core.policy import require

    require(actor, "ownership.manage")
    if not record.has_file:
        raise UploadError("The file has been removed.")
    with record.file.open("rb") as fh:
        result, scanner = scan(fh)
    RegisterImportScan.objects.create(register_import=record, result=result, scanner=scanner)
    record_event(
        "register.file_rescanned",
        actor=actor,
        request=request,
        target=record,
        metadata={"scan": result},
    )
    return result


def load(record: RegisterImport) -> Sheet:
    """Read a stored register; only once its scan allows it."""
    if not record.has_file:
        raise RegisterError("The file has been removed.")
    if not scan_ok(record):
        raise RegisterError("The file has not passed the malware check.")
    with record.file.open("rb") as fh:
        data = fh.read(MAX_BYTES + 1)
    return read(data, record.kind)


def run_import(
    record: RegisterImport, *, expect: str, actor, request=None, choices: dict | None = None
) -> dict:
    """Import a stored, checked register as the board member ``actor``."""
    from audit.services import record_event
    from core.policy import require

    require(actor, "ownership.manage")
    require(actor, "person.manage")
    if record.imported_at is None:
        # Outside the import's transaction: the own-home refusals stay
        # audited whatever happens to the import (BUG-002).
        # A file that cannot be read is refused below with its own message.
        with contextlib.suppress(RegisterError):
            refuse_own_stages(check(load(record), actor=actor), actor=actor, request=request)
    with transaction.atomic():
        locked = RegisterImport.objects.select_for_update().get(pk=record.pk)
        if locked.imported_at is not None:
            raise UploadError("This file has already been imported.")
        result = check(load(locked), actor=actor)
        if result.problems:
            raise UploadError("The file has problems; fix them and upload it again.")
        if result.fingerprint() != expect:
            raise UploadError(
                "The register changed since it was checked. Check the new figures and import again."
            )
        counts = write(result, actor=actor, request=request, choices=choices)
        locked.imported_at = timezone.now()
        locked.imported_by = actor
        locked.counts = counts
        locked.save(update_fields=["imported_at", "imported_by", "counts"])
        record_event(
            "register.imported",
            actor=actor,
            request=request,
            target=locked,
            metadata={
                "lots": counts["lots_filled"],
                "owners": counts["owners"],
                "people_created": counts["people_created"],
                "lots_created": counts["lots_created"],
                "lots_left_alone": counts["lots_left_alone"],
                "people_matched": counts["people_matched"],
                "rows": counts["rows"],
                "stages": counts["stages"],
                "emails": counts["emails"],
                "contacts": counts["contacts"],
                "conflicts": counts["conflicts"],
                "changed": counts["changed"],
            },
        )
    return counts


def remove_file(record: RegisterImport, *, actor, request=None, reason: str = "board") -> None:
    """Delete the stored file (it holds personal data); the record stays."""
    from audit.services import record_event
    from core.policy import SYSTEM, require

    if actor is not SYSTEM:
        require(actor, "ownership.manage")
    with transaction.atomic():
        locked = RegisterImport.objects.select_for_update().get(pk=record.pk)
        if not locked.has_file:
            return
        # The file goes first: if the bucket refuses, the record still
        # shows the file as kept and the board (or tonight's run) tries again.
        locked.file.storage.delete(locked.file.name)
        locked.file = ""
        locked.file_removed_at = timezone.now()
        locked.file_removed_by = None if actor is SYSTEM else actor
        locked.save(update_fields=["file", "file_removed_at", "file_removed_by"])
        record_event(
            "register.file_removed",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=locked,
            metadata={"reason": reason},
        )


def purge_old_files(now=None) -> int:
    """Remove register files older than ``REGISTER_IMPORT_FILE_DAYS`` (the
    nightly task). Audited per file with reason "retention"."""
    from core.policy import SYSTEM

    now = now or timezone.now()
    cutoff = now - datetime.timedelta(days=settings.REGISTER_IMPORT_FILE_DAYS)
    old = RegisterImport.objects.filter(uploaded_at__lt=cutoff, file_removed_at__isnull=True)
    count = 0
    for record in old.exclude(file=""):
        remove_file(record, actor=SYSTEM, reason="retention")
        count += 1
    return count


# --- The current register, in the template's format (D54 addendum) --------------------


def export_rows(*, actor) -> list[list[str]]:
    """Every home with its current owners, one row per owner (joint owners
    on repeated rows), in the template's columns and order: name (the legal
    name when recorded), email, the ownership's start and type, the first
    phone, the mailing address for post and the delivery choice (0.86.0:
    email, post or blank). The collection columns stay empty; former owners
    are left out. A home with no owner yet is one row with the owner columns
    empty (owner 2026-12-07). Board only
    (``ownership.manage``). Uploading it unedited changes nothing."""
    from core import phones as phone_rules
    from core.policy import require

    require(actor, "ownership.manage")
    with system_access("register export"):
        ownerships = list(
            Ownership.objects.active().select_related("lot", "person").order_by("lot__number", "id")
        )
        owned = {o.lot_id for o in ownerships}
        empty = list(Lot.objects.exclude(pk__in=owned).order_by("number"))
    phones, mailing = _profiles({o.person_id for o in ownerships})
    deliveries = _deliveries({o.person_id for o in ownerships})
    rows = []
    for lot in empty:  # one row with the owner columns empty (owner 2026-12-07)
        rows.append([str(lot.number), _clean(lot.street_address)] + [""] * (len(ALL_COLUMNS) - 2))
    for o in ownerships:
        person = o.person
        m = mailing.get(person.pk) or {}
        rows.append(
            [
                str(o.lot.number),
                _clean(o.lot.street_address),
                _clean(person.legal_name or person.display_name),
                (person.email or "").strip(),
                o.start_date.isoformat(),
                o.ownership_type,
                phone_rules.display(phones[person.pk]["first"]) if person.pk in phones else "",
                m.get("street", ""),
                m.get("city", ""),
                m.get("state", ""),
                m.get("zip", ""),
                "",
                "",
                "",
                deliveries.get(person.pk, ""),
            ]
        )
    rows.sort(key=lambda r: int(r[0]))
    return rows


def export_csv(rows) -> bytes:
    return _csv_bytes(rows)


def export_xlsx(rows) -> bytes:
    return _xlsx_bytes(rows)


# --- Templates ---------------------------------------------------------------------------

EXAMPLE_ROWS = [
    [
        "1",
        "100 Example Lane",
        "EXAMPLE \u2013 delete: Pat Sample",
        "pat.sample@example.com",
        "2019-06-14",
        "sole",
        "215-555-0100",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
        "",
    ],
    [
        "2",
        "102 Example Lane",
        "EXAMPLE \u2013 delete: Sam Sample",
        "",
        "2021-03-02",
        "joint",
        "",
        "PO Box 100",
        "Exampleton",
        "PA",
        "19000",
        "first",
        "2026-10-15",
        "Example Co. notice log, October 2026",
        "",
    ],
]

INSTRUCTIONS = [
    ("lot", "Required", "The lot number on the plat, a whole number (1, 2, 3 ...)."),
    (
        "street_address",
        "Required",
        "The home's street address, e.g. 100 Example Lane. People know homes by this. "
        "Only a home with no owner yet that is still being built may leave it blank; it "
        "shows as Lot N (no address yet) until a later upload adds it.",
    ),
    (
        "owner_name",
        "Required with an owner",
        "The owner's name as on the deed. One row per owner: repeat the lot and address "
        "on a second row for joint owners (a husband and wife are two rows). A trust or "
        "company is one owner. For a home with no owner yet, leave every owner column "
        "blank (one row for the home).",
    ),
    (
        "owner_email",
        "Optional",
        "Their email, used for the invitation to sign in. Someone already in the portal "
        "with this email and the same name is matched, not added twice. Joint owners who "
        "share one email: it stays with the one who has it in the portal already, else goes to "
        "the first of them listed, and the others can add their "
        "own later. The same goes for owners of two homes with one email, or an email that "
        "belongs to someone with another name: the check page lists each one.",
    ),
    (
        "owner_since",
        "Required with an owner",
        "The deed date, YYYY-MM-DD (e.g. 2019-06-14). An Excel date cell works too.",
    ),
    (
        "ownership_type",
        "Optional",
        "sole, joint, trust or entity. Blank: sole, or joint when a lot has several owners.",
    ),
    ("owner_phone", "Optional", "A phone number, e.g. 215-555-0123."),
    (
        "mailing_street",
        "Optional",
        "Only when post goes somewhere other than the home: the street or PO box.",
    ),
    ("mailing_city", "Optional", "With mailing_street: the city or town."),
    ("mailing_state", "Optional", "With mailing_street: the two-letter state, e.g. PA."),
    ("mailing_zip", "Optional", "With mailing_street: the 5-digit ZIP code."),
    (
        "collection_stage",
        "Optional",
        "Only for a home behind with the previous manager: where its collection stood "
        "there: none, reminder, first, second, final or attorney (a lien or the "
        "attorney). The portal's notices continue from that stage.",
    ),
    (
        "last_notice_on",
        "Optional",
        "With collection_stage: the date of the last notice the previous manager sent, "
        "YYYY-MM-DD (needed from the first notice on).",
    ),
    (
        "collection_citation",
        "Optional",
        "With collection_stage: where it is recorded in the previous manager's records, "
        "e.g. Old company notice log, October 2026.",
    ),
    (
        "delivery",
        "Leave as it is",
        "How the owner gets notices, statements and letters: email, post, or blank when "
        "they have not chosen. The download fills it in; an upload never changes it, "
        "because only the owner chooses email, on My profile. Until then, notices go by "
        "mail.",
    ),
]

INSTRUCTION_NOTES = [
    "Delete the two EXAMPLE rows before importing: rows whose lot or owner name starts "
    "with EXAMPLE are refused.",
    "Keep the header row (row 1) exactly as it is. Other columns are ignored.",
    "Joint owners: one row each, with the same lot and address. Small differences in "
    "the address (Lane or Ln, capitals, a period) are fine; the first row's spelling "
    "is kept. The same owner listed twice is skipped.",
    "Homes that already have current owners in the portal keep them; a change of owner "
    "is a transfer on the home's page. Uploading the register again fills in a missing "
    "email for a current owner whose name matches, who has no email and has not signed "
    "up yet, when nobody else in the portal has that email. Anything else that differs "
    "is listed as a conflict to look at: the portal's record is kept unless you choose the "
    "file's (never for owners: a sale is a transfer on the home's page).",
    "To correct what the portal holds, download the current register on the import page, "
    "edit it and upload it again; uploading it unedited changes nothing.",
    "Importing the same file twice is safe: nothing is added twice. To add emails, add "
    "them to your copy of the file and upload it again.",
    "This file will hold owners' names and emails. Keep it private and delete your copy "
    "after the import.",
]


def _csv_bytes(rows) -> bytes:
    from core.lists import safe_cell

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(ALL_COLUMNS)
    writer.writerows([safe_cell(c) for c in row] for row in rows)
    return ("\ufeff" + out.getvalue()).encode("utf-8")


def template_csv() -> bytes:
    return _csv_bytes(EXAMPLE_ROWS)


def template_xlsx() -> bytes:
    return _xlsx_bytes(EXAMPLE_ROWS, examples=True)


def _xlsx_bytes(rows, *, examples: bool = False) -> bytes:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    from core.lists import safe_cell

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Register"
    sheet.append(ALL_COLUMNS)
    bold = Font(bold=True)
    for cell in sheet[1]:
        cell.font = bold
    grey = PatternFill("solid", fgColor="EEEEEE")
    for values in rows:
        # Text is formula-safe (a leading = never becomes a formula).
        row = [safe_cell(v) for v in values]
        row[0] = int(row[0])
        row[4] = datetime.date.fromisoformat(row[4]) if row[4] else None
        sheet.append(row)
    for row in sheet.iter_rows(min_row=2, max_row=1 + len(rows)):
        for cell in row:
            if examples:
                cell.fill = grey
        row[4].number_format = "yyyy-mm-dd"
        for cell in (row[6], row[10]):  # phone and ZIP stay text
            cell.number_format = "@"
    widths = [6, 26, 32, 28, 12, 15, 15, 22, 16, 13, 11, 16, 14, 36, 10]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[openpyxl.utils.get_column_letter(index)].width = width
    sheet.freeze_panes = "A2"

    notes = workbook.create_sheet("Instructions")
    notes.append(["Home and owner register: how to fill it in"])
    notes["A1"].font = Font(bold=True, size=13)
    notes.append([])
    notes.append(["Column", "Required?", "What to enter"])
    for cell in notes[3]:
        cell.font = bold
    for row in INSTRUCTIONS:
        notes.append(list(row))
    notes.append([])
    for note in INSTRUCTION_NOTES:
        notes.append([note])
    notes.column_dimensions["A"].width = 18
    notes.column_dimensions["B"].width = 11
    notes.column_dimensions["C"].width = 90
    for row in notes.iter_rows(min_row=4):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    out = io.BytesIO()
    workbook.save(out)
    return out.getvalue()
