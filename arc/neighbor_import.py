"""Import home neighbors (D176, owner 2026-12-07): each home's left and right
neighbors and other affected homes from the development plan, from a
spreadsheet, instead of one home at a time on Home neighbors.

The same pattern as the register import (D54, ``community.register_import``):
an upload with limits and a malware scan gate, a private stored file removed
later, a dry-run check page, Import, and a done page. Board only, with the
permission of the Home neighbors page (``arc.configure``). Every change goes
through ``arc.signoffs.set_neighbors``, so its rules and its audit apply.

Columns (header row required)::

    lot,left_neighbor,right_neighbor,also_affected

Each value is a lot number; ``also_affected`` holds several, separated by
commas, semicolons or spaces. A blank cell means no neighbor on that side.
Not symmetric: each row is that home's own neighbors. Homes not in the file
are left as they are.

Recorded neighbors are the up-to-date record: where the file differs from a
side the portal already has, the portal's is kept unless the board chooses
the file's (the register's conflict pattern). A side the portal has empty is
filled in from the file. Requests already started keep the neighbors they
were sent to (``SignoffRequest.locked``); the new neighbors apply to new ones.

Nothing from the file is logged or audited except counts.
"""

from __future__ import annotations

import csv
import datetime
import hashlib
import io
import re
from dataclasses import dataclass, field

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from arc.models import OPEN_STATES, ArcRequest, LotNeighbor, NeighborImport
from community import register_import as ri
from community.models import Lot
from core.scoping import system_access

COLUMNS = ["lot", "left_neighbor", "right_neighbor", "also_affected"]
SIDES = ("left", "right", "other")
SIDE_COLUMN = {"left": "left_neighbor", "right": "right_neighbor", "other": "also_affected"}
SIDE_LABELS = {"left": "Left neighbor", "right": "Right neighbor", "other": "Also affected"}
MAX_ALSO = 30
WHAT = "a home neighbors file"
XLSX_TYPE = ri.XLSX_TYPE
UPLOAD_TYPES = {"csv", "xlsx"}
PERMISSION = "arc.configure"
_NUMBER = re.compile(r"^(?:lot\s*)?#?\s*(\d{1,5})$", re.IGNORECASE)

NeighborError = ri.RegisterError
Problem = ri.Problem


class UploadError(ValueError):
    """An upload or import that was refused. The message is safe to show."""


@dataclass(frozen=True)
class Conflict:
    """A side of a home where the file and the portal differ and the portal
    already has a value (D176): the portal's is kept unless the board
    chooses the file's. ``portal`` and ``file`` are lot labels for the page;
    ``value`` is what "Use the file's" sets (a lot id, None, or a tuple of
    lot ids for Also affected)."""

    lot: int
    side: str
    lot_id: int
    portal: str
    file: str
    value: object = None
    home: str = ""

    @property
    def key(self) -> str:
        return f"{self.lot}-{self.side}"

    @property
    def label(self) -> str:
        return SIDE_LABELS[self.side]


@dataclass
class Check:
    """What importing the file would do. ``plans``: lot number -> the sides
    filled in automatically ({side: value}); ``current``: lot number -> the
    portal's sides; ``lot_ids``: number -> pk."""

    rows: int
    problems: list[Problem]
    unknown_columns: list[str] = field(default_factory=list)
    plans: dict = field(default_factory=dict)
    conflicts: list[Conflict] = field(default_factory=list)
    unchanged: list[int] = field(default_factory=list)
    current: dict = field(default_factory=dict)
    wanted: dict = field(default_factory=dict)
    lot_ids: dict = field(default_factory=dict)
    labels: dict = field(default_factory=dict)
    open_requests: list[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def neighbors_added(self) -> int:
        added = 0
        for sides in self.plans.values():
            for side, value in sides.items():
                added += len(value) if side == "other" else int(value is not None)
        return added

    @property
    def conflict_lots(self) -> list[int]:
        return sorted({c.lot for c in self.conflicts})

    @property
    def nothing_to_change(self) -> bool:
        return self.ok and not self.plans and not self.conflicts

    def counts(self) -> dict:
        return {
            "rows": self.rows,
            "homes_set": len(self.plans),
            "neighbors_added": self.neighbors_added,
            "unchanged": len(self.unchanged),
            "conflicts": len(self.conflicts),
            "conflict_homes": len(self.conflict_lots),
            "open_requests": len(self.open_requests),
        }

    def fingerprint(self) -> str:
        """What the board confirmed: the figures and the exact changes, so
        a file or a portal that changed since the check is checked again."""
        body = repr(
            (
                sorted(
                    (n, sorted((s, _key(v)) for s, v in p.items())) for n, p in self.plans.items()
                ),
                sorted((c.lot, c.side, _key(c.value)) for c in self.conflicts),
                sorted(self.unchanged),
            )
        )
        c = self.counts()
        digest = hashlib.sha256(body.encode()).hexdigest()[:16]
        return f"{c['homes_set']}-{c['neighbors_added']}-{c['conflicts']}-{c['unchanged']}-{digest}"


def _key(value):
    if isinstance(value, tuple | list | set | frozenset):
        return tuple(sorted(value))
    return value


# --- Reading -----------------------------------------------------------------------------


def _check_header(header: list[str]) -> list[str]:
    if len(header) > ri.MAX_COLUMNS:
        raise NeighborError(f"Too many columns (at most {ri.MAX_COLUMNS}).")
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise NeighborError(f"Missing column(s): {', '.join(missing)}.")
    return [h[:40] for h in dict.fromkeys(header) if h and h not in COLUMNS][:10]


def read(data: bytes, kind: str) -> ri.Sheet:
    return ri.read(data, kind, header_check=_check_header, what=WHAT)


# --- Checking ----------------------------------------------------------------------------


def _number(value: str) -> int | None:
    m = _NUMBER.match(" ".join((value or "").split()))
    return int(m.group(1)) if m else None


def _shown(value: str) -> str:
    value = " ".join((value or "").split())
    return value if len(value) <= 20 else value[:17] + "..."


def _parts(value: str) -> list[str]:
    """also_affected: commas or semicolons, and spaces between plain numbers."""
    out: list[str] = []
    for part in re.split(r"[,;]+", value or ""):
        part = part.strip()
        if not part:
            continue
        if _number(part) is not None:
            out.append(part)
        else:
            out.extend(part.split())
    return out


def recorded() -> dict:
    """lot number -> {"left": n|None, "right": n|None, "other": set of n},
    for every home with a neighbor recorded. One query."""
    out: dict[int, dict] = {}
    with system_access("neighbors import: recorded"):
        rows = LotNeighbor.objects.unscoped("recorded: neighbors").values_list(
            "lot__number", "neighbor__number", "side"
        )
        for lot, neighbor, side in rows:
            sides = out.setdefault(lot, {"left": None, "right": None, "other": set()})
            if side in ("left", "right"):
                sides[side] = neighbor
            else:
                sides["other"].add(neighbor)
    return out


def _empty() -> dict:
    return {"left": None, "right": None, "other": set()}


def check(sheet: ri.Sheet, *, actor=None) -> Check:
    """Read every row, find the problems and compare with the portal.
    Nothing is written."""
    with system_access("neighbors import: lots"):
        lots = {n: (pk, label) for pk, n, label in _lot_rows()}
    result = Check(rows=len(sheet.rows), problems=[], unknown_columns=sheet.unknown_columns)
    result.lot_ids = {n: pk for n, (pk, _label) in lots.items()}
    result.labels = {
        n: label if label.startswith("Lot ") else f"{label} (Lot {n})"
        for n, (_pk, label) in lots.items()
    }
    seen: dict[int, int] = {}
    for row in sheet.rows:
        number = row["_row"]
        problems: list[Problem] = []

        def problem(message, column="", *, _row=number, _problems=problems):
            _problems.append(Problem(message, row=_row, column=column))

        raw = (row.get("lot") or "").strip()
        if raw.upper().startswith(ri.EXAMPLE.upper()):
            problem("an EXAMPLE row: delete it before uploading", "lot")
            result.problems += problems
            continue
        lot = _number(raw)
        if not raw:
            problem("the lot number is missing", "lot")
        elif lot is None:
            problem(f'"{_shown(raw)}" is not a lot number', "lot")
        elif lot not in lots:
            problem(f"there is no lot {lot} in the portal", "lot")
        elif lot in seen:
            problem(f"lot {lot} has two rows (rows {seen[lot]} and {number})", "lot")
        if lot is not None and lot not in seen:
            seen[lot] = number
        wanted = _empty()
        for side in ("left", "right"):
            column = SIDE_COLUMN[side]
            value = (row.get(column) or "").strip()
            if not value:
                continue
            n = _number(value)
            if n is None:
                problem(f'"{_shown(value)}" is not a lot number', column)
            elif n not in lots:
                problem(f"there is no lot {n} in the portal", column)
            elif n == lot:
                problem(f"lot {n} is listed as its own neighbor", column)
            else:
                wanted[side] = n
        if wanted["left"] is not None and wanted["left"] == wanted["right"]:
            problem(
                f"lot {wanted['left']} is both the left and the right neighbor", "right_neighbor"
            )
        parts = _parts(row.get("also_affected") or "")
        if len(parts) > MAX_ALSO:
            problem(f"more than {MAX_ALSO} homes in also_affected", "also_affected")
            parts = []
        for part in parts:
            n = _number(part)
            if n is None:
                problem(f'"{_shown(part)}" is not a lot number', "also_affected")
            elif n not in lots:
                problem(f"there is no lot {n} in the portal", "also_affected")
            elif n == lot:
                problem(f"lot {n} is listed as its own neighbor", "also_affected")
            elif n in wanted["other"]:
                problem(f"lot {n} is listed twice in also_affected", "also_affected")
            elif n == wanted["left"]:
                problem(f"lot {n} is already the left neighbor", "also_affected")
            elif n == wanted["right"]:
                problem(f"lot {n} is already the right neighbor", "also_affected")
            else:
                wanted["other"].add(n)
        result.problems += problems
        if not problems and lot is not None:
            result.wanted[lot] = wanted
    if result.problems:
        result.wanted = {}
        return result
    result.current = recorded()
    _compare(result)
    _open_requests(result)
    return result


def _lot_rows():
    out = []
    for lot in Lot.objects.order_by("number"):
        out.append((lot.pk, lot.number, lot.label))
    return out


def _label(result: Check, value, side: str) -> str:
    if side == "other":
        return ", ".join(result.labels[n] for n in sorted(value)) if value else ""
    return result.labels[value] if value is not None else ""


def _compare(result: Check) -> None:
    """Per home and side: the same, filled in (the portal has none), or a
    conflict (the portal has one and the file differs). A home with any
    conflict has every differing side as a conflict, so the default (keep
    the portal's) is always a valid set of neighbors."""
    for lot, wanted in sorted(result.wanted.items()):
        portal = result.current.get(lot, _empty())
        differs = [s for s in SIDES if portal[s] != wanted[s]]
        if not differs:
            result.unchanged.append(lot)
            continue
        conflicted = any(portal[s] for s in differs)
        if not conflicted:
            result.plans[lot] = {
                s: (tuple(sorted(wanted[s])) if s == "other" else wanted[s]) for s in differs
            }
            continue
        for s in differs:
            result.conflicts.append(
                Conflict(
                    lot=lot,
                    side=s,
                    lot_id=result.lot_ids[lot],
                    portal=_label(result, portal[s], s),
                    file=_label(result, wanted[s], s),
                    value=tuple(sorted(wanted[s])) if s == "other" else wanted[s],
                    home=result.labels[lot],
                )
            )


def _open_requests(result: Check) -> None:
    """Homes whose neighbors would change and that have an open ARC request:
    those requests keep the neighbors they were sent to."""
    changing = set(result.plans) | {c.lot for c in result.conflicts}
    if not changing:
        return
    with system_access("neighbors import: open requests"):
        numbers = (
            ArcRequest.objects.unscoped("neighbors import")
            .filter(lot__number__in=changing, state__in=OPEN_STATES)
            .values_list("lot__number", flat=True)
            .distinct()
        )
        result.open_requests = sorted(set(numbers))


# --- Writing -----------------------------------------------------------------------------


def chosen(result: Check, choices: dict | None) -> list[Conflict]:
    """The conflicts where the board chose "Use the file's"."""
    choices = choices or {}
    return [c for c in result.conflicts if choices.get(f"choice-{c.key}") == "file"]


def final_sides(result: Check, choices: dict | None) -> dict:
    """lot number -> the sides it will have after the import, for every
    home that changes; refuses a mix of choices that would make one home a
    neighbor twice."""
    use = {(c.lot, c.side): c for c in chosen(result, choices)}
    out: dict[int, dict] = {}
    for lot, sides in result.plans.items():
        portal = result.current.get(lot, _empty())
        final = {s: portal[s] for s in SIDES}
        final.update({s: (set(v) if s == "other" else v) for s, v in sides.items()})
        out[lot] = final
    for lot, side in use:
        final = out.setdefault(lot, {**result.current.get(lot, _empty())})
        value = use[(lot, side)].value
        final[side] = set(value) if side == "other" else value
    for lot, final in out.items():
        named = [final["left"], final["right"], *final["other"]]
        named = [n for n in named if n is not None]
        if len(named) != len(set(named)):
            raise UploadError(
                f"Lot {lot}: those choices would list the same home twice. Choose the "
                "portal's or the file's for every side of this home."
            )
    return out


def write(result: Check, *, actor, request=None, choices: dict | None = None) -> dict:
    """Set each changing home's neighbors through ``signoffs.set_neighbors``
    (its permission check and its per-home ``arc.neighbors_set`` audit)."""
    from arc import signoffs

    finals = final_sides(result, choices)
    numbers = set(finals)
    for final in finals.values():
        numbers |= {final["left"], final["right"], *final["other"]} - {None}
    with system_access("neighbors import: write"):
        objs = {lot.number: lot for lot in Lot.objects.filter(number__in=list(numbers))}
    for number, final in sorted(finals.items()):
        signoffs.set_neighbors(
            objs[number],
            left=objs[final["left"]] if final["left"] is not None else None,
            right=objs[final["right"]] if final["right"] is not None else None,
            others=[objs[n] for n in sorted(final["other"])],
            actor=actor,
            request=request,
        )
    used = chosen(result, choices)
    counts = result.counts()
    counts["changed"] = len(used)
    counts["kept"] = len(result.conflicts) - len(used)
    counts["homes_changed"] = len(finals)
    counts["conflict_list"] = [
        [c.lot, c.label, "changed" if c in used else "kept"] for c in result.conflicts
    ]
    return counts


# --- Uploaded files ----------------------------------------------------------------------


def scan(fileobj):  # a seam for tests, like register_import.scan
    from documents.scanning import scan as run

    return run(fileobj)


def latest_scan(record: NeighborImport) -> str:
    newest = record.scans.first()
    return newest.result if newest else record.scan_result


def scan_ok(record: NeighborImport) -> bool:
    from documents.services import scan_allows_download

    return scan_allows_download(latest_scan(record))


def upload(uploaded, *, actor, request=None) -> NeighborImport:
    """Check, scan and store an uploaded neighbors file privately. Nothing
    is imported here."""
    from audit.services import record_event
    from core.policy import require
    from documents.models import ScanResult
    from documents.validation import UploadRejected, check_upload, safe_filename

    require(actor, PERMISSION)
    if uploaded is None:
        raise UploadError("Choose the home neighbors file (CSV or Excel .xlsx).")
    name = (uploaded.name or "").lower()
    if name.endswith((".xlsm", ".xlsb", ".xls", ".xltm")):
        raise UploadError(
            "Only CSV and Excel .xlsx files are accepted. Save the workbook as "
            "'Excel Workbook (.xlsx)': workbooks with macros are never accepted."
        )
    if uploaded.size is not None and uploaded.size > ri.MAX_BYTES:
        raise UploadError(
            f"A home neighbors file must be {ri.MAX_BYTES // 1_000_000} MB or smaller."
        )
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
            "arc.neighbors_upload_blocked",
            actor=actor,
            request=request,
            metadata={"reason": "malware"},
        )
        raise UploadError("The file was flagged by the malware scanner and was not stored.")
    record = NeighborImport(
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
            "arc.neighbors_file_uploaded",
            actor=actor,
            request=request,
            target=record,
            metadata={"kind": kind.ext, "scan": result, "size": uploaded.size},
        )
    return record


def rescan(record: NeighborImport, *, actor, request=None) -> str:
    from arc.models import NeighborImportScan
    from audit.services import record_event
    from core.policy import require

    require(actor, PERMISSION)
    if not record.has_file:
        raise UploadError("The file has been removed.")
    with record.file.open("rb") as fh:
        result, scanner = scan(fh)
    NeighborImportScan.objects.create(neighbor_import=record, result=result, scanner=scanner)
    record_event(
        "arc.neighbors_file_rescanned",
        actor=actor,
        request=request,
        target=record,
        metadata={"scan": result},
    )
    return result


def load(record: NeighborImport) -> ri.Sheet:
    """Read a stored file; only once its scan allows it."""
    if not record.has_file:
        raise NeighborError("The file has been removed.")
    if not scan_ok(record):
        raise NeighborError("The file has not passed the malware check.")
    with record.file.open("rb") as fh:
        data = fh.read(ri.MAX_BYTES + 1)
    return read(data, record.kind)


def run_import(
    record: NeighborImport, *, expect: str, actor, request=None, choices: dict | None = None
) -> dict:
    """Import a stored, checked file as the board member ``actor``."""
    from audit.services import record_event
    from core.policy import require

    require(actor, PERMISSION)
    with transaction.atomic():
        locked = NeighborImport.objects.select_for_update().get(pk=record.pk)
        if locked.imported_at is not None:
            raise UploadError("This file has already been imported.")
        result = check(load(locked), actor=actor)
        if result.problems:
            raise UploadError("The file has problems; fix them and upload it again.")
        if result.fingerprint() != expect:
            raise UploadError(
                "The neighbors changed since the file was checked. Check the new figures and "
                "import again."
            )
        counts = write(result, actor=actor, request=request, choices=choices)
        locked.imported_at = timezone.now()
        locked.imported_by = actor
        locked.counts = counts
        locked.save(update_fields=["imported_at", "imported_by", "counts"])
        record_event(
            "arc.neighbors_imported",
            actor=actor,
            request=request,
            target=locked,
            metadata={
                "rows": counts["rows"],
                "homes_set": counts["homes_set"],
                "neighbors_added": counts["neighbors_added"],
                "unchanged": counts["unchanged"],
                "conflicts": counts["conflicts"],
                "changed": counts["changed"],
            },
        )
    return counts


def remove_file(record: NeighborImport, *, actor, request=None, reason: str = "board") -> None:
    """Delete the stored file; the record stays."""
    from audit.services import record_event
    from core.policy import SYSTEM, require

    if actor is not SYSTEM:
        require(actor, PERMISSION)
    with transaction.atomic():
        locked = NeighborImport.objects.select_for_update().get(pk=record.pk)
        if not locked.has_file:
            return
        locked.file.storage.delete(locked.file.name)
        locked.file = ""
        locked.file_removed_at = timezone.now()
        locked.file_removed_by = None if actor is SYSTEM else actor
        locked.save(update_fields=["file", "file_removed_at", "file_removed_by"])
        record_event(
            "arc.neighbors_file_removed",
            actor=None if actor is SYSTEM else actor,
            request=request,
            target=locked,
            metadata={"reason": reason},
        )


def purge_old_files(now=None) -> int:
    """Remove neighbors files older than ``REGISTER_IMPORT_FILE_DAYS`` (the
    nightly task that also removes register files)."""
    from core.policy import SYSTEM

    now = now or timezone.now()
    cutoff = now - datetime.timedelta(days=settings.REGISTER_IMPORT_FILE_DAYS)
    old = NeighborImport.objects.filter(uploaded_at__lt=cutoff, file_removed_at__isnull=True)
    count = 0
    for record in old.exclude(file=""):
        remove_file(record, actor=SYSTEM, reason="retention")
        count += 1
    return count


# --- The current neighbors, in the template's format ----------------------------------


def export_rows(*, actor) -> list[list[str]]:
    """Every home, one row each, with its recorded neighbors as lot numbers
    (blank where none). Uploaded unedited, it changes nothing."""
    from core.policy import require

    require(actor, PERMISSION)
    current = recorded()
    with system_access("neighbors export"):
        numbers = list(Lot.objects.order_by("number").values_list("number", flat=True))
    rows = []
    for n in numbers:
        sides = current.get(n, _empty())
        rows.append(
            [
                str(n),
                "" if sides["left"] is None else str(sides["left"]),
                "" if sides["right"] is None else str(sides["right"]),
                ", ".join(str(o) for o in sorted(sides["other"])),
            ]
        )
    return rows


EXAMPLE_ROWS = [
    ["EXAMPLE 3", "2", "4", "10, 11"],
    ["EXAMPLE 4", "3", "5", ""],
]

INSTRUCTIONS = [
    (
        "lot",
        "Required",
        "The home's lot number on the plat, a whole number (1, 2, 3 ...). One row per home.",
    ),
    (
        "left_neighbor",
        "Optional",
        "The lot number of the home on its left, as on the development plan. Blank: no neighbor "
        "on that side.",
    ),
    (
        "right_neighbor",
        "Optional",
        "The lot number of the home on its right. Blank: no neighbor on that side.",
    ),
    (
        "also_affected",
        "Optional",
        "Other lots a project at this home affects (across the street, behind it), "
        "separated by commas, e.g. 10, 11. Semicolons or spaces work too (if Excel turns "
        "10,11 into 1011, use 10; 11).",
    ),
]

INSTRUCTION_NOTES = [
    "Delete the two EXAMPLE rows before uploading: rows whose lot starts with EXAMPLE are refused.",
    "Keep the header row (row 1) exactly as it is. Other columns are ignored.",
    "Each row is that home's own neighbors; they need not mirror (a corner lot's neighbor may "
    "list other homes).",
    "Homes not in the file keep their neighbors. Where the portal already has a neighbor on a "
    "side and the file differs, the portal's is kept unless you choose the file's on the check "
    "page. A side with none recorded is filled in from the file.",
    "To correct what the portal holds, download the current neighbors list on the import page, "
    "edit it and upload it again; uploading it unedited changes nothing.",
    "Architectural requests already started keep the neighbors they were sent to; the new "
    "neighbors apply to requests started after the import.",
]


def _csv_bytes(rows) -> bytes:
    from core.lists import safe_cell

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    writer.writerows([safe_cell(c) for c in row] for row in rows)
    return ("﻿" + out.getvalue()).encode("utf-8")


def _xlsx_bytes(rows, *, examples: bool = False) -> bytes:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    from core.lists import safe_cell

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Home neighbors"
    sheet.append(COLUMNS)
    bold = Font(bold=True)
    for cell in sheet[1]:
        cell.font = bold
    grey = PatternFill("solid", fgColor="EEEEEE")
    for values in rows:
        row = [safe_cell(v) for v in values]
        for i in range(3):  # lot numbers as numbers where they are numbers
            if row[i].isdigit():
                row[i] = int(row[i])
            elif row[i] == "":
                row[i] = None
        row[3] = row[3] or None
        sheet.append(row)
    for row in sheet.iter_rows(min_row=2, max_row=1 + len(rows)):
        row[3].number_format = "@"  # "10, 11" stays text
        if examples:
            for cell in row:
                cell.fill = grey
    for letter, width in zip("ABCD", (10, 16, 16, 30), strict=True):
        sheet.column_dimensions[letter].width = width
    sheet.freeze_panes = "A2"

    notes = workbook.create_sheet("Instructions")
    notes.append(["Home neighbors: how to fill it in"])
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


def template_csv() -> bytes:
    return _csv_bytes(EXAMPLE_ROWS)


def template_xlsx() -> bytes:
    return _xlsx_bytes(EXAMPLE_ROWS, examples=True)


def export_csv(rows) -> bytes:
    return _csv_bytes(rows)


def export_xlsx(rows) -> bytes:
    return _xlsx_bytes(rows)
