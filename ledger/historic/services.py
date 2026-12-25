"""Historic data import (D129, format v2 D139): upload, preview, category
mapping, import, corrections, the basis of each month, the board's notes on
unexplained differences, and the stored layer the insights read.

Who: finance readers see it (``historic.view``); the manager may upload and
preview (``historic.upload``); importing, mapping, deciding corrections and
noting differences are the board's (``historic.commit``, ``historic.map``,
``historic.decide``, ``historic.note``).

Safe re-imports: every row has a stable ``row_id``. A new one is added; the
same values are skipped; different values become a correction for the board
(nothing overwritten); a row missing from a later package is listed as "not
in this export" and nothing is deleted. Every record is append-only.

Nothing from a package's text columns is logged or audited: counts, ids,
months and the format's file names only.
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field

from django.db import transaction

from audit.services import record_event
from core.locks import lock
from core.policy import SYSTEM, require
from ledger.historic import package as pk
from ledger.historic.models import (
    UNAUDITED,
    HistoricBatch,
    HistoricCategoryMap,
    HistoricCorrection,
    HistoricCorrectionDecision,
    HistoricDifferenceNote,
    HistoricMonthBasis,
    HistoricRecord,
    HistoricUpload,
    HistoricUploadScan,
    MapSide,
)

UPLOAD_TYPES = {"zip", "xlsx"}
LOCK_KEY = 129_001  # pg_advisory_xact_lock key of the historic import (D129)
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
__all__ = ["UNAUDITED"]


class HistoricError(ValueError):
    """A refusal; the message is safe to show."""


def _user(actor):
    return None if actor is SYSTEM else actor


# --- The stored layer ------------------------------------------------------------------------


def current_records(file: str | None = None) -> dict[tuple[str, str], HistoricRecord]:
    """The newest version of every stored row, by (file, row_id)."""
    qs = HistoricRecord.objects.order_by("file", "row_id", "version")
    if file:
        qs = qs.filter(file=file)
    out: dict[tuple[str, str], HistoricRecord] = {}
    for record in qs:
        out[(record.file, record.row_id)] = record
    return out


def current_values(file: str) -> list[dict]:
    return [r.values for r in current_records(file).values()]


def pending_corrections():
    return (
        HistoricCorrection.objects.filter(decision__isnull=True)
        .select_related("current", "batch")
        .order_by("created_at", "id")
    )


def month_bases() -> dict[datetime.date, str]:
    """The reporting basis of every imported month (D139): the newest
    recorded basis; a month never recorded is "not stated"."""
    out: dict[datetime.date, str] = {}
    for row in HistoricMonthBasis.objects.order_by("created_at", "id"):
        out[row.month] = row.basis
    return out


def basis_label(basis: str | None) -> str:
    return pk.BASIS_LABELS.get(basis or pk.NOT_STATED, pk.BASIS_LABELS[pk.NOT_STATED])


def last_month() -> datetime.date | None:
    """The last month the historic layer has figures for."""
    record = (
        HistoricRecord.objects.filter(file__in=["lines", "balances"], month__isnull=False)
        .order_by("-month")
        .first()
    )
    return record.month if record else None


# --- The chart of accounts and the mapping ---------------------------------------------------


def side_of(kind: str) -> str | None:
    return {"income": MapSide.INCOME, "expense": MapSide.EXPENSE}.get(kind)


def chart_accounts() -> dict[str, list[str]]:
    """The chart lines a source category may map to, by side: the active
    income and expense accounts of the chart of accounts (0.54.0,
    ``ledger.chart``), and the account each code is mapped to now."""
    from ledger import chart

    income = [a.label for a in chart.choices("income")]
    expense = [a.label for a in chart.choices("expense")]
    for (side, _code), account in mapping().items():
        (income if side == MapSide.INCOME else expense).append(account)
    return {
        MapSide.INCOME: sorted(set(income)),
        MapSide.EXPENSE: sorted(set(expense)),
    }


def mapping() -> dict[tuple[str, str], str]:
    """(side, category_code) -> chart account: the newest mapping row wins,
    read through the chart of accounts, so a renamed or renumbered account
    keeps its mapped codes (0.54.0)."""
    from ledger import chart

    renamed = chart.renames()
    out: dict[tuple[str, str], str] = {}
    for m in HistoricCategoryMap.objects.order_by("mapped_at", "id"):
        out[(m.side, m.category_code)] = renamed.get(m.account, m.account)
    return out


_WORD = re.compile(r"[a-z]+")


def suggest(side: str, code: str, name: str, choices: list[str]) -> str:
    """A first guess for an unmapped code: the chart line sharing most words
    with the code and the source's label (shown pre-selected, never saved
    until a board member saves the mapping)."""
    words = set(_WORD.findall(f"{code} {name}".lower())) - {"and", "the", "of", "fees", "fee"}
    best, score = "", 0
    for account in choices:
        overlap = len(words & set(_WORD.findall(account.lower())))
        if overlap > score:
            best, score = account, overlap
    return best


def save_mapping(*, side: str, code: str, account: str, actor, request=None) -> HistoricCategoryMap:
    require(actor, "historic.map")
    if side not in MapSide.values:
        raise HistoricError("Choose income or spending.")
    code = (code or "").strip().lower()
    if not pk._CODE.match(code):
        raise HistoricError("That is not a category code from a package.")
    account = (account or "").strip()
    if account not in chart_accounts()[side]:
        raise HistoricError("Choose a line of the chart of accounts.")
    before = mapping().get((side, code))
    if before == account:
        return HistoricCategoryMap.objects.filter(side=side, category_code=code).last()
    with transaction.atomic():
        row = HistoricCategoryMap.objects.create(
            side=side, category_code=code, account=account, mapped_by=_user(actor)
        )
        record_event(
            "historic.mapped",
            actor=_user(actor),
            request=request,
            target=row,
            metadata={"side": side, "changed": before is not None},
        )
    return row


def account_for(values: dict, maps: dict) -> str:
    """The chart account of a stored line or budget row (its mapping, else
    its source label marked unmapped)."""
    side = side_of(values.get("kind", ""))
    mapped = maps.get((side, values.get("category_code", ""))) if side else None
    if mapped:
        return mapped
    label = values.get("category_name") or values.get("category_code") or "Other"
    return f"{label} (not mapped)"


# --- Upload ----------------------------------------------------------------------------------


def scan(fileobj):  # a seam for tests, like documents.services.scan
    from documents.scanning import scan as run

    return run(fileobj)


def latest_scan(upload: HistoricUpload) -> str:
    newest = upload.scans.first()
    return newest.result if newest else upload.scan_result


def scan_ok(upload: HistoricUpload) -> bool:
    from documents.services import scan_allows_download

    return scan_allows_download(latest_scan(upload))


def upload(uploaded, *, actor, request=None) -> HistoricUpload:
    """Check the file (type by content, size, scan), refuse a package whose
    manifest does not match, then store it privately as evidence. Nothing is
    imported here."""
    from documents.models import ScanResult
    from documents.validation import UploadRejected, check_upload, safe_filename

    require(actor, "historic.upload")
    if uploaded is None:
        raise HistoricError("Choose the package (.zip) or the workbook (.xlsx).")
    name = (uploaded.name or "").lower()
    if name.endswith((".xlsm", ".xlsb", ".xls", ".xltm")):
        raise HistoricError("Only the .zip package or an Excel .xlsx workbook is accepted.")
    if uploaded.size is not None and uploaded.size > pk.MAX_BYTES:
        raise HistoricError(f"A package must be {pk.MAX_BYTES // (1024 * 1024)} MB or smaller.")
    try:
        kind = check_upload(uploaded, allowed=UPLOAD_TYPES)
    except UploadRejected as exc:
        raise HistoricError(str(exc)) from exc
    data = b"".join(uploaded.chunks())
    uploaded.seek(0)
    result, _scanner = scan(uploaded)
    uploaded.seek(0)
    if result == ScanResult.INFECTED:
        record_event(
            "historic.upload_refused",
            actor=_user(actor),
            request=request,
            metadata={"reason": "malware", "kind": kind.ext},
        )
        raise HistoricError("The file was flagged by the malware scanner and was not stored.")
    try:
        parsed = pk.read(data, kind.ext)
    except pk.PackageError as exc:
        record_event(
            "historic.upload_refused",
            actor=_user(actor),
            request=request,
            metadata={"reason": "manifest", "kind": kind.ext},
        )
        raise HistoricError(f"The package was refused: {exc}") from exc
    record = HistoricUpload(
        kind=kind.ext,
        original_filename=safe_filename(uploaded.name, kind.ext),
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        scan_result=result,
        manifest=parsed.manifest,
        period_start=parsed.manifest["period_start"],
        period_end=parsed.manifest["period_end"],
        uploaded_by=_user(actor),
    )
    with transaction.atomic():
        record.file.save("upload", uploaded, save=False)
        record.save()
        record_event(
            "historic.uploaded",
            actor=_user(actor),
            request=request,
            target=record,
            metadata={
                "upload_id": record.pk,
                "kind": kind.ext,
                "scan": result,
                "size": record.size,
                "period_start": record.period_start,
                "period_end": record.period_end,
                "rows": sum(len(v) for v in parsed.rows.values()),
            },
        )
    return record


def rescan(record: HistoricUpload, *, actor, request=None) -> str:
    require(actor, "historic.upload")
    with record.file.open("rb") as fh:
        result, scanner = scan(fh)
    HistoricUploadScan.objects.create(upload=record, result=result, scanner=str(scanner)[:50])
    record_event(
        "historic.rescanned",
        actor=_user(actor),
        request=request,
        target=record,
        metadata={"upload_id": record.pk, "scan": result},
    )
    return result


def load(record: HistoricUpload) -> pk.Package:
    if not scan_ok(record):
        raise HistoricError("The file has not passed the malware check.")
    with record.file.open("rb") as fh:
        data = fh.read(pk.MAX_BYTES + 1)
    try:
        return pk.read(data, record.kind)
    except pk.PackageError as exc:
        raise HistoricError(str(exc)) from exc


# --- Bank against books, and the board's notes (D139) ------------------------------------------

RECONCILED, UNEXPLAINED, NOTED = "reconciled", "unexplained", "noted"
ROUNDING_LIMIT = 100  # cents: "differences under $1"
ROUNDING_REASON = "Rounding: a difference under $1"


def current_notes() -> dict[tuple[datetime.date, str], HistoricDifferenceNote]:
    """The newest note for each (month, fund)."""
    out: dict[tuple[datetime.date, str], HistoricDifferenceNote] = {}
    for n in HistoricDifferenceNote.objects.select_related("noted_by").order_by("noted_at", "id"):
        out[(n.month, n.fund)] = n
    return out


def differences(table: dict, basis: str, notes: dict | None = None) -> list[dict]:
    """Every fund and month whose books can be compared with the bank (an
    opening and a closing balance): the difference before the reconciling
    items, the items, what is left unexplained, and its status:
    "reconciled" (within $0.01), "noted" (a board member's note for this very
    difference) or "unexplained". Nothing here changes a figure."""
    from core.money import format_cents

    notes = current_notes() if notes is None else notes
    out = []
    for month in sorted(table):
        for fund in pk.FUNDS:
            cell = table[month][fund]
            if cell.unexplained is None:
                continue
            note = notes.get((month, fund))
            if not cell.unexplained_differs:
                status, label = RECONCILED, "reconciled"
                note = None
            else:
                label = f"{pk.against_bank(basis)}: {format_cents(cell.unexplained)} unexplained"
                if note is not None and note.difference_cents == cell.unexplained:
                    status = NOTED
                else:
                    status, note = UNEXPLAINED, None
            out.append(
                {
                    "month": month,
                    "key": f"{pk.month_key(month)}:{fund}",
                    "fund": fund,
                    "before": cell.difference,
                    "differs_before": cell.differs,
                    "reconciling": cell.reconciling,
                    "items": cell.items,
                    "unexplained": cell.unexplained,
                    "status": status,
                    "label": label,
                    "note": note,
                }
            )
    return out


def difference_summary(rows: list[dict]) -> dict:
    """ "N months differ before explanations, M after, K noted" (each fund's
    month counted once)."""
    before = sum(1 for d in rows if d["differs_before"])
    after = sum(1 for d in rows if d["status"] != RECONCILED)
    noted = sum(1 for d in rows if d["status"] == NOTED)
    return {
        "before": before,
        "after": after,
        "noted": noted,
        "text": f"{before} month{'s' if before != 1 else ''} differ before explanations, "
        f"{after} after, {noted} noted",
    }


def note_differences(
    record: HistoricUpload, keys, *, reason: str, actor, request=None, rounding: bool = False
) -> list[HistoricDifferenceNote]:
    """A board member notes one or more unexplained fund-months of the
    package's review with a reason: one append-only record per fund and
    month, audited once with the count. A note never changes a figure."""
    require(actor, "historic.note")
    reason = " ".join((reason or "").split())
    if not reason:
        raise HistoricError("Say why the difference is acceptable (for example, rounding).")
    if len(reason) > 500:
        raise HistoricError("Keep the reason to 500 characters.")
    if pk.looks_personal(reason):
        raise HistoricError(
            "The reason looks like it holds an email address, a phone number or an account "
            "number. Leave personal data out."
        )
    keys = list(dict.fromkeys(keys))
    if not keys:
        raise HistoricError("Choose at least one month to note.")
    with transaction.atomic():
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK_KEY])
        view = preview(record)
        open_rows = {d["key"]: d for d in view.can_note}
        chosen = []
        for key in keys:
            row = open_rows.get(key)
            if row is None:
                raise HistoricError(
                    "A month chosen is not an unexplained difference of this package (it may "
                    "have been noted already). Look at the table again."
                )
            if rounding and abs(row["unexplained"]) >= ROUNDING_LIMIT:
                raise HistoricError("Only differences under $1 are noted as rounding.")
            chosen.append(row)
        made = [
            HistoricDifferenceNote.objects.create(
                upload=record,
                month=row["month"],
                fund=row["fund"],
                difference_cents=row["unexplained"],
                basis=view.basis,
                reason=reason,
                rounding=rounding,
                noted_by=_user(actor),
            )
            for row in chosen
        ]
        record_event(
            "historic.differences_noted",
            actor=_user(actor),
            request=request,
            target=record,
            metadata={"upload_id": record.pk, "count": len(made), "rounding": rounding},
        )
    return made


def note_rounding(record: HistoricUpload, *, actor, request=None) -> list[HistoricDifferenceNote]:
    """ "Note all differences under $1 as rounding": one note per fund and
    month, one confirmation (the page asks), one audit event."""
    require(actor, "historic.note")
    keys = [d["key"] for d in preview(record).rounding]
    if not keys:
        raise HistoricError("No unexplained difference under $1 is left to note.")
    return note_differences(
        record, keys, reason=ROUNDING_REASON, actor=actor, request=request, rounding=True
    )


# --- Preview ---------------------------------------------------------------------------------

NEW, SKIPPED, CHANGED, PENDING, GONE = "new", "skipped", "changed", "pending", "not_in_export"


@dataclass
class Preview:
    upload: HistoricUpload
    package: pk.Package
    outcomes: dict  # file -> {new, skipped, changed, pending, not_in_export}
    row_outcome: dict  # (file, row_id) -> outcome
    checks: list
    months: list  # [{month, funds: {fund: FundMonth}}]
    categories: list  # [{side, code, names, account, suggested, choices}]
    go_live: dict | None
    batch: HistoricBatch | None
    same_file_imported: HistoricBatch | None = None
    notes: list = field(default_factory=list)
    basis: str = pk.NOT_STATED
    differences: list = field(default_factory=list)  # see ``differences()``

    @property
    def basis_label(self) -> str:
        return basis_label(self.basis)

    @property
    def difference_summary(self) -> dict:
        return difference_summary(self.differences)

    @property
    def can_note(self) -> list:
        """The fund-months a board member may note: unexplained, not noted."""
        return [d for d in self.differences if d["status"] == UNEXPLAINED]

    @property
    def rounding(self) -> list:
        """Unexplained differences under $1 ("Note all ... as rounding")."""
        return [d for d in self.can_note if abs(d["unexplained"]) < ROUNDING_LIMIT]

    @property
    def totals(self) -> dict:
        out = dict.fromkeys((NEW, SKIPPED, CHANGED, PENDING, GONE), 0)
        for counts in self.outcomes.values():
            for k, v in counts.items():
                out[k] += v
        return out

    @property
    def closed(self) -> list[str]:
        """D-HISTORY-CLOSE: the closed months and years this package would
        add or change a figure in (sorted labels); importing is refused
        until they are reopened."""
        out = set()
        for row in self.package.all_rows():
            if self.row_outcome.get((row.file, row.row_id)) not in (NEW, CHANGED):
                continue
            label = closed_label(row.file, row.month, row.values)
            if label:
                out.add(label)
        return sorted(out)

    @property
    def credits(self) -> list:
        """Every income or expense line with a negative amount (a credit or
        reversal of its category, D139), listed for the board before and
        after importing: month, fund, kind, category, amount, description,
        source and what importing does with the row."""
        return [
            {
                "row_id": r.row_id,
                "month": r.month,
                "fund": r.values.get("fund", ""),
                "kind": r.values.get("kind", ""),
                "category_code": r.values.get("category_code", ""),
                "category_name": r.values.get("category_name", ""),
                "amount": r.values.get("amount"),
                "description": r.values.get("description", ""),
                "source_ref": r.values.get("source_ref", ""),
                "outcome": self.row_outcome.get(("lines", r.row_id), ""),
            }
            for r in pk.credits(self.package.rows.get("lines", []))
        ]

    @property
    def unmapped(self) -> list:
        return [c for c in self.categories if not c["account"]]

    @property
    def can_commit(self) -> bool:
        return self.package.ok and not self.unmapped and self.batch is None and not self.closed

    def fingerprint(self) -> str:
        """What the board saw: the file, the outcome counts and the mapping
        of its categories. Importing refuses if any of it changed since."""
        body = json.dumps(
            {
                "sha": self.upload.sha256,
                "outcomes": self.outcomes,
                "map": sorted((c["side"], c["code"], c["account"]) for c in self.categories),
            },
            sort_keys=True,
        )
        return hashlib.sha256(body.encode()).hexdigest()


def closed_label(file: str, month, values: dict) -> str:
    """The closed period a historic row falls in ("2025-03" or "FY2025"),
    else "" (D-HISTORY-CLOSE: closed history is reference only)."""
    from ledger.books import periods

    if month is not None:
        key = periods.month_key(month)
        return key if periods.is_closed_period(key) else ""
    if file == "budgets" and values.get("fiscal_year"):
        key = periods.year_key(int(values["fiscal_year"]))
        return key if periods.is_closed_period(key, periods.PeriodKind.YEAR) else ""
    return ""


def _closed_words(labels: list[str]) -> str:
    shown = ", ".join(labels[:6]) + (f" and {len(labels) - 6} more" if len(labels) > 6 else "")
    return (
        f"These figures fall in closed periods ({shown}). Closed history is reference only: "
        "ask the board to reopen the period on Month and year close first."
    )


def _pending_values() -> dict[tuple[str, str], list[dict]]:
    out: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for c in pending_corrections():
        out[(c.file, c.row_id)].append(c.values)
    return out


def _outcomes(parsed: pk.Package):
    stored = current_records()
    pending = _pending_values()
    outcomes = {name: dict.fromkeys((NEW, SKIPPED, CHANGED, PENDING, GONE), 0) for name in pk.FILES}
    row_outcome = {}
    seen = set()
    for row in parsed.all_rows():
        key = (row.file, row.row_id)
        seen.add(key)
        current = stored.get(key)
        if current is None:
            outcome = NEW
        elif current.values == row.values:
            outcome = SKIPPED
        elif row.values in pending.get(key, []):
            outcome = PENDING
        else:
            outcome = CHANGED
        outcomes[row.file][outcome] += 1
        row_outcome[key] = outcome
    start, end = parsed.period_start, parsed.period_end
    for (file, _row_id), record in stored.items():
        if (file, _row_id) in seen:
            continue
        if file == "budgets":
            fy = record.values.get("fiscal_year")
            inside = fy is not None and start.year <= fy <= end.year
        else:
            inside = record.month is not None and start <= record.month <= end
        if inside:
            outcomes[file][GONE] += 1
    return outcomes, row_outcome


def _categories(parsed: pk.Package) -> list[dict]:
    maps = mapping()
    choices = chart_accounts()
    found: dict[tuple[str, str], set[str]] = defaultdict(set)
    for name in ("lines", "budgets"):
        for row in parsed.rows.get(name, []):
            side = side_of(row.values["kind"])
            if side:
                found[(side, row.values["category_code"])].add(
                    row.values.get("category_name") or row.values["category_code"]
                )
    out = []
    for (side, code), names in sorted(found.items()):
        account = maps.get((side, code), "")
        out.append(
            {
                "side": side,
                "side_label": MapSide(side).label,
                "code": code,
                "names": sorted(names)[:3],
                "account": account,
                "suggested": account or suggest(side, code, " ".join(names), choices[side]),
                "choices": choices[side],
            }
        )
    return out


def go_live_check(last_closing: dict[str, int | None], last_month: datetime.date | None) -> dict:
    """The books' opening balances at go-live against the last historic
    month's closing bank balances, by fund."""
    from ledger.books import funds
    from ledger.models import AccountingSetup

    start = funds.books_start()
    if start is None:
        return {
            "ok": None,
            "detail": "The portal's books have no start date yet (Accounting setup), so the "
            "opening balances cannot be compared.",
            "rows": [],
        }
    opening = dict.fromkeys(pk.FUNDS, 0)
    setups = list(funds.accounts())
    if setups:
        for s in setups:
            opening[s.fund] += s.opening_balance_cents or 0
    else:
        opening["operating"] = AccountingSetup.get().opening_cash_cents or 0
    rows = []
    ok = True
    for fund in pk.FUNDS:
        closing = last_closing.get(fund)
        diff = None if closing is None else closing - opening[fund]
        if diff is None or abs(diff) > pk.TOLERANCE:
            ok = False
        rows.append(
            {"fund": fund, "historic": closing, "opening": opening[fund], "difference": diff}
        )
    # The start date is the opening balances' "as of" day (balances at the
    # end of it): the books cover from the next day. History to October 31
    # and books from November 1 are next to each other.
    expected = start.replace(day=1)
    first_day = start + datetime.timedelta(days=1)
    notes = []
    if last_month is not None and last_month != expected:
        ok = False
        notes.append(
            f"The last historic month is {last_month:%B %Y}; the books start on "
            f"{first_day:%B %-d, %Y}, so the months compared are not next to each other."
        )
    return {
        "ok": ok,
        "books_start": start,
        "first_day": first_day,
        "detail": "At go-live, the last historic month's closing balances should equal the "
        "portal's opening balances.",
        "rows": rows,
        "notes": notes,
    }


def preview(record: HistoricUpload) -> Preview:
    parsed = load(record)
    outcomes, row_outcome = _outcomes(parsed)
    checks, table = pk.checks(parsed)
    basis = pk.basis_of(parsed.manifest)
    diffs = differences(table, basis)
    by_cell = {(d["month"], d["fund"]): d for d in diffs}
    months = [
        {
            "month": m,
            "funds": table[m],
            "cells": [(f, table[m][f], by_cell.get((m, f))) for f in pk.FUNDS],
        }
        for m in sorted(table)
    ]
    last = None
    last_closing: dict[str, int | None] = {}
    for m in sorted(table, reverse=True):
        if any(table[m][f].closing is not None for f in pk.FUNDS):
            last = m
            last_closing = {f: table[m][f].closing for f in pk.FUNDS}
            break
    go_live = go_live_check(last_closing, last) if parsed.rows.get("balances") else None
    batch = HistoricBatch.objects.filter(upload=record).select_related("committed_by").first()
    same = (
        HistoricBatch.objects.filter(sha256=record.sha256).exclude(upload=record).first()
        if batch is None
        else None
    )
    notes = []
    from ledger.books import funds

    first_live = funds.first_month()
    if first_live:
        after = sum(1 for r in parsed.all_rows() if r.month is not None and r.month >= first_live)
        if after:
            notes.append(
                f"{after} row{'s' if after != 1 else ''} fall in or after {first_live:%B %Y}, "
                "when the portal's books start: they are kept in the historic layer, but the "
                "trends use the live books from that month."
            )
    notes += _basis_notes(parsed, basis)
    return Preview(
        upload=record,
        package=parsed,
        outcomes=outcomes,
        row_outcome=row_outcome,
        checks=checks,
        months=months,
        categories=_categories(parsed),
        go_live=go_live,
        batch=batch,
        same_file_imported=same,
        notes=notes,
        basis=basis,
        differences=diffs,
    )


def _package_months(parsed: pk.Package) -> set[datetime.date]:
    return {r.month for r in parsed.all_rows() if r.month is not None}


def _basis_notes(parsed: pk.Package, basis: str) -> list[str]:
    """Say when this package's basis differs from what its months carry: never
    mix bases silently."""
    recorded = month_bases()
    months = _package_months(parsed)
    if basis == pk.NOT_STATED:
        stated = sorted(m for m in months if recorded.get(m, pk.NOT_STATED) != pk.NOT_STATED)
        if stated:
            return [
                f"This package (format version 1) does not state its basis; {len(stated)} of "
                "its months already carry a stated basis, which they keep."
            ]
        return []
    other = sorted(
        m for m in months if recorded.get(m, pk.NOT_STATED) not in (pk.NOT_STATED, basis)
    )
    if other:
        was = sorted({basis_label(recorded[m]).lower() for m in other})
        return [
            f"This package states the {basis_label(basis).lower()}; {len(other)} of its months "
            f"were imported before on the {' and '.join(was)}. Importing records the "
            f"{basis_label(basis).lower()} for them; rows with different figures wait as "
            "corrections."
        ]
    return []


# --- Import ----------------------------------------------------------------------------------


def commit(record: HistoricUpload, *, expect: str, actor, request=None) -> HistoricBatch:
    """Import a checked package as the board member ``actor``: new rows are
    stored, changed rows become corrections, nothing is overwritten or
    deleted."""
    require(actor, "historic.commit")
    with transaction.atomic():
        # Serialise imports: two at once could both add the same new row (the
        # unique version constraint would refuse the second, but late). An
        # advisory lock, not SELECT ... FOR UPDATE: uploads are append-only, so
        # the portal's database login may not lock their rows (0.51.0 500).
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK_KEY])
        locked = HistoricUpload.objects.get(pk=record.pk)
        if HistoricBatch.objects.filter(upload=locked).exists():
            raise HistoricError("This package has already been imported.")
        view = preview(locked)
        if not view.package.ok:
            raise HistoricError("The package has problems; fix them and upload it again.")
        if view.unmapped:
            raise HistoricError("Map every category to the chart of accounts first.")
        if view.closed:
            raise HistoricError(_closed_words(view.closed))
        if view.fingerprint() != expect:
            raise HistoricError(
                "Something changed since the preview (another import, a correction or a "
                "mapping). Check the new figures and import again."
            )
        stored = current_records()
        pending = _pending_values()
        summary = view.difference_summary
        batch = HistoricBatch.objects.create(
            upload=locked,
            sha256=locked.sha256,
            period_start=locked.period_start,
            period_end=locked.period_end,
            basis=view.basis,
            counts={
                "files": view.outcomes,
                **view.totals,
                "differences": {k: summary[k] for k in ("before", "after", "noted")},
            },
            committed_by=_user(actor),
        )
        new_records = []
        for row in view.package.all_rows():
            key = (row.file, row.row_id)
            current = stored.get(key)
            if current is None:
                new_records.append(
                    HistoricRecord(
                        file=row.file,
                        row_id=row.row_id,
                        version=1,
                        batch=batch,
                        values=row.values,
                        month=row.month,
                    )
                )
            elif current.values != row.values and row.values not in pending.get(key, []):
                HistoricCorrection.objects.create(
                    batch=batch,
                    file=row.file,
                    row_id=row.row_id,
                    current=current,
                    values=row.values,
                )
        HistoricRecord.objects.bulk_create(new_records, batch_size=500)
        _record_bases(batch, view)
        totals = view.totals
        record_event(
            "historic.imported",
            actor=_user(actor),
            request=request,
            target=batch,
            metadata={
                "batch_id": batch.pk,
                "upload_id": locked.pk,
                "new": totals[NEW],
                "skipped": totals[SKIPPED],
                "corrections": totals[CHANGED],
                "pending": totals[PENDING],
                "not_in_export": totals[GONE],
                "period_start": locked.period_start,
                "period_end": locked.period_end,
                "basis": view.basis,
                "differ_before": summary["before"],
                "differ_after": summary["after"],
                "noted": summary["noted"],
            },
        )
    return batch


def _record_bases(batch: HistoricBatch, view: Preview) -> None:
    """Every month the package has figures for carries the package's basis: a
    stated basis is recorded (the newest wins); "not stated" only where the
    month has none yet, so a version 1 re-import never hides a stated one."""
    recorded = month_bases()
    rows = []
    for month in sorted(_package_months(view.package)):
        if closed_label("lines", month, {}):
            continue  # D-HISTORY-CLOSE: a closed month keeps the basis it closed with
        before = recorded.get(month)
        if view.basis == pk.NOT_STATED:
            if before is not None:
                continue
        elif before == view.basis:
            continue
        rows.append(HistoricMonthBasis(batch=batch, month=month, basis=view.basis))
    HistoricMonthBasis.objects.bulk_create(rows, batch_size=500)


def decide(correction: HistoricCorrection, *, accept: bool, reason: str, actor, request=None):
    """Accept (a new version of the row, with the reason; the earlier value
    stays on record) or reject a correction. A board member decides."""
    require(actor, "historic.decide")
    reason = (reason or "").strip()
    if accept and not reason:
        raise HistoricError("Say why the corrected figure is right.")
    with transaction.atomic():
        # Corrections and records are append-only: advisory locks, never
        # row locks (core.locks). The import's own lock first, so a decision
        # and an import that adds corrections to the same row take turns (the
        # row lock on the newest record used to do that), then the correction.
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [LOCK_KEY])
        lock(HistoricCorrection, correction.pk)
        locked = HistoricCorrection.objects.get(pk=correction.pk)
        if HistoricCorrectionDecision.objects.filter(correction=locked).exists():
            raise HistoricError("This correction has already been decided.")
        newest = (
            HistoricRecord.objects.filter(file=locked.file, row_id=locked.row_id)
            .order_by("-version")
            .first()
        )
        # The corrected row's own month: a correction can move a figure to another
        # month (a budget row has none; its fiscal year is in its values).
        proposed = (
            pk.parse_month(locked.values.get("month") or "") if newest.month is not None else None
        )
        label = (
            closed_label(locked.file, proposed, locked.values)
            or closed_label(newest.file, newest.month, newest.values)
            if accept
            else ""
        )
        if label:
            raise HistoricError(_closed_words([label]))
        if accept and newest.pk != locked.current_id:
            raise HistoricError(
                "The figure was corrected since this correction arrived: reject this one, "
                "or import the package again to see it against the current figure."
            )
        decision = HistoricCorrectionDecision.objects.create(
            correction=locked, accepted=accept, reason=reason[:2000], decided_by=_user(actor)
        )
        if accept:
            version = HistoricRecord.objects.create(
                file=locked.file,
                row_id=locked.row_id,
                version=newest.version + 1,
                batch=locked.batch,
                correction=locked,
                values=locked.values,
                month=proposed,
            )
            record_event(
                "historic.correction_accepted",
                actor=_user(actor),
                request=request,
                target=version,
                metadata={
                    "correction_id": locked.pk,
                    "file": locked.file,
                    "version": version.version,
                },
            )
        else:
            record_event(
                "historic.correction_rejected",
                actor=_user(actor),
                request=request,
                target=locked,
                metadata={"correction_id": locked.pk, "file": locked.file},
            )
    return decision


def changed_fields(correction: HistoricCorrection) -> list[tuple[str, str, str]]:
    """(column, earlier value, new value) as people read them."""
    from core.money import format_cents

    money = {c for cols in pk.MONEY.values() for c in cols}
    old = correction.current.values

    def show(column, value):
        if value is None or value == "":
            return "(empty)"
        return format_cents(value) if column in money else str(value)

    return [
        (k, show(k, old.get(k)), show(k, correction.values.get(k)))
        for k in correction.values
        if old.get(k) != correction.values.get(k)
    ]


# --- My items --------------------------------------------------------------------------------


def board_items(user) -> list:
    from django.urls import reverse

    from core import features
    from core.my_items import Item
    from core.policy import can

    if not (features.enabled("historic_import") and can(user, "historic.decide")):
        return []
    n = pending_corrections().count()
    if not n:
        return []
    return [
        Item(
            "Finance overview",
            f"Historic data: {n} correction{'s' if n != 1 else ''} to accept or reject",
            "A later package gave different figures for rows already imported.",
            reverse("historic_import") + "#corrections",
            "info",
            nav="historic_import",
        )
    ]


# --- The template ----------------------------------------------------------------------------

# One fictional example row per file. Its row_id starts with "example:" so an
# unchanged template is refused instead of imported.
EXAMPLE_ROWS = {
    "lines": [
        [
            "example:lines:2023-10:operating:expense:lawn-care:1",
            "2023-10",
            "operating",
            "expense",
            "lawn-care",
            "Lawn care",
            "1850.00",
            "October mowing (example)",
            "Management company monthly report 2023-10 p.3",
        ]
    ],
    "balances": [
        ["example:balances:2023-10:operating", "2023-10", "operating", "2023-10-31", "24500.00"]
    ],
    "budgets": [
        [
            "example:budgets:2023:10:operating:expense:lawn-care",
            "2023",
            "10",
            "operating",
            "expense",
            "lawn-care",
            "Lawn care",
            "1800.00",
        ]
    ],
    "collections": [
        [
            "example:collections:2023-10",
            "2023-10",
            "44",
            "44",
            "41",
            "150.00",
            "900.00",
            "3",
            "450.00",
        ]
    ],
    "reconciling": [
        [
            "example:reconciling:2023-10:operating:receivables:1",
            "2023-10",
            "operating",
            "receivables",
            "-450.00",
            "Assessments charged but not yet received (example)",
            "Management company monthly report 2023-10 p.2",
        ]
    ],
}


def _csv_bytes(name: str, rows: list[list[str]]) -> bytes:
    import csv

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(pk.FILES[name])
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


def build_zip(
    tables: dict[str, list[list[str]]],
    *,
    start: str,
    end: str,
    version: int = pk.VERSION,
    basis: str | None = pk.ACCRUAL,
    **labels,
) -> bytes:
    """A package in the exchange format with a correct manifest (the
    template, the demo data and the tests use it). Version 2 by default,
    accrual basis; ``version=1`` writes no basis."""
    files = {}
    bodies = {}
    for name in pk.FILES:
        if name not in tables:
            continue
        body = _csv_bytes(name, tables[name])
        bodies[f"{name}.csv"] = body
        files[f"{name}.csv"] = {
            "rows": len(tables[name]),
            "sha256": hashlib.sha256(body).hexdigest(),
        }
    manifest = {
        "format": pk.FORMAT,
        "version": version,
        "association": labels.get("association", "Example Homeowners' Association"),
        "source": labels.get("source", "Management company monthly financial reports"),
        "period_start": start,
        "period_end": end,
        "generated_at": labels.get("generated_at", "2026-11-29T00:00:00Z"),
        "generated_by": labels.get("generated_by", "historic data template"),
        "unaudited": True,
        "files": files,
    }
    if version != 1 and basis is not None:
        manifest["basis"] = basis
    out = io.BytesIO()

    # A fixed date on every member, so the same tables always make the same
    # file (same sha256): re-importing a package is recognised as the same file
    # however many seconds apart the two were built.
    def member(name: str) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        return info

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member(pk.MANIFEST_NAME), json.dumps(manifest, indent=2))
        for name, body in bodies.items():
            archive.writestr(member(name), body)
    return out.getvalue()


def template_zip() -> bytes:
    return build_zip(EXAMPLE_ROWS, start="2023-10", end="2023-10", generated_by="template")


def build_xlsx(
    tables: dict[str, list[list[str]]],
    *,
    start: str,
    end: str,
    version: int = pk.VERSION,
    basis: str | None = pk.ACCRUAL,
) -> bytes:
    import openpyxl
    from openpyxl.styles import Font

    book = openpyxl.Workbook()
    manifest = book.active
    manifest.title = "manifest"
    manifest.append(["key", "value"])
    for key, value in (
        ("format", pk.FORMAT),
        ("version", version),
        *((("basis", basis),) if version != 1 and basis is not None else ()),
        ("association", "Example Homeowners' Association"),
        ("source", "Management company monthly financial reports"),
        ("period_start", start),
        ("period_end", end),
        ("generated_by", "historic data template"),
        ("unaudited", "TRUE"),
    ):
        manifest.append([key, value])
    for name in pk.FILES:
        if name in tables:
            manifest.append([f"{name}.csv", len(tables[name])])
    bold = Font(bold=True)
    for name in pk.FILES:
        if name not in tables:
            continue
        sheet = book.create_sheet(name)
        sheet.append(pk.FILES[name])
        for cell in sheet[1]:
            cell.font = bold
        for row in tables[name]:
            sheet.append(row)
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                cell.number_format = "@"  # keep "2023-10" and "1850.00" as written
        sheet.freeze_panes = "A2"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def template_xlsx() -> bytes:
    return build_xlsx(EXAMPLE_ROWS, start="2023-10", end="2023-10")


HOWTO = [
    (
        "lines.csv",
        "One row per income or spending line in a month: the month (YYYY-MM), the fund "
        # us-english: keep (names the import's kind column)
        "(operating or reserve), the kind (income, expense, transfer_in, transfer_out), the "
        "source's category code and label, the amount (two decimal places, never zero; a minus "
        "sign only on an income or expense line, for a credit or reversal of that category, "
        "e.g. -2050.00 for a snow removal charge partly backed out), a short description and "
        "where it came from (the report and page). Transfers are always positive. A transfer "
        "between funds appears once on each side with the same source_ref.",
    ),
    (
        "balances.csv",
        "One row per bank account (operating or reserve) at each month end, with the date and "
        "the bank balance (a minus sign only if the account was overdrawn).",
    ),
    (
        "budgets.csv",
        "One row per budget line: the fiscal year, the month (1 to 12, the calendar month; "
        # us-english: keep (names the import's kind column)
        "empty for an annual amount, spread evenly), the fund, kind, category and amount.",
    ),
    (
        "collections.csv",
        "One row per month: how many homes there were, were billed and paid, the monthly "
        "assessment, the total prepaid and how many homes had prepaid, and the total owed. "
        "Totals only: never a home, an owner or an account.",
    ),
    (
        "reconciling.csv",
        "Version 2, optional. One row per item that explains why a fund's bank balance "
        "differs from its books at a month end: the month, the fund, the item (receivables, "
        "payables, prepaids, uncleared_checks, deposits_in_transit, interfund, equity or "
        "other), the amount (signed, two decimal places: positive when the bank is higher than "
        "the books; each amount is the month's change, not the outstanding position), a short "
        "description and where it came from. Besides this file, a minus sign is allowed only "
        "on an overdrawn bank balance and on an income or expense line (a credit or reversal).",
    ),
    (
        "manifest.json",
        "The package's label: format hoa-historic, version 2, the basis (accrual or "
        "modified_cash), the period, and for each CSV its row count and SHA-256. The exporter "
        "writes it; in the workbook it is the manifest sheet (key and value, each sheet's row "
        "count, no SHA-256). Version 1 packages (no basis, no reconciling.csv) are still "
        "accepted; their months carry 'basis not stated'.",
    ),
]
